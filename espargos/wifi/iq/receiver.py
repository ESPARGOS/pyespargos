"""WiFi IQ measurements across the boards of a pool and reference-path phase calibration."""

from collections import OrderedDict, deque
from contextlib import ExitStack
from copy import copy
from espargos.calibration import Sensor, Calibration, CalibrationGroup, CalibrationState, SensorCorrection, fit_phase_delay, selected_receivers
from dataclasses import dataclass, replace
from functools import lru_cache
import threading
import time

import numpy as np

from .packet import WiFiIQPacket

from espargos.wifi.native.cluster import LLTFMeasurement
from espargos.delivery.subscriptions import ClusterSource
from espargos.hardware import gain_phase_calibration
from . import estimator
from espargos.delivery.assembler import ClusterAssembler
from espargos.delivery.cluster import SensorCluster
from espargos.delivery.backlog import BacklogField
from espargos.delivery.board_clocks import BoardClocks
from espargos.wifi.iq import control as wifi_iq_control


@dataclass(frozen=True)
class _Frame:
    """What identifies a packet on air, the same for every board that receives it."""

    frequency: int
    rf_switch: int
    source_mac: str | None
    sequence_control: int
    length: int
    prefix: bytes
    is_11b: bool = False
    center_offset_hz: int = 0

    @property
    def timing_window_us(self):
        # A management or data header identifies the frame beyond its timestamp.
        # Retries and control frames can repeat within a short interframe space.
        if len(self.prefix) >= 24 and self.prefix[0] & 12 != 4 and not self.prefix[1] & 8:
            return 250
        return 8


# FFT window shifts are integral at 20 MSa/s and periodic over one L-LTF.
_WINDOW_ROTATION = np.exp(-2j * np.pi / 64 * np.outer(np.arange(64), np.arange(-26, 27))).astype(np.complex64)


class _WindowTiming:
    """Relative ADC counter origins for the sensors that observed a common packet."""

    def __init__(self, shape, period=64, domains=None, ring_size=16384):
        self.ring_size = ring_size
        self.period = period
        self.origins = np.full(shape, -1, dtype=int)
        self.groups = np.full(shape, -1, dtype=int)
        self.epochs = np.zeros(shape, dtype=np.uint64)
        # ADC counters only keep a fixed offset between sensors on one clock.
        self.domains = np.zeros(shape, dtype=int) if domains is None else np.asarray(domains)
        self.next_group = 0
        self.packet_offsets = {}
        self._relearn = None

    def relearn(self, mask):
        """Learn the origins of these sensors again from the next packet they share."""
        self._relearn = mask.copy()

    def window_difference(self, first, second):
        """Signed sample difference, if both ADC origins are known on the same clock."""
        a, epoch_a, index_a = first
        b, epoch_b, index_b = second
        if index_a is None or index_b is None or self.groups[a] < 0 or self.groups[a] != self.groups[b]:
            return None
        if self.epochs[a] != epoch_a or self.epochs[b] != epoch_b:
            return None
        difference = (index_b - self.origins[b]) - (index_a - self.origins[a])
        half = self.period // 2
        return (difference + half) % self.period - half

    def compare_packet(self, first, second, *, learn=False, header_time_us=None):
        """Compare two training positions in the sensors' 16K-sample ADC rings."""
        if first[0] > second[0]:
            first, second = second, first
        a, epoch_a, index_a = first
        b, epoch_b, index_b = second
        if a == b or index_a < 0 or index_b < 0 or self.domains[a] != self.domains[b]:
            return None
        key = a, b
        epochs = epoch_a, epoch_b
        offset = (index_a - index_b) % self.ring_size
        half = self.ring_size // 2
        previous = self.packet_offsets.get(key)
        current = previous is not None and previous[0] == epochs
        error = abs((offset - previous[1] + half) % self.ring_size - half) if current else self.ring_size
        confirmed = current and previous[2] >= 3
        if learn:
            # Two matching MAC identities establish the counter offset.
            self.packet_offsets[key] = epochs, offset, 3 if error <= 32 and (confirmed or previous[3] is None) else 2, None
        elif header_time_us is not None and not confirmed:
            # Some PHYs never produce a MAC on this modem. Require three
            # distinct receptions with CRC-verified signalling and consistent
            # sample offsets. A repeated comparison cannot add evidence.
            if not current or previous[3] is None or header_time_us - previous[3] > 1000:
                votes = previous[2] + 1 if error <= 8 and previous[3] is not None else 1
                self.packet_offsets[key] = epochs, offset, votes, header_time_us
        return error <= 32 if confirmed else None

    @staticmethod
    def _initial_shift(a, b):
        # A half-sample delay can put both integer peaks below the coherence
        # threshold even on REF. Zero-pad to test half steps, then keep the
        # stronger adjacent integer window. Calibration handles the residual.
        k = np.arange(len(a)) - len(a) // 2
        use = (k != 0) & np.isfinite(a) & np.isfinite(b)
        if not use.any():
            return None
        x, y = a[use], b[use]
        power = np.linalg.norm(x) * np.linalg.norm(y)
        cross = np.zeros(128, dtype=complex)
        cross[k[use] % 128] = x.conj() * y
        scores = np.abs(np.fft.fft(cross)[np.arange(-32, 33)])
        peak = scores.argmax()
        if not power or scores[peak] < 0.8 * power:
            return None
        if peak % 2:
            peak += 1 if scores[peak + 1] > scores[peak - 1] else -1
        return int(peak // 2 - 16)

    def shifts(self, positions, epochs, channels=None):
        present = positions >= 0
        relearn, self._relearn = self._relearn, None
        if relearn is not None:
            self.groups[relearn] = -1
        # An individual sensor can leave WiFi IQ and rejoin while the other
        # ADC counters keep running. Its new ring has an unrelated origin.
        self.groups[present & (self.epochs != epochs)] = -1
        self.epochs[present] = epochs[present]
        shifts = np.zeros(positions.shape, dtype=int)
        for domain in np.unique(self.domains[present]):
            self._align(present & (self.domains == domain), positions, channels, shifts)
        return shifts

    def _align(self, present, positions, channels, shifts):
        if np.count_nonzero(present) < 2:
            return
        known = present & (self.groups >= 0)
        anchor = np.flatnonzero(known if known.any() else present)[0]
        if not known.any():
            self.groups.flat[anchor] = self.next_group
            self.origins.flat[anchor] = 0
            self.next_group += 1
        group = self.groups.flat[anchor]
        packet_time = positions.flat[anchor] - self.origins.flat[anchor]
        spectra = None if channels is None else channels.reshape(positions.size, -1)
        for i in np.flatnonzero(present & (self.groups != group)):
            old = self.groups.flat[i]
            if old == group:
                continue  # Another antenna just connected this group.
            shift = 0 if spectra is None else self._initial_shift(spectra[anchor], spectra[i])
            if shift is None:
                continue
            offset = positions.flat[i] - packet_time - shift
            if old < 0:
                self.origins.flat[i] = offset % self.period
                self.groups.flat[i] = group
            else:
                members = self.groups == old
                self.origins[members] = (self.origins[members] + offset - self.origins.flat[i]) % self.period
                self.groups[members] = group
        linked = present & (self.groups == group)
        shifts[linked] = (positions[linked] - self.origins[linked] - packet_time) % self.period


class WiFiIQCluster(SensorCluster):
    """WiFi IQ captures that the sensors reported for one packet."""

    def __init__(self, key, revisions, timing, estimator="training"):
        super().__init__(revisions)
        self.frame, self.training_time = key[0], key[2]
        self.is_11b = self.frame.is_11b
        self.has_lltf = not self.is_11b
        self._barker_reference = None
        # Per board: (clock epoch, configuration counter, arrival time, trigger time), in that board's own counter.
        self._contexts = {}
        self._clocked = set()
        self.source_mac = self.frame.source_mac
        self.host_timestamp = time.time()
        self.capture_timestamps = np.full(self.shape, np.nan)
        self.rx_gain = np.full(self.shape, np.nan)
        self.cfo = np.full(self.shape, np.nan)
        self.rf_switch_state = np.full(self.shape, 255, dtype=np.uint8)
        self.epochs = np.zeros(self.shape, np.uint32)
        self._tokens = np.zeros(self.shape, np.uint64)
        self.estimator = estimator
        self._packets = {}
        self._spatial = None
        self._refined = None
        self.timing = timing
        self.ring_positions = np.full(self.shape, -1, dtype=int)
        self.window_shifts = np.zeros(self.shape, dtype=int)
        self._channel = np.full((*self.shape, 35 if self.is_11b else 53), np.nan, np.complex64)

    _missing_values = {"rf_switch_state": 255, "ring_positions": -1}

    calibration = None
    _hosts = ()

    @property
    def sensors(self):
        """The :class:`Sensor <espargos.calibration.Sensor>` identities that reported.

        :rtype: tuple[espargos.calibration.Sensor, ...]
        """
        return tuple(self.states)

    @property
    def states(self) -> dict:
        """Calibration state of each reporting sensor: ``{Sensor: CalibrationState}``."""
        frame, result = self.frame, {}
        for b, (clock_epoch, generation, _, _) in sorted(self._contexts.items()):
            revision = self.board_revisions[b]
            for a in range(8):
                position = (b, *revision.sensor_index_to_row_col(a))
                if self.completion[position]:
                    state = _state(self._hosts[b], a, frame.frequency, clock_epoch, int(self.epochs[position]), generation, frame.center_offset_hz)
                    result[state.sensor] = state
        return result

    def snapshot(self, mask, expected) -> "WiFiIQCluster":
        view = super().snapshot(mask, expected)
        if mask is not None:
            view._packets = {pos: p for pos, p in view._packets.items() if mask[pos]}
            view._spatial = view._refined = None
        return view

    def add_message(self, board_index, message) -> bool:
        pos = self.get_sensor_position(board_index, message.sensor_index)
        p = message.payload
        if not self.source_mac and p.source_mac and p.crc_valid:
            # The modem verdict can arrive after the raw capture. Keep the
            # cluster ID and update its identity, even for the same sensor.
            self.source_mac = p.source_mac
            self.frame = replace(self.frame, source_mac=p.source_mac, sequence_control=p.sequence_control, length=p.length, prefix=p.prefix)
        elif self.completion[pos]:
            # The software decoder may have identified this capture before
            # its hardware verdict. Enrich only the identical capture and
            # keep packets in previously delivered snapshots unchanged.
            previous = self._packets[pos]
            if previous.rx_start_ticks is not None or p.rx_start_ticks is None or previous.local_end_us != p.local_end_us or _token(previous) != _token(p):
                return False
            self._packets[pos] = copy(previous)
            self._packets[pos].rx_start_ticks = p.rx_start_ticks
            return True
        start, cfo, gain, channel = p.training_measurement
        if board_index not in self._contexts:
            boot = p.boot_us if p.evidence & (1 << 18) else None
            self._contexts[board_index] = p.clock_epoch, p.generation, p.time_us + (start - p.end) / 20, boot
        if self.is_11b:
            if self._barker_reference is None:
                self._barker_reference = p.barker, (pos, _token(p), None if p.ring_start is None else p.ring_start + start)
            else:
                reference, origin = self._barker_reference
                alignment = p.barker.align(reference)
                if alignment is None:
                    return False
                offset, rotation = alignment
                start += offset
                # Short sign sequences can agree at the wrong symbol. A
                # residual of half a symbol or more contradicts the ADC timing.
                if p.ring_start is not None:
                    error = self.timing.window_difference(origin, (pos, _token(p), p.ring_start + start))
                    if error is not None and abs(error) >= 10:
                        return False
                channel = channel * rotation
        self._channel[pos] = channel
        if p.ring_start is not None:
            self.ring_positions[pos] = (p.ring_start + start) % self.timing.ring_size
        if p.source_mac and p.crc_valid and self.frame.timing_window_us == 250:
            new = pos, _token(p), self.ring_positions[pos]
            for other, packet in self._packets.items():
                if not packet.source_mac or not packet.crc_valid:
                    continue
                self.timing.compare_packet(new, (other, self._tokens[other], self.ring_positions[other]), learn=True)
        self._packets[pos] = p
        self._spatial = None
        self._refined = None
        self.capture_timestamps[pos] = (p.time_us + (start - p.end) / 20) * 1e-6
        self.rx_gain[pos] = p.normal_table_gain(gain)
        self.epochs[pos] = p.receiver_epoch
        self._tokens[pos] = _token(p)
        self.cfo[pos] = cfo
        self.rf_switch_state[pos] = p.rf_switch
        self._mark_sensor_position_complete(pos)
        return True

    @property
    def sensor_timestamps(self) -> np.ndarray:
        """Sensor-local hardware RX times in seconds, NaN where the modem did not report.

        For the approximate timing of the IQ training window, including
        captures without a hardware verdict, use :attr:`capture_timestamps`.
        """
        times = np.full(self.shape, np.nan)
        for pos, packet in self._packets.items():
            times[pos] = packet.get_hardware_rx_timestamp_ns() / 1e9
        return times

    @property
    def clock_offsets(self) -> np.ndarray | None:
        """Offsets in seconds to subtract from sensor_timestamps for a common clock."""
        if self.calibration is None:
            return None
        states = self.states
        groups = self.calibration.partition(states.values())
        if len(groups) != 1 or not groups[0].sample_clock_offsets_s:
            return None
        offsets = np.full(self.shape, np.nan)
        for sensor, offset in groups[0].sample_clock_offsets_s.items():
            if sensor in states:
                offsets[self.get_sensor_position(self._hosts.index(sensor.host), sensor.index)] = offset
        return offsets

    @property
    def iq_packets(self) -> tuple[WiFiIQPacket, ...]:
        return tuple(self._packets.values())

    @property
    def spatial_csi(self):
        """Per-stream HT or HE channel, or None without usable spatial training.

        :rtype: espargos.wifi.iq.spatial.SpatialCSI | None
        """
        if self._spatial is not None:
            return self._spatial
        from .spatial import measure

        # A shared oscillator gives all antennas in a clock group the same
        # CFO. Independent noisy offsets accumulate phase errors between
        # the legacy preamble and the spatial training fields.
        carriers = {}
        first = None
        for pos, packet in self._packets.items():
            domain = self.timing.domains[pos]
            if domain not in carriers:
                carriers[domain] = np.nanmedian(self.cfo[self.timing.domains == domain])
            result = measure(packet, carriers[domain])
            if result is None:
                continue
            if first is None:
                first = result
                channels = np.full((*self.shape, *first.coefficients.shape), np.nan, np.complex64)
                gains = np.full(self.shape, np.nan)
            if (result.phy, result.mcs, result.spatial_streams) != (first.phy, first.mcs, first.spatial_streams) or not np.array_equal(result.frequencies_hz, first.frequencies_hz) or result.coefficients.shape != first.coefficients.shape:
                continue
            frequencies = result.frequencies_hz + result.center_offset_hz
            rotation = np.exp(-2j * np.pi * frequencies * self.window_shifts[pos] / packet.sample_rate)
            channels[pos] = result.coefficients * rotation
            gains[pos] = result.rx_gain
        if first is not None:
            self._spatial = replace(first, coefficients=channels, rx_gain=gains)
        return self._spatial

    def deserialize_csi_dsss(self) -> np.ndarray:
        """Return the DSSS channel coefficients in board, row, column and frequency order."""
        return self._channel * _WINDOW_ROTATION[self.window_shifts % 64, 9:-9]

    @property
    def lltf(self) -> LLTFMeasurement:
        """Legacy training measurement with the mask of usable antennas."""
        return LLTFMeasurement(self, self.completion & self.has_lltf & np.isfinite(self._channel).any(axis=-1))

    def deserialize_csi_lltf(self) -> np.ndarray:
        """Return the legacy training coefficients in board, row, column and subcarrier order."""
        if self.estimator != "training" and self._packets and self._refined is None:
            self._refined = estimator.refine_channels(self._packets, self.estimator, self._channel)
        channels = self._channel if self._refined is None else self._refined
        return channels * _WINDOW_ROTATION[self.window_shifts % 64]


def _token(packet):
    """One number that changes whenever a sensor's ADC counter restarts."""
    return (int(packet.clock_epoch) & 0xFFFFFFFF) << 32 | (int(packet.receiver_epoch) & 0xFFFFFFFF)


_SUBCARRIERS = np.arange(-26, 27) * 312500.0


@lru_cache(maxsize=4096)
def _state(host, sensor_index, frequency, clock_epoch, receiver_epoch, generation, offset):
    return CalibrationState(Sensor(host, sensor_index), "wifi_iq", float(frequency + offset), 40e6 if offset else 20e6, int(clock_epoch), int(receiver_epoch), (("generation", int(generation)),))


class _PhaseCorrection:
    """Per-subcarrier weights of one resolved group, with the reference gains factored out."""

    def __init__(self, group, hosts, revisions):
        self.group = group
        self.reference_id = group.reference_id
        shape = (len(hosts), 2, 4)
        self.frequency = group.frequency_hz
        self.gains = np.full(shape, np.nan)
        self.weights = np.full((*shape, 53), np.nan, np.complex64)
        index = {host: i for i, host in enumerate(hosts)}
        gains = group.details.get("rx_gain", {})
        self.offset = group.details.get("center_offset_hz", 0)
        self.delays = np.full(shape, np.nan)
        grid = self.frequency - self.offset + _SUBCARRIERS
        for correction in group.corrections:
            sensor = correction.state.sensor
            b = index[sensor.host]
            position = (b, *revisions[b].sensor_index_to_row_col(sensor.index))
            self.weights[position] = correction.response(grid)
            self.delays[position] = correction.delay_s
            self.gains[position] = gains.get(sensor, np.nan)
        # Factor out the reference gain correction so each packet can use its measured gain.
        self.gain_adjusted_weights = gain_phase_calibration.apply(self.weights.conj(), self.gains).conj()

    @classmethod
    def joined(cls, corrections):
        """The sensors of independent references side by side, each corrected with its own reference."""
        result = copy(corrections[0])
        result.group = result.reference_id = None
        for other in corrections[1:]:
            own = np.isfinite(other.delays)
            for name in ("gains", "delays"):
                setattr(result, name, np.where(own, getattr(other, name), getattr(result, name)))
            for name in ("weights", "gain_adjusted_weights"):
                setattr(result, name, np.where(own[..., None], getattr(other, name), getattr(result, name)))
        return result

    def for_cluster(self, cluster):
        usable = cluster.completion & np.isfinite(self.gains) & np.isfinite(cluster.rx_gain)
        if not usable.any():
            return None
        if np.array_equal(usable, cluster.completion) and np.array_equal(self.gains[usable], cluster.rx_gain[usable]):
            return self
        correction = copy(self)
        weights = np.where(usable[..., None], self.gain_adjusted_weights, np.nan)
        correction.weights = gain_phase_calibration.apply(weights, cluster.rx_gain)
        return correction

    def apply_spatial(self, measurement):
        # Evaluate the measured phase and delay at each physical tone.
        # The HT/HE active bands can extend beyond the 52 legacy tones.
        frequencies = measurement.frequencies_hz + measurement.center_offset_hz
        center = np.where(np.isfinite(measurement.rx_gain), self.gain_adjusted_weights[..., 26], np.nan)
        trained = gain_phase_calibration.apply(center, measurement.rx_gain)
        weights = trained[..., None] * np.exp(-2j * np.pi * self.delays[..., None] * frequencies)
        weights = weights.astype(np.complex64)
        return replace(measurement, coefficients=measurement.coefficients * weights[..., None, :])

    def apply_dsss(self, csi):
        return csi * self.weights[..., 9:-9]

    def apply_lltf(self, csi):
        return csi * self.weights

    def apply(self, cluster, csi_format=None):
        """Correct the common training field, or the spatial channels when asked for."""
        if csi_format is None:
            csi_format = "dsss" if cluster.is_11b else "lltf"
        if csi_format == "lltf" and cluster.has_lltf:
            return self.apply_lltf(cluster.deserialize_csi_lltf())
        if csi_format == "dsss" and cluster.is_11b:
            return self.apply_dsss(cluster.deserialize_csi_dsss())
        if csi_format == "spatial" and cluster.spatial_csi is not None:
            return self.apply_spatial(cluster.spatial_csi)
        raise ValueError(f"Packet does not contain {csi_format} CSI")


@dataclass
class _Session:
    """The receiver context a board's reference was measured in (a derived cache, the store holds the corrections)."""

    generation: int
    clock_epoch: int
    frequency: int
    reference_id: str


class WiFiIQReceiver(ClusterAssembler):
    """Associate the reports of one WiFi packet across the sensors and boards of the pool."""

    backlog_fields = ("lltf", "dsss", "rx_gain", "cfo", "rf_switch_state", "timestamp", "host_timestamp", "mac")

    extra_backlog_fields = {
        "spatial_csi": BacklogField((), object, per_sensor=False, fill_value=None),
        "iq_packets": BacklogField((), object, per_sensor=False, fill_value=None),
        "dsss": BacklogField((35,), np.complex64, per_sensor=True, fill_value=np.nan),
    }

    def apply_calibration(self, cluster, csi_format=None, *, calibration=None):
        """Return a calibrated channel array for LLTF or DSSS.

        With ``csi_format="spatial"``, the result is a
        :class:`~espargos.wifi.iq.spatial.SpatialCSI` with one channel per stream.

        :rtype: numpy.ndarray | espargos.wifi.iq.spatial.SpatialCSI
        """
        from espargos.calibration import CalibrationError

        correction = self._calibration_for(cluster, calibration)
        if correction is None:
            snapshot = cluster.calibration if calibration is None else getattr(calibration, "snapshot", calibration)
            references = 0 if snapshot is None else len(snapshot.partition(cluster.states.values()))
            if references > 1 and cluster.frame.rf_switch != 1:
                raise CalibrationError(f"The reporting sensors use {references} separate phase references. Subscribe with sensors= for the sensors of one reference")
            raise CalibrationError("No matching WiFi IQ reference for this packet")
        return correction.apply(cluster, csi_format)

    def _calibration_for(self, cluster, calibration=None):
        """Look up the packet’s reference and account for each reporting sensor’s gain."""
        calibration = cluster.calibration if calibration is None else getattr(calibration, "snapshot", calibration)
        if calibration is None or cluster.frame.rf_switch == 1:
            return None
        groups = calibration.partition(cluster.states.values())
        return self._correction(groups[0]).for_cluster(cluster) if len(groups) == 1 else None

    def _calibration_per_reference(self, cluster):
        """Like :meth:`_calibration_for`, but a packet received by several groups is corrected group by group."""
        if cluster.calibration is None or cluster.frame.rf_switch == 1:
            return None
        corrections = [self._correction(group) for group in cluster.calibration.partition(cluster.states.values())]
        if not corrections:
            return None
        return (corrections[0] if len(corrections) == 1 else _PhaseCorrection.joined(corrections)).for_cluster(cluster)

    def _correction(self, group):
        cached = self._models.get(id(group))
        if cached is None or cached.group is not group:
            if len(self._models) > 64:
                self._models.clear()
            cached = self._models[id(group)] = _PhaseCorrection(group, self._hosts, self.board_revisions)
        return cached

    def reference_id(self, cluster, *, calibration=None) -> str | None:
        """The phase reference of this packet's correction, or None without a matching calibration.

        Packets with equal IDs can be combined coherently.
        """
        correction = self._calibration_for(cluster, calibration)
        return correction.reference_id if correction is not None else None

    def __init__(self, owner):
        super().__init__(owner)
        self.measurements = ClusterSource(self, WiFiIQCluster)
        self._estimator = "training"
        self._expected = np.ones(self.shape, bool)
        self._sessions = {}
        self._models = {}
        self._tracked = {}
        self._hosts = tuple(b.host for b in self.boards)
        self._applied_settings = {}
        self._settings_lock = threading.Lock()
        self._shared = OrderedDict()
        self._window_timing = {}
        self._board_clocks = getattr(owner, "_board_clocks", None) or BoardClocks()
        self._board_frequency = {}
        self._calibration_lock = threading.Lock()
        self._calibration_reference = None
        try:
            for i, board in enumerate(self.boards):
                self._subscribe_sensor_messages(i, WiFiIQPacket)
        except Exception:
            self._close()
            raise

    def _expected_for(self, cluster):
        # Every WiFi IQ sensor that listens on the packet's channel can report it.
        mask = np.zeros(self.shape, bool)
        for b in range(len(self.boards)):
            if self._board_frequency.get(b, cluster.frame.frequency) == cluster.frame.frequency:
                mask[b] = self._expected[b]
        return mask

    def _complete(self, cluster):
        expected = self._expected_for(cluster)
        return bool(expected.any() and cluster.completion[expected].all())

    def _timing(self, frequency, offset=0):
        frequency = frequency, offset
        timing = self._window_timing.get(frequency)
        if timing is None:
            clocks = list(self._owner.clock_groups)
            domains = np.zeros(self.shape, int)
            for b, board in enumerate(self.boards):
                domains[b] = clocks.index(self._owner._clock_by_host[board.host])
            timing = self._window_timing[frequency] = _WindowTiming(self.shape, period=256, domains=domains, ring_size=8192 if offset else 16384)
        return timing

    def _get_cluster_cache_name(self, board_index, message):
        return "packets"

    def _superseded(self, board_index, clock_epoch, generation):
        state = self._applied_settings.get(board_index)
        if state is None:
            return False
        current_clock, current_generation, previous_clock = state
        return clock_epoch == previous_clock or (clock_epoch == current_clock and (generation - current_generation) & 0xFFFFFFFF >= 0x80000000)

    def _observe_settings(self, board_index, clock_epoch, generation):
        # Settings replies and stream records can arrive on different threads.
        # Keep the preceding boot so a delayed datagram cannot switch us back.
        with self._settings_lock:
            if self._superseded(board_index, clock_epoch, generation):
                return False
            clock, current, previous = self._applied_settings.get(board_index, (None, None, None))
            if (clock_epoch, generation) != (clock, current):
                if clock_epoch != clock:
                    previous = clock
                    # The board restarted, and its timestamp counter with it.
                    self._board_clocks.forget(board_index)
                self._applied_settings[board_index] = clock_epoch, generation, previous
            return True

    def _apply_config(self, board_index, settings):
        state = wifi_iq_control.set_config(self.boards[board_index], settings)
        if state.get("clock_epoch") is not None:
            self._observe_settings(board_index, state["clock_epoch"], state["generation"])
        return state

    def _add_sensor_message(self, board_index, message):
        # Some firmware records split one sensor's snapshot and modem verdict.
        # Match them on that sensor's shared trigger before searching for training.
        p = message.payload
        if p.sample_rate == 40_000_000:
            p = p.primary
            message = replace(message, payload=p)
        if p.flags & 2 and not self._observe_settings(board_index, p.clock_epoch, p.generation):
            return None
        if p.flags & 2:
            self._board_frequency[board_index] = p.frequency_hz
        if p.kind == b"WFM1" or (p.kind.startswith(b"WFC") and p.evidence & (1 << 18)):
            key = board_index, message.sensor_index, p.clock_epoch, p.receiver_epoch, p.generation, p.boot_us
            other = self._shared.pop(key, None)
            if other is None or (other.kind == b"WFM1") == (p.kind == b"WFM1"):
                self._shared[key] = p
                if len(self._shared) > 128:
                    self._shared.popitem(last=False)
            else:
                raw, verdict = (other, p) if p.kind == b"WFM1" else (p, other)
                p = copy(raw)
                shift = p.end - verdict.end + 20 * (verdict.local_end_us - p.local_end_us)
                p.training = max(0, verdict.training + shift) if verdict.training != 65535 else 0
                p.frame = max(0, min(len(p.raw), verdict.frame + shift))
                p.phy, p.evidence, p.length = verdict.phy, verdict.evidence, verdict.length
                p.rx_start_ticks = verdict.rx_start_ticks
                p.half_rate = verdict.half_rate
                p.source_mac, p.sequence_control = verdict.source_mac, verdict.sequence_control
                p.prefix, p.crc_valid = verdict.prefix, verdict.crc_valid
                message = replace(message, payload=p)
            if p.kind.startswith(b"WFC") and not p.evidence & 1:
                message = replace(message, payload=copy(p))
        updated = super()._add_sensor_message(board_index, message)
        if updated is not None:
            cluster = updated[2]
            frame = cluster.frame
            # A partial packet updates only its reporting sensor. Rebuilding
            # every sensor's calibration state for each arrival is quadratic.
            if frame.rf_switch != 1:
                state = _state(self._hosts[board_index], message.sensor_index, frame.frequency, p.clock_epoch, p.receiver_epoch, p.generation, frame.center_offset_hz)
                if self._tracked.get(state.sensor) is not state:
                    self._tracked = {**self._tracked, state.sensor: state}
            if len(cluster._contexts) > 1 and board_index not in cluster._clocked and frame.source_mac is not None and (frame.timing_window_us == 250 or frame.rf_switch == 1):
                # A packet that several boards identified shows the offset between their timestamp counters.
                cluster._clocked.add(board_index)
                mine = cluster._contexts[board_index][2]
                for other, context in cluster._contexts.items():
                    if other != board_index:
                        self._board_clocks.observe(other, context[2], board_index, mine)
        return updated

    def _get_cluster_key(self, board_index, message):
        p = message.payload
        if not p.flags & 2 or not p.raw.size:
            return None
        if p.kind.startswith(b"WFC") and p.evidence & (1 << 18) and not p.evidence & 1:
            from espargos.packet_decoders import wifi

            decoded = wifi(p.raw.astype("=u4", copy=False).tobytes())
            if decoded and decoded["mac_valid"] and decoded["crc_valid"] and len(decoded["prefix"]) >= 24:
                p.source_mac = decoded["transmitter"].hex()
                p.prefix = decoded["prefix"]
                p.sequence_control = int.from_bytes(p.prefix[22:24], "little")
                p.training, p.training_words = decoded["training_start"], decoded["training_words"]
                p.cfo, p.phy, p.length = decoded["cfo_hz"], decoded["phy"], decoded["length_bytes"]
                p.half_rate = decoded["rate_half_mbps"]
                p.crc_valid = True
        identified = p.source_mac and p.crc_valid
        if not identified:
            # The modem may not report a MAC for a wider or multi-stream
            # packet, or for HE20 on a bonded channel. Require a validated
            # PHY header before admitting an anonymous measurement.
            header = p.phy_header
            if header is None:
                return None
            if header["phy"] == 2:
                phy_only = p.wide is not None or bool(header["prefix"][0] & 0x80 or header["mcs"] >= 8 or header["stbc"])
            else:
                phy_only = p.wide is not None or header["he"]["bandwidth_mhz"] > 20 or header["he"]["space_time_streams"] > 1
            if not phy_only or (p.training_words and abs(header["training_start"] - p.training) > 4):
                return None
            if not p.training_words:
                p.training, p.training_words = header["training_start"], header["training_words"]
                p.cfo = header["cfo_hz"]
            p.phy, p.length = header["phy"], header["length_bytes"]
        if p.training_measurement is None:
            return None
        instant = p.time_us + (p.training_measurement[0] - p.end) / 20
        frame = _Frame(
            p.frequency_hz,
            # R and L are simultaneous observations of the same over-air frame.
            2 if p.rf_switch in (2, 3) else p.rf_switch,
            p.source_mac if identified else None,
            p.sequence_control if identified else 0,
            p.length,
            p.prefix if identified else header["prefix"],
            p.phy == 1,
            p.wide.frequency_hz - p.frequency_hz if p.wide is not None else 0,
        )
        boot = p.boot_us if p.evidence & (1 << 18) else None
        return frame, board_index, instant, boot, message.sensor_index

    def _resolve_cluster_key(self, name, key, cache, board_index, message):
        frame, _, instant, boot, _ = key
        p = message.payload
        context = p.clock_epoch, p.generation
        reference = self._calibration_reference
        # The cabled generator increments the sequence number every
        # transmission. Its identical CRC-checked MAC headers identify
        # one packet even while the sensors' UART clocks are settling.
        is_reference = frame.rf_switch == 1 and reference is not None and reference.get(board_index) == (p.generation, frame.source_mac)
        unique = frame.source_mac is not None and frame.timing_window_us == 250

        def ring_agreement(cluster, *, local=False):
            """Whether the ADC counters place this report in the cluster's packet, or None while they cannot tell."""
            if p.ring_start is None:
                return None
            pos = cluster.get_sensor_position(board_index, message.sensor_index)
            index = (p.ring_start + p.training_measurement[0]) % cluster.timing.ring_size
            comparisons = [
                cluster.timing.compare_packet(
                    (pos, _token(p), index),
                    (q, cluster._tokens[q], cluster.ring_positions[q]),
                    header_time_us=instant if local and q[0] == board_index else None,
                )
                for q in cluster._packets
            ]
            known = [v for v in comparisons if v is not None]
            return all(known) if known else None

        def same_board(cluster):
            clock_epoch, generation, when, trigger = cluster._contexts[board_index]
            if (clock_epoch, generation) != context:
                return False
            apart = abs(when - instant)
            # Most cached packets are well outside the timing window. Discard
            # those before comparing MAC headers or decoding PHY signalling.
            # Shared triggers allow 500 us of skew plus 3 us arrival jitter.
            if apart > (5000 if is_reference else 503):
                return False
            same_frame = cluster.frame == frame
            if same_frame and frame.source_mac:
                if is_reference or apart <= frame.timing_window_us:
                    return True
                if not unique or apart > 500:
                    return False
            elif not same_frame:
                # A PHY-only report and a MAC verdict can describe the same
                # transmission. Require matching signalling AND sample timing.
                other = cluster.frame
                if apart > 500 or bool(other.source_mac) == bool(frame.source_mac):
                    return False
                if (other.frequency, other.rf_switch, other.center_offset_hz) != (frame.frequency, frame.rf_switch, frame.center_offset_hz):
                    return False
                prefix = other.prefix if frame.source_mac else frame.prefix
                packets = (p,) if frame.source_mac else cluster.iq_packets
                if not any((h := packet.phy_header) and h["prefix"] == prefix for packet in packets):
                    return False
            if boot is not None and trigger is not None:
                # The UART clock offset cancels when comparing the arrival
                # time to the shared GPIO edge on each sensor. A capture can
                # contain two successive packets with identical PHY headers.
                return abs(boot - trigger) <= 500 and abs((instant - boot) - (when - trigger)) <= 3
            # A wide capture wraps every 409.6 us. Never widen the time
            # window on the strength of a repeating PHY header alone.
            return (apart <= 250 or (unique and same_frame)) and ring_agreement(cluster, local=True) is True

        def other_board(cluster):
            """Whether a packet that only other boards reported so far is this one."""
            apart = [d for b, c in cluster._contexts.items() if (d := self._board_clocks.difference(b, c[2], board_index, instant)) is not None]
            margin = 5000 if is_reference else 250
            if any(abs(difference) > window + margin for difference, window in apart):
                return False
            if is_reference or unique:
                # The sequence number names the transmission. The timestamp counters of two boards only confirm it once their offset is known.
                return True
            # A frame that can repeat needs the counter offset and the ADC positions to agree.
            return bool(apart) and ring_agreement(cluster) is True

        matches = [k for k, c in cache.items() if board_index in c._contexts and same_board(c)]
        if len(matches) > 1:
            return None
        if matches:
            return matches[0]
        if len(self.boards) == 1:
            return key
        matches = [k for k, c in cache.items() if board_index not in c._contexts and c.frame == frame and other_board(c)]
        return matches[0] if len(matches) == 1 else key

    def _create_cluster(self, name, key, board_index, message):
        frame = key[0]
        cluster = WiFiIQCluster(key, self.board_revisions, self._timing(frame.frequency, frame.center_offset_hz), "training" if frame.rf_switch == 1 else self.estimator)
        cluster._hosts = self._hosts
        cluster.calibration = self._owner.calibrations.snapshot
        return cluster

    def _stale(self, cluster):
        return any(self._superseded(b, context[0], context[1]) for b, context in cluster._contexts.items())

    def _on_cluster_updated(self, name, key, cluster):
        if self._stale(cluster):
            return True
        cluster.window_shifts = cluster.timing.shifts(cluster.ring_positions, cluster._tokens, cluster._channel)
        self._try_callbacks(cluster, final=self._complete(cluster))
        return False

    def _on_cluster_expired(self, name, key, cluster):
        if not self._stale(cluster):
            self._try_callbacks(cluster, final=True, expired=True)
        return False

    def _get_cluster_cache_timeout(self, name):
        return 0.5

    def _board_sensors(self, board_index):
        return tuple(Sensor(self.boards[board_index].host, a) for a in range(8))

    def _invalidate_board(self, board_index):
        """Discard the phase correction when a board loses its clock reference or retunes."""
        host = self._hosts[board_index]
        self._tracked = {sensor: state for sensor, state in self._tracked.items() if sensor.host != host}
        if self._sessions.pop(board_index, None) is not None:
            self._owner.calibrations.forget(self._board_sensors(board_index), mode="wifi_iq")
        self._clear_cluster_cache("packets", matching=lambda cluster: board_index in cluster._contexts)

    def _invalidate(self, sensors=None):
        hosts = None if sensors is None else {s.host for s in sensors}
        for b, board in enumerate(self.boards):
            if hosts is None or board.host in hosts:
                self._invalidate_board(b)

    def modes_changed(self, board_index, before, after) -> None:
        if any(a != b and "wifi_iq" in (a, b) for a, b in zip(before, after)):
            self._invalidate_board(board_index)

    def _tracked_states(self):
        """Current state of each WiFi IQ sensor from its latest packets, without hardware I/O."""
        return dict(self._tracked)

    @property
    def estimator(self):
        """Waveform fields used for CSI: training, headers, or payload."""
        return self._estimator

    @estimator.setter
    def estimator(self, mode):
        if mode not in estimator.MODES:
            raise ValueError(f"Unknown WiFi IQ estimator: {mode}")
        self._estimator = mode
        self._clear_cluster_cache("packets")

    @staticmethod
    def _normal_gain(config, ids):
        modes = config["gain_mode"]
        return all((modes[a] if isinstance(modes, list) else modes) in ("manual", "auto") for a in ids)

    def _apply_settings(self, settings, board_index):
        """Write radio settings and retain a compatible phase reference."""
        with self._calibration_lock:
            before = wifi_iq_control.get_config(self.boards[board_index])
            after = self._apply_config(board_index, settings)
            session = self._sessions.get(board_index)
            if session is not None:
                same_channel = all(before.get(k) == after.get(k) for k in ("channel", "secondary", "filter_bw_mhz"))
                same_gain = all(before.get(k) == after.get(k) for k in ("gain_mode", "rx_gain", "expert_gain_words"))
                ids = [a for a, mode in enumerate(self.boards[board_index].sensor_modes()) if mode == "wifi_iq"]
                compatible_gain = same_gain or (self._normal_gain(after, ids) and self._normal_gain(before, ids))
                if session.generation == before["generation"] and same_channel and compatible_gain:
                    if after["generation"] != session.generation:
                        self._rebind(board_index, after["generation"])
                else:
                    self._invalidate_board(board_index)
            return after

    def _rebind(self, board_index, generation):
        """Keep the reference across a settings change that only advanced the configuration counter."""
        session = self._sessions[board_index]
        sensors = set(self._board_sensors(board_index))
        settings = (("generation", int(generation)),)

        def moved(state):
            return replace(state, settings=settings)

        store = self._owner.calibrations
        store.update(lambda current: current.rebind({c.state: moved(c.state) for g in current.groups if g.mode == "wifi_iq" for c in g.corrections if c.state.sensor in sensors and dict(c.state.settings).get("generation") == session.generation}))
        self._tracked = {sensor: (moved(state) if sensor in sensors and dict(state.settings).get("generation") == session.generation else state) for sensor, state in self._tracked.items()}
        session.generation = int(generation)

    def _calibrate(self, sensors, *, timeout=10):
        """Measure relative L-LTF phase and delay using the dedicated or local WiFi IQ reference generator.

        The selected sensors of a clock group receive the same reference
        packets and form one group.
        """
        if not np.isfinite(timeout) or timeout <= 0:
            raise ValueError("Calibration timeout must be positive")
        groups, calibrated = [], []
        with self._owner._lock, self._calibration_lock:
            self._owner._read_clocks()
            # Boards whose stored reference matches their configuration before this measurement.
            current = {b for b, session in self._sessions.items() if wifi_iq_control.get_config(self.boards[b])["generation"] == session.generation}
            selection = {}
            for board_index, board in enumerate(self.boards):
                indices = [s.index for s in sensors if s.host == board.host]
                if indices:
                    selection.setdefault(self._owner._clock_by_host[board.host], {})[board_index] = indices
            for clock, boards in selection.items():
                with ExitStack() as restore:
                    measured = self._measure_reference(clock, boards, timeout, restore)
                group = self._owner._publish_calibration(self._reference_group(clock, measured))
                for board_index in boards:
                    self._sessions[board_index] = _Session(measured["generations"][board_index], measured["clock_epochs"][board_index], measured["frequency"], group.reference_id)
                # The measurement itself is the latest observation of these sensors.
                self._tracked = {**self._tracked, **{c.state.sensor: c.state for c in group.corrections}}
                groups.append(group)
                calibrated.extend(boards)
            # Generating the reference advances the clock master's configuration
            # counter. Its receivers and its own reference are unchanged.
            for board_index in sorted(set(calibrated) | current):
                state = wifi_iq_control.get_config(self.boards[board_index])
                if state["generation"] != self._sessions[board_index].generation:
                    self._observe_settings(board_index, state["clock_epoch"], state["generation"])
                    self._rebind(board_index, state["generation"])
            groups = [next(g for g in self._owner.calibrations.snapshot.groups if g.reference_id == group.reference_id) for group in groups]
        return Calibration(tuple(groups), {"method": "wifi-iq-reference"})

    def _reference_group(self, clock, measured):
        from espargos.sensor_calibration import compute_reference_path_delays

        cables = self._owner.reference_cables
        paths = compute_reference_path_delays(self.boards, cables["cable_lengths"], cables["cable_velocity_factors"])
        offset = measured.get("center_offset_hz", 0)
        frequency = float(measured["frequency"] + offset)
        corrections, gains, removed, offsets = [], {}, {}, {}
        for board_index in sorted(measured["generations"]):
            board = self.boards[board_index]
            for a in range(8):
                position = (board_index, *board.revision.sensor_index_to_row_col(a))
                if position not in measured["mean"]:
                    continue
                phase, delay = fit_phase_delay(measured["mean"][position], measured.get("tones", _SUBCARRIERS))
                path = float(paths[position])
                state = _state(board.host, a, measured["frequency"], measured["clock_epochs"][board_index], int(measured["epochs"][position]), measured["generations"][board_index], offset)
                # Remove the measured response and the delay that exists only on the reference path.
                corrections.append(SensorCorrection(state, -phase - 2 * np.pi * frequency * path, path - delay))
                gains[state.sensor] = float(measured["gains"][position])
                removed[state.sensor] = path
                if position in measured.get("clock_deltas", {}):
                    offsets[state.sensor] = measured["clock_deltas"][position] - path
        return CalibrationGroup(tuple(corrections), clock_group=clock, method="wifi-iq-reference", details={"rx_gain": gains, "center_offset_hz": offset}, reference_path_s=removed, sample_clock_offsets_s=offsets)

    def _measure_reference(self, clock, selection, timeout, restore):
        """Measure the selected sensors of one clock group on the same reference packets.

        ``selection`` maps board indices to sensor indices.
        """
        from espargos.hardware.controller_reference import MANUAL, prepare_packet_reference, reference_policy, select_reference_mode

        boards = sorted(selection)
        configs = {b: wifi_iq_control.get_config(self.boards[b]) for b in boards}
        channels = {(config["channel"], config.get("secondary", 0)) for config in configs.values()}
        if len(channels) != 1:
            raise ValueError(f"WiFi IQ calibration needs one channel within a clock group, the selected boards use {sorted(channels)}")
        expected = np.zeros(self.shape, bool)
        for b in boards:
            expected[b] = selected_receivers(self, b, selection[b])
            ids = [a for a in range(8) if expected[(b, *self.boards[b].revision.sensor_index_to_row_col(a))]]
            if not ids or not self._normal_gain(configs[b], ids):
                raise ValueError("WiFi IQ calibration requires active receivers in automatic or manual gain mode")
        controller = self._owner.master_for(clock)
        # With the manual policy the generator is switched on for the measurement. Otherwise a board
        # that measures only its own sensors starts it by selecting the reference input.
        if any(self.boards[b] is not controller for b in boards) or reference_policy(controller, "wifi_iq") == MANUAL:
            address = prepare_packet_reference(restore, controller, "wifi_iq", *channels.pop())
        else:
            select_reference_mode(restore, controller, "wifi_iq")
            address = configs[boards[0]]["reference_address"]
        address = address.replace(":", "").lower()
        for b in boards:
            self._invalidate_board(b)
        done = threading.Event()
        sensors = list(zip(*np.where(expected)))
        anchor = sensors[0]
        observations = [deque(maxlen=8) for _ in sensors]
        clock_deltas = [deque(maxlen=8) for _ in sensors]
        epochs = np.zeros(self.shape, dtype=np.uint32)
        gains = np.full(self.shape, np.nan)
        result = []
        generations, references = {}, {}

        def restore_input(b, settings):
            generations[b] = self._apply_config(b, settings)["generation"]

        restore.callback(setattr, self, "_calibration_reference", None)
        for b in boards:
            config = configs[b]
            # The cabled reference has its own signal level. Use a repeatable gain
            # for the measurement, regardless of how the sensors receive packets.
            # A short OFDM capture is sufficient for the reference packet. An
            # antenna's longer capture or low reporting limit can otherwise leave
            # the receivers reporting different packets from the same generator.
            # The direct internal reference reaches the sensors at higher power
            # than a reference distributed through the kit splitter.
            gain = 15 if config["reference_source"] == 0 else 30
            words = 2048 if config.get("secondary") else 1024
            reference_config = dict(rf_switch=1, gain_mode="manual", rx_gain=gain, boot_sync=False, ofdm_words=words, dsss_words=words, max_pps=250)
            if "reference_gains" in config:  # Older controllers apply their own overrides on REF.
                reference_config["reference_gains"] = [None] * 8
            restore.callback(restore_input, b, {key: config[key] for key in reference_config})
            references[b] = self._apply_config(b, reference_config)["generation"]
        # Sensors that met on antenna packets learn their sample origins again on the reference.
        for timing in tuple(self._window_timing.values()):
            timing.relearn(expected)
        self._calibration_reference = {b: (generation, address) for b, generation in references.items()}

        def observe(cluster):
            if done.is_set() or not cluster.has_lltf or cluster.frame.rf_switch != 1 or cluster.source_mac != address:
                return
            measured = np.zeros(self.shape, bool)
            for b, context in cluster._contexts.items():
                measured[b] = references.get(b) == context[1]
            valid = cluster.completion & expected & measured & (cluster.rf_switch_state == 1) & np.isfinite(cluster.rx_gain)
            if not valid[anchor]:
                return
            # All phases are relative to the same sensor, but different
            # pairs can hear different transmissions of the reference packet.
            if epochs[anchor] != cluster.epochs[anchor] or gains[anchor] != cluster.rx_gain[anchor]:
                for history in observations + clock_deltas:
                    history.clear()
            offset = cluster.frame.center_offset_hz
            tones = _SUBCARRIERS
            if offset:
                spatial = cluster.spatial_csi
                if spatial is None or spatial.phy != "HT40":
                    return
                channels = spatial.coefficients[..., 0, :]
                tones = spatial.frequencies_hz
                valid &= np.isfinite(channels).all(axis=-1)
                if not valid[anchor]:
                    return
            else:
                channels = cluster.deserialize_csi_lltf()
            timestamps = cluster.sensor_timestamps
            for pos, history, deltas in zip(sensors, observations, clock_deltas):
                if not valid[pos]:
                    continue
                if epochs[pos] != cluster.epochs[pos] or gains[pos] != cluster.rx_gain[pos]:
                    history.clear()
                    deltas.clear()
                if np.isfinite(timestamps[pos]) and np.isfinite(timestamps[anchor]):
                    deltas.append(timestamps[pos] - timestamps[anchor])
                epochs[pos], gains[pos] = cluster.epochs[pos], cluster.rx_gain[pos]
                relative = channels[pos] * channels[anchor].conj()
                history.append(relative / np.maximum(np.abs(relative), 1e-12))
            if any(len(history) < 4 for history in observations):
                return
            mean = np.array([np.mean(history, axis=0) for history in observations])
            if not np.all(np.median(np.abs(mean), axis=-1) >= 0.9):
                return
            clock_epochs = {b: cluster._contexts[b][0] for b in boards if b in cluster._contexts}
            if len(clock_epochs) != len(boards):
                return
            offsets = {pos: float(np.mean(deltas)) for pos, deltas in zip(sensors, clock_deltas) if deltas}
            result.append(
                dict(clock_deltas=offsets, mean=dict(zip(sensors, mean)), tones=tones, center_offset_hz=offset, epochs=epochs.copy(), gains=gains.copy(), frequency=cluster.frame.frequency, clock_epochs=clock_epochs, generations=generations)
            )
            done.set()

        handle = self.measurements.subscribe(observe)
        restore.callback(handle.close)
        deadline = time.monotonic() + timeout
        while not done.is_set():
            if time.monotonic() >= deadline:
                index = {(b, *self.boards[b].revision.sensor_index_to_row_col(a)): a for b in boards for a in range(8)}
                missing = [f"{self._hosts[pos[0]]} sensor {index[pos]}" for pos, history in zip(sensors, observations) if len(history) < 4]
                detail = f" Missing: {', '.join(missing[:8])}." if missing else " The sensors disagree in phase from packet to packet."
                raise TimeoutError("No coherent WiFi IQ reference. Check reference generation, gain and signal level." + detail)
            if self.processing:
                done.wait(0.05)
            else:
                self._owner.run(timeout=0.05)
        return result[0]
