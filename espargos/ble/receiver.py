"""Pool-owned BLE event assembly, independent of advertisers and visualization."""

from dataclasses import replace
import threading
import numpy as np

from espargos.delivery.subscriptions import ClusterSource
from espargos.delivery.assembler import ClusterAssembler
from espargos.calibration import Sensor, CalibrationError, Calibration
from .cluster import BLECluster
from .packet import BLEPacket
from .association import packet_candidates
from espargos.ble import control as ble_control

__all__ = ["BLEReceiver", "BLECalibrationError"]


class BLECalibrationError(CalibrationError):
    """No applicable BLE phase calibration is available."""


class BLEReceiver(ClusterAssembler):
    """Obtain through ``pool.ble`` and process using ``pool.run()`` or its worker.

    Construction subscribes without changing modes, tuning, gain or reference TX.
    All qualified packet types are assembled, including non-advertising PDUs.
    CRC validity remains separate from packet detection.
    Events are currently assembled per board. A capture is pool-shaped and
    lists the sensors that reported, so nothing in the API depends on that.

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
        self._board_clocks = {}
        self._generations = {}
        self._calibrated_epochs = {}
        self._last_states = {}
        self._measured_states = {}
        self._models = {}
        self._hosts = tuple(b.host for b in self.boards)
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
        mask = np.zeros(self.shape, bool)
        mask[cluster.board_index] = self._expected[cluster.board_index]
        return mask

    def _complete(self, cluster):
        b = cluster.board_index
        expected = self._expected[b]
        return bool(np.any(expected) and np.all(cluster.completion[b][expected]))

    def _get_cluster_cache_name(self, board_index, sensor_message):
        return "packets"

    def _get_cluster_key(self, board_index, sensor_message):
        p = sensor_message.payload
        return board_index, p.clock_epoch, p.generation, p.settings, p.identity, p.time_us, p.sequence

    def _resolve_cluster_key(self, cache_name, proposed_key, cache, board_index, sensor_message):
        candidates = packet_candidates(cache.values(), board_index, sensor_message)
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
            self.dropped += len(evicted)
        for key, cluster in evicted:
            self._on_cluster_expired("packets", key, cluster)
        super()._expire_cluster_caches()

    def _add_sensor_message(self, board_index, message):
        p = message.payload
        with self._state_lock:
            if not p.synchronized:
                return None
            clock, previous_clock = self._board_clocks.get(board_index, (None, None))
            if p.clock_epoch != clock:
                if p.clock_epoch == previous_clock:
                    return None
                self._board_clocks[board_index] = p.clock_epoch, clock
                if clock is not None:
                    # The controller starts its configuration counter again on boot.
                    self._invalidate_board(board_index)
                    self._generations.pop(board_index, None)
                    self._epochs = {k: v for k, v in self._epochs.items() if k[0] != board_index}
            generation = self._generations.get(board_index)
            if generation is not None and p.generation != generation:
                if not 0 < (p.generation - generation) & 0xFFFFFFFF < 0x80000000:
                    return None
                self._invalidate_board(board_index)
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
            if p.qualified:
                return super()._add_sensor_message(board_index, message)
            return None

    def _on_cluster_updated(self, cache_name, cluster_key, cluster):
        self._try_callbacks(cluster, final=self._complete(cluster))
        # Retain even delivered events until expiry so late peer captures still
        # see all candidates and cannot contaminate a different repeated PDU.
        return False

    def _get_cluster_cache_timeout(self, cache_name):
        return self.settle_timeout

    def _on_cluster_expired(self, cache_name, cluster_key, cluster):
        cluster.settled = True
        self._try_callbacks(cluster, final=True, expired=True)
        return False

    def _board_sensors(self, board_index):
        return tuple(Sensor(self.boards[board_index].host, a) for a in range(8))

    def _invalidate_board(self, board_index):
        """Caller holds state lock. Do not mix receiver epochs or retain calibration."""
        if self._calibrated_epochs.pop(board_index, None) is not None:
            self._owner.calibrations.forget(self._board_sensors(board_index), mode="ble")
        with self._cluster_lock:
            cache = self._cluster_caches.get("packets", {})
            for key in [k for k, c in cache.items() if c.board_index == board_index]:
                cache.pop(key)

    def modes_changed(self, board_index, before, after):
        if any(old != new and "ble" in (old, new) for old, new in zip(before, after)):
            self._invalidate(self._board_sensors(board_index))

    def _invalidate(self, sensors=None):
        """Discard corrections after external mode, tuning or gain changes."""
        hosts = None if sensors is None else {s.host for s in sensors}
        with self._state_lock:
            for b, board in enumerate(self.boards):
                if hosts is None or board.host in hosts:
                    self._invalidate_board(b)

    def _tracked_states(self):
        """Current state of each BLE sensor from its latest packet, without hardware I/O."""
        from .calibration import state_of

        with self._state_lock:
            packets = dict(self._last_states)
            states = {sensor: state for b, measured in self._measured_states.items() if b in self._calibrated_epochs for sensor, state in measured.items()}
        states.update({state.sensor: state for (b, a), p in packets.items() for state in [state_of(self._hosts[b], a, p)] if p.rf_switch_mode != 1})
        return states

    def _published(self, board_index, group):
        with self._state_lock:
            self._calibrated_epochs[board_index] = {c.state.sensor.index: c.state.session for c in group.corrections}
            # A measurement is itself an observation of these sensors, until a packet shows otherwise.
            self._measured_states[board_index] = {c.state.sensor: c.state for c in group.corrections}

    def _apply_settings(self, config, board_indices):
        """Write board-wide live BLE settings, keeping the reference where the change allows it.

        RF input, board-wide gain and capture length/rate preserve the
        reference correction. They do not retune the held oscillator. Capture
        timing is estimated per packet, with rate-aware IF correction. Other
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
                    self._invalidate_board(b)
                    state = ble_control.set_config(board, config)
                    preserved = all(previous.get(k) == state.get(k) for k in ble_control.CONFIG_KEYS if k not in ("rf_switch", "rx_gain", "gain_mode", "decimation"))
                    if previous.get("gain_mode") != state.get("gain_mode") and "expert" in (previous.get("gain_mode"), state.get("gain_mode")):
                        preserved = False
                    if retained.groups and preserved:
                        settings = ble_control.packet_settings(state)
                        groups = []
                        for group in retained.groups:
                            corrections = []
                            for c in group.corrections:
                                word = settings[c.state.sensor.index] if isinstance(settings, tuple) else settings
                                corrections.append(_replace(c, state=_replace(c.state, settings=(("generation", state["generation"]), ("settings", word)))))
                            groups.append(_replace(group, corrections=tuple(corrections)))
                            self._published(b, groups[-1])
                        store.publish(Calibration(tuple(groups)))
                    self._generations[b] = state["generation"]
                    self._epochs = {k: v for k, v in self._epochs.items() if k[0] != b}
                    self._last_states = {k: v for k, v in self._last_states.items() if k[0] != b}

    def packet_iq(self, cluster):
        """Time-align this packet across receivers and return its uncalibrated IQ."""
        from .iq import align_packet_iq

        return align_packet_iq(cluster)

    def _model(self, cluster, calibration):
        from .calibration import DenseResponse

        calibration = cluster.calibration if calibration is None else getattr(calibration, "snapshot", calibration)
        try:
            group = calibration.resolve(cluster.states.values())
        except (KeyError, ValueError) as error:
            raise BLECalibrationError("No matching BLE reference for this packet’s settings and receiver epochs") from error
        cached = self._models.get(id(group))
        if cached is None or cached[0] is not group:
            if len(self._models) > 64:
                self._models.clear()
            cached = self._models[id(group)] = group, DenseResponse.of(group, self._hosts, self.board_revisions)
        return cached

    def apply_calibration(self, cluster, *, calibration=None):
        """Time-align the packet and apply its measured reference to the full IQ waveform.

        Uses the calibration that was active when the packet was received, or
        the one supplied. Sensors without a correction contain NaN.
        """
        if (cluster.packet.settings >> 24) & 0xFF == 1:
            if any(not p.gain_reported for p in cluster._packets[cluster.completion]):
                raise BLECalibrationError("BLE AGC phase requires packet gain metadata. Update sensor firmware")
        return self.packet_iq(cluster).corrected(self._model(cluster, calibration)[1])

    def reference_id(self, cluster, *, calibration=None):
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
        Returns one group per board until events are associated across boards.
        """
        from .calibration import calibrate

        groups = []
        with self._owner._lock:
            if reference_address is None:
                self._owner._read_clocks()
            for b, board in enumerate(self.boards):
                indices = [s.index for s in sensors if s.host == board.host]
                if not indices:
                    continue
                group = self._owner._publish_calibration(calibrate(self, b, samples, timeout, reference_address, indices))
                self._published(b, group)
                groups.append(group)
        return Calibration(tuple(groups), {"method": "ble-reference"})
