#!/usr/bin/env python

"""WiFi reception, scheduled transmission and calibration across a pool.

Groups per-sensor CSI into packet clusters and matches them with TX reports.
"""

from uuid import uuid4

import numpy as np

from espargos.delivery.subscriptions import ClusterSource
from . import cfo
from .native import calibration as csi_calibration
from . import association as csi_association
from espargos import board
from .native import cluster as csi_cluster
from .native import packet as csi_packet
from .tx import packet as wifi_tx_packet
from espargos.hardware import sensor
from .tx import schedule as wifi_tx
from . import frames as wifi
from espargos.delivery.assembler import ClusterAssembler
from espargos.sensor_calibration import ClockReferenceScope
from espargos.delivery.cluster import SensorCluster
from espargos.calibration import Antenna, CalibrationError

__all__ = ["WiFiTransceiver", "CalibrationError"]


# WiFi configuration fields that legitimately differ between boards. Pool-wide
# reads and writes must leave these board-local calibration settings untouched.
WIFI_CONFIG_PER_BOARD_KEYS = {
    "calib-source",
    "calib-mode",
    "calib-txpower",
    "calib-interval",
}

_CACHE_OTA = "ota"
_CACHE_CALIBRATION = "calibration"


class WiFiTransceiver(ClusterAssembler):
    """WiFi reception, scheduled transmission, calibration and TX/CSI association."""

    def __init__(
        self,
        owner,
        ota_cache_timeout=5,
        gain_phase_compensation=True,
    ):
        """
        Constructor for the WiFiTransceiver class.

        :param owner: The owning Pool. Obtain this transceiver through ``pool.wifi``.
        :param ota_cache_timeout: Optional. The timeout in seconds after which over-the-air CSI data is considered stale and discarded
                                  if the cluster is not complete
        :param gain_phase_compensation: Whether to correct the deterministic
                                        phase jumps caused when AGC switches
                                        analog gain elements. When enabled
                                        (the default), each sensor's reported
                                        gain-table index selects a fixed,
                                        hardware-characterized phase correction
                                        that is applied whenever CSI is
                                        deserialized. The correction rotates
                                        phase without changing amplitude.
                                        Disabling it returns CSI without this
                                        additional rotation.
        """
        super().__init__(owner)
        self.frames = ClusterSource(self, csi_cluster.CSICluster)
        self._expected = np.ones(self.shape, dtype=bool)
        # Matching timestamps within FRAME_TIMESTAMP_TOLERANCE_NS is not transitive, so it cannot define dictionary-key equality.
        # Group candidates by exact Wi-Fi frame key, then check signatures and timestamp tolerance within that group.
        self._association_index: dict[str, dict[wifi.WiFiFrameKey, set[wifi.WiFiFrameKey | csi_association.FrameCandidate]]] = {}

        self._ota_cache_timeout = ota_cache_timeout
        self._emit_calibration_csi = False
        self._gain_phase_enabled = bool(gain_phase_compensation)
        self._association_last_timestamp_us: dict[tuple[int, int], int] = {}
        self._measured_times = {}
        self._capture_states = {}
        self._packet_calibrations = None
        self._association_serial = 0
        self._association_stats = {
            "observations": 0,
            "dropped_without_calibration": 0,
            "dropped_without_timestamp": 0,
            "dropped_ambiguous": 0,
            "clusters_created": 0,
            "observations_matched": 0,
            "max_timestamp_residual_ns": 0,
        }

        for board_index, board_obj in enumerate(self.boards):
            wifi_rx = board_obj.wifi_rx
            wifi_tx = board_obj.wifi_tx
            self._subscribe_sensor_messages(
                board_index,
                wifi_rx,
                wifi_rx.subscribe_csi,
            )
            self._subscribe_sensor_messages(
                board_index,
                wifi_tx,
                wifi_tx.subscribe_reports,
            )

        self._calibration: csi_calibration.CSICalibration | None = None
        # Native CSI has no hardware phase epoch. Distinguish references even
        # when two pool instances observe the same board at the same settings.
        epoch = uuid4().int
        self._wifi_calibration_epochs = {Antenna(b.host, a): epoch for b in self.boards for a in range(8)}

    def get_calibration_states(self):
        """Read WiFi calibration states keyed by hardware :class:`Antenna`.

        Checks current channels, modes and boot IDs. WiFi has no hardware
        calibration epoch. Call :meth:`invalidate_calibration` after external
        retunes/restarts, even if restoring the same settings.
        """
        from .native.scoped_calibration import states

        return states(self)

    def modes_changed(self, board_index, before, after):
        changed = [Antenna(self.boards[board_index].host, a) for a, (old, new) in enumerate(zip(before, after)) if old != new and "wifi" in (old, new)]
        if changed:
            self.invalidate_calibration(antennas=changed)

    def invalidate_calibration(self, *, antennas=None):
        """Invalidate all WiFi corrections, or only the specified antennas."""
        if antennas is not None:
            antennas = set(antennas)
            if not antennas <= self._wifi_calibration_epochs.keys():
                raise ValueError("Calibration antennas must belong to this pool")
        self._invalidate_association_timebase("calibration explicitly invalidated", antennas=antennas)

    def _calibration_for(self, cluster, *, calibration=None):
        """Return the correction for the reporting antennas, or None without a common reference."""
        from .native.scoped_calibration import WiFiPacketCalibrations

        if calibration is not None:
            return WiFiPacketCalibrations(self.boards, calibration, cluster._capture_states).for_cluster(cluster)
        return cluster._packet_calibrations.for_cluster(cluster) if cluster._packet_calibrations else None

    def apply_calibration(self, cluster, csi_format="lltf", *, calibration=None):
        """Correct this packet on its subcarrier grid. Unmeasured antennas contain NaN."""
        formats = {"lltf": "lltf", "ht20": "ht20ltf", "ht40": "ht40ltf", "he20": "he20ltf"}
        if csi_format not in formats or not getattr(cluster, "has_" + formats[csi_format]):
            raise ValueError(f"Packet does not contain {csi_format} CSI")
        correction = self._calibration_for(cluster, calibration=calibration)
        if correction is None:
            raise CalibrationError("No common WiFi calibration for the reporting antennas on this channel")
        return correction.apply(csi_format, getattr(cluster, "deserialize_csi_" + formats[csi_format])())

    def set_rf_switch(self, state: sensor.RFSwitchState | dict[int, sensor.RFSwitchState]):
        """
        Set RF switch state for all boards in the pool.

        :param state: A common RF switch state or a mapping of antenna IDs to states on each board.
        """
        for board in self.boards:
            board.wifi_rx.set_rf_switch(state)

    @staticmethod
    def _common_setting(values, what, ignore_keys=()):
        """Read a common value without changing any board's configuration."""
        if not values:
            raise ValueError(f"{what}: no boards in pool")

        def comparable(value):
            return {k: v for k, v in value.items() if k not in ignore_keys} if isinstance(value, dict) else value

        first = comparable(values[0])
        for index, value in enumerate(values[1:], 1):
            if comparable(value) != first:
                raise ValueError(f"{what}: boards 0 and {index} differ; read or configure each Board explicitly")
        return values[0]

    def get_rf_switch(self) -> sensor.RFSwitchState | dict[int, sensor.RFSwitchState]:
        """
        Get the common RF switch state, raising if boards disagree.

        :return: The common RF switch state or per-antenna mapping shared by the boards.
        """
        if not self.boards:
            raise ValueError("No boards in pool to get RF switch state from")

        states = [b.wifi_rx.get_rf_switch() for b in self.boards]
        return self._common_setting(
            states,
            "RF switch state",
        )

    def set_mac_filter(self, mac_filter: dict):
        """
        Set the MAC address filter for all boards in the pool. Will only accept packets from the specified MAC address.

        This is forwarded to :meth:`pyespargos.board_wifi_rx.WiFiRxCapability.set_mac_filter` for each board.
        """
        for board in self.boards:
            board.wifi_rx.set_mac_filter(mac_filter)

    def clear_mac_filter(self):
        """
        Clear the MAC address filter for all boards in the pool.
        """
        for board in self.boards:
            board.wifi_rx.clear_mac_filter()

    def get_mac_filter(self) -> dict:
        """
        Return MAC filter configuration, raising if boards disagree.

        This is forwarded to :meth:`pyespargos.board_wifi_rx.WiFiRxCapability.get_mac_filter` for each board.
        """
        filters = [b.wifi_rx.get_mac_filter() for b in self.boards]
        return self._common_setting(
            filters,
            "MAC filter",
        )

    def get_csi_acquisition_config(self) -> dict:
        """
        Return CSI acquire config, raising if boards disagree.
        """
        cfgs = [b.wifi_rx.get_csi_acquisition_config() for b in self.boards]
        return self._common_setting(
            cfgs,
            "CSI acquire config",
        )

    def set_csi_acquisition_config(self, config: dict):
        """
        Set CSI acquisition configuration on all boards in this pool and sanity-check that all boards
        end up with the same config.

        This is forwarded to :meth:`pyespargos.board_wifi_rx.WiFiRxCapability.set_csi_acquisition_config` for each board.
        For the expected JSON/dict format, refer to that method's documentation.

        :param config: CSI acquisition configuration dict to apply to all boards.
        :raises EspargosUnexpectedResponseError: If any board returns an unexpected response.
        """
        for b in self.boards:
            b.wifi_rx.set_csi_acquisition_config(config)
        _ = self.get_csi_acquisition_config()

    def get_cfo_correction(self) -> dict:
        """
        Return CFO correction config, raising if boards disagree.
        """
        configs = [b.wifi_rx.get_cfo_correction() for b in self.boards]
        return self._common_setting(
            configs,
            "CFO correction",
        )

    def set_cfo_correction(self, auto: bool, value: int = 0):
        """
        Configure CFO correction on all boards in this pool.
        """
        for b in self.boards:
            b.wifi_rx.set_cfo_correction(auto, value)
        _ = self.get_cfo_correction()

    def set_cfo_correction_hz(self, auto: bool, value_hz: float = 0):
        """Configure automatic or fixed CFO in Hz on every board.

        See :meth:`espargos.wifi.native.capability.WiFiRxCapability.set_cfo_correction_hz`.
        """
        self.set_cfo_correction(auto, cfo.correction_hz_to_raw(value_hz))

    def get_cfo_correction_hz(self) -> dict:
        """Return common ``auto`` and quantized ``value_hz`` settings."""
        config = self.get_cfo_correction()
        return {"auto": config["auto"], "value_hz": cfo.correction_raw_to_hz(config["value"])}

    def get_gain_settings(self) -> dict:
        """
        Return gain settings, raising if boards disagree.
        """
        settings = [b.wifi_rx.get_gain_settings() for b in self.boards]
        return self._common_setting(
            settings,
            "Gain settings",
        )

    def set_gain_settings(self, settings: dict):
        """
        Set gain settings on all boards in this pool.

        This is forwarded to :meth:`pyespargos.board_wifi_rx.WiFiRxCapability.set_gain_settings` for each board.
        Values may be scalars, board-local ``(row, column)`` arrays applied to every
        board, or pool-wide ``(board, row, column)`` arrays.

        :param settings: Gain settings dict to apply to all boards.
        :raises EspargosUnexpectedResponseError: If any board returns an unexpected response.
        """
        per_board_settings = [dict() for _ in self.boards]
        for key, value in settings.items():
            array = np.asarray(value)
            if array.shape == self.shape:
                for board_index in range(len(self.boards)):
                    per_board_settings[board_index][key] = array[board_index]
            else:
                for board_settings in per_board_settings:
                    board_settings[key] = value

        for board_obj, board_settings in zip(self.boards, per_board_settings):
            board_obj.wifi_rx.set_gain_settings(board_settings)

    def get_wifi_channel_overrides(self) -> dict:
        """
        Return per-sensor WiFi channel overrides, raising if boards disagree.
        """
        settings = [b.wifi_rx.get_channel_overrides() for b in self.boards]
        return self._common_setting(
            settings,
            "WiFi channel overrides",
        )

    def set_wifi_channel_overrides(self, settings: dict, *, board_index=None, antennas=None):
        """
        Set per-sensor WiFi channel overrides on all boards in this pool and sanity-check that all boards end up with the same settings.

        This is forwarded to :meth:`pyespargos.board_wifi_rx.WiFiRxCapability.set_channel_overrides` for each board.
        For the expected JSON/dict format, refer to that method's documentation.

        ``board_index`` optionally scopes the write to one board. ``antennas``
        identifies the hardware IDs changed by a prepared per-sensor update.
        Other entries in settings must retain their previous channel values.
        Calibration is invalidated even when a write loses its reply.

        :param settings: Per-sensor WiFi channel override settings dict to apply to all boards.
        :raises EspargosUnexpectedResponseError: If any board returns an unexpected response.
        """
        indices = range(len(self.boards)) if board_index is None else [board_index]
        ids = tuple(range(8) if antennas is None else antennas)
        if any(type(a) is not int or not 0 <= a < 8 for a in ids):
            raise ValueError("Use hardware antenna IDs 0–7")
        for bi in indices:
            try:
                self.boards[bi].wifi_rx.set_channel_overrides(settings)
            finally:
                self.invalidate_calibration(antennas=[Antenna(self.boards[bi].host, a) for a in ids])
        if board_index is None:
            _ = self.get_wifi_channel_overrides()

    def get_tx_configs(self) -> list[dict]:
        """
        Return scheduled WiFi TX configuration for all boards in the pool.
        """
        return [b.wifi_tx.get_config() for b in self.boards]

    def get_tx_config(self) -> dict:
        """
        Return scheduled WiFi TX configuration. Sanity-check all boards report the same value.
        """
        configs = self.get_tx_configs()
        self._common_setting(configs, "WiFi TX config")
        return configs[0]

    def set_tx_config(self, config: dict | wifi_tx.WiFiTxConfig):
        """
        Set scheduled WiFi TX configuration on the boards in this pool.

        ``config`` may either be a single controller config dict applied to every board,
        or a :class:`espargos.wifi.tx.schedule.WiFiTxConfig` containing one config per board.
        """
        if isinstance(config, wifi_tx.WiFiTxConfig):
            if len(config.board_configs) != len(self.boards):
                raise ValueError(f"WiFiTxConfig contains {len(config.board_configs)} board configs, expected {len(self.boards)}")
            for board_obj, board_config in zip(self.boards, config.board_configs):
                self._owner._wifi_tx_boards.add(board_obj)
                board_obj.wifi_tx.set_config(board_config)
            return

        for b in self.boards:
            self._owner._wifi_tx_boards.add(b)
            b.wifi_tx.set_config(config)

    def stop_transmission(self):
        """Disable scheduled WiFi TX on all sensors, leaving reception running."""
        self.set_tx_config({"active_by_antid": [False] * 8})

    def get_wifi_config(self) -> dict:
        """
        Return WiFi config, raising if pool-wide settings disagree.

        Board-local calibration fields are excluded from both comparison, so each board retains its own values.
        """
        wifi_configs = [b.wifi_rx.get_config() for b in self.boards]
        return self._common_setting(
            wifi_configs,
            "WiFi config",
            ignore_keys=WIFI_CONFIG_PER_BOARD_KEYS,
        )

    def set_wifi_config(self, wifi_config: dict):
        """
        Set WiFi config on all boards and sanity-check resulting configs match across boards.

        This is forwarded to :meth:`pyespargos.board_wifi_rx.WiFiRxCapability.set_config` for each board.
        For the expected JSON/dict format, refer to that method's documentation.

        Fields listed in :data:`WIFI_CONFIG_PER_BOARD_KEYS` are ignored and not
        propagated because they may legitimately differ between boards. Set
        those directly through :meth:`pyespargos.board_wifi_rx.WiFiRxCapability.set_config`.

        :param wifi_config: WiFi configuration dict to apply to all boards.
        :raises EspargosUnexpectedResponseError: If any board returns an unexpected response.
        """
        wifi_config = {key: value for key, value in wifi_config.items() if key not in WIFI_CONFIG_PER_BOARD_KEYS}
        for b in self.boards:
            b.wifi_rx.set_config(wifi_config)
        _ = self.get_wifi_config()
        self._invalidate_association_timebase("Wi-Fi configuration changed")

    def _expected_for(self, cluster):
        if cluster.tx_index < 0:
            return self._expected
        expected = self._expected.copy()
        expected.flat[cluster.tx_index] = False
        return expected

    def _complete(self, cluster):
        expected = self._expected
        return bool(np.any(expected) and np.all(cluster.completion[expected]))

    @property
    def emit_calibration_csi(self) -> bool:
        """Return whether calibration CSI is emitted through normal callbacks."""

        return self._emit_calibration_csi

    @emit_calibration_csi.setter
    def emit_calibration_csi(self, enabled: bool):
        """
        Control whether calibration CSI clusters are emitted through normal CSI callbacks.

        Calibration clusters remain marked as calibration packets via
        :attr:`espargos.wifi.native.cluster.CSICluster.is_calibration`.
        """
        self._emit_calibration_csi = bool(enabled)

    @property
    def gain_phase_compensation(self) -> bool:
        """Whether deserialized CSI is corrected for gain-element phase jumps."""

        return self._gain_phase_enabled

    @gain_phase_compensation.setter
    def gain_phase_compensation(self, enabled: bool):
        """Enable or disable gain-element phase correction for new CSI."""

        enabled = bool(enabled)
        if enabled == self._gain_phase_enabled:
            return
        self._gain_phase_enabled = enabled
        self.invalidate_calibration()
        self._clear_cluster_cache(_CACHE_OTA)
        self._clear_cluster_cache(_CACHE_CALIBRATION)

    def calibrate(self, *, duration=2):
        """Measure the pool's WiFi receivers on their current channels."""
        antennas = list(self.get_calibration_states())
        return self._owner.select(antennas=antennas).calibrate(duration=duration)

    def measure_reference(self, first: Antenna, second: Antenna, *, duration=2):
        """Measure the relative WiFi phase and delay of two anchors without replacing their groups."""
        from .native.scoped_calibration import calibrate

        owner = self._owner
        antennas = (first, second)
        with owner._lock:
            if first == second or any(a not in owner.antennas for a in antennas):
                raise ValueError("Supply two distinct anchor antennas belonging to the pool")
            owner.open()
            owner._read_clocks()
            clock = owner._selected_clock(antennas)
            with owner._using_clock(clock):
                return calibrate(self, antennas=antennas, duration=duration, run_in_thread=not self.processing, reference_only=True, **owner.reference_cables)

    @property
    def calibration(self) -> csi_calibration.CSICalibration | None:
        """
        Get the stored calibration values.

        :return: The stored calibration values as a :class:`.csi_calibration.CSICalibration` object
        """
        return self._calibration

    def _refresh_dense_calibration(self, cables, velocities):
        """Expose a full-channel model to array-shaped CSI consumers when covered."""
        times = self._measured_times
        if len(times) != 8 * len(self.boards) or len({v.channel for v in times.values()}) != 1:
            return
        timing = np.empty(self.shape)
        phase = np.empty(self.shape)
        for bi, board in enumerate(self.boards):
            for a in range(8):
                alignment = times[Antenna(board.host, a)]
                pos = (bi, *board.revision.antenna_id_to_row_col(a))
                timing[pos], phase[pos] = alignment.delay, alignment.phase
        scope = ClockReferenceScope.POOL if len({v.reference_id for v in times.values()}) == 1 else ClockReferenceScope.GROUPS
        self._calibration = csi_calibration.CSICalibration(self.boards, *alignment.channel, timing, phase, cables, velocities, scope)

    @property
    def association_stats(self) -> dict:
        """Return counters for generic frame-identity association."""

        return dict(self._association_stats)

    @property
    def timestamp_association_available(self) -> bool:
        """Whether calibration provides one clock domain for this pool."""

        calibration = self._calibration
        return calibration is not None and calibration.clock_scope == ClockReferenceScope.POOL

    def _invalidate_association_timebase(self, reason: str, *, warn: bool = True, invalidate_scoped: bool = True, antennas=None) -> None:
        """Invalidate calibration and discard timestamp-associated clusters."""

        with self._cluster_lock:
            affected = self._wifi_calibration_epochs.keys() if antennas is None else antennas
            self._capture_states = {a: state for a, state in self._capture_states.items() if a not in affected}
            self._packet_calibrations = None
            retired = {v.reference_id for a in affected if (v := self._measured_times.pop(a, None)) is not None}
            had_calibration = self._calibration is not None
            self._calibration = None
            if invalidate_scoped:
                self._owner._forget_calibration(affected, mode="wifi")
                epoch = uuid4().int
                for a in affected:
                    self._wifi_calibration_epochs[a] = epoch
            for a in affected:
                self._association_last_timestamp_us.pop((self._owner.hosts.index(a.host), a.antid), None)
            cache = self._cluster_caches.get(_CACHE_OTA, {})
            timestamp_clusters = [(key, cluster) for key, cluster in cache.items() if not retired.isdisjoint(cluster._clock_anchors)]
        # Removing directly from the cache would leave stale keys in the candidate index.
        for key, cluster in timestamp_clusters:
            self._remove_cluster_if_current(_CACHE_OTA, key, cluster)
        if had_calibration and warn:
            self._logger.warning("Timestamp-based frame association disabled: %s; run calibration again", reason)

    def _observe_sensor_clock(
        self,
        board_index: int,
        sensor_message: sensor.SensorMessage,
    ) -> None:
        """Invalidate a stale REFTX timebase when a sensor clock restarts."""

        stream_packet = sensor_message.payload
        if not isinstance(stream_packet, csi_packet.CSIPacket):
            return
        sensor_id = (board_index, sensor_message.antenna_id)
        timestamp_us = int(stream_packet.global_timestamp_us)
        previous = self._association_last_timestamp_us.get(sensor_id)
        if previous is not None and timestamp_us + 1_000_000 < previous:
            self._logger.warning("Sensor %s/%s timestamp restarted (%s → %s µs)", self.boards[board_index].host, sensor_message.antenna_id, previous, timestamp_us)
            self._invalidate_association_timebase("sensor timestamp restarted", warn=False, antennas=[Antenna(self.boards[board_index].host, sensor_message.antenna_id)])
        latest = self._association_last_timestamp_us.get(sensor_id)
        if latest is None or timestamp_us > latest:
            self._association_last_timestamp_us[sensor_id] = timestamp_us

    def _frame_identity(
        self,
        board_index: int,
        sensor_message: sensor.SensorMessage,
    ) -> csi_association.FrameCandidate | None:
        """Build one generic identity, or decline unsafe control association."""

        self._association_stats["observations"] += 1
        stream_packet = sensor_message.payload
        signature = csi_association.FrameSignature.from_packet(stream_packet)
        measured = self._measured_times.get(Antenna(self.boards[board_index].host, sensor_message.antenna_id))
        if measured is None or (signature.channel, signature.secondary_channel_relative) != measured.channel:
            if csi_association.is_control_frame(stream_packet):
                self._association_stats["dropped_without_calibration"] += 1
                return None
            self._association_serial += 1
            return csi_association.FrameCandidate(
                instance_id=self._association_serial,
                signature=signature,
            )

        reference_timestamp_ns = csi_association.frame_reference_timestamp_ns(stream_packet, measured.delay)
        if reference_timestamp_ns is None:
            self._association_stats["dropped_without_timestamp"] += 1
            return None
        self._association_serial += 1
        return csi_association.FrameCandidate(
            instance_id=self._association_serial,
            signature=signature,
            timestamp_ns=reference_timestamp_ns,
            reference_id=measured.reference_id,
        )

    def _get_cluster_cache_name(
        self,
        board_index: int,
        sensor_message: sensor.SensorMessage,
    ) -> str:
        stream_packet = sensor_message.payload
        if isinstance(stream_packet, csi_packet.CSIPacket):
            return _CACHE_CALIBRATION if stream_packet.is_calibration else _CACHE_OTA
        if isinstance(stream_packet, wifi_tx_packet.WiFiTxReportPacket):
            return _CACHE_OTA
        raise TypeError(f"Unsupported WiFiTransceiver sensor-message payload: {type(stream_packet).__name__}")

    def _get_cluster_key(
        self,
        board_index: int,
        sensor_message: sensor.SensorMessage,
    ) -> wifi.WiFiFrameKey | csi_association.FrameCandidate | None:
        self._observe_sensor_clock(board_index, sensor_message)
        stream_packet = sensor_message.payload
        if isinstance(stream_packet, csi_packet.CSIPacket):
            return self._frame_identity(board_index, sensor_message)
        return wifi.WiFiFrameKey.from_packet(stream_packet)

    def _on_cluster_cached(self, cache_name, cluster_key, sensor_cluster):
        index = self._association_index.setdefault(cache_name, {})
        index.setdefault(sensor_cluster.frame_key, set()).add(cluster_key)

    def _on_cluster_removed(self, cache_name, cluster_key, sensor_cluster):
        index = self._association_index[cache_name]
        keys = index[sensor_cluster.frame_key]
        keys.remove(cluster_key)
        if not keys:
            del index[sensor_cluster.frame_key]

    def _on_cluster_cache_cleared(self, cache_name):
        self._association_index.pop(cache_name, None)

    def _resolve_cluster_key(
        self,
        cache_name,
        proposed_key,
        cache,
        board_index,
        sensor_message,
    ):
        candidates = []
        is_csi = isinstance(proposed_key, csi_association.FrameCandidate)
        frame_key = proposed_key.frame_key if is_csi else proposed_key
        index = self._association_index.get(cache_name, {})

        for existing_key in index.get(frame_key, ()):
            cluster = cache[existing_key]
            if cluster._capture_states is not self._capture_states:
                continue
            match = None
            if is_csi:
                anchor = cluster.frame_identity
                if isinstance(anchor, csi_association.FrameCandidate):
                    local_anchor = cluster._clock_anchors.get(proposed_key.reference_id)
                    if local_anchor is not None:
                        match = local_anchor.match(proposed_key)
                    elif anchor.signature == proposed_key.signature and not csi_association.is_control_frame(sensor_message.payload):
                        match = csi_association.FrameMatch(None)
                else:
                    # A cluster created from a WiFi TX report has no RX timestamp until CSI arrives.
                    match = csi_association.FrameMatch(None)
            elif isinstance(existing_key, csi_association.FrameCandidate):
                # WiFi TX reports have no RX timestamp, so require a unique matching CSI cluster.
                match = csi_association.FrameMatch(None)
            if match is None:
                continue
            position = cluster.get_sensor_position(board_index, sensor_message.antenna_id)
            if is_csi and cluster.completion[position]:
                continue
            if not is_csi and cluster.has_tx_report:
                continue
            candidates.append((match, existing_key, cluster))

        if len(candidates) > 1:
            self._association_stats["dropped_ambiguous"] += 1
            return None
        if len(candidates) == 1:
            match, existing_key, cluster = candidates[0]
            if is_csi:
                cluster._clock_anchors.setdefault(proposed_key.reference_id, proposed_key)
            if is_csi and not isinstance(cluster.frame_identity, csi_association.FrameCandidate):
                cluster.frame_identity = proposed_key
            self._association_stats["observations_matched"] += 1
            if match.timestamp_residual_ns is not None:
                self._association_stats["max_timestamp_residual_ns"] = max(
                    self._association_stats["max_timestamp_residual_ns"],
                    match.timestamp_residual_ns,
                )
            return existing_key

        if proposed_key in cache:
            if cache[proposed_key]._capture_states is not self._capture_states:
                return None
            if is_csi and proposed_key.reference_id is not None:
                self._association_stats["dropped_ambiguous"] += 1
                return None
            return proposed_key

        self._association_stats["clusters_created"] += 1
        return proposed_key

    def _create_cluster(
        self,
        cache_name: str,
        cluster_key: wifi.WiFiFrameKey | csi_association.FrameCandidate,
        board_index: int,
        first_message: sensor.SensorMessage,
    ) -> csi_cluster.CSICluster:
        frame_key = cluster_key.frame_key if isinstance(cluster_key, csi_association.FrameCandidate) else cluster_key
        cluster = csi_cluster.CSICluster(
            frame_key,
            self.board_revisions,
            gain_phase_compensation=self._gain_phase_enabled,
            frame_identity=cluster_key,
        )
        from .native.scoped_calibration import WiFiPacketCalibrations

        cluster._clock_calibration = self._calibration if self.timestamp_association_available else None
        cluster._capture_states = self._capture_states
        cluster._packet_calibrations = None
        if self._capture_states:
            active = self._owner._phase_delay_calibration
            cached = self._packet_calibrations
            if cached is None or cached[0] is not active or cached[1] is not self._capture_states:
                cached = active, self._capture_states, WiFiPacketCalibrations(self.boards, active, self._capture_states)
                self._packet_calibrations = cached
            cluster._packet_calibrations = cached[2]
        cluster._clock_anchors = {cluster_key.reference_id: cluster_key} if isinstance(cluster_key, csi_association.FrameCandidate) else {}
        return cluster

    def _on_cluster_updated(
        self,
        cache_name: str,
        cluster_key: wifi.WiFiFrameKey,
        sensor_cluster: SensorCluster,
    ) -> bool:
        if not isinstance(sensor_cluster, csi_cluster.CSICluster):
            raise TypeError(f"WiFiTransceiver received unexpected cluster type: {type(sensor_cluster).__name__}")

        if cache_name == _CACHE_CALIBRATION:
            if self._emit_calibration_csi:
                self._try_callbacks(sensor_cluster, final=self._complete(sensor_cluster))
            return False

        expected = self._expected_for(sensor_cluster)
        complete = expected.any() and sensor_cluster.completion[expected].all() and (sensor_cluster.has_tx_report or not sensor_cluster.is_scheduled_tx)
        self._try_callbacks(sensor_cluster, final=complete)
        return complete

    def _get_cluster_cache_timeout(self, cache_name: str) -> float | None:
        return self._ota_cache_timeout

    def _on_cluster_expired(self, cache_name, cluster_key, sensor_cluster) -> bool:
        # Complete calibration clusters feed calibrate() and stay. A stale
        # incomplete one must go: sequence numbers wrap every 4096 packets,
        # and the next reference packet with the same number would complete
        # it with observations taken 41 s apart.
        if cache_name == _CACHE_OTA:
            self._try_callbacks(sensor_cluster, final=True, expired=True)
        return cache_name == _CACHE_CALIBRATION and sensor_cluster.complete
