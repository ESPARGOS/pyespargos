"""Waveform sources, antenna assignments and steering for IQ transmission."""

from dataclasses import dataclass, replace
from contextlib import contextmanager
from types import MappingProxyType

import numpy as np

from espargos.calibration import Antenna, CalibrationState
from espargos.steering import Beamspace, Weights, antenna_weight

from .sources import Stream
from .waveforms import CW, IQSamples, Waveform, SAMPLE_RATE, _finite


@dataclass(frozen=True)
class _SignalSettings:
    waveform: Waveform | Stream
    amplitude: float
    antennas: tuple
    steering: object = None
    delay_samples: object = None

    def __post_init__(self):
        delays = {a: _finite(value, "delay_samples") for a, value in (self.delay_samples or {}).items()}
        if any(a not in self.antennas or abs(value) > 8192 for a, value in delays.items()):
            raise ValueError("Delays must address this beam’s antennas and lie within ±8192 samples")
        if isinstance(self.waveform, Stream) and any(delays.values()):
            raise ValueError("Per-antenna sample delays require a looped waveform")
        object.__setattr__(self, "delay_samples", MappingProxyType(delays))


class TXSignal:
    """A repeating or streamed waveform assigned to a set of antennas."""

    def __init__(self, collection, settings):
        self._collection, self._settings = collection, settings

    def update(self, **settings):
        with self._collection.transmitter.update():
            if self is not self._collection._stream_beam and self not in self._collection:
                raise ValueError("This signal has been removed")
            if "antennas" in settings:
                settings["antennas"] = self._collection._antennas(settings["antennas"])
            if "waveform" in settings and isinstance(settings["waveform"], Stream) != isinstance(self.waveform, Stream):
                raise ValueError("Configure the live stream separately from cyclic beams")
            self._settings = replace(self._settings, **settings)

    @property
    def delay_samples(self):
        """Cyclic delay per antenna, in playback samples. Omitted antennas use zero."""
        return self._settings.delay_samples

    @delay_samples.setter
    def delay_samples(self, value):
        self.update(delay_samples=value)

    def open_stream(self):
        """Open the writer for this beam using its configured source and steering."""
        return self._collection.transmitter.open_stream(signal=self)

    def remove(self):
        with self._collection.transmitter.update():
            if self is self._collection._stream_beam:
                self._collection._stream_beam = None
            else:
                self._collection._items.remove(self)

    @property
    def antennas(self):
        return self._settings.antennas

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
        return tuple(signal for signal in self._sources() if antenna in signal.antennas)

    def _antennas(self, antennas):
        tx = self.transmitter
        available = {Antenna(b.host, a) for b in tx.boards for a in range(8)}
        if antennas is None:
            antennas = [Antenna(b.host, a) for i, b in enumerate(tx.boards) for a, mode in enumerate(tx.states[i]["modes"]) if mode == "iq_tx"]
        elif hasattr(antennas, "antennas"):
            antennas = antennas.antennas
        result = tuple(dict.fromkeys(antennas))
        if not result or not set(result) <= available:
            raise ValueError("Select antennas belonging to this pool")
        return result

    def add(self, *, waveform, amplitude=0.1, antennas=None, steering=None, delay_samples=None):
        if isinstance(waveform, Stream):
            raise ValueError("Configure the live beam with tx.configure_stream()")
        return self._add(waveform, amplitude, antennas, steering, delay_samples)

    def _add(self, waveform, amplitude, antennas, steering, delay_samples=None):
        with self.transmitter.update():
            signal = TXSignal(self, _SignalSettings(waveform, amplitude, self._antennas(antennas), steering, delay_samples))
            if isinstance(waveform, Stream):
                self._stream_beam = signal
            else:
                self._items.append(signal)
        return signal

    def clear(self):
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

    def _check_beam_calibration(self, antennas=None, preparing=False):
        """Geometric beams need a common TX reference, raw weights do not."""
        tx = self.transmitter
        calibration = tx.owner.calibrations
        sensors = {Antenna(b.host, a): tx.states[bi]["sensors"][a] for bi, b in enumerate(tx.boards) for a in range(8)}
        known = {c.state.antenna for g in calibration.phase_delay_groups for c in g.corrections if c.state.direction == "tx"}
        for signal in self._sources():
            if not isinstance(signal.steering, Beamspace):
                continue
            members = set(signal.antennas)
            if antennas is not None and not members.intersection(antennas):
                continue
            if members:
                tx.owner.master_for(tx.owner._selected_clock(members))
            # Waveforms are normally prepared before the first calibration.
            if preparing and not members.intersection(known):
                continue
            states = [CalibrationState.from_tx_status(a.host, sensors[a]) for a in signal.antennas]
            calibration.require_coherent(states)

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
            if s.steering is not None and not isinstance(s.steering, (Beamspace, Weights)):
                raise TypeError("steering must be Beamspace, Weights, or None")
            targets.update(s.antennas)
        plans = []
        for i, board in enumerate(tx.boards):
            rate = tx.states[i].get("sample_rate_hz", SAMPLE_RATE)
            groups = {}
            for a in range(8):
                antenna = Antenna(board.host, a)
                assigned = self._assigned_to(antenna)
                if not assigned and antenna not in self._targets:
                    continue
                if tx.states[i]["modes"][a] != "iq_tx":
                    if assigned:
                        raise ValueError(f"{antenna}: sensor must be in IQ TX mode")
                    continue
                limit = tx.states[i].get("max_beams", 4)
                if len(assigned) - (self._stream_beam in assigned) > limit:
                    raise ValueError(f"{antenna}: at most {limit} cyclic signals can contribute to one sensor")
                groups.setdefault(assigned, []).append(a)
            board_plan = []
            for assigned, antennas in groups.items():
                records = []
                total = np.zeros(8)
                for signal in assigned:
                    s = signal._settings
                    weights = np.zeros(8, complex)
                    for a in antennas:
                        antenna = Antenna(board.host, a)
                        position = None if not isinstance(s.steering, Beamspace) or tx.positions is None else tx.positions[i, a]
                        weights[a] = antenna_weight(
                            s.steering,
                            antenna,
                            position,
                            tx.states[i]["sensors"][a]["frequency_hz"],
                        )
                    weights *= s.amplitude
                    total += np.abs(weights)
                    if isinstance(s.waveform, Stream):
                        if rate != 16_000_000 or self._samples > 2048:
                            raise ValueError("Stream beams require 16 MSa/s playback and at most 2048 replay samples")
                        recipe = {"type": "stream", "samples": self._samples}
                    else:
                        recipe = s.waveform.recipe(self._samples, sample_rate_hz=rate)
                    record = dict(waveform={**recipe, "amplitude": 1.0, "antennas": antennas}, real=weights.real.tolist(), imag=weights.imag.tolist())
                    if s.delay_samples:
                        record["delay_samples"] = [s.delay_samples.get(Antenna(board.host, a), 0.0) for a in range(8)]
                    records.append((s.waveform, record))
                if np.any(total > 1.000001):
                    raise ValueError("Sum of signal amplitude × weight magnitude must not exceed 1 per sensor")
                if not records:
                    records = [(CW(), dict(waveform=dict(type="cw", frequency_hz=0, samples=self._samples, amplitude=0, antennas=antennas), real=[1.0] * 8, imag=[0.0] * 8))]
                board_plan.append((antennas, records))
            plans.append(board_plan)
        return plans, targets
