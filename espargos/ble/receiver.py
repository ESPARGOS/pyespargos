"""Pool-owned BLE event assembly, independent of advertisers and visualization."""

from dataclasses import replace
import threading
import numpy as np

from espargos.delivery.subscriptions import ClusterSource
from espargos.delivery.assembler import ClusterAssembler
from espargos.delivery.board_clocks import BoardClocks
from espargos.calibration import Sensor, CalibrationError, Calibration
from .cluster import BLECluster
from .packet import BLEPacket
from . import iq
from .association import board_time, packet_candidates
from espargos.ble import control as ble_control

__all__ = ["BLEReceiver", "BLECalibrationError"]


class BLECalibrationError(CalibrationError):
    """No applicable BLE phase calibration is available."""


class BLEReceiver(ClusterAssembler):
    """Obtain through ``pool.ble`` and process using ``pool.run()`` or its worker.

    Construction subscribes without changing modes, tuning, gain or reference TX.
    All qualified packet types are assembled, including non-advertising PDUs.
    CRC validity remains separate from packet detection.
    An event holds the captures of one transmission from every board that
    received it.

    Consumers receive raw BLECluster objects. Phase estimation and calibration
    are explicit operations. Partial clusters and early discovery use ordinary
    cluster callback predicates, just as other receivers do.
    """

    def __init__(self, owner, settle_timeout=1.0, max_clusters=48):
        if settle_timeout <= 0 or max_clusters < 1:
            raise ValueError("Require positive settle timeout and cache limit")
        super().__init__(owner)
        self.measurements = ClusterSource(self, BLECluster)
        self.settle_timeout = float(settle_timeout)
        self.max_clusters = int(max_clusters)
        self._expected = np.ones(self.shape, bool)
        self._epochs = {}
        self._board_clocks_seen = {}
        self._generations = {}
        self._calibrated_epochs = {}
        self._last_states = {}
        self._measured_states = {}
        self._models = {}
        self._hosts = tuple(b.host for b in self.boards)
        self._board_clocks = getattr(owner, "_board_clocks", None) or BoardClocks()
        self._board_channel = {}
        self._state_lock = threading.RLock()
        self._control_lock = threading.Lock()
        self.dropped = 0
        try:
            for b, board in enumerate(self.boards):
                self._subscribe_sensor_messages(b, BLEPacket)
        except Exception:
            self._close()
            raise

    def _expected_for(self, cluster):
        # Every BLE sensor that listens on the packet's channel can report it.
        mask = np.zeros(self.shape, bool)
        channel = cluster.packet.channel
        for b in range(len(self.boards)):
            if self._board_channel.get(b, channel) == channel:
                mask[b] = self._expected[b]
        return mask

    def _complete(self, cluster):
        expected = self._expected_for(cluster)
        return bool(np.any(expected) and np.all(cluster.completion[expected]))

    def _get_cluster_cache_name(self, board_index, sensor_message):
        return "packets"

    def _get_cluster_key(self, board_index, sensor_message):
        p = sensor_message.payload
        return board_index, p.clock_epoch, p.generation, p.settings, p.identity, p.time_us, p.sequence

    def _resolve_cluster_key(self, cache_name, proposed_key, cache, board_index, sensor_message):
        candidates = packet_candidates(cache.values(), board_index, sensor_message, self._board_clocks)
        if len(candidates) > 1:
            self.dropped += 1
            return None
        return candidates[0].event_key if candidates else proposed_key

    def _create_cluster(self, cache_name, cluster_key, board_index, first_message):
        cluster = BLECluster(cluster_key, board_index, first_message.payload, self.board_revisions)
        cluster._hosts = self._hosts
        cluster.calibration = self._owner.calibrations.snapshot
        return cluster

    def _expire_cluster_caches(self):
        # A busy advertiser can fill the cache before the time limit. Offer
        # these partial events to subscribers once, after the current batch.
        with self._cluster_lock:
            cache = self._cluster_caches.get("packets", {})
            evicted = []
            while len(cache) > self.max_clusters:
                key = next(iter(cache))
                evicted.append((key, cache.pop(key)))
        for key, cluster in evicted:
            # Complete events stay in the cache to disambiguate repetitions.
            # Only an early eviction of an incomplete event costs us reports.
            if not cluster.settled:
                self.dropped += 1
                self._on_cluster_expired("packets", key, cluster)
        super()._expire_cluster_caches()

    def _add_sensor_message(self, board_index, message):
        p = message.payload
        with self._state_lock:
            if not p.synchronized:
                return None
            clock, previous_clock = self._board_clocks_seen.get(board_index, (None, None))
            if p.clock_epoch != clock:
                if p.clock_epoch == previous_clock:
                    return None
                self._board_clocks_seen[board_index] = p.clock_epoch, clock
                if clock is not None:
                    # The controller starts its configuration counter again on boot, and its timestamp counter too.
                    self._board_clocks.forget(board_index)
                    self._invalidate_board(board_index)
                    self._generations.pop(board_index, None)
                    self._reset_reports(board_index)
            generation = self._generations.get(board_index)
            if generation is not None and p.generation != generation:
                if not 0 < (p.generation - generation) & 0xFFFFFFFF < 0x80000000:
                    return None
                self._invalidate_board(board_index)
                self._reset_reports(board_index)
            self._generations[board_index] = p.generation
            key = board_index, message.sensor_index
            current = p.clock_epoch, p.receiver_epoch, p.generation, p.settings
            previous = self._epochs.get(key)
            if previous is not None:
                if previous[0] != current:
                    self._invalidate_board(board_index)
                elif not 0 < (p.sequence - previous[1]) & 0xFFFFFFFF < 0x80000000:
                    return None
            calibrated = self._calibrated_epochs.get(board_index)
            if calibrated is not None and message.sensor_index in calibrated and calibrated[message.sensor_index] != (p.clock_epoch, p.receiver_epoch):
                # apply_config clears packet sequencing, but a preserved
                # calibration still has to witness the same hardware epoch.
                self._invalidate_board(board_index)
            if previous is None or previous[0] != current:
                self._last_states[key] = p
            self._epochs[key] = current, p.sequence
            self._board_channel[board_index] = p.channel
            if not p.qualified:
                return None
            updated = super()._add_sensor_message(board_index, message)
            if updated is not None:
                cluster = updated[2]
                if board_index not in cluster._clocked:
                    # Record each board pair once per transmission, even if
                    # more sensors from the first board arrive later.
                    cluster._clocked.add(board_index)
                    for other in cluster._contexts:
                        if other != board_index:
                            self._board_clocks.observe(other, board_time(cluster, other), board_index, p.time_us)
            return updated

    def _on_cluster_updated(self, cache_name, cluster_key, cluster):
        cluster.settled = self._complete(cluster)
        self._try_callbacks(cluster, final=cluster.settled)
        # Retain even delivered events until expiry so late peer captures still
        # see all candidates and cannot contaminate a different repeated PDU.
        return False

    def _get_cluster_cache_timeout(self, cache_name):
        return self.settle_timeout

    def _on_cluster_expired(self, cache_name, cluster_key, cluster):
        if not cluster.settled:
            cluster.settled = True
            self._try_callbacks(cluster, final=True, expired=True)
        return False

    def _board_sensors(self, board_index):
        return tuple(Sensor(self.boards[board_index].host, a) for a in range(8))

    def _invalidate_board(self, board_index):
        """Caller holds state lock. Do not mix receiver epochs or retain calibration."""
        if self._calibrated_epochs.pop(board_index, None) is not None:
            self._owner.calibrations.forget(self._board_sensors(board_index), mode="ble")
        self._drop_events(board_index)

    def _reset_reports(self, board_index):
        # A board-wide change starts all sensor sequences together. Leaving
        # individual old epochs here would discard the new event once for
        # every antenna reporting its first packet.
        self._epochs = {k: v for k, v in self._epochs.items() if k[0] != board_index}
        self._last_states = {k: v for k, v in self._last_states.items() if k[0] != board_index}

    def modes_changed(self, board_index, before, after) -> None:
        if any(old != new and "ble" in (old, new) for old, new in zip(before, after)):
            self._invalidate(self._board_sensors(board_index))

    def _invalidate(self, sensors=None):
        """Discard corrections after external mode, tuning or gain changes."""
        hosts = None if sensors is None else {s.host for s in sensors}
        with self._state_lock:
            for b, board in enumerate(self.boards):
                if hosts is None or board.host in hosts:
                    self._invalidate_board(b)
                    self._reset_reports(b)

    def _tracked_states(self):
        """Current state of each BLE sensor from its latest packet, without hardware I/O."""
        from .calibration import state_of

        with self._state_lock:
            packets = dict(self._last_states)
            states = {sensor: state for b, measured in self._measured_states.items() if b in self._calibrated_epochs for sensor, state in measured.items()}
        states.update({state.sensor: state for (b, a), p in packets.items() for state in [state_of(self._hosts[b], a, p)] if p.rf_switch_mode != 1})
        return states

    def _published(self, group):
        """Remember the receiver epochs a published group was measured in, board by board."""
        with self._state_lock:
            for b, host in enumerate(self._hosts):
                states = {c.state.sensor: c.state for c in group.corrections if c.state.sensor.host == host}
                if states:
                    self._calibrated_epochs[b] = {sensor.index: state.session for sensor, state in states.items()}
                    # A measurement is itself an observation of these sensors, until a packet shows otherwise.
                    self._measured_states[b] = states

    def _drop_events(self, board_index):
        self._clear_cluster_cache("packets", matching=lambda cluster: board_index in cluster._contexts)

    def _apply_settings(self, config, board_indices):
        """Write board-wide live BLE settings, keeping the reference where the change allows it.

        RF input, board-wide gain and capture length/rate preserve the
        reference correction. They do not retune the held oscillator. Sample
        timestamps give the relative timing of each capture. Other
        configuration changes and unexpected receiver epochs invalidate it.
        """
        from dataclasses import replace as _replace

        with self._control_lock:
            for b in board_indices:
                with self._state_lock:
                    board = self.boards[b]
                    previous = ble_control.get_config(board)
                    store = self._owner.calibrations
                    retained = store.snapshot.select(sensors=self._board_sensors(b), mode="ble")
                    self._drop_events(b)
                    try:
                        state = ble_control.set_config(board, config)
                    except Exception:
                        self._invalidate_board(b)
                        raise
                    preserved = all(previous.get(k) == state.get(k) for k in ble_control.CONFIG_KEYS if k not in ("rf_switch", "rx_gain", "gain_mode", "decimation"))
                    if previous.get("gain_mode") != state.get("gain_mode") and "expert" in (previous.get("gain_mode"), state.get("gain_mode")):
                        preserved = False
                    if retained.groups and preserved:
                        # Move the stored corrections to the new settings. They stay in their group, which can span boards.
                        settings = ble_control.packet_settings(state)
                        moved = {}
                        for group in retained.groups:
                            for c in group.corrections:
                                word = settings[c.state.sensor.index] if isinstance(settings, tuple) else settings
                                moved[c.state] = _replace(c.state, settings=(("generation", state["generation"]), ("settings", word)))
                        store.update(lambda current: current.rebind(moved))
                        self._measured_states[b] = {new.sensor: new for new in moved.values()}
                    else:
                        self._invalidate_board(b)
                    self._generations[b] = state["generation"]
                    self._reset_reports(b)

    def packet_iq(self, cluster) -> iq.BLEPacketIQ:
        """Align packet IQ without correcting receiver phase or delay.

        A matching calibration supplies the clock offsets for sample timestamps.
        Otherwise the receiver estimates the offsets by waveform correlation.
        """

        try:
            _, model = self._model(cluster, None)
        except BLECalibrationError:
            return iq.align_packet_iq(cluster)
        return iq.align_packet_iq(cluster, model.clock_offsets)

    def _model(self, cluster, calibration):
        from .calibration import DenseResponse

        calibration = cluster.calibration if calibration is None else getattr(calibration, "snapshot", calibration)
        try:
            group = calibration.resolve(cluster.states.values())
        except (KeyError, ValueError) as error:
            references = len(calibration.partition(cluster.states.values()))
            if references > 1:
                raise BLECalibrationError(f"The reporting sensors use {references} separate phase references. Subscribe with sensors= for the sensors of one reference") from error
            raise BLECalibrationError("No matching BLE reference for this packet’s settings and receiver epochs") from error
        cached = self._models.get(id(group))
        if cached is None or cached[0] is not group:
            if len(self._models) > 64:
                self._models.clear()
            cached = self._models[id(group)] = group, DenseResponse.of(group, self._hosts, self.board_revisions)
        return cached

    def apply_calibration(self, cluster, *, calibration=None) -> iq.BLEPacketIQ:
        """Time-align the packet and apply its measured reference to the full IQ waveform.

        Uses the calibration that was active when the packet was received, or
        the one supplied. Sensors without sample timestamps contain NaN.

        :raises BLECalibrationError: If the calibration does not match the
            reporting sensors or automatic gain metadata is missing.
        """
        if (cluster.packet.settings >> 24) & 0xFF == 1:
            if any(not p.gain_reported for p in cluster._packets[cluster.completion]):
                raise BLECalibrationError("BLE AGC phase requires packet gain metadata. Update sensor firmware")

        model = self._model(cluster, calibration)[1]
        return iq.align_packet_iq(cluster, model.clock_offsets).corrected(model)

    def reference_id(self, cluster, *, calibration=None) -> str | None:
        """The phase reference of this packet's correction, or None without a matching calibration.

        Packets with equal IDs can be combined coherently.
        """
        try:
            return self._model(cluster, calibration)[0].reference_id
        except BLECalibrationError:
            return None

    def _calibrate(self, sensors, *, samples=8, timeout=8.0, reference_address=None):
        """Measure narrowband phase on REF and restore the previous antenna input.

        Each sensor needs ``samples`` measurements with the same reference sensor.
        Only advertisements from the reference transmitter are accepted. Its address
        comes from the dedicated reference controller or the local board. Supply
        ``reference_address`` when using an external reference generator.

        Requires active BLE receivers, LE1M or LE2M, and a reference signal on
        the selected channel. Acquisition also processes packets when called
        without a background worker. Acquisition temporarily selects manual gain using the
        configured rx_gain index. The previous gain mode and RF input are restored
        on success and failure. PCB reference propagation delays are
        removed using the board revision. No persistent settings or TX policy change.
        The selected sensors of a clock group receive the same advertisements
        and form one group.
        """
        from .calibration import calibrate

        groups = []
        with self._owner._lock:
            if reference_address is None:
                self._owner._read_clocks()
            selection = {}
            for b, board in enumerate(self.boards):
                indices = [s.index for s in sensors if s.host == board.host]
                if indices:
                    selection.setdefault(self._owner._clock_by_host[board.host], {})[b] = indices
            for clock, boards in selection.items():
                group = self._owner._publish_calibration(calibrate(self, clock, boards, samples, timeout, reference_address))
                self._published(group)
                groups.append(group)
        return Calibration(tuple(groups), {"method": "ble-reference"})
