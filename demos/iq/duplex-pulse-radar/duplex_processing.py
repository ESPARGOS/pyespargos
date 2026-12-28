"""Pulse compression on one eight-element aperture with host-steered dwells."""

from importlib import import_module

import numpy as np

from demos.iq.radar.processing import COUNTER_MODULUS, SAMPLES, Sampling
from espargos.iq.pulse_radar import RATE

pulse = import_module("demos.iq.pulse-radar.pulse_processing")


class DuplexSampling(Sampling):
    @property
    def interval_chunks(self):
        # Both intervals contain whole banks of four alternating chirps.
        return 480 if self.short_windows else 1800

    @property
    def accumulation_chunks(self):
        return self.interval_chunks

    def trigger(self):
        if self.short_windows:
            return dict(mode="batched_accumulate", profile_length_chunks=1, profile_period_chunks=self.interval_chunks, profiles_per_batch=8)
        return dict(mode="accumulate", interval_chunks=self.interval_chunks, offset_chunks=0)


class DuplexProcessor(pulse.PulseProcessor):
    sampling_type = DuplexSampling

    @classmethod
    def sampling_for(cls, config):
        return DuplexSampling(RATE, True, SAMPLES, config["processing.short_windows"])

    def __init__(self, pilot, positions, *args, **kwargs):
        self.pilot = tuple(pilot)
        super().__init__(positions, *args, **kwargs)
        # Reconstruct the same measured matched filter in the plot helper.
        self.plot_config = (type(self), self.pilot, *self.plot_config[1:])

    def _setup_aperture(self, positions, sample_rate):
        if positions.shape != (8, 2) or not np.isfinite(positions).all() or sample_rate != RATE:
            raise ValueError("Duplex radar requires eight antenna positions and a 40 MSa/s receiver")
        self.rx_indices = self.tx_indices = np.arange(8)
        self.virtual_positions = positions.copy()
        self.virtual_positions[:, 1] = 0  # Combine rows for azimuth.

    def _pilot_spectra(self):
        return np.asarray([self.pilot])


class DuplexSweep(pulse.AzimuthSweep):
    """The host chooses each TX direction. Time within a dwell comes from the ADC."""

    def __init__(self, processor, step, limit):
        super().__init__(processor, step, limit)
        self.number = 0
        self.first = None

    @property
    def direction(self):
        return int(self.angles[self.number % len(self.angles)])

    def push(self, index, channels, *view):
        if self.first is None:
            self.first = index
        delta = (index - self.first) % COUNTER_MODULUS
        if delta >= COUNTER_MODULUS // 2:
            return None
        slot, remainder = divmod(delta, self.p.interval_chunks)
        if remainder:
            raise RuntimeError("Pulse window clock changed. Recalibrate the array.")
        if self.view != view:
            self.doppler = (self.empty,) * len(self.angles)
            self.peaks.fill(-200)
            self.view = view
        if slot < self.p.history:
            self.burst[:, slot] = self.weights[self.number % len(self.angles), :, None] * channels
            self.valid[slot] = True
        if slot < self.p.history - 1:
            return None
        maps = self._finish(self.number + 1)
        self.number += 1
        self.first = None
        self.valid.fill(False)
        return maps
