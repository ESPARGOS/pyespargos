"""Phase/delay corrections and the hardware states for which they are valid.

Groups have a common phase reference. Combining groups stores independent
measurements. It does not establish coherence between their references.
"""

from dataclasses import dataclass, field, replace
from types import MappingProxyType
from collections.abc import Mapping
import math
from numbers import Integral
from .clock_group import ClockGroup
import uuid
import numpy as np


class CalibrationError(RuntimeError):
    """A reference measurement failed or does not cover the supplied capture."""


def selected_receivers(receiver, board_index, antenna_ids):
    """Board-shaped selection of active receivers for a packet reference measurement."""
    active = receiver._expected[board_index]
    if antenna_ids is None:
        mask = active.copy()
    else:
        mask = np.zeros_like(active)
        for a in antenna_ids:
            if not isinstance(a, Integral) or not 0 <= a < 8:
                raise ValueError("Select hardware antenna IDs 0–7")
            mask[receiver.board_revisions[board_index].antenna_id_to_row_col(a)] = True
    if not mask.any() or (mask & ~active).any():
        raise ValueError("Select active receivers on the board being calibrated")
    return mask


@dataclass(frozen=True, order=True)
class Antenna:
    """A controller address and its hardware antenna ID (not row/column)."""

    host: str
    antid: int

    def __post_init__(self):
        if not self.host or not isinstance(self.antid, Integral) or not 0 <= self.antid < 8:
            raise ValueError("An antenna needs a controller address and ID 0–7")


@dataclass(frozen=True)
class CalibrationState:
    """Phase-sensitive state. Gain and waveform amplitude are deliberately absent.

    For IQ, ``epoch`` is the RX fire time or TX sample origin in nanoseconds.
    Native WiFi uses a pool-local clock epoch. Reboot IDs distinguish a
    restarted device even when its local timestamp happens to repeat.
    ``settings`` can bind additional application-specific configuration.
    ``sample_origin_ns`` records RX grid sample zero for timing transfer.
    ``valid_from_generation`` excludes IQ queued before returning from REF.
    """

    antenna: Antenna
    direction: str
    frequency_hz: float
    sample_rate_hz: float
    boot_id: int
    epoch: int
    settings: tuple = ()
    sample_origin_ns: int | None = field(default=None, compare=False)
    valid_from_generation: int | None = field(default=None, compare=False)

    def __post_init__(self):
        if self.direction not in ("rx", "tx"):
            raise ValueError("direction must be rx or tx")
        if not all(math.isfinite(v) and v > 0 for v in (self.frequency_hz, self.sample_rate_hz)):
            raise ValueError("frequency and sample rate must be positive and finite")
        if not isinstance(self.boot_id, Integral) or not isinstance(self.epoch, Integral) or self.boot_id < 0 or self.epoch < 0:
            raise ValueError("boot ID and epoch must be nonnegative")
        if self.valid_from_generation is not None and not 0 <= self.valid_from_generation <= 0xFFFFFFFF:
            raise ValueError("Invalid capture configuration generation")
        hash(self.settings)
        if self.sample_origin_ns is not None and not isinstance(self.sample_origin_ns, Integral):
            raise ValueError("Sample origin must be an integer timestamp")

    @classmethod
    def from_tx_status(cls, host, sensor):
        if sensor.get("applied_mode") != "iq_tx" or not sensor.get("enabled") or not sensor.get("origin_ns"):
            raise ValueError("Sensor is not running timestamped IQ TX")
        rate = sensor.get("sample_rate_hz", 80e6)
        if sensor.get("applied_sample_rate_hz", rate) != rate:
            raise ValueError("Transmit sample rate is still changing")
        return cls(Antenna(host, sensor["antid"]), "tx", sensor["frequency_hz"], rate, sensor["boot_id"], sensor["origin_ns"], (("samples", sensor["samples"]),))

    @classmethod
    def from_iq_packet(cls, host, antid, packet, boot_id):
        """Validate RX against an actual packet and the device's current boot ID."""
        from .iq_rx_stream import IQStreamPacket

        if isinstance(packet, IQStreamPacket):
            if not packet.synchronized:
                raise ValueError("IQ stream has no synchronized sample grid")
            origin = packet.grid_origin_ns
        else:
            base = (packet.source_chunk_index - packet.chunk_counter) & 0xFFFFFF
            origin = packet.fire_time_ns - round(base * 256e9 / packet.sample_rate_hz)
        return cls(Antenna(host, antid), "rx", packet.center_freq_hz, packet.sample_rate_hz, boot_id, packet.fire_time_ns, sample_origin_ns=origin, valid_from_generation=getattr(packet, "config_generation", None))


@dataclass(frozen=True)
class AntennaCorrection:
    """Multiply by exp(j*phase_rad - j*2π*(f-center)*delay_s)."""

    state: CalibrationState
    phase_rad: float
    delay_s: float

    def __post_init__(self):
        if not math.isfinite(self.phase_rad) or not math.isfinite(self.delay_s):
            raise ValueError("Corrections must be finite")

    def response(self, frequencies_hz):
        return np.exp(1j * self.phase_rad - 2j * np.pi * (np.asarray(frequencies_hz) - self.state.frequency_hz) * self.delay_s)


@dataclass(frozen=True)
class CalibrationGroup:
    """One coherent group, for one direction, frequency and sample rate.

    ``reference_id`` identifies the measurement's phase reference. A subset
    retains this ID, even when it no longer contains the reference antenna.
    """

    corrections: tuple[AntennaCorrection, ...]
    reference_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    clock_group: ClockGroup | None = None

    @property
    def antennas(self):
        return tuple(c.state.antenna for c in self.corrections)

    @property
    def mode(self):
        state = self.corrections[0].state
        return dict(state.settings).get("mode", "iq_" + state.direction)

    @property
    def frequency_hz(self):
        return self.corrections[0].state.frequency_hz

    def __post_init__(self):
        object.__setattr__(self, "corrections", tuple(self.corrections))
        states = [c.state for c in self.corrections]
        if not states or len({s.antenna for s in states}) != len(states):
            raise ValueError("A group needs distinct antennas")
        if self.clock_group is not None and any(s.antenna.host not in self.clock_group.hosts for s in states):
            raise ValueError("A calibration group can only contain antennas from its clock group")
        if len({(s.direction, s.frequency_hz, s.sample_rate_hz) for s in states}) != 1:
            raise ValueError("A group must share direction, frequency and sample rate")


@dataclass(frozen=True)
class PacketReference:
    """One board's BLE or WiFi IQ reference, including its packet-specific model."""

    mode: str
    clock_group: ClockGroup
    antennas: tuple[Antenna, ...]
    frequency_hz: float
    reference_id: str
    model: object = field(repr=False, compare=False)


@dataclass(frozen=True)
class Calibration:
    """An immutable collection of scoped RX and/or TX calibration groups.

    Looking up an unmeasured or stale state raises KeyError, never silently
    substitutes zero correction. Different frequencies and subsets can coexist.
    """

    groups: tuple[CalibrationGroup | PacketReference, ...] = ()
    diagnostics: Mapping = field(default_factory=dict)

    @property
    def phase_delay_groups(self):
        return tuple(group for group in self.groups if isinstance(group, CalibrationGroup))

    @property
    def packet_references(self):
        return tuple(group for group in self.groups if isinstance(group, PacketReference))

    def _select_packet(self, receiver, mode, cluster):
        board = receiver.boards[cluster.board_index]
        measured = getattr(cluster, "_reference", None)
        if measured is not None:
            for ref in self.packet_references:
                if ref.mode == mode and ref.reference_id == measured.reference_id and ref.antennas[0].host == board.host:
                    mask = np.zeros(cluster.shape, bool)
                    for antenna in ref.antennas:
                        mask[cluster.get_sensor_position(cluster.board_index, antenna.antid)] = True
                    if (mask & cluster.completion).any():
                        return cluster if not (~mask & cluster.completion).any() else cluster.snapshot(mask, cluster.completion)
        raise CalibrationError("The supplied calibration does not cover this packet's reference and antennas")

    def __post_init__(self):
        object.__setattr__(self, "groups", tuple(self.groups))
        object.__setattr__(self, "diagnostics", MappingProxyType(dict(self.diagnostics)))
        states = [c.state for g in self.phase_delay_groups for c in g.corrections]
        if len(set(states)) != len(states):
            raise ValueError("Ambiguous calibration: duplicate antenna states")

    def correction(self, state):
        for group in self.phase_delay_groups:
            for correction in group.corrections:
                if correction.state == state:
                    return correction
        raise KeyError(f"No calibration for {state}")

    def response(self, states, frequencies_hz):
        """Correction matrix in the requested sensor order, at absolute RF frequencies.

        ``states`` must describe the sensors used for the capture. Missing or
        stale states raise KeyError. The result has shape (sensors, frequencies).
        Each direction must share one calibration reference. Independent
        groups must be processed separately.
        """
        frequencies = np.asarray(frequencies_hz, dtype=float)
        if frequencies.ndim != 1 or not np.all(np.isfinite(frequencies)):
            raise ValueError("frequencies_hz must be a finite one-dimensional RF frequency grid")
        states = tuple(states)
        self.require_coherent(states)
        corrections = [self.correction(state).response(frequencies) for state in states]
        return np.stack(corrections) if corrections else np.empty((0, len(frequencies)), complex)

    def require_coherent(self, states):
        """Require current corrections with one reference per RX/TX direction."""
        references = {}
        clock = None
        for state in states:
            self.correction(state)
            group = next(g for g in self.phase_delay_groups if any(c.state == state for c in g.corrections))
            if group.clock_group is not None:
                if clock is not None and clock != group.clock_group:
                    raise ValueError(f"Sensors are in independent clock groups {clock.hosts} and {group.clock_group.hosts}")
                clock = group.clock_group
            previous = references.setdefault(state.direction, group.reference_id)
            if previous != group.reference_id:
                raise ValueError("Sensors have independent calibration references. Calibrate them together or process each group separately.")

    def _check_replacement(self, keys):
        """Reject partial replacement before a measurement changes hardware."""
        keys = set(keys)
        for group in self.phase_delay_groups:
            members = {(c.state.antenna, c.state.direction, c.state.frequency_hz) for c in group.corrections}
            if members & keys and not members <= keys:
                missing = ", ".join(f"{a.host}/{a.antid} ({direction}, {frequency:g} Hz)" for a, direction, frequency in sorted(members - keys))
                raise ValueError(f"Recalibrate the complete calibration group. Also select: {missing}")

    def covers(self, states):
        try:
            for state in states:
                self.correction(state)
            return True
        except KeyError:
            return False

    def without(self, antennas, *, mode=None):
        """Forget the selected antennas while keeping unrelated groups and roles."""
        removed = set(antennas)
        if not removed or not any((mode is None or group.mode == mode) and removed.intersection(group.antennas) for group in self.groups):
            return self
        groups = []
        for group in self.groups:
            if mode is not None and group.mode != mode:
                groups.append(group)
            elif isinstance(group, PacketReference):
                members = tuple(a for a in group.antennas if a not in removed)
                if members:
                    groups.append(replace(group, antennas=members))
            else:
                remaining = tuple(c for c in group.corrections if c.state.antenna not in removed)
                if remaining:
                    groups.append(replace(group, corrections=remaining))
        return Calibration(tuple(groups), self.diagnostics)

    def retime(self, states):
        """Transfer IQ corrections to new sample origins without remeasuring RF.

        The caller must retain the RF frequency, sample rate and PLL state.
        Pool.refresh_calibration checks changes made through the pool. This
        operation alone cannot detect a retune away and back by another client.
        Unmeasured directions are never inferred from the other direction.
        """
        states = {(s.antenna, s.direction): s for s in states}
        groups = []
        for group in self.phase_delay_groups:
            corrections = []
            for c in group.corrections:
                old = c.state
                new = states.get((old.antenna, old.direction))
                if new is None or new == old:
                    corrections.append(c)
                    continue
                if (old.frequency_hz, old.sample_rate_hz, old.boot_id, old.settings) != (new.frequency_hz, new.sample_rate_hz, new.boot_id, new.settings):
                    continue
                if old.direction == "rx":
                    if old.sample_origin_ns is None or new.sample_origin_ns is None:
                        continue
                    delta = new.sample_origin_ns - old.sample_origin_ns
                    # RX grid indices wrap every 2**24 chunks at 80 MS/s.
                    wrap = round((1 << 24) * 256e9 / old.sample_rate_hz)
                    delta = (delta + wrap // 2) % wrap - wrap // 2
                else:
                    # Below 80 MSa/s the start timestamp does not resolve a
                    # replay-start sample ambiguity. Measure the final epoch.
                    if old.sample_rate_hz != 80e6:
                        continue
                    delta = new.epoch - old.epoch
                # Timestamps truncate half nanoseconds. Elapsed starts on
                # the unchanged 80 MHz clock are whole 12.5 ns ticks.
                ticks = (2 * int(delta) + 12) // 25
                if old.direction == "tx":
                    samples = dict(old.settings).get("samples")
                    if not samples:
                        continue
                    ticks = -((ticks + samples // 2) % samples - samples // 2)
                corrections.append(replace(c, state=new, delay_s=c.delay_s + ticks / 80e6))
            if corrections:
                groups.append(replace(group, corrections=tuple(corrections)))
        return Calibration(tuple(groups) + self.packet_references, self.diagnostics)

    def select(self, antennas=None, direction=None, frequency_hz=None):
        antennas = None if antennas is None else set(antennas)
        groups = []
        for group in self.phase_delay_groups:
            selected = tuple(c for c in group.corrections if (antennas is None or c.state.antenna in antennas) and (direction is None or c.state.direction == direction) and (frequency_hz is None or c.state.frequency_hz == frequency_hz))
            if selected:
                groups.append(replace(group, corrections=selected))
        packets = []
        for ref in self.packet_references:
            if direction == "tx" or frequency_hz is not None and frequency_hz != ref.frequency_hz:
                continue
            members = tuple(a for a in ref.antennas if antennas is None or a in antennas)
            if members:
                packets.append(replace(ref, antennas=members))
        return Calibration((*groups, *packets), self.diagnostics)

    def align(self, other, *, using):
        """Combine two disjoint phase-and-delay groups in the reference of two jointly measured anchors.

        Each anchor must have the same hardware state in its original group
        and in the reference measurement. The returned calibration is independent
        of the pool. Aligning stored results neither measures nor changes hardware.
        """
        if any(len(result.groups) != 1 or result.packet_references for result in (self, other, using)):
            raise ValueError("Select exactly one calibration group for each input")
        left, right, reference = self.groups[0], other.groups[0], using.groups[0]
        if reference.clock_group is None or any(g.clock_group != reference.clock_group for g in (left, right)):
            raise ValueError("Reference alignment requires one known, shared clock group")
        if len(reference.corrections) != 2:
            raise ValueError("The reference must contain two jointly measured anchors")
        if {c.state.antenna for c in left.corrections}.intersection(c.state.antenna for c in right.corrections):
            raise ValueError("The two calibration groups must have disjoint antennas")
        paths = {(c.state.direction, c.state.frequency_hz, c.state.sample_rate_hz, dict(c.state.settings).get("mode")) for group in (left, right, reference) for c in group.corrections}
        if len(paths) != 1:
            raise ValueError("The groups must share an RF path, direction, frequency and sample rate")

        anchors = {c.state.antenna: c for c in reference.corrections}
        corrections = []
        for group in (left, right):
            matches = [c for c in group.corrections if c.state.antenna in anchors]
            if len(matches) != 1:
                raise ValueError("Measure one reference anchor from each calibration group")
            original = matches[0]
            measured = anchors[original.state.antenna]
            if original.state != measured.state or original.state.sample_origin_ns != measured.state.sample_origin_ns:
                raise ValueError(f"{original.state.antenna}: anchor state changed between measurements")
            # The anchor's correction in the new reference divided by its
            # original correction is the transform for every group member.
            phase = measured.phase_rad - original.phase_rad
            delay = measured.delay_s - original.delay_s
            corrections.extend(replace(c, phase_rad=c.phase_rad + phase, delay_s=c.delay_s + delay) for c in group.corrections)
        aligned = replace(reference, corrections=tuple(corrections))
        return Calibration((aligned,), {"method": "reference-alignment", "sources": (self, other), "reference": using})

    def merge(self, newer):
        """Replace complete groups, rejecting partial overlap.

        Other frequency groups remain stored, but only match their original
        hardware epochs. Retuning back does not make an old calibration valid.
        """

        def key(c):
            s = c.state
            return s.antenna, s.direction, s.frequency_hz

        replaced = {key(c) for g in newer.phase_delay_groups for c in g.corrections}
        self._check_replacement(replaced)
        groups = [group for group in self.phase_delay_groups if not any(key(c) in replaced for c in group.corrections)]
        replaced_packets = {(ref.mode, ref.antennas[0].host) for ref in newer.packet_references}
        packets = tuple(ref for ref in self.packet_references if (ref.mode, ref.antennas[0].host) not in replaced_packets)
        return Calibration((*groups, *packets, *newer.groups), newer.diagnostics)
