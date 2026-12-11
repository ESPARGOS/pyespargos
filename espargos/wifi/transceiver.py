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
from espargos.calibration import Sensor, CalibrationError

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
_CALIBRATION_CACHE_CLUSTERS = 4096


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
        self.measurements = ClusterSource(self, csi_cluster.CSICluster)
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
        self._derived_for = (None, None)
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
            self._subscribe_sensor_messages(board_index, csi_packet.CSIPacket)
            self._subscribe_sensor_messages(board_index, wifi_tx_packet.WiFiTxReportPacket)

        self._calibration: csi_calibration.CSICalibration | None = None
        self._sensor_identities = [[Sensor(b.host, a) for a in range(8)] for b in self.boards]
        self._hosts = tuple(b.host for b in self.boards)
        # Native CSI has no hardware phase epoch. Distinguish references even
        # when two pool instances observe the same board at the same settings.
        epoch = uuid4().int
        self._wifi_calibration_epochs = {Sensor(b.host, a): epoch for b in self.boards for a in range(8)}

    def _tracked_states(self):
        """States of the sensors this receiver last calibrated or observed, without hardware I/O."""
        return dict(self._capture_states)

    def _alignment(self):
        """Per-sensor clock alignment, rebuilt when the store or the tracked states change."""
        store = self._owner.calibrations
        version, states = store.version, self._capture_states
        if self._derived_for[0] != version or self._derived_for[1] is not states:
            from .native.scoped_calibration import alignments
            from espargos.sensor_calibration import compute_reference_path_delays

            self._measured_times, self._calibration = {}, None
            if states:
                cables = self._owner.reference_cables
                paths = compute_reference_path_delays(self.boards, cables["cable_lengths"], cables["cable_velocity_factors"])
                self._measured_times = alignments(self.boards, store.snapshot, states, paths)
                self._refresh_dense_calibration(cables["cable_lengths"], cables["cable_velocity_factors"])
            self._derived_for = (version, states)
        return self._measured_times

    def modes_changed(self, board_index, before, after):
        changed = [Sensor(self.boards[board_index].host, a) for a, (old, new) in enumerate(zip(before, after)) if old != new and "wifi" in (old, new)]
        if changed:
            self.invalidate_calibration(sensors=changed)

    def _invalidate(self, sensors=None):
        self.invalidate_calibration(sensors=sensors)

    def invalidate_calibration(self, *, sensors=None):
        """Invalidate all WiFi corrections, or only the specified sensors."""
        if sensors is not None:
            sensors = set(sensors)
            if not sensors <= self._wifi_calibration_epochs.keys():
                raise ValueError("Calibration sensors must belong to this pool")
        self._invalidate_association_timebase("calibration explicitly invalidated", sensors=sensors)

    def _calibration_for(self, cluster, *, calibration=None):
        """Return the correction for the reporting sensors, or None without a common reference."""
        from .native.scoped_calibration import WiFiPacketCalibrations

        if calibration is not None:
            return WiFiPacketCalibrations(self.boards, calibration, cluster._capture_states).for_cluster(cluster)
        return cluster._packet_calibrations.for_cluster(cluster) if cluster._packet_calibrations else None

    def _calibration_per_reference(self, cluster):
        """Like :meth:`_calibration_for`, but a packet received by several groups is corrected group by group."""
        return cluster._packet_calibrations.per_reference(cluster) if cluster._packet_calibrations else None

    def reference_id(self, cluster, *, calibration=None):
        """The phase reference of this packet's correction, or None without a matching calibration.

        Packets with equal IDs can be combined coherently.
        """
        correction = self._calibration_for(cluster, calibration=getattr(calibration, "snapshot", calibration))
        return correction.group.reference_id if correction is not None else None

    def apply_calibration(self, cluster, csi_format="lltf", *, calibration=None):
        """Correct this packet on its subcarrier grid. Unmeasured sensors contain NaN."""
        formats = {"lltf": "lltf", "ht20": "ht20ltf", "ht40": "ht40ltf", "he20": "he20ltf"}
        if csi_format not in formats or not getattr(cluster, "has_" + formats[csi_format]):
            raise ValueError(f"Packet does not contain {csi_format} CSI")
        calibration = getattr(calibration, "snapshot", calibration)
        correction = self._calibration_for(cluster, calibration=calibration)
        if correction is None:
            from .native.scoped_calibration import WiFiPacketCalibrations

            available = WiFiPacketCalibrations(self.boards, calibration, cluster._capture_states) if calibration is not None else cluster._packet_calibrations
            references = len(available.matching(cluster)) if available else 0
            if references > 1:
                raise CalibrationError(f"The reporting sensors use {references} separate phase references. Subscribe with sensors= for the sensors of one reference at a time")
            raise CalibrationError("No common WiFi calibration for the reporting sensors on this channel")
        return correction.apply(csi_format, getattr(cluster, "deserialize_csi_" + formats[csi_format])())

    def apply_tx_timing(self, cluster, csi):
        """Refer the L-LTF CSI of a packet that one of the pool's sensors sent to its transmit time.

        ``csi`` is the result of :meth:`apply_calibration` for ``"lltf"``. The
        transmit timestamp of the packet and the transmitter's delay, measured
        by :class:`WiFiTxRxLink <espargos.wifi.WiFiTxRxLink>`, are removed, so
        the remaining delay is the travel time from the transmitting to the
        receiving antenna. Raises :class:`CalibrationError` without that
        measurement.
        """
        from .processing import get_frequencies_lltf

        offsets = cluster.clock_offsets
        if not cluster.has_tx_report or offsets is None or cluster.tx_index < 0:
            raise ValueError("Packet was not sent by a calibrated sensor of this pool")
        b, row, column = np.unravel_index(cluster.tx_index, self.shape)
        revision = self.boards[b].revision
        index = next(i for i in range(self.shape[1] * self.shape[2]) if tuple(revision.sensor_index_to_row_col(i)) == (row, column))
        transmitter = Sensor(self.boards[b].host, index)
        receivers = [Sensor(board.host, i) for bi, board in enumerate(self.boards) for i in range(self.shape[1] * self.shape[2]) if cluster.completion[(bi, *board.revision.sensor_index_to_row_col(i))]]
        # Raises CalibrationError while no TX–RX link relates the transmitter to these receivers.
        delay = self._owner.calibrations.tx_rx_delay(transmitter, receivers)
        frequencies = get_frequencies_lltf(cluster.primary_channel)
        stamp = cluster.tx_report.get_hardware_tx_timestamp_ns() / 1e9
        return wifi_tx.correct_csi_tx_timestamps(csi[np.newaxis], np.asarray([stamp]), np.asarray([cluster.tx_index]), frequencies - np.mean(frequencies), offsets, tx_timestamp_offset_s=delay)[0]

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

    @property
    def calibration(self) -> csi_calibration.CSICalibration | None:
        """
        Get the stored calibration values.

        :return: The stored calibration values as a :class:`.CSICalibration` object, or None without a calibration
        """
        self._alignment()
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
                alignment = times[Sensor(board.host, a)]
                pos = (bi, *board.revision.sensor_index_to_row_col(a))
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

        self._alignment()
        calibration = self._calibration
        return calibration is not None and calibration.clock_scope == ClockReferenceScope.POOL

    def _invalidate_association_timebase(self, reason: str, *, warn: bool = True, invalidate_scoped: bool = True, sensors=None) -> None:
        """Invalidate calibration and discard timestamp-associated clusters."""

        with self._cluster_lock:
            affected = set(self._wifi_calibration_epochs if sensors is None else sensors)
            times = self._alignment()
            retired = {v.reference_id for a in affected if (v := times.get(a)) is not None}
            had_calibration = self._calibration is not None
            self._capture_states = {a: state for a, state in self._capture_states.items() if a not in affected}
            self._packet_calibrations = None
            self._measured_times = {a: v for a, v in times.items() if a not in affected}
            self._calibration = None
            if invalidate_scoped:
                epoch = uuid4().int
                for a in affected:
                    self._wifi_calibration_epochs[a] = epoch
            for a in affected:
                self._association_last_timestamp_us.pop((self._owner.hosts.index(a.host), a.index), None)
            cache = self._cluster_caches.get(_CACHE_OTA, {})
            timestamp_clusters = [(key, cluster) for key, cluster in cache.items() if not retired.isdisjoint(cluster._clock_anchors)]
        if invalidate_scoped:
            self._owner._forget_calibration(affected, mode="wifi")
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
        sensor_id = (board_index, sensor_message.sensor_index)
        timestamp_us = int(stream_packet.global_timestamp_us)
        previous = self._association_last_timestamp_us.get(sensor_id)
        if previous is not None and timestamp_us + 1_000_000 < previous:
            self._logger.warning("Sensor %s/%s timestamp restarted (%s → %s µs)", self.boards[board_index].host, sensor_message.sensor_index, previous, timestamp_us)
            self._invalidate_association_timebase("sensor timestamp restarted", warn=False, sensors=[Sensor(self.boards[board_index].host, sensor_message.sensor_index)])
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
        measured = self._alignment().get(self._sensor_identities[board_index][sensor_message.sensor_index])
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
            position = cluster.get_sensor_position(board_index, sensor_message.sensor_index)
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
        cluster._hosts = self._hosts
        active = cluster.calibration = self._owner.calibrations.snapshot
        if self._capture_states:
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

        if not sensor_cluster.completion.any():
            # Only the transmit report of a scheduled packet has arrived. There is nothing to deliver yet.
            return False
        # A sensor does not receive the packet it transmits. While the transmit report of a scheduled
        # packet is missing, every sensor is expected, so one of this pool's own packets stays open
        # until the report names the transmitter. A scheduled packet of another array, which all
        # sensors receive and for which no report will come, is complete right away.
        expected = self._expected_for(sensor_cluster)
        complete = expected.any() and sensor_cluster.completion[expected].all()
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
            if sensor_cluster.completion.any():
                self._try_callbacks(sensor_cluster, final=True, expired=True)
            return False
        if not sensor_cluster.complete:
            return False
        # Sensors left on the reference feed outside calibrate() keep
        # receiving. Hold one turn of the sequence counter, oldest out first.
        with self._cluster_lock:
            return len(self._cluster_caches.get(cache_name, ())) <= _CALIBRATION_CACHE_CLUSTERS
