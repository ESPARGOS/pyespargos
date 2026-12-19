"""Waveform sources, antenna assignments and steering for IQ transmission."""

from dataclasses import dataclass, replace
from contextlib import contextmanager
from types import MappingProxyType

import numpy as np

from espargos.calibration import Sensor, CalibrationState
from espargos.steering import Beamformer, SensorArray, check_steering, sensor_weights

from .sources import Stream
from .waveforms import CW, IQSamples, Waveform, SAMPLE_RATE, _finite


@dataclass(frozen=True)
class _SignalSettings:
    waveform: Waveform | Stream
    amplitude: float
    sensors: tuple
    steering: object = None
    delay_samples: object = None

    def __post_init__(self):
        delays = {a: _finite(value, "delay_samples") for a, value in (self.delay_samples or {}).items()}
        if any(a not in self.sensors or abs(value) > 8192 for a, value in delays.items()):
            raise ValueError("Delays must address this beam’s sensors and lie within ±8192 samples")
        if isinstance(self.waveform, Stream) and any(delays.values()):
            raise ValueError("Per-antenna sample delays require a looped waveform")
        object.__setattr__(self, "delay_samples", MappingProxyType(delays))


class TXSignal:
    """A repeating or streamed waveform assigned to a set of sensors."""

    def __init__(self, collection, settings):
        self._collection, self._settings = collection, settings

    def update(self, **settings) -> None:
        with self._collection.transmitter.update():
            if self is not self._collection._stream_beam and self not in self._collection:
                raise ValueError("This signal has been removed")
            if "sensors" in settings:
                settings["sensors"] = self._collection._sensors(settings["sensors"])
            if "waveform" in settings and isinstance(settings["waveform"], Stream) != isinstance(self.waveform, Stream):
                raise ValueError("Configure the live stream separately from cyclic beams")
            self._settings = replace(self._settings, **settings)

    @property
    def delay_samples(self):
        """Cyclic delay per antenna, in playback samples. Omitted sensors use zero."""
        return self._settings.delay_samples

    @delay_samples.setter
    def delay_samples(self, value):
        self.update(delay_samples=value)

    def open_stream(self):
        """Open the writer for this beam using its configured source and steering.

        :rtype: espargos.iq.tx.stream.IQTxStream
        """
        return self._collection.transmitter.open_stream(signal=self)

    def remove(self) -> None:
        with self._collection.transmitter.update():
            if self is self._collection._stream_beam:
                self._collection._stream_beam = None
            else:
                self._collection._items.remove(self)

    @property
    def sensors(self):
        return self._settings.sensors

    @property
    def waveform(self):
        return self._settings.waveform

    @waveform.setter
    def waveform(self, value):
        self.update(waveform=value)

    @property
    def amplitude(self):
        return self._settings.amplitude

    @amplitude.setter
    def amplitude(self, value):
        self.update(amplitude=value)

    @property
    def steering(self):
        return self._settings.steering

    @steering.setter
    def steering(self, value):
        self.update(steering=value)


class TXSignals:
    def __init__(self, transmitter):
        self.transmitter = transmitter
        self._items = []
        self._stream_beam = None
        self._editing = False
        self._samples = 1024
        self._targets = set()

    def __iter__(self):
        return iter(tuple(self._items))

    def __len__(self):
        return len(self._items)

    def __getitem__(self, index):
        return self._items[index]

    def _sources(self):
        if self._stream_beam is not None:
            yield self._stream_beam
        yield from self._items

    def _assigned_to(self, antenna):
        """Return signals in the beam slot order used by this sensor."""
        return tuple(signal for signal in self._sources() if antenna in signal.sensors)

    def _sensors(self, sensors):
        tx = self.transmitter
        available = {Sensor(b.host, a) for b in tx.boards for a in range(8)}
        if sensors is None:
            sensors = [Sensor(b.host, a) for i, b in enumerate(tx.boards) for a, mode in enumerate(tx.sensor_modes[i]) if mode == "iq_tx"]
        elif hasattr(sensors, "sensors"):
            sensors = sensors.sensors
        result = tuple(dict.fromkeys(sensors))
        if not result or not set(result) <= available:
            raise ValueError("Select sensors belonging to this pool")
        return result

    def add(self, *, waveform, amplitude=0.1, sensors=None, steering=None, delay_samples=None) -> TXSignal:
        if isinstance(waveform, Stream):
            raise ValueError("Configure the live beam with tx.configure_stream()")
        return self._add(waveform, amplitude, sensors, steering, delay_samples)

    def _add(self, waveform, amplitude, sensors, steering, delay_samples=None):
        with self.transmitter.update():
            signal = TXSignal(self, _SignalSettings(waveform, amplitude, self._sensors(sensors), steering, delay_samples))
            if isinstance(waveform, Stream):
                self._stream_beam = signal
            else:
                self._items.append(signal)
        return signal

    def clear(self) -> None:
        with self.transmitter.update():
            self._items.clear()

    @contextmanager
    def update(self, *, samples=None, start_sample=None):
        """Validate the complete configuration before sending any waveform commands."""
        tx = self.transmitter
        with tx.owner._lock:
            if tx.closed:
                raise RuntimeError("Transmitter is closed")
            if getattr(tx, "_stream", None) is not None and not tx._stream.closed:
                raise RuntimeError("Close the stream before changing the stored beam scene")
            if self._editing:
                if samples is not None or start_sample is not None:
                    raise ValueError("Set timing and replay length on the outer update")
                yield tx
                return
            old_items, old_stream = list(self._items), self._stream_beam
            old = [(signal, signal._settings) for signal in self._sources()]
            old_samples = self._samples
            self._editing = True
            try:
                if samples is not None:
                    if not isinstance(samples, int) or samples < 256 or samples > 8192 or samples & (samples - 1):
                        raise ValueError("Replay length must be a power of two from 256 to 8192")
                    self._samples = samples
                if start_sample is not None and (not isinstance(start_sample, int) or start_sample < 0 or start_sample >= 2**53 or start_sample % self._samples):
                    raise ValueError("start_sample must be a nonnegative replay-buffer boundary below 2**53")
                yield tx
                plans, targets = self._compile()
                for schedule in set(getattr(tx, "_steering_runs", {}).values()):
                    schedule.require_finished()
                tx._steering_uplink = None
                tx._apply_signals(plans, start_sample)
                self._targets = targets
            except BaseException:
                self._items, self._stream_beam = old_items, old_stream
                for signal, settings in old:
                    signal._settings = settings
                self._samples = old_samples
                raise
            finally:
                self._editing = False

    def _weights(self, signal, steering=None, overrides=None):
        """Weights of all sensors of one signal, ``{Sensor: complex}``, without its amplitude.

        ``steering`` replaces the signal's own setting. ``overrides`` maps
        other signals to the steering they are about to get.
        """
        tx = self.transmitter
        steering = signal.steering if steering is None else steering
        sensors = list(signal.sensors)
        if not isinstance(steering, Beamformer):
            return sensor_weights(steering, sensors, None, None)
        index = {b.host: i for i, b in enumerate(tx.boards)}
        frequencies = np.array([tx.states[index[a.host]]["sensors"][a.index]["frequency_hz"] for a in sensors], dtype=float)
        return sensor_weights(steering, sensors, self._array(sensors), frequencies, self._other_targets(signal, sensors, overrides))

    def _array(self, sensors):
        """Where these sensors are, in their aperture and in world coordinates."""
        tx = self.transmitter
        if tx.positions is None:
            return SensorArray()
        index = {b.host: i for i, b in enumerate(tx.boards)}
        where = [(index[a.host], a.index) for a in sensors]
        positions = np.array([tx.positions[w] for w in where])
        ids = getattr(tx, "aperture_ids", None)
        apertures = 1 if ids is None else len({int(ids[w]) for w in where})
        if apertures > 1 or not np.isfinite(positions).all():
            positions = None
        world = getattr(tx, "world_positions", None)
        if world is not None:
            world = np.array([world[w] for w in where])
            world = world if np.isfinite(world).all() else None
        return SensorArray(positions, world, apertures=apertures)

    def _other_targets(self, signal, sensors, overrides=None):
        """Targets of the other beams that share sensors with this signal."""
        others = []
        for other in self._sources():
            if other is signal or not set(other.sensors).intersection(sensors):
                continue
            current = (overrides or {}).get(other, other.steering)
            if isinstance(current, Beamformer):
                others.append(current.target)
        return others

    def _check_beam_calibration(self, sensors=None, preparing=False):
        """Geometric beams need a common TX reference, raw weights do not."""
        tx = self.transmitter
        calibration = tx.owner.calibrations
        sensor_states = {Sensor(b.host, a): tx.states[bi]["sensors"][a] for bi, b in enumerate(tx.boards) for a in range(8)}
        known = {c.state.sensor for g in calibration.groups for c in g.corrections if c.state.direction == "tx"}
        for signal in self._sources():
            if not isinstance(signal.steering, Beamformer):
                continue
            members = set(signal.sensors)
            if sensors is not None and not members.intersection(sensors):
                continue
            if members:
                tx.owner.master_for(tx.owner._selected_clock(members))
            # Waveforms are normally prepared before the first calibration.
            if preparing and not members.intersection(known):
                continue
            states = [CalibrationState.from_tx_status(a.host, sensor_states[a]) for a in signal.sensors]
            calibration.require(states, "FT")

    def _compile(self):
        tx = self.transmitter
        self._check_beam_calibration(preparing=True)
        targets = set()
        for signal in self._sources():
            s = signal._settings
            if not isinstance(s.waveform, (Waveform, Stream)):
                raise TypeError("waveform must be a Waveform or Stream")
            amplitude = _finite(s.amplitude, "amplitude")
            if not 0 <= amplitude <= 1:
                raise ValueError("amplitude must lie between 0 and 1")
            check_steering(s.steering)
            targets.update(s.sensors)
        plans = []
        resolved = {}
        for i, board in enumerate(tx.boards):
            rate = tx.states[i].get("sample_rate_hz", SAMPLE_RATE)
            groups = {}
            for a in range(8):
                antenna = Sensor(board.host, a)
                assigned = self._assigned_to(antenna)
                if not assigned and antenna not in self._targets:
                    continue
                if tx.sensor_modes[i][a] != "iq_tx":
                    if assigned:
                        raise ValueError(f"{antenna}: sensor must be in IQ TX mode")
                    continue
                limit = tx.states[i].get("max_beams", 4)
                if len(assigned) - (self._stream_beam in assigned) > limit:
                    raise ValueError(f"{antenna}: at most {limit} cyclic signals can contribute to one sensor")
                groups.setdefault(assigned, []).append(a)
            board_plan = []
            for assigned, sensors in groups.items():
                records = []
                total = np.zeros(8)
                for signal in assigned:
                    s = signal._settings
                    weights = np.zeros(8, complex)
                    if signal not in resolved:
                        resolved[signal] = self._weights(signal)
                    for a in sensors:
                        weights[a] = resolved[signal][Sensor(board.host, a)]
                    weights *= s.amplitude
                    total += np.abs(weights)
                    if isinstance(s.waveform, Stream):
                        if rate != 16_000_000 or self._samples > 2048:
                            raise ValueError("Stream beams require 16 MSa/s playback and at most 2048 replay samples")
                        recipe = {"type": "stream", "samples": self._samples}
                    else:
                        recipe = s.waveform.recipe(self._samples, sample_rate_hz=rate)
                    record = dict(waveform={**recipe, "amplitude": 1.0, "antennas": sensors}, real=weights.real.tolist(), imag=weights.imag.tolist())
                    if s.delay_samples:
                        record["delay_samples"] = [s.delay_samples.get(Sensor(board.host, a), 0.0) for a in range(8)]
                    records.append((s.waveform, record))
                if np.any(total > 1.000001):
                    raise ValueError("Sum of signal amplitude × weight magnitude must not exceed 1 per sensor")
                if not records:
                    records = [(CW(), dict(waveform=dict(type="cw", frequency_hz=0, samples=self._samples, amplitude=0, antennas=sensors), real=[1.0] * 8, imag=[0.0] * 8))]
                board_plan.append((sensors, records))
            plans.append(board_plan)
        return plans, targets
