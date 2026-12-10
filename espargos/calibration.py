"""Phase/delay corrections, the hardware states they are valid for, and the pool's store.

A :class:`CalibrationGroup` is one measurement: sensors that share one phase
and delay reference. A :class:`Calibration` is an immutable set of groups.
Groups that contain the same sensor in the same hardware state are joined
through that sensor when a consumer asks for sensors from both. The pool keeps
its active groups in one :class:`CalibrationStore`.
"""

from dataclasses import dataclass, field, replace
from types import MappingProxyType
from collections.abc import Mapping
import json
import math
from numbers import Integral
import threading
import time
from .clock_group import ClockGroup
import uuid
import numpy as np

__all__ = ["Sensor", "CalibrationState", "SensorCorrection", "CalibrationGroup", "Calibration", "CalibrationStore", "CalibrationError", "fit_phase_delay"]


def fit_phase_delay(response, offsets_hz):
    """Phase at offset zero and delay of a measured frequency response.

    ``response`` holds complex values over ``offsets_hz`` (frequency minus the
    reference frequency). Their magnitudes weight the fit. Returns
    ``(phase_rad, delay_s)`` of ``exp(j * (phase - 2π · offset · delay))``.
    """
    response, offsets_hz = np.asarray(response), np.asarray(offsets_hz, dtype=np.float64)
    usable = np.isfinite(response) & (np.abs(response) > 0)
    if usable.sum() < 2:
        raise ValueError("A phase and delay fit needs at least two usable frequencies")
    response, offsets_hz = response[usable], offsets_hz[usable]
    weight = np.abs(response)
    phase = np.unwrap(np.angle(response))
    center = np.average(offsets_hz, weights=weight)
    slope = np.sum(weight * (offsets_hz - center) * (phase - np.average(phase, weights=weight))) / np.sum(weight * (offsets_hz - center) ** 2)
    return float(np.angle(np.sum(response * np.exp(-1j * slope * offsets_hz)))), float(-slope / (2 * np.pi))


class CalibrationError(RuntimeError):
    """A reference measurement failed or does not cover the supplied capture.

    When ``calibrate()`` fails after some clock groups were already measured,
    ``partial`` holds the :class:`Calibration` that was published and
    ``failed`` the sensors that were not calibrated.
    """

    def __init__(self, *args, partial=None, failed=()):
        super().__init__(*args)
        self.partial = partial
        self.failed = tuple(failed)


def selected_receivers(receiver, board_index, sensor_indices):
    """Board-shaped selection of active receivers for a packet reference measurement."""
    active = receiver._expected[board_index]
    if sensor_indices is None:
        mask = active.copy()
    else:
        mask = np.zeros_like(active)
        for a in sensor_indices:
            if not isinstance(a, Integral) or not 0 <= a < 8:
                raise ValueError("Select hardware sensor IDs 0–7")
            mask[receiver.board_revisions[board_index].sensor_index_to_row_col(a)] = True
    if not mask.any() or (mask & ~active).any():
        raise ValueError("Select active receivers on the board being calibrated")
    return mask


@dataclass(frozen=True, order=True)
class Sensor:
    """One sensor: its controller address and hardware index (not row/column)."""

    host: str
    index: int

    def __post_init__(self):
        if not self.host or not isinstance(self.index, Integral) or not 0 <= self.index < 8:
            raise ValueError("A sensor needs a controller address and ID 0–7")


@dataclass(frozen=True)
class CalibrationState:
    """What a correction is valid for. Gain and waveform amplitude are deliberately absent.

    Three parts decide how two states relate:

    * the *path* (``mode``, frequency, sample rate and mode-specific ``settings``),
    * the *session* (``boot_id`` and ``epoch``: one lock of the radio),
    * the *timing* (``sample_origin_ns``, IQ only).

    The same path and session mean a correction applies. The same path and
    boot with a new epoch and known origins can be retimed. Anything else is
    stale. For IQ, ``epoch`` is the RX fire time or TX sample origin in
    nanoseconds. Modes without a hardware epoch (native WiFi) use one that the
    pool advances when it invalidates a sensor.
    ``valid_from_generation`` excludes IQ queued before returning from REF.
    """

    sensor: Sensor
    mode: str
    frequency_hz: float
    sample_rate_hz: float
    boot_id: int
    epoch: int
    settings: tuple = ()
    sample_origin_ns: int | None = field(default=None, compare=False)
    valid_from_generation: int | None = field(default=None, compare=False)

    def __post_init__(self):
        if not isinstance(self.mode, str) or not self.mode.isidentifier() or self.mode in ("rx", "tx"):
            raise ValueError("mode must be a sensor mode name such as wifi, ble, iq_rx or iq_tx")
        if not all(math.isfinite(v) and v > 0 for v in (self.frequency_hz, self.sample_rate_hz)):
            raise ValueError("frequency and sample rate must be positive and finite")
        if not isinstance(self.boot_id, Integral) or not isinstance(self.epoch, Integral) or self.boot_id < 0 or self.epoch < 0:
            raise ValueError("boot ID and epoch must be nonnegative")
        if self.valid_from_generation is not None and not 0 <= self.valid_from_generation <= 0xFFFFFFFF:
            raise ValueError("Invalid capture configuration generation")
        hash(self.settings)
        if self.sample_origin_ns is not None and not isinstance(self.sample_origin_ns, Integral):
            raise ValueError("Sample origin must be an integer timestamp")

    @property
    def direction(self):
        """``"tx"`` for transmit modes, otherwise ``"rx"``."""
        return "tx" if self.mode.endswith("_tx") else "rx"

    @property
    def path(self):
        """The signal path: mode, frequency, sample rate and mode-specific settings."""
        return self.mode, self.frequency_hz, self.sample_rate_hz, self.settings

    @property
    def session(self):
        """One lock of the radio: boot ID and epoch."""
        return self.boot_id, self.epoch

    @classmethod
    def from_tx_status(cls, host, sensor):
        if sensor.get("applied_mode") != "iq_tx" or not sensor.get("enabled") or not sensor.get("origin_ns"):
            raise ValueError("Sensor is not running timestamped IQ TX")
        rate = sensor.get("sample_rate_hz", 80e6)
        if sensor.get("applied_sample_rate_hz", rate) != rate:
            raise ValueError("Transmit sample rate is still changing")
        return cls(Sensor(host, sensor["antid"]), "iq_tx", sensor["frequency_hz"], rate, sensor["boot_id"], sensor["origin_ns"], (("samples", sensor["samples"]),))

    @classmethod
    def from_iq_packet(cls, host, sensor_index, packet, boot_id):
        """Validate RX against an actual packet and the device's current boot ID."""
        from .iq.rx.stream import IQStreamPacket

        if isinstance(packet, IQStreamPacket):
            if not packet.synchronized:
                raise ValueError("IQ stream has no synchronized sample grid")
            origin = packet.grid_origin_ns
        else:
            base = (packet.source_chunk_index - packet.chunk_counter) & 0xFFFFFF
            origin = packet.fire_time_ns - round(base * 256e9 / packet.sample_rate_hz)
        return cls(Sensor(host, sensor_index), "iq_rx", packet.center_freq_hz, packet.sample_rate_hz, boot_id, packet.fire_time_ns, sample_origin_ns=origin, valid_from_generation=getattr(packet, "config_generation", None))


@dataclass(frozen=True)
class SensorCorrection:
    """Multiply by exp(j*phase_rad - j*2π*(f-center)*delay_s).

    Use :meth:`response` instead of the two fields: a later release can add a
    per-sensor amplitude, and then the response is no longer of unit magnitude.
    """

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
    """One measurement: sensors sharing one reference, in one mode at one frequency and sample rate.

    ``reference_id`` identifies the measurement's phase reference. A subset
    retains this ID, even when it no longer contains the reference sensor.
    ``method`` names how the group was measured and ``measured_at`` is the
    wall-clock time. ``details`` holds what the mode recorded about the
    measurement (quality figures, the reference gain). ``reference_path_s`` records the reference-path delay
    (traces and cables) that was removed for each sensor, so corrections can be
    re-referred if those values are corrected later. A group returned by
    :meth:`Calibration.resolve` that combines several measurements lists them
    in ``sources`` and reports their disagreement in ``residual``.
    """

    corrections: tuple[SensorCorrection, ...]
    reference_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    clock_group: ClockGroup | None = None
    method: str | None = field(default=None, compare=False)
    measured_at: float | None = field(default_factory=time.time, compare=False)
    details: Mapping = field(default_factory=dict, compare=False, repr=False)
    reference_path_s: Mapping = field(default_factory=dict, compare=False, repr=False)
    sources: tuple = field(default=(), compare=False)
    residual: Mapping = field(default_factory=dict, compare=False)

    @property
    def sensors(self):
        return tuple(c.state.sensor for c in self.corrections)

    @property
    def states(self):
        return tuple(c.state for c in self.corrections)

    @property
    def mode(self):
        return self.corrections[0].state.mode

    @property
    def direction(self):
        return self.corrections[0].state.direction

    @property
    def frequency_hz(self):
        return self.corrections[0].state.frequency_hz

    def __post_init__(self):
        object.__setattr__(self, "corrections", tuple(self.corrections))
        for name in ("details", "reference_path_s", "residual"):
            object.__setattr__(self, name, MappingProxyType(dict(getattr(self, name))))
        object.__setattr__(self, "sources", tuple(self.sources))
        states = [c.state for c in self.corrections]
        if not states or len({s.sensor for s in states}) != len(states):
            raise ValueError("A group needs distinct sensors")
        if self.clock_group is not None and any(s.sensor.host not in self.clock_group.hosts for s in states):
            raise ValueError("A calibration group can only contain sensors from its clock group")
        if len({(s.mode, s.frequency_hz, s.sample_rate_hz) for s in states}) != 1:
            raise ValueError("A group must share mode, frequency and sample rate")

    def correction(self, sensor):
        """The correction of one :class:`Sensor` (or of the sensor of a state)."""
        sensor = getattr(sensor, "sensor", sensor)
        for correction in self.corrections:
            if correction.state.sensor == sensor:
                return correction
        raise KeyError(f"No calibration for {sensor}")

    def response(self, frequencies_hz, sensors=None):
        """Correction matrix of shape (sensors, frequencies) at absolute RF frequencies.

        Rows follow ``sensors`` (:class:`Sensor` identities or a selection),
        or the group's own order when omitted.
        """
        frequencies = np.asarray(frequencies_hz, dtype=float)
        if frequencies.ndim != 1 or not np.all(np.isfinite(frequencies)):
            raise ValueError("frequencies_hz must be a finite one-dimensional RF frequency grid")
        if sensors is None:
            members = self.corrections
        else:
            members = [self.correction(sensor) for sensor in getattr(sensors, "sensors", sensors)]
        return np.stack([c.response(frequencies) for c in members]) if members else np.empty((0, len(frequencies)), complex)


def _key(state):
    return state.sensor, state.mode, state.frequency_hz


def _wrap(phase):
    return (phase + math.pi) % (2 * math.pi) - math.pi


@dataclass(frozen=True)
class Calibration:
    """An immutable collection of calibration groups, oldest first.

    Looking up an unmeasured or stale state raises KeyError, never silently
    substitutes zero correction. Different frequencies, modes and subsets can
    coexist, and a sensor can be in several groups. Two groups that contain a
    sensor in the same state are connected through it: :meth:`resolve` then
    returns one coherent group for sensors of both, in the reference of the
    oldest group. ``links`` holds relations between groups, such as TX–RX
    delay records.
    """

    groups: tuple[CalibrationGroup, ...] = ()
    diagnostics: Mapping = field(default_factory=dict)
    links: tuple = ()

    def __post_init__(self):
        object.__setattr__(self, "groups", tuple(self.groups))
        object.__setattr__(self, "links", tuple(self.links))
        object.__setattr__(self, "diagnostics", MappingProxyType(dict(self.diagnostics)))
        if not all(isinstance(g, CalibrationGroup) for g in self.groups):
            raise TypeError("A calibration contains CalibrationGroup objects")
        object.__setattr__(self, "_cache", {})

    # -- lookup -----------------------------------------------------------------

    def _lookup(self):
        """state -> [(group index, correction)], oldest group first."""
        lookup = self._cache.get("lookup")
        if lookup is None:
            lookup = {}
            for index, group in enumerate(self.groups):
                for correction in group.corrections:
                    lookup.setdefault(correction.state, []).append((index, correction))
            self._cache["lookup"] = lookup
        return lookup

    def _frames(self):
        """Per group: (component frame index, phase and delay transform into it, residuals).

        Groups are connected when they contain a sensor in the same state and
        share the clock group. The frame of a component is its oldest group.
        """
        frames = self._cache.get("frames")
        if frames is not None:
            return frames
        neighbours = {i: {} for i in range(len(self.groups))}
        for state, members in self._lookup().items():
            for a, first in members:
                for b, second in members:
                    if a == b or self.groups[a].clock_group != self.groups[b].clock_group:
                        continue
                    if first.state.sample_origin_ns != second.state.sample_origin_ns:
                        continue
                    neighbours[a].setdefault(b, []).append((first, second))
        frames = {}
        for root in range(len(self.groups)):
            if root in frames:
                continue
            frames[root] = (root, 0.0, 0.0, 0.0, 0.0)
            pending = [root]
            while pending:
                # Expand the oldest reachable group first so each group joins through the oldest path.
                pending.sort()
                current = pending.pop(0)
                _, phase, delay, _, _ = frames[current]
                for other, shared in sorted(neighbours[current].items()):
                    if other in frames:
                        continue
                    phases = np.array([first.phase_rad + phase - second.phase_rad for first, second in shared])
                    delays = np.array([first.delay_s + delay - second.delay_s for first, second in shared])
                    mean_phase = float(np.angle(np.mean(np.exp(1j * phases))))
                    mean_delay = float(np.mean(delays))
                    frames[other] = (root, mean_phase, mean_delay, float(np.max(np.abs(_wrap(phases - mean_phase)))), float(np.max(np.abs(delays - mean_delay))))
                    pending.append(other)
        self._cache["frames"] = frames
        return frames

    def correction(self, state):
        """The stored correction for this exact state, from the oldest group that has it."""
        members = self._lookup().get(state)
        if not members:
            raise KeyError(f"No calibration for {state}")
        return members[0][1]

    def group_of(self, state):
        """The oldest measured group containing this exact state."""
        members = self._lookup().get(state)
        if not members:
            raise KeyError(f"No calibration for {state}")
        return self.groups[members[0][0]]

    def resolve(self, states):
        """One coherent group covering these states, joined across measurements if needed.

        ``states`` describe the sensors used for a capture (``capture.states``)
        and must share one direction. Missing or stale states raise KeyError.
        Sensors without a common reference raise ValueError. The result is in
        the reference of the oldest connected group and keeps its
        ``reference_id``. When several measurements were combined, ``sources``
        lists their reference IDs and ``residual`` the largest disagreement of
        shared sensors (``phase_rad``, ``delay_s``).
        """
        states = tuple(states)
        if not states:
            raise ValueError("Supply at least one state")
        cached = self._cache.get(states)
        if cached is not None:
            return cached
        lookup, frames = self._lookup(), self._frames()
        members = []
        for state in states:
            entry = lookup.get(state)
            if not entry:
                raise KeyError(f"No calibration for {state}")
            members.append(entry[0])
        roots = {frames[index][0] for index, _ in members}
        if len(roots) > 1:
            clocks = {self.groups[r].clock_group for r in roots}
            if len(clocks) > 1 and None not in clocks:
                first, second = sorted(clocks, key=lambda c: c.hosts)[:2]
                raise ValueError(f"Sensors are in independent clock groups {first.hosts} and {second.hosts}")
            raise ValueError("Sensors have independent calibration references. Calibrate them together, measure a sensor of each group together, or process each group separately.")
        root = roots.pop()
        used = sorted({index for index, _ in members})
        frame = self.groups[root]
        if used == [root]:
            result = replace(frame, corrections=tuple(c for _, c in members)) if len(members) != len(frame.corrections) or tuple(c for _, c in members) != frame.corrections else frame
        else:
            corrections = []
            for index, correction in members:
                _, phase, delay, _, _ = frames[index]
                corrections.append(replace(correction, phase_rad=correction.phase_rad + phase, delay_s=correction.delay_s + delay))
            residual = {"phase_rad": max(frames[i][3] for i in used), "delay_s": max(frames[i][4] for i in used)}
            result = CalibrationGroup(tuple(corrections), frame.reference_id, frame.clock_group, method="joined", measured_at=frame.measured_at, sources=tuple(self.groups[i].reference_id for i in sorted({root, *used})), residual=residual)
        if len(self._cache) < 256:
            self._cache[states] = result
        return result

    def partition(self, states):
        """Coherent groups for these states: one resolved group per independent reference.

        States without a current correction are left out.
        """
        lookup, frames = self._lookup(), self._frames()
        by_root = {}
        for state in states:
            entry = lookup.get(state)
            if entry:
                by_root.setdefault(frames[entry[0][0]][0], []).append(state)
        return tuple(self.resolve(tuple(members)) for _, members in sorted(by_root.items()))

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
        if not states:
            return np.empty((0, len(frequencies)), complex)
        resolved = self._resolve_directions(states)
        return np.stack([resolved[state].response(frequencies) for state in states])

    def _resolve_directions(self, states):
        result, clock = {}, None
        for direction in ("rx", "tx"):
            selected = tuple(s for s in states if s.direction == direction)
            if not selected:
                continue
            group = self.resolve(selected)
            if group.clock_group is not None:
                if clock is not None and clock != group.clock_group:
                    raise ValueError(f"Sensors are in independent clock groups {clock.hosts} and {group.clock_group.hosts}")
                clock = group.clock_group
            result.update(zip(selected, group.corrections))
        return result

    def require_coherent(self, states):
        """Require current corrections with one reference per RX/TX direction."""
        self._resolve_directions(tuple(states))

    def _check_replacement(self, keys):
        """Reject a measurement that would re-lock only part of a group.

        Used by modes whose measurement changes the hardware state of the
        measured sensors (IQ): the rest of the group would lose its reference.
        """
        keys = set(keys)
        for group in self.groups:
            members = {(c.state.sensor, c.state.direction, c.state.frequency_hz) for c in group.corrections}
            if members & keys and not members <= keys:
                missing = ", ".join(f"{a.host}/{a.index} ({direction}, {frequency:g} Hz)" for a, direction, frequency in sorted(members - keys))
                raise ValueError(f"Recalibrate the complete calibration group. Also select: {missing}")

    def covers(self, states):
        """Whether every state has a current correction (not whether they share a reference)."""
        lookup = self._lookup()
        return all(state in lookup for state in states)

    # -- derived calibrations -----------------------------------------------------

    def _with_groups(self, groups):
        kept = {g.reference_id for g in groups}
        links = tuple(link for link in self.links if all(r in kept for r in getattr(link, "reference_ids", ())))
        return Calibration(tuple(groups), self.diagnostics, links)

    def without(self, sensors, *, mode=None):
        """Forget the selected sensors while keeping unrelated groups and modes."""
        removed = set(getattr(sensors, "sensors", sensors))
        if not removed or not any((mode is None or group.mode == mode) and removed.intersection(group.sensors) for group in self.groups):
            return self
        groups = []
        for group in self.groups:
            if mode is not None and group.mode != mode:
                groups.append(group)
            else:
                remaining = tuple(c for c in group.corrections if c.state.sensor not in removed)
                if remaining:
                    groups.append(group if len(remaining) == len(group.corrections) else replace(group, corrections=remaining))
        return self._with_groups(groups)

    def rebind(self, states):
        """Move corrections to new states without remeasuring: ``{old_state: new_state}``.

        For changes that are known not to alter the measured phase and delay,
        for example a gain edit that only advances a configuration counter.
        """
        states = dict(states)
        if not states:
            return self
        groups = []
        for group in self.groups:
            if any(c.state in states for c in group.corrections):
                group = replace(group, corrections=tuple(replace(c, state=states.get(c.state, c.state)) for c in group.corrections))
            groups.append(group)
        return self._with_groups(groups)

    def retime_to_sample_origins(self, states):
        """Transfer IQ corrections to new sample origins without remeasuring RF.

        The caller must retain the RF frequency, sample rate and PLL state.
        The pool does this for changes made through ``configure()``. This
        operation alone cannot detect a retune away and back by another client.
        Unmeasured directions are never inferred from the other direction.
        Groups of modes without sample origins are kept unchanged.
        """
        states = {(s.sensor, s.direction): s for s in states}
        groups = []
        for group in self.groups:
            if group.mode not in ("iq_rx", "iq_tx"):
                groups.append(group)
                continue
            corrections = []
            for c in group.corrections:
                old = c.state
                new = states.get((old.sensor, old.direction))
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
        return self._with_groups(groups)

    def select(self, sensors=None, direction=None, frequency_hz=None, mode=None):
        """The groups restricted to these sensors, direction, frequency and mode."""
        sensors = None if sensors is None else set(getattr(sensors, "sensors", sensors))
        groups = []
        for group in self.groups:
            if mode is not None and group.mode != mode:
                continue
            selected = tuple(c for c in group.corrections if (sensors is None or c.state.sensor in sensors) and (direction is None or c.state.direction == direction) and (frequency_hz is None or c.state.frequency_hz == frequency_hz))
            if selected:
                groups.append(group if len(selected) == len(group.corrections) else replace(group, corrections=selected))
        return self._with_groups(groups)

    def merge(self, newer):
        """Add newer measurements. Groups are kept oldest first.

        An older correction is dropped when a newer group measured the same
        sensor, mode and frequency in a different state: the old state cannot
        occur again. An older group is dropped when one newer group measured
        all of its sensors again in unchanged states. Otherwise both stay, and
        sensors they share in the same state connect them (see :meth:`resolve`).
        Other frequencies remain stored but only match their original states.
        """
        if not newer.groups:
            return Calibration(self.groups, newer.diagnostics or self.diagnostics, (*self.links, *newer.links)) if newer.links or newer.diagnostics else self
        measured = [{_key(c.state): c.state for c in group.corrections} for group in newer.groups]
        latest = {}
        for states in measured:
            latest.update(states)
        groups = []
        for group in self.groups:
            keys = [_key(c.state) for c in group.corrections]
            if any(all(states.get(k) == c.state for k, c in zip(keys, group.corrections)) for states in measured):
                continue
            remaining = tuple(c for k, c in zip(keys, group.corrections) if latest.get(k, c.state) == c.state)
            if remaining:
                groups.append(group if len(remaining) == len(group.corrections) else replace(group, corrections=remaining))
        kept = {g.reference_id for g in (*groups, *newer.groups)}
        links = tuple(link for link in (*self.links, *newer.links) if all(r in kept for r in getattr(link, "reference_ids", ())))
        return Calibration((*groups, *newer.groups), newer.diagnostics, links)

    # -- persistence ----------------------------------------------------------------

    def save(self, path):
        """Write the groups to a JSON file. Links and diagnostics are not stored.

        A loaded calibration corrects recorded captures, which carry their
        states. It is not valid for a new session of the same hardware: the RF
        phase is not restored after a relock.
        """

        def state(s):
            return dict(
                host=s.sensor.host,
                index=s.sensor.index,
                mode=s.mode,
                frequency_hz=s.frequency_hz,
                sample_rate_hz=s.sample_rate_hz,
                boot_id=int(s.boot_id),
                epoch=int(s.epoch),
                settings=_plain(s.settings),
                sample_origin_ns=None if s.sample_origin_ns is None else int(s.sample_origin_ns),
                valid_from_generation=s.valid_from_generation,
            )

        document = dict(
            format="espargos-calibration",
            version=1,
            groups=[
                dict(
                    reference_id=g.reference_id,
                    clock_group=None if g.clock_group is None else dict(hosts=list(g.clock_group.hosts), master=g.clock_group.master_host),
                    method=g.method,
                    measured_at=g.measured_at,
                    reference_path_s=[[s.host, s.index, float(v)] for s, v in g.reference_path_s.items()],
                    corrections=[dict(state=state(c.state), phase_rad=c.phase_rad, delay_s=c.delay_s) for c in g.corrections],
                )
                for g in self.groups
            ],
        )
        with open(path, "w") as file:
            json.dump(document, file)

    @classmethod
    def load(cls, path):
        """Read a calibration written by :meth:`save`."""
        with open(path) as file:
            document = json.load(file)
        if document.get("format") != "espargos-calibration" or document.get("version") != 1:
            raise ValueError("Not an ESPARGOS calibration file of a supported version")
        groups = []
        for g in document["groups"]:
            corrections = []
            for c in g["corrections"]:
                s = c["state"]
                state = CalibrationState(
                    Sensor(s["host"], s["index"]), s["mode"], s["frequency_hz"], s["sample_rate_hz"], s["boot_id"], s["epoch"], _frozen(s["settings"]), sample_origin_ns=s["sample_origin_ns"], valid_from_generation=s["valid_from_generation"]
                )
                corrections.append(SensorCorrection(state, c["phase_rad"], c["delay_s"]))
            clock = g["clock_group"]
            groups.append(
                CalibrationGroup(
                    tuple(corrections),
                    g["reference_id"],
                    None if clock is None else ClockGroup(clock["hosts"], master=clock["master"]),
                    method=g["method"],
                    measured_at=g["measured_at"],
                    reference_path_s={Sensor(host, index): value for host, index, value in g["reference_path_s"]},
                )
            )
        return cls(tuple(groups))


def _plain(value):
    if isinstance(value, tuple):
        return [_plain(v) for v in value]
    if isinstance(value, np.generic):
        return value.item()
    return value


def _frozen(value):
    return tuple(_frozen(v) for v in value) if isinstance(value, list) else value


class CalibrationStore:
    """The pool's active calibration groups: ``pool.calibrations``.

    The store is the single place where calibrations live. It holds an
    immutable :class:`Calibration` and replaces it when sensors are measured,
    retimed or invalidated. Reading methods of :class:`Calibration` (``groups``,
    ``resolve``, ``response``, ``select``, ...) are available directly on the
    store and act on the current snapshot.
    """

    def __init__(self, pool=None):
        self._pool = pool
        self._lock = threading.RLock()
        self._current = Calibration()
        self._version = 0
        self._callbacks = []
        self._installed = {}

    @property
    def snapshot(self):
        """The current immutable :class:`Calibration`."""
        return self._current

    @property
    def version(self):
        """Increases on every change. Use it to key derived data."""
        return self._version

    def on_change(self, callback):
        """Call ``callback(store)`` after every change. Returns a handle with ``close()``.

        The callback runs on the thread that changed the store, which can be
        the processing thread. Return promptly and do not calibrate from it.
        """
        if not callable(callback):
            raise TypeError("callback must be callable")
        with self._lock:
            self._callbacks.append(callback)
        return _ChangeSubscription(self, callback)

    def _replace(self, calibration):
        with self._lock:
            if calibration is self._current:
                return calibration
            self._current = calibration
            self._version += 1
            callbacks = tuple(self._callbacks)
        for callback in callbacks:
            callback(self)
        return calibration

    def publish(self, measured):
        """Add a fresh measurement (a :class:`Calibration` or one group) and return it as stored.

        A pool's store adds the layout's installation residual to receive
        corrections, so that every mode's corrections refer to the antennas.
        """
        if self._pool is not None:
            measured = self._pool._refer_to_antennas(measured)
        with self._lock:
            self._replace(self._current.merge(Calibration((measured,)) if isinstance(measured, CalibrationGroup) else measured))
        return measured

    def forget(self, sensors=None, *, mode=None):
        """Drop the corrections of these sensors (all sensors when omitted), optionally for one mode."""
        with self._lock:
            if sensors is None:
                sensors = {s for g in self._current.groups for s in g.sensors}
            return self._replace(self._current.without(sensors, mode=mode))

    def update(self, function):
        """Replace the snapshot by ``function(snapshot)`` atomically."""
        with self._lock:
            return self._replace(function(self._current))

    def add_link(self, link):
        """Store a relation between groups, such as a TX–RX delay record."""
        with self._lock:
            current = self._current
            kept = tuple(existing for existing in current.links if getattr(existing, "reference_ids", None) != getattr(link, "reference_ids", ()))
            return self._replace(Calibration(current.groups, current.diagnostics, (*kept, link)))

    def covers(self, selection):
        """Whether these sensors can be corrected right now, without hardware I/O.

        ``selection`` is a sensor selection or an iterable of
        :class:`CalibrationState`. For a selection, the answer uses the states
        that the pool's receivers last observed for each sensor, so it turns
        false as soon as a retune, relock or invalidation is seen.
        """
        sensors = getattr(selection, "sensors", None)
        if sensors is None:
            return self._current.covers(selection)
        if self._pool is None:
            raise ValueError("A store without a pool needs explicit states")
        states = self._pool._tracked_states()
        return bool(sensors) and all(s in states and self._current.covers([states[s]]) for s in sensors)

    def save(self, path):
        self._current.save(path)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._current, name)

    def __repr__(self):
        return f"CalibrationStore(version={self._version}, groups={len(self._current.groups)})"


class _ChangeSubscription:
    def __init__(self, store, callback):
        self._store, self._callback = store, callback

    def close(self):
        with self._store._lock:
            if self._callback in self._store._callbacks:
                self._store._callbacks.remove(self._callback)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
