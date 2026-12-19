"""Phase/delay measurements, the hardware states they are valid for, and the pool's store.

A :class:`CalibrationGroup` is one measurement of sensors against a common
reference. A :class:`Relation` is one measured relation between particular
sensors, such as the delay from a transmitter to a receiver. A
:class:`Calibration` holds both together with independent RF switch timings. Corrections for the sensors
a consumer asks about are solved from every stored measurement that is still
valid (see :mod:`espargos.calibration.solver`), so measurements of different
selections combine when they share a sensor in the same hardware state. The
pool keeps its measurements in one :class:`CalibrationStore`.
"""

from dataclasses import asdict, dataclass, field, replace
from types import MappingProxyType
from collections.abc import Mapping
import json
import math
from numbers import Integral
import threading
import time
from ..clock_group import ClockGroup
from ..iq.blanking import MAX_PERIOD_NS, TICK_NS, round_to_tick, validate_durations
import uuid
import numpy as np

__all__ = ["BlankingCalibration", "Sensor", "CalibrationState", "SensorCorrection", "CalibrationGroup", "Relation", "Calibration", "CalibrationStore", "CalibrationError", "fit_phase_delay"]


def fit_phase_delay(response, offsets_hz) -> tuple[float, float]:
    """Phase at offset zero and delay of a measured frequency response.

    ``response`` holds complex values over ``offsets_hz`` (frequency minus the
    reference frequency). Their magnitudes weight the fit. Returns
    ``(phase_rad, delay_s)`` of ``exp(j * (phase - 2π · offset · delay))``.
    """
    response, offsets_hz = np.asarray(response), np.asarray(offsets_hz, dtype=np.float64)
    usable = np.isfinite(response) & (np.abs(response) > 0)
    if usable.sum() < 2:
        raise ValueError("A phase and delay fit needs at least two usable frequencies")
    order = np.argsort(offsets_hz[usable], kind="stable")
    response, offsets_hz = response[usable][order], offsets_hz[usable][order]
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
class BlankingCalibration:
    """Reference-path power crossings relative to the IQ grid, independent of phase calibration."""

    sensor: Sensor
    sample_rate_hz: float
    blank_ns: int
    active_ns: int
    isolate_delay_s: float
    activate_delay_s: float

    def __post_init__(self):
        if not isinstance(self.sensor, Sensor) or not math.isfinite(self.sample_rate_hz) or self.sample_rate_hz <= 0:
            raise ValueError("Invalid blanking sensor or sample rate")
        if not all(math.isfinite(v) for v in (self.isolate_delay_s, self.activate_delay_s)):
            raise ValueError("Blanking delays must be finite")
        validate_durations(self.blank_ns, self.active_ns)

    def schedule(self, *, offset_ns=0, blank_ns=None, active_ns=None, antenna=True) -> dict[str, int]:
        """Return a schedule for :meth:`configure <espargos.pool.SensorSelection.configure>`.

        ``offset_ns`` is the desired start of isolation on the IQ sample grid.
        Negative offsets wrap into the preceding period. The two measured
        delays advance the commands independently. Set ``antenna=False``
        for the reference path. Overriding the measured durations is approximate.
        """
        blank = self.blank_ns if blank_ns is None else blank_ns
        active = self.active_ns if active_ns is None else active_ns
        period = blank + active
        if not math.isfinite(offset_ns):
            raise ValueError("Blanking offset must be finite")
        if min(blank, active) <= 0 or period % TICK_NS or period > MAX_PERIOD_NS:
            raise ValueError("Use positive durations with a total period of 1 to 65535 ticks of 25 ns")
        # On the antenna path the additional RF gates reconnect about two ticks later.
        start = round_to_tick(offset_ns - self.isolate_delay_s * 1e9)
        end = round_to_tick(offset_ns + blank - self.activate_delay_s * 1e9 - (50 if antenna else 0))
        if not 0 < end - start < period:
            raise ValueError(
                f"{self.sensor.host}/{self.sensor.index}: Cannot schedule {blank:g} ns blank and {active:g} ns active "
                f"with measured isolation and activation delays of {self.isolate_delay_s * 1e9:.1f} and {self.activate_delay_s * 1e9:.1f} ns. "
                "Repeat RF blanking calibration or lengthen the short interval."
            )
        return dict(blank_ns=end - start, active_ns=int(period) - (end - start), offset_ns=start % int(period))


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
    def direction(self) -> str:
        """``"tx"`` for transmit modes, otherwise ``"rx"``."""
        return "tx" if self.mode.endswith("_tx") else "rx"

    @property
    def path(self) -> tuple:
        """The signal path: mode, frequency, sample rate and mode-specific settings."""
        return self.mode, self.frequency_hz, self.sample_rate_hz, self.settings

    @property
    def session(self) -> tuple:
        """One lock of the radio: boot ID and epoch."""
        return self.boot_id, self.epoch

    @classmethod
    def from_tx_status(cls, host, sensor) -> "CalibrationState":
        if sensor.get("applied_mode") != "iq_tx" or not sensor.get("enabled") or not sensor.get("origin_ns"):
            raise ValueError("Sensor is not running timestamped IQ TX")
        rate = sensor.get("sample_rate_hz", 80e6)
        if sensor.get("applied_sample_rate_hz", rate) != rate:
            raise ValueError("Transmit sample rate is still changing")
        return cls(Sensor(host, sensor["antid"]), "iq_tx", sensor["frequency_hz"], rate, sensor["boot_id"], sensor["origin_ns"], (("samples", sensor["samples"]),))

    @classmethod
    def from_iq_packet(cls, host, sensor_index, packet, boot_id) -> "CalibrationState":
        """Validate RX against an actual packet and the device's current boot ID."""
        from ..iq.rx.stream import IQStreamPacket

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
    #: Standard deviations of the measurement, where the procedure estimated them. They weight the solver.
    phase_std_rad: float | None = field(default=None, compare=False)
    delay_std_s: float | None = field(default=None, compare=False)

    def __post_init__(self):
        if not math.isfinite(self.phase_rad) or not math.isfinite(self.delay_s):
            raise ValueError("Corrections must be finite")
        for std in (self.phase_std_rad, self.delay_std_s):
            if std is not None and not (math.isfinite(std) and std >= 0):
                raise ValueError("Standard deviations must be finite and nonnegative")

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
    #: Capture clock origins relative to one sensor, in seconds. Only meaningful within this group.
    sample_clock_offsets_s: Mapping = field(default_factory=dict, compare=False, repr=False)

    @property
    def sensors(self) -> tuple[Sensor, ...]:
        return tuple(c.state.sensor for c in self.corrections)

    @property
    def states(self) -> tuple[CalibrationState, ...]:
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
        for name in ("details", "reference_path_s", "residual", "sample_clock_offsets_s"):
            object.__setattr__(self, name, MappingProxyType(dict(getattr(self, name))))
        object.__setattr__(self, "sources", tuple(self.sources))
        states = [c.state for c in self.corrections]
        if not states or len({s.sensor for s in states}) != len(states):
            raise ValueError("A group needs distinct sensors")
        if self.clock_group is not None and any(s.sensor.host not in self.clock_group.hosts for s in states):
            raise ValueError("A calibration group can only contain sensors from its clock group")
        if len({(s.mode, s.frequency_hz, s.sample_rate_hz) for s in states}) != 1:
            raise ValueError("A group must share mode, frequency and sample rate")

    def correction(self, sensor) -> SensorCorrection:
        """The correction of one :class:`Sensor` (or of the sensor of a state)."""
        sensor = getattr(sensor, "sensor", sensor)
        for correction in self.corrections:
            if correction.state.sensor == sensor:
                return correction
        raise KeyError(f"No calibration for {sensor}")

    def response(self, frequencies_hz, sensors=None) -> np.ndarray:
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


@dataclass(frozen=True)
class Relation:
    """One measured relation between the transmit and receive chains of particular sensors.

    ``terms`` lists ``(state, role, coefficient)``, where ``role`` is ``"rx"``
    or ``"tx"`` and names the chain of the sensor in that state. The relation
    states that the coefficient-weighted sum of the chains' delays equals
    ``delay_s``, and of their phases ``phase_rad``. A chain's delay and phase
    are what its correction removes: a correction is their negative, up to
    the reference of its group.

    ``phase_rad`` is ``None`` when the measurement determines the delay only,
    for example over a path whose length is known but whose phase is not.
    ``delay_period_s`` is set when the delay is only known modulo a period.
    The standard deviations weight the solver.

    Two forms are common. A transmitter and a receiver measured over a path
    of known delay give ``((tx, "tx", 1), (rx, "rx", 1))``: see
    :meth:`tx_rx`. Two sensors that exchanged pilots in both directions give
    the reciprocity relation of :meth:`reciprocity`.
    """

    terms: tuple
    delay_s: float
    phase_rad: float | None = None
    delay_std_s: float | None = field(default=None, compare=False)
    phase_std_rad: float | None = field(default=None, compare=False)
    delay_period_s: float | None = None
    kind: str = "relation"
    method: str | None = field(default=None, compare=False)
    measured_at: float | None = field(default_factory=time.time, compare=False)

    def __post_init__(self):
        terms = tuple((state, role, int(coefficient)) for state, role, coefficient in self.terms)
        if not terms or any(not isinstance(state, CalibrationState) or role not in ("rx", "tx") or not coefficient for state, role, coefficient in terms):
            raise ValueError("A relation needs (state, 'rx' or 'tx', nonzero coefficient) terms")
        if len({(state, role) for state, role, _ in terms}) != len(terms):
            raise ValueError("A relation names each chain once")
        object.__setattr__(self, "terms", terms)
        if not math.isfinite(self.delay_s) or self.phase_rad is not None and not math.isfinite(self.phase_rad):
            raise ValueError("Relations must be finite")
        for value in (self.delay_std_s, self.phase_std_rad, self.delay_period_s):
            if value is not None and not (math.isfinite(value) and value >= 0):
                raise ValueError("Standard deviations and periods must be finite and nonnegative")

    @property
    def states(self) -> tuple[CalibrationState, ...]:
        return tuple(state for state, _, _ in self.terms)

    @property
    def sensors(self) -> tuple[Sensor, ...]:
        return tuple(state.sensor for state, _, _ in self.terms)

    @classmethod
    def tx_rx(cls, transmitter, receiver, delay_s, phase_rad=None, **fields) -> "Relation":
        """The delay (and phase, if known) of the transmit chain of ``transmitter`` plus the receive chain of ``receiver``.

        This is what a one-way measurement over a known path leaves after the
        path has been removed.
        """
        return cls(((transmitter, "tx", 1), (receiver, "rx", 1)), delay_s, phase_rad, kind="tx-rx", **fields)

    @classmethod
    def reciprocity(cls, first, second, delay_s, phase_rad, **fields) -> "Relation":
        """The transmit-minus-receive chain of one sensor relative to that of another.

        ``first`` and ``second`` are each a pair ``(tx_state, rx_state)`` of
        one sensor. Two-way pilot exchanges measure this without knowing the
        path between the sensors.
        """
        return cls(((first[0], "tx", 1), (first[1], "rx", -1), (second[0], "tx", -1), (second[1], "rx", 1)), delay_s, phase_rad, kind="reciprocity", **fields)


def _key(state):
    return state.sensor, state.mode, state.frequency_hz


def _identity(state):
    return state, state.sample_origin_ns


def _relation_key(relation):
    return relation.kind, frozenset((state.sensor, state.mode, state.frequency_hz, role, k) for state, role, k in relation.terms)


def _origin_shift(old, new):
    """Change of a correction's delay when an IQ sensor's capture or replay restarts, or None when it cannot be transferred."""
    if (old.frequency_hz, old.sample_rate_hz, old.boot_id, old.settings) != (new.frequency_hz, new.sample_rate_hz, new.boot_id, new.settings):
        return None
    if old.direction == "rx":
        if old.sample_origin_ns is None or new.sample_origin_ns is None:
            return None
        delta = new.sample_origin_ns - old.sample_origin_ns
        # RX grid indices wrap every 2**24 chunks at 80 MS/s.
        wrap = round((1 << 24) * 256e9 / old.sample_rate_hz)
        delta = (delta + wrap // 2) % wrap - wrap // 2
    else:
        # Below 80 MSa/s the start timestamp does not resolve a
        # replay-start sample ambiguity. Measure the final epoch.
        if old.sample_rate_hz != 80e6:
            return None
        delta = new.epoch - old.epoch
    # Timestamps truncate half nanoseconds. Elapsed starts on
    # the unchanged 80 MHz clock are whole 12.5 ns ticks.
    ticks = (2 * int(delta) + 12) // 25
    if old.direction == "tx":
        samples = dict(old.settings).get("samples")
        if not samples:
            return None
        ticks = -((ticks + samples // 2) % samples - samples // 2)
    return ticks / 80e6


@dataclass(frozen=True)
class Calibration:
    """An immutable collection of calibration groups, relations and RF switch timings.

    Looking up an unmeasured or stale state raises KeyError, never silently
    substitutes zero correction. Different frequencies, modes and subsets can
    coexist, and a sensor can be in several groups. Corrections are solved
    from all measurements together, so two groups that contain a sensor in
    the same state are connected through it: :meth:`resolve` then returns one
    coherent group for sensors of both, in the reference of the oldest group.
    ``relations`` holds measurements between particular sensors, such as the
    delay from a transmitter to a receiver. :meth:`provides` tells which
    calibration levels the measurements reach for given sensors.
    """

    groups: tuple[CalibrationGroup, ...] = ()
    diagnostics: Mapping = field(default_factory=dict)
    relations: tuple = ()
    blanking: tuple[BlankingCalibration, ...] = ()

    def blanking_timing(self, sensor, *, sample_rate_hz=None, blank_ns=None, active_ns=None) -> BlankingCalibration:
        """Return the latest switch measurement matching the supplied conditions.

        Durations refer to the measurement before delay correction. Raises
        ``KeyError`` if no matching measurement exists for this sensor.
        """
        for timing in reversed(self.blanking):
            if timing.sensor != sensor or (sample_rate_hz is not None and timing.sample_rate_hz != sample_rate_hz):
                continue
            if blank_ns is not None and timing.blank_ns != blank_ns:
                continue
            if active_ns is None or timing.active_ns == active_ns:
                return timing
        raise KeyError(f"No matching RF blanking measurement for {sensor}")

    def __post_init__(self):
        object.__setattr__(self, "blanking", tuple(self.blanking))
        if not all(isinstance(b, BlankingCalibration) for b in self.blanking):
            raise TypeError("Expected BlankingCalibration records")
        object.__setattr__(self, "groups", tuple(self.groups))
        object.__setattr__(self, "relations", tuple(self.relations))
        object.__setattr__(self, "diagnostics", MappingProxyType(dict(self.diagnostics)))
        if not all(isinstance(g, CalibrationGroup) for g in self.groups):
            raise TypeError("A calibration contains CalibrationGroup objects")
        if not all(isinstance(r, Relation) for r in self.relations):
            raise TypeError("The relations of a calibration are Relation objects")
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

    @property
    def system(self):
        """The :class:`CalibrationSystem <espargos.calibration.solver.CalibrationSystem>` of these measurements."""
        system = self._cache.get("system")
        if system is None:
            from .solver import CalibrationSystem

            system = self._cache["system"] = CalibrationSystem(self)
        return system

    def correction(self, state) -> SensorCorrection:
        """The stored correction for this exact state, from the oldest group that has it."""
        members = self._lookup().get(state)
        if not members:
            raise KeyError(f"No calibration for {state}")
        return members[0][1]

    def group_of(self, state) -> CalibrationGroup:
        """The oldest measured group containing this exact state."""
        members = self._lookup().get(state)
        if not members:
            raise KeyError(f"No calibration for {state}")
        return self.groups[members[0][0]]

    def resolve(self, states) -> CalibrationGroup:
        """One coherent group covering these states, solved from all measurements that connect them.

        ``states`` describe the sensors used for a capture (``capture.states``)
        and must share one direction. Missing or stale states raise KeyError.
        Sensors without a common reference raise ValueError. The result is in
        the reference of the oldest group it is connected to and keeps that
        group's ``reference_id``. When several measurements were combined,
        ``sources`` lists their reference IDs and ``residual`` the largest
        deviation of a measurement from the solution (``phase_rad``, ``delay_s``).
        """
        from .solver import node

        states = tuple(states)
        if not states:
            raise ValueError("Supply at least one state")
        cached = self._cache.get(states)
        if cached is not None:
            return cached
        lookup = self._lookup()
        members = []
        for state in states:
            entry = lookup.get(state)
            if not entry:
                raise KeyError(f"No calibration for {state}")
            members.append(entry[0])
        system = self.system
        chains = [node(correction.state) for _, correction in members]
        if not all(system.determined([(chain, 1), (chains[0], -1)]) for chain in chains[1:]):
            clocks = {self.groups[index].clock_group for index, _ in members}
            if len(clocks) > 1 and None not in clocks:
                first, second = sorted(clocks, key=lambda c: c.hosts)[:2]
                raise ValueError(f"Sensors are in independent clock groups {first.hosts} and {second.hosts}")
            raise ValueError("Sensors have independent calibration references. Calibrate them together, measure a sensor of each group together, or process each group separately.")
        used = sorted({index for index, _ in members})
        direction = states[0].direction
        # The oldest group of this direction whose reference the measurements connect to these sensors.
        root = next(index for index, group in enumerate(self.groups) if index == used[0] or group.direction == direction and system.determined([(chains[0], 1), (("frame", index), -1)]))
        frame = self.groups[root]
        if used == [root]:
            result = replace(frame, corrections=tuple(c for _, c in members)) if len(members) != len(frame.corrections) or tuple(c for _, c in members) != frame.corrections else frame
        else:
            corrections = []
            for (_, correction), chain in zip(members, chains):
                terms = [(chain, 1), (("frame", root), -1)]
                (delay, delay_std), (phase, phase_std) = system.delay_of(terms), system.phase_of(terms)
                corrections.append(replace(correction, phase_rad=-phase, delay_s=-delay, phase_std_rad=phase_std, delay_std_s=delay_std))
            result = CalibrationGroup(
                tuple(corrections),
                frame.reference_id,
                frame.clock_group,
                method="joined",
                measured_at=frame.measured_at,
                sources=tuple(g.reference_id for i, g in enumerate(self.groups) if i in used or i == root or system.determined([(chains[0], 1), (("frame", i), -1)])),
                residual=system.residual(chains),
            )
        if len(self._cache) < 256:
            self._cache[states] = result
        return result

    def partition(self, states) -> tuple[CalibrationGroup, ...]:
        """Coherent groups for these states: one resolved group per independent reference.

        States without a current correction are left out.
        """
        from .solver import node

        lookup, system = self._lookup(), self.system
        parts = []
        for state in states:
            entry = lookup.get(state)
            if not entry:
                continue
            chain = node(entry[0][1].state)
            for first, members in parts:
                if state.direction == members[0].direction and system.determined([(chain, 1), (first, -1)]):
                    members.append(state)
                    break
            else:
                parts.append((chain, [state]))
        return tuple(self.resolve(tuple(members)) for _, members in parts)

    def response(self, states, frequencies_hz) -> np.ndarray:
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

    def covers(self, states) -> bool:
        """Whether every state has a current correction (not whether they share a reference)."""
        lookup = self._lookup()
        return all(state in lookup for state in states)

    # -- calibration levels ---------------------------------------------------------

    def provides(self, states) -> frozenset[str]:
        """The calibration levels the measurements reach for sensors in ``states``.

        A frozenset of ``"FR"`` (receivers share a reference), ``"FT"``
        (transmitters share one), ``"R"`` (the transmit-to-receive relation of
        each sensor is known relative to the others), ``"F-delay"`` (the delay
        from every transmitter to every receiver is known) and ``"F"`` (FR,
        FT, and delay and phase from every transmitter to every receiver).
        """
        return self.system.provides(states)

    def require(self, states, levels) -> None:
        """Raise :class:`CalibrationError` unless ``levels`` (such as ``"FR+FT"``) hold for sensors in ``states``.

        A level that cannot apply to these sensors, such as ``FT`` without a
        transmitting sensor, raises ValueError.
        """
        from .solver import LEVELS, parse_levels

        states = tuple(states)
        wanted = parse_levels(levels)
        problems = [f"{level}: {reason}" for level in LEVELS if level in wanted for reason in [self.system.missing(states, level)] if reason]
        if problems:
            raise CalibrationError("Calibration not reached. " + ". ".join(problems))

    def tx_rx_offset(self, transmitter, receivers) -> tuple[float, float | None]:
        """Delay and phase that remain from ``transmitter`` to the corrected ``receivers``.

        ``transmitter`` is the state of a transmitting sensor and ``receivers``
        the states of the receiving sensors of a capture. The result is the
        hardware delay of the link after the transmit correction (applied on
        the sensor for IQ) and the receive corrections of
        :meth:`resolve(receivers) <resolve>`. Remove it to place range zero at
        the antennas. Returns ``(delay_s, phase_rad)`` with ``phase_rad`` set
        to ``None`` while only the delay is measured. Raises
        :class:`CalibrationError` when no measurement relates the two sides.
        """
        from .solver import node

        receivers = tuple(receivers)
        cached = self._cache.get(("tx-rx", transmitter, receivers))
        if cached is not None:
            return cached
        group = self.resolve(receivers)
        system = self.system
        lookup = self._lookup()
        entry = lookup.get(transmitter) if transmitter.direction == "tx" else None
        chain = node(entry[0][1].state) if entry else node(transmitter, "tx")
        applied = entry[0][1] if entry else None
        delays, phases = [], []
        for state, correction in zip(receivers, group.corrections):
            terms = [(chain, 1), (node(lookup[state][0][1].state), 1)]
            if not system.determined(terms, phase=False):
                raise CalibrationError(f"No TX–RX measurement relates {transmitter.sensor.host}/{transmitter.sensor.index} to the receivers. Run a TX–RX link procedure")
            delays.append(system.delay_of(terms)[0] + correction.delay_s + (applied.delay_s if applied else 0.0))
            if system.determined(terms):
                phases.append(system.phase_of(terms)[0] + correction.phase_rad + (applied.phase_rad if applied else 0.0))
        phase = float(np.angle(np.mean(np.exp(1j * np.asarray(phases))))) if len(phases) == len(delays) else None
        result = float(np.mean(delays)), phase
        if len(self._cache) < 256:
            self._cache["tx-rx", transmitter, receivers] = result
        return result

    def tx_rx_relations(self, delays_s, receivers, *, period_s=None, stds_s=None, method=None) -> tuple[Relation, ...]:
        """Relations for TX–RX delays that were measured with this calibration's corrections applied.

        The inverse of :meth:`tx_rx_offset`. ``delays_s`` maps the state of
        each measured transmitter to the delay that remained from it to the
        corrected ``receivers`` (their states) after the known path was
        removed. ``period_s`` is the ambiguity of the measurement, if any, and
        ``stds_s`` optional standard deviations per transmitter state. Add
        the result with :meth:`merge` or ``pool.calibrations.add_relations()``.
        """
        receivers = tuple(receivers)
        group = self.resolve(receivers)
        anchor, correction = receivers[0], group.corrections[0]
        lookup = self._lookup()
        relations = []
        for transmitter, delay in delays_s.items():
            applied = lookup[transmitter][0][1].delay_s if transmitter.direction == "tx" and transmitter in lookup else 0.0
            relations.append(Relation.tx_rx(transmitter, anchor, float(delay) - correction.delay_s - applied, delay_std_s=None if stds_s is None else stds_s.get(transmitter), delay_period_s=period_s, method=method))
        return tuple(relations)

    # -- derived calibrations -----------------------------------------------------

    def _with_groups(self, groups, relations=None):
        return Calibration(tuple(groups), self.diagnostics, self.relations if relations is None else relations, self.blanking)

    def without(self, sensors, *, mode=None, keep_blanking=False) -> "Calibration":
        """Forget the selected sensors while keeping unrelated measurements and modes."""
        removed = set(getattr(sensors, "sensors", sensors))

        def touches(relation):
            return any(state.sensor in removed and (mode is None or state.mode == mode) for state in relation.states)

        blanking = tuple(b for b in self.blanking if keep_blanking or mode is not None or b.sensor not in removed)
        affected = any((mode is None or group.mode == mode) and removed.intersection(group.sensors) for group in self.groups)
        if not affected and blanking == self.blanking and not any(touches(r) for r in self.relations):
            return self
        groups = []
        for group in self.groups:
            if mode is not None and group.mode != mode:
                groups.append(group)
            else:
                remaining = tuple(c for c in group.corrections if c.state.sensor not in removed)
                if remaining:
                    groups.append(group if len(remaining) == len(group.corrections) else replace(group, corrections=remaining))
        return Calibration(tuple(groups), self.diagnostics, tuple(r for r in self.relations if not touches(r)), blanking)

    def shifted(self, delays_s) -> "Calibration":
        """Add ``{state: seconds}`` to the stored delay corrections of these states, in every group that holds them.

        For a correction that is known to be off by a definite amount, such as
        a whole sample-clock tick. Relations are measurements and stay as they are.
        """
        delays_s = dict(delays_s)
        if not delays_s:
            return self
        groups = []
        for group in self.groups:
            if any(c.state in delays_s for c in group.corrections):
                group = replace(group, corrections=tuple(replace(c, delay_s=c.delay_s + delays_s.get(c.state, 0.0)) for c in group.corrections))
            groups.append(group)
        return self._with_groups(groups)

    def rebind(self, states) -> "Calibration":
        """Move measurements to new states without remeasuring: ``{old_state: new_state}``.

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
        relations = tuple(replace(r, terms=tuple((states.get(state, state), role, k) for state, role, k in r.terms)) if any(state in states for state in r.states) else r for r in self.relations)
        return self._with_groups(groups, relations)

    def retime_to_sample_origins(self, states) -> "Calibration":
        """Transfer IQ corrections to new sample origins without remeasuring RF.

        The caller must retain the RF frequency, sample rate and PLL state.
        The pool does this for changes made through ``configure()``. This
        operation alone cannot detect a retune away and back by another client.
        Unmeasured directions are never inferred from the other direction.
        Measurements of modes without sample origins are kept unchanged.
        Relations follow the sensors they name.
        """
        states = {(s.sensor, s.direction): s for s in states}
        groups = []
        moved, dropped = {}, set()  # old state -> (new state, change of the correction delay)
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
                shift = _origin_shift(old, new)
                if shift is None:
                    dropped.add(_identity(old))
                    continue
                moved[_identity(old)] = (new, shift)
                corrections.append(replace(c, state=new, delay_s=c.delay_s + shift))
            if corrections:
                groups.append(replace(group, corrections=tuple(corrections)))
        relations = []
        for relation in self.relations:
            terms, delay = [], relation.delay_s
            for state, role, k in relation.terms:
                identity = _identity(state)
                if identity not in moved and identity not in dropped and state.mode in ("iq_rx", "iq_tx"):
                    # A sensor that only occurs in relations is retimed the same way.
                    new = states.get((state.sensor, state.direction))
                    if new is not None and new != state:
                        shift = _origin_shift(state, new)
                        if shift is None:
                            dropped.add(identity)
                        else:
                            moved[identity] = (new, shift)
                if identity in dropped:
                    break
                if identity in moved:
                    state, shift = moved[identity]
                    # The chain delay is the negative of its correction.
                    delay -= k * shift
                terms.append((state, role, k))
            else:
                relations.append(replace(relation, terms=tuple(terms), delay_s=delay))
        return self._with_groups(groups, tuple(relations))

    def select(self, sensors=None, direction=None, frequency_hz=None, mode=None) -> "Calibration":
        """The measurements restricted to these sensors, direction, frequency and mode.

        A relation stays when every sensor it names is selected.
        """
        sensors = None if sensors is None else set(getattr(sensors, "sensors", sensors))
        groups = []
        for group in self.groups:
            if mode is not None and group.mode != mode:
                continue
            selected = tuple(c for c in group.corrections if (sensors is None or c.state.sensor in sensors) and (direction is None or c.state.direction == direction) and (frequency_hz is None or c.state.frequency_hz == frequency_hz))
            if selected:
                groups.append(group if len(selected) == len(group.corrections) else replace(group, corrections=selected))
        relations = tuple(
            r
            for r in self.relations
            if all((sensors is None or state.sensor in sensors) and (direction is None or role == direction) and (frequency_hz is None or state.frequency_hz == frequency_hz) and (mode is None or state.mode == mode) for state, role, _ in r.terms)
        )
        blanking = tuple(b for b in self.blanking if (sensors is None or b.sensor in sensors) and mode in (None, "iq_rx", "iq_tx"))
        return Calibration(tuple(groups), self.diagnostics, relations, blanking)

    def merge(self, newer) -> "Calibration":
        """Add newer measurements. Groups are kept oldest first.

        An older correction is dropped when a newer group measured the same
        sensor, mode and frequency in a different state: the old state cannot
        occur again. An older group is dropped when one newer group measured
        all of its sensors again in unchanged states. Otherwise both stay, and
        sensors they share in the same state connect them (see :meth:`resolve`).
        Other frequencies remain stored but only match their original states.
        A relation is dropped when one of its sensors was measured again in a
        different state, and replaced by a newer relation of the same sensors.
        """
        if not newer.groups and not newer.relations and not newer.blanking:
            return replace(self, diagnostics=newer.diagnostics) if newer.diagnostics else self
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
        replaced = {_relation_key(r) for r in newer.relations}
        relations = tuple(r for r in self.relations if _relation_key(r) not in replaced and all(latest.get(_key(state), state) == state for state in r.states))

        def key(b):
            return b.sensor, b.sample_rate_hz, b.blank_ns, b.active_ns

        updated = {key(b) for b in newer.blanking}
        timings = tuple(b for b in self.blanking if key(b) not in updated)
        return Calibration((*groups, *newer.groups), newer.diagnostics or self.diagnostics, (*relations, *newer.relations), timings + newer.blanking)

    # -- persistence ----------------------------------------------------------------

    def save(self, path) -> None:
        """Write groups, relations and RF switch timings to a JSON file. Diagnostics are not stored.

        A loaded calibration corrects recorded captures, which carry their
        states. It is not valid for a new session of the same hardware: the RF
        phase is not restored after a relock.
        """
        document = dict(
            format="espargos-calibration",
            version=2,
            blanking=[asdict(b) for b in self.blanking],
            groups=[
                dict(
                    reference_id=g.reference_id,
                    clock_group=None if g.clock_group is None else dict(hosts=list(g.clock_group.hosts), master=g.clock_group.master_host),
                    method=g.method,
                    measured_at=g.measured_at,
                    sample_clock_offsets_s=[[s.host, s.index, float(v)] for s, v in g.sample_clock_offsets_s.items()],
                    reference_path_s=[[s.host, s.index, float(v)] for s, v in g.reference_path_s.items()],
                    corrections=[dict(state=_state_document(c.state), phase_rad=c.phase_rad, delay_s=c.delay_s, phase_std_rad=c.phase_std_rad, delay_std_s=c.delay_std_s) for c in g.corrections],
                )
                for g in self.groups
            ],
            relations=[
                dict(
                    terms=[dict(state=_state_document(state), role=role, coefficient=k) for state, role, k in r.terms],
                    delay_s=r.delay_s,
                    phase_rad=r.phase_rad,
                    delay_std_s=r.delay_std_s,
                    phase_std_rad=r.phase_std_rad,
                    delay_period_s=r.delay_period_s,
                    kind=r.kind,
                    method=r.method,
                    measured_at=r.measured_at,
                )
                for r in self.relations
            ],
        )
        with open(path, "w") as file:
            json.dump(document, file)

    @classmethod
    def load(cls, path) -> "Calibration":
        """Read a calibration written by :meth:`save`."""
        with open(path) as file:
            document = json.load(file)
        if document.get("format") != "espargos-calibration" or document.get("version") not in (1, 2):
            raise ValueError("Not an ESPARGOS calibration file of a supported version")
        groups = []
        for g in document["groups"]:
            corrections = [SensorCorrection(_state_from_document(c["state"]), c["phase_rad"], c["delay_s"], c.get("phase_std_rad"), c.get("delay_std_s")) for c in g["corrections"]]
            clock = g["clock_group"]
            groups.append(
                CalibrationGroup(
                    tuple(corrections),
                    g["reference_id"],
                    None if clock is None else ClockGroup(clock["hosts"], master=clock["master"]),
                    method=g["method"],
                    measured_at=g["measured_at"],
                    sample_clock_offsets_s={Sensor(host, index): value for host, index, value in g.get("sample_clock_offsets_s", [])},
                    reference_path_s={Sensor(host, index): value for host, index, value in g["reference_path_s"]},
                )
            )
        relations = [
            Relation(
                tuple((_state_from_document(t["state"]), t["role"], t["coefficient"]) for t in r["terms"]),
                r["delay_s"],
                r["phase_rad"],
                r["delay_std_s"],
                r["phase_std_rad"],
                r["delay_period_s"],
                r["kind"],
                method=r["method"],
                measured_at=r["measured_at"],
            )
            for r in document.get("relations", ())
        ]
        timings = tuple(BlankingCalibration(**{**b, "sensor": Sensor(**b["sensor"])}) for b in document.get("blanking", ()))
        return cls(tuple(groups), relations=tuple(relations), blanking=timings)


def _state_document(s):
    return dict(
        host=s.sensor.host,
        index=s.sensor.index,
        mode=s.mode,
        frequency_hz=_plain(s.frequency_hz),
        sample_rate_hz=_plain(s.sample_rate_hz),
        boot_id=int(s.boot_id),
        epoch=int(s.epoch),
        settings=_plain(s.settings),
        sample_origin_ns=None if s.sample_origin_ns is None else int(s.sample_origin_ns),
        valid_from_generation=_plain(s.valid_from_generation),
    )


def _state_from_document(s):
    return CalibrationState(Sensor(s["host"], s["index"]), s["mode"], s["frequency_hz"], s["sample_rate_hz"], s["boot_id"], s["epoch"], _frozen(s["settings"]), sample_origin_ns=s["sample_origin_ns"], valid_from_generation=s["valid_from_generation"])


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
    ``relations``, ``resolve``, ``response``, ``select``, ...) are available
    directly on the store and act on the current snapshot.
    """

    def __init__(self, pool=None):
        self._pool = pool
        self._lock = threading.RLock()
        self._current = Calibration()
        self._version = 0
        self._callbacks = []
        self._installed = {}

    @property
    def snapshot(self) -> Calibration:
        """The current immutable :class:`Calibration`."""
        return self._current

    @property
    def version(self) -> int:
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

    def publish(self, measured) -> Calibration | CalibrationGroup:
        """Add a fresh measurement (a :class:`Calibration` or one group) and return it as stored.

        A pool's store adds the layout's installation residual to receive
        corrections, so that every mode's corrections refer to the antennas.
        """
        if self._pool is not None:
            measured = self._pool._refer_to_antennas(measured)
        with self._lock:
            self._replace(self._current.merge(Calibration((measured,)) if isinstance(measured, CalibrationGroup) else measured))
        return measured

    def forget(self, sensors=None, *, mode=None) -> Calibration:
        """Drop the corrections of these sensors (all sensors when omitted), optionally for one mode."""
        with self._lock:
            if sensors is None:
                sensors = {s for g in self._current.groups for s in g.sensors} | {b.sensor for b in self._current.blanking}
            return self._replace(self._current.without(sensors, mode=mode))

    def update(self, function):
        """Replace the snapshot by ``function(snapshot)`` atomically."""
        with self._lock:
            return self._replace(function(self._current))

    def add_relations(self, relations) -> Calibration:
        """Store measured :class:`Relation` objects. A relation of the same sensors and kind is replaced."""
        relations = (relations,) if isinstance(relations, Relation) else tuple(relations)
        with self._lock:
            return self._replace(self._current.merge(Calibration(relations=relations)))

    def _states(self, selection):
        """The current states of a selection's sensors, or the given states."""
        sensors = getattr(selection, "sensors", None)
        if sensors is None:
            return tuple(selection)
        if self._pool is None:
            raise ValueError("A store without a pool needs explicit states")
        tracked = self._pool._tracked_states()
        return tuple(tracked[s] for s in sensors if s in tracked), tuple(s for s in sensors if s not in tracked)

    def provides(self, selection) -> frozenset[str]:
        """The calibration levels reached for a selection (or for explicit states) right now, without hardware I/O.

        See :meth:`Calibration.provides`. Sensors whose current state the
        pool has not observed count as uncalibrated.
        """
        states = self._states(selection)
        if getattr(selection, "sensors", None) is None:
            return self._current.provides(states)
        states, unknown = states
        return frozenset() if unknown or not states else self._current.provides(states)

    def require(self, selection, levels) -> None:
        """Raise :class:`CalibrationError` unless ``levels`` hold for a selection (or for explicit states)."""
        states = self._states(selection)
        if getattr(selection, "sensors", None) is not None:
            states, unknown = states
            if unknown:
                raise CalibrationError("Calibration not reached. No calibration for " + ", ".join(f"{s.host}/{s.index}" for s in unknown))
        self._current.require(states, levels)

    def tx_rx_delay(self, transmitter, receivers) -> float:
        """Hardware delay from ``transmitter`` (a :class:`Sensor`) to the corrected receivers of a selection, in seconds.

        See :meth:`Calibration.tx_rx_offset`.
        """
        if self._pool is None:
            raise ValueError("A store without a pool needs explicit states: use tx_rx_offset()")
        tracked = self._pool._tracked_states()
        sensors = [s for s in getattr(receivers, "sensors", receivers) if s != transmitter]
        missing = [s for s in (transmitter, *sensors) if s not in tracked]
        if missing:
            raise CalibrationError("No calibration for " + ", ".join(f"{s.host}/{s.index}" for s in missing))
        return self._current.tx_rx_offset(tracked[transmitter], [tracked[s] for s in sensors if tracked[s].direction == "rx"])[0]

    def covers(self, selection) -> bool:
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

    def save(self, path) -> None:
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
