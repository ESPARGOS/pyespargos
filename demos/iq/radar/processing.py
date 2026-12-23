"""Common radar geometry, capture history and range, velocity and angle plots."""

from collections import deque
from dataclasses import dataclass
from functools import lru_cache
import math

import numpy as np
from scipy.fft import next_fast_len

SAMPLES = 256
PULSE_SAMPLES = 24
MAX_PULSE_SAMPLES = 64
EDGE_BINS = 8  # Leave 2.5 MHz at each band edge at 80 MSa/s.
RATE = 80e6
C = 299792458.0
DOPPLER_WINDOWS = 72
DOPPLER_OVERSAMPLING = 4
COUNTER_MODULUS = 1 << 32  # Accumulation packets carry a 32-bit source chunk index.
# Accumulation windows per RX rate, in 256-sample chunks. A sensor delivers up
# to 180 accumulated records per second, so each window is as long as that
# allows (5.7 ms) and one window follows the next. The sensor averages as many
# repetitions of a window as it can process, which sets the noise floor.
ACCUMULATION_CHUNKS = {80e6: 1792, 40e6: 896, 20e6: 448, 10e6: 224, 8e6: 180, 4e6: 90}
SHORT_WINDOW = 1.6384e-3  # seconds
MAX_REPLAY_SAMPLES = 8192
SAMPLE_RATES = tuple(ACCUMULATION_CHUNKS)
# Each RX chunk must span a power-of-two number of TX samples.
PULSE_RATES = (80e6, 40e6, 20e6, 10e6)


@dataclass(frozen=True)
class Sampling:
    """Sample-rate-dependent settings shared by waveform, capture and display.

    TX runs at 80 MSa/s and RX vectors always contain 256 samples. The pilot
    period divides both the TX buffer and the RX vector duration, including
    at 8/4 MSa/s where the firmware requires a longer power-of-two buffer.
    """

    rate: float = RATE
    pulse: bool = False
    listen_stop: int = SAMPLES
    short_windows: bool = False

    def __post_init__(self):
        if self.pulse and self.rate not in PULSE_RATES:
            raise ValueError("Unsupported pulse radar sample rate")
        if self.rate not in SAMPLE_RATES:
            raise ValueError(f"Unsupported RX sample rate: {self.rate}")

    @property
    def sample_step(self):
        return round(RATE / self.rate)

    @property
    def tx_samples(self):
        return 1 << (SAMPLES * self.sample_step - 1).bit_length()

    @property
    def pilot_period(self):
        return math.gcd(self.tx_samples, SAMPLES * self.sample_step)

    @property
    def bin_stride(self):
        return SAMPLES * self.sample_step // self.pilot_period

    @property
    def accumulation_chunks(self):
        return ACCUMULATION_CHUNKS[self.rate]

    @property
    def interval_chunks(self):
        # Doppler uses the distance between delivered windows. A sensor would
        # skip windows if more than 180 per second were requested.
        if self.short_windows:
            # Batched profiles are half as large when they average at most
            # 64 pulses. Four receivers can then send one every 1.64 ms.
            return round(SHORT_WINDOW * self.rate) // SAMPLES
        offered = int(self.rate) // SAMPLES // self.accumulation_chunks
        stride = max(1, math.ceil(offered / 180))
        return stride * self.accumulation_chunks

    @property
    def dt(self):
        return self.interval_chunks * SAMPLES / self.rate

    @property
    def range_maximum(self):
        return self.unambiguous_range * self.listen_stop / SAMPLES if self.pulse else 15 * RATE / self.rate

    @property
    def unambiguous_range(self):
        if self.pulse:
            return C * SAMPLES / (2 * self.rate)
        # Each transmitter occupies every second pilot tone.
        return C * SAMPLES / (4 * self.bin_stride * self.rate)

    def display_range(self, requested=0):
        if isinstance(requested, bool) or not math.isfinite(requested) or requested < 0:
            raise ValueError("Range maximum must be a finite nonnegative number (metres)")
        if self.pulse:
            # End on a point of the range FFT, which has two per sample.
            step = self.unambiguous_range / (2 * SAMPLES)
            return step * math.ceil(min(requested or self.range_maximum, self.range_maximum) / step - 1e-6)
        # Keep the endpoint below the repeated zero-delay response.
        return min(requested or self.range_maximum, math.floor(self.unambiguous_range))

    def doppler_bins(self, history):
        # Pad to an efficient FFT length without changing capture duration.
        return (next_fast_len(history) if self.pulse else history) * DOPPLER_OVERSAMPLING

    def history(self, seconds):
        return round(seconds / self.dt)


INTERVAL = Sampling().interval_chunks


class RadarProcessor:
    """Shared antenna grid and time axes for a coherent aperture."""

    pulse = False

    @classmethod
    def sampling_for(cls, config):
        return Sampling(config["sample_rate"] * 1e6, cls.pulse)

    def __init__(self, positions, frequency=2385e6, history=DOPPLER_WINDOWS, sample_rate=RATE, range_maximum=0, blank_samples=0, pulse_samples=PULSE_SAMPLES, pulse_period_chunks=1, listen_stop=SAMPLES, short_windows=False):
        positions = np.asarray(positions).reshape(-1, 2)
        self.plot_config = (type(self), tuple(map(tuple, positions)), frequency, history, sample_rate, range_maximum, blank_samples, pulse_samples, pulse_period_chunks, listen_stop, short_windows)
        self.pulse_samples = pulse_samples
        self.sampling = Sampling(sample_rate, self.pulse, listen_stop, short_windows)
        self.blank_samples = blank_samples
        self.blind_range = blank_samples * C / (2 * sample_rate)
        if self.blind_range >= self.sampling.display_range(range_maximum):
            raise ValueError("Increase maximum range or shorten receive blanking")
        self.tx_samples = self.sampling.tx_samples * pulse_period_chunks
        # Pulses alternate in polarity where the replay buffer has room for two.
        self.alternating = self.pulse and 2 * self.tx_samples <= MAX_REPLAY_SAMPLES
        self.replay_samples = self.tx_samples * (2 if self.alternating else 1)
        self._setup_aperture(positions, sample_rate)
        self.receiver_count = len(self.rx_indices)
        self.path_count = len(self.virtual_positions)

        self.frequency = frequency
        self.sample_rate = sample_rate
        self.interval_chunks = self.sampling.interval_chunks
        self.history = history
        self.dt = self.sampling.dt
        # Two points per received sample. With one, a pulse echo halfway
        # between them would lose 1.5 dB.
        maximum = self.sampling.display_range(range_maximum)
        self.ranges = np.linspace(0, maximum, round(maximum / self.sampling.unambiguous_range * 2 * SAMPLES) + 1 if self.pulse else 121)
        self.doppler_bins = self.sampling.doppler_bins(history)
        self.processing_doppler_bins = 2 * history
        self.velocities = -np.fft.fftshift(np.fft.fftfreq(self.doppler_bins, self.dt)) * C / (2 * frequency)

        # The cropped velocity view spans ±2 m/s in both radar demos.
        self.walking_bins = abs(self.velocities) <= 2
        self.offsets = np.fft.fftfreq(SAMPLES, 1 / sample_rate)
        indices = np.arange(SAMPLES) * self.sampling.sample_step % self.tx_samples
        self.pilots = np.stack([np.fft.fft(p.synthesize(samples=self.replay_samples)[indices]) for p in self.waveforms])
        self._setup_filter()
        self.delay_matrix = np.exp(2j * np.pi * self.offsets[:, None] * (2 * self.ranges[None, :] / C)).astype(np.complex64)
        # Each TX uses only its own tones. Keep compact matrices ready for the
        # range transform, including the sparse tone sets at 8/4 MSa/s.
        self.range_matrices = tuple(self.delay_matrix[mask] for mask in self.masks)

        # Find the grid coordinates of each virtual antenna.
        coordinates = []
        spacings = []
        for axis in range(2):
            values = np.unique(np.round(self.virtual_positions[:, axis], 9))
            spacing = np.min(np.diff(values)) if len(values) > 1 else C / (2 * frequency)
            indices = (self.virtual_positions[:, axis] - values[0]) / spacing
            if not np.allclose(indices, np.rint(indices), atol=1e-6):
                raise ValueError("Radar requires a regular antenna grid")
            coordinates.append(np.rint(indices).astype(int))
            spacings.append(spacing)

        self.aperture_spacing = spacings[0]
        self.aperture_x, self.aperture_y = coordinates
        self.aperture_shape = (int(self.aperture_y.max()) + 1, int(self.aperture_x.max()) + 1)
        self.spatial_fft_shape = (self.aperture_shape[0], max(128, 2 * self.aperture_shape[1]))
        self.beam_directions = np.fft.fftshift(np.fft.fftfreq(self.spatial_fft_shape[1], spacings[0])) * C / frequency
        self.beamspace_period = C / (frequency * self.aperture_spacing)
        self.angles = np.rad2deg(np.arcsin(np.clip(self.beam_directions, -1, 1)))
        visible = np.flatnonzero(abs(self.beam_directions) <= 1)
        self.visible_beams = slice(visible[0], visible[-1] + 1)

        self.range_weights = np.ones(SAMPLES)
        self.reset()

    def reset(self):
        self.frames = deque(maxlen=self.history)
        self.last_index = None
        self.missing = 0

    def push(self, channels, chunk_index):
        if self.last_index is not None:
            delta = (chunk_index - self.last_index) % COUNTER_MODULUS
            if delta == 0:
                return False
            if delta >= COUNTER_MODULUS // 2:
                age = (self.last_index - chunk_index) % COUNTER_MODULUS
                slot = len(self.frames) - 1 - age // self.interval_chunks
                if age % self.interval_chunks or slot < 0 or self.frames[slot] is not None:
                    return False
                self.frames[slot] = channels.copy()
                self.missing -= 1
                return True
            if delta % self.interval_chunks or delta > self.interval_chunks * self.history:
                self.frames.clear()
            else:
                for _ in range(delta // self.interval_chunks - 1):
                    self.frames.append(None)
                    self.missing += 1

        self.last_index = chunk_index
        self.frames.append(channels.copy())
        return True

    def capture_window(self):
        """Copy just the measured frequency bins into a self-contained plot window."""
        if len(self.frames) < self.history:
            return None
        valid = np.array([frame is not None for frame in self.frames])
        if valid.mean() < 0.8:
            return None
        dtype = np.result_type(*(frame.dtype for frame in self.frames if frame is not None))
        bands = []
        for tx, mask in enumerate(self.masks):
            paths = slice(tx * self.receiver_count, (tx + 1) * self.receiver_count)
            data = np.zeros((self.receiver_count, self.history, np.count_nonzero(mask)), dtype)
            for t, frame in enumerate(self.frames):
                if frame is not None:
                    data[:, t] = frame[paths, :][:, mask]
            bands.append(data)
        return valid, bands

    def maps(self):
        """Compute both power maps from the same capture window."""
        window = self.capture_window()
        if window is None:
            return None
        return self._window_maps(*window)

    def background_power(self, range_doppler):
        """Measure the noise floor outside typical hand and walking speeds."""
        outer = range_doppler[np.searchsorted(self.ranges, self.blind_range) :, abs(self.velocities) > 2.5]
        return max(float(np.median(np.median(outer, axis=1))), 1e-20)

    def display_maps(self, maps):
        """Power in dB, using one background reference for both plots."""
        reference = self.background_power(maps[0])
        result = [10 * np.log10(np.maximum(power / reference, 1e-20)) for power in maps]
        return result[0][:, ::-1], result[1]


# Each plotting process retains only the model for its current settings.
@lru_cache(maxsize=1)
def _plot_processor(processor, *args):
    return processor(*args)


def render_maps(config, range_weights, window):
    """Compute one display frame in the plotting process."""
    processor = _plot_processor(*config)
    processor.range_weights = range_weights
    return processor.display_maps(processor._window_maps(*window))
