"""Pulse compression and coherent integration."""

import math

import numpy as np
from scipy import fft
from scipy.signal.windows import tukey

from espargos.algorithms.beamforming import steering_vector
from espargos.iq.tx.waveforms import IQSamples, LFM
from demos.iq.radar.processing import COUNTER_MODULUS, DOPPLER_OVERSAMPLING, RATE, SAMPLES, RadarProcessor, Sampling

# Half-power edges relative to the chirp. Isolate RX before connecting TX.
RX_LEAD_NS = 450
TX_LEAD_NS = 350
RX_RECOVERY_NS = 150


def panel_halves(positions):
    """Use physical aperture rows, independent of board order and rotation."""
    y = positions[:, 1]
    if not np.isfinite(positions).all() or np.any(y == 0):
        raise ValueError("Pulse radar needs a panel split between two rows")
    top, bottom = np.flatnonzero(y > 0), np.flatnonzero(y < 0)
    if not len(top) or len(top) != len(bottom):
        raise ValueError("Pulse radar needs equally populated upper and lower halves")
    return top, bottom


class PulseProcessor(RadarProcessor):
    pulse = True

    @classmethod
    def sampling_for(cls, config):
        rate = config["sample_rate"] * 1e6
        stop = SAMPLES
        if config["blank_samples"] == -1 and config["pulse_period_chunks"] == 1:
            # The next switch transition falls inside this capture. Its
            # leading edge precedes the measured half-power point by up
            # to 250 ns. A gap between pulses already excludes it.
            lead = RX_LEAD_NS if config["rx_blanking"] else TX_LEAD_NS if config["tx_blanking"] else 0
            if lead:
                stop -= math.ceil((lead + 300) * rate / 1e9)
        return Sampling(rate, True, stop)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        stop = self.sampling.listen_stop
        if self.blank_samples or stop < SAMPLES:
            # At the far end of the period only the leading part of an
            # echo survives. Normalize by the remaining filter norm so
            # the noise level stays comparable across range bins.
            taps = fft.fft(self.delay_matrix.T * self.matched, axis=1)[:, self.blank_samples : stop]
            taps -= taps.mean(axis=1, keepdims=True)
            norm = np.linalg.norm(taps, axis=1)
            # Limit gain to 12 dB as the observable energy vanishes.
            self.range_matrices[0][:] *= norm.max() / np.maximum(norm, 0.25 * norm.max())

    def _setup_aperture(self, positions, sample_rate):
        self.tx_indices, self.rx_indices = panel_halves(positions)
        # Keep pulse duty cycle and recovery time in RX samples constant.
        # The transmitter always replays at 80 MSa/s for kit calibration.
        length = self.pulse_samples * self.sampling.sample_step
        edge = self.sampling.rate / 2
        chirp = LFM(-edge, edge, duration_s=length / RATE).synthesize(samples=self.tx_samples)
        # Smooth both edges to reduce out-of-band energy.
        chirp[:length] *= tukey(length + 2, 0.5)[1:-1]
        self.waveforms = [IQSamples(chirp)]
        self.virtual_positions = positions[self.rx_indices].copy()
        self.virtual_positions[:, 1] = 0

    def _setup_filter(self):
        # Suppress the first Doppler sidelobes of stronger moving echoes.
        # A modest taper keeps the peak narrow for short sweep dwells.
        self.slow_window = np.kaiser(self.history, 3.0)
        self.doppler_phases = np.exp(-2j * np.pi * np.arange(self.doppler_bins) / self.doppler_bins).astype(np.complex64)
        # DC is already removed in the time domain. Notching a single bin
        # here spreads a strong short echo over the entire range profile.
        self.masks = np.ones_like(self.pilots, dtype=bool)
        pilot = self.pilots[0]
        self.matched = pilot.conj() / np.vdot(pilot, pilot).real

    _mask_response = None

    def _listening_mask(self, correction):
        # Calibration gives each RX its own delay. The capture callback
        # and matched filter must exclude the same raw ADC samples.
        if correction is not self._mask_response:
            response = np.broadcast_to(correction, (self.receiver_count, SAMPLES))
            advance = np.argmax(abs(fft.ifft(response, axis=-1)), axis=-1)[:, None]
            advance = (advance + SAMPLES // 2) % SAMPLES - SAMPLES // 2
            phase = np.arange(SAMPLES) + advance
            start = self.blank_samples - advance
            if self.tx_samples == self.sampling.tx_samples:
                # With back-to-back pulses the previous period ends here.
                phase %= SAMPLES
            else:
                # With a gap, samples before the pulse belong to the gap.
                # Wrapping them creates a spurious echo at maximum range.
                start = np.maximum(start, 0)
            self._listen = (phase >= self.blank_samples) & (phase < self.sampling.listen_stop)
            self._lengths = self._listen.sum(axis=-1, keepdims=True)
            # Collect the same number of observations for each phase of
            # the interference, even when the listening interval wraps.
            period = round(self.sample_rate / 5e6)
            cycles = self._lengths.min() // period
            # Early echoes and switch recovery bias the interference
            # estimate and repeat at every 200 ns if subtracted. Estimate
            # it from the later two thirds, retaining enough complete
            # cycles for the median to reject a full pulse.
            minimum = 2 * (self.pulse_samples + period) // period + 1
            skip = min(cycles // 3, max(0, cycles - minimum))
            start = start + skip * period
            cycles -= skip
            first = start + (np.arange(period) - start) % period
            self._pattern_indices = (first[:, None, :] + np.arange(cycles)[:, None] * period) % SAMPLES
            self._mask_response = correction
        return self._listen

    def listening_peak(self, iq, correction):
        # Gain-phase correction rotates I and Q. Magnitude gives a
        # conservative bound on either ADC rail and retains DC overload.
        return float(np.max(abs(iq), where=self._listening_mask(correction), initial=0))

    def _remove_interference(self, iq, correction):
        # Captures show coherent tones at -5 and +15 MHz. They repeat
        # every 200 ns and correlate with the chirp at every range.
        # Estimate each phase of that pattern separately on each RX.
        # A median keeps a short echo from being copied to every period.
        listen = self._listening_mask(correction)
        cycles, period = self._pattern_indices.shape[1:]
        if cycles * period < 2 * (self.pulse_samples + period):
            # Too few repetitions to distinguish the pulse from the pattern.
            dc = iq.sum(axis=-1, keepdims=True, where=listen) / self._lengths.clip(min=1)
            return np.where(listen, iq - dc, 0)
        blocks = iq[..., np.arange(self.receiver_count)[:, None, None], self._pattern_indices]

        # Sorting these short, finite vectors is faster than two general
        # np.median calls per capture. I and Q need independent medians.
        def median(values):
            ordered = np.sort(values, axis=-2)
            mid = cycles // 2
            if cycles % 2:
                return ordered[..., mid, :]
            return (ordered[..., mid - 1, :] + ordered[..., mid, :]) * 0.5

        pattern = median(blocks.real) + 1j * median(blocks.imag)
        residual = iq.reshape(*iq.shape[:-1], -1, period) - pattern[..., None, :]
        return np.where(listen, residual.reshape(iq.shape), 0)

    def channels(self, iq, correction):
        iq = self._remove_interference(iq, correction)
        spectrum = fft.fft(iq, axis=-1) * correction
        return (spectrum * self.matched).astype(np.complex64)

    def capture_window(self, zero_doppler_filter=True):
        window = super().capture_window()
        if window is None:
            return None
        valid, bands = window
        return valid, bands[0], zero_doppler_filter

    def background_power(self, range_doppler):
        # A strong echo can fill most independent Doppler bins on a short
        # dwell. Limit the local noise correction to 3 dB so that the echo
        # cannot suppress its own peak and shift the apparent beam angle.
        rows = np.median(range_doppler[:, ::DOPPLER_OVERSAMPLING], axis=1)
        floor = max(float(np.median(rows[self.ranges >= self.blind_range])), 1e-20)
        # Beyond the last complete echo the range filter amplifies noise.
        # Retain the full local correction there.
        last_full = self.sampling.range_maximum - self.pulse_samples * self.sampling.unambiguous_range / SAMPLES
        full = self.ranges <= last_full
        rows[full] = np.minimum(rows[full], 2 * floor)
        return np.maximum(rows, floor)[:, None]

    def _range_weights(self, valid, tones):
        """Reduce the contribution of frequencies dominated by interference."""
        # Aim for 16 independent pairs. With gaps, also require at least
        # 16 actual adjacent differences before estimating noise power.
        min_pairs = 16
        if valid.sum() < 2 * min_pairs:
            return 1
        beam = tones.mean(axis=0) if tones.ndim == 3 else tones
        # Differences cancel stationary echoes. Ignore gaps and undo the
        # matched filter's spectral shape before comparing noise power.
        changes = np.diff(beam, axis=0)[valid[1:] & valid[:-1]]
        if len(changes) < min_pairs:
            return 1
        pilot = abs(self.matched[self.masks[0]]) ** 2
        power = np.mean(abs(changes) ** 2, axis=0)
        # Bound division near spectral nulls, 60 dB below peak pilot power.
        noise = power / np.maximum(pilot, pilot.max() * 1e-6)
        # The lower quartile stays representative when interference
        # occupies much of one side of the chirp.
        floor = np.percentile(noise, 25)
        if floor <= 0:
            return 1
        # Leave frequencies within 6 dB of the quieter part of the band
        # alone. Weight the rest inversely to their noise power.
        limit = 4 * floor
        weights = limit / np.maximum(limit, noise)
        # Keep the response to a delayed copy of the transmitted pulse at unity.
        return (weights * (pilot.sum() / (pilot @ weights))).astype(np.float32)

    def _profiles(self, valid, tones, zero_doppler_filter):
        """Integrate one direction or a stack of individual receiver histories."""
        weight = self.slow_window * valid
        weight /= weight.sum()
        energy = np.ones(self.doppler_bins)
        stationary = np.einsum("t,...tf->...f", weight, tones)
        tones = (tones - stationary[..., None, :]).astype(np.complex64)
        if zero_doppler_filter:
            # Subtracting the mean also removes part of a slow echo. Normalize
            # each Doppler template by its remaining energy, otherwise its
            # peak moves away from zero. The DC template vanishes entirely.
            energy -= abs(fft.fft(weight, n=self.doppler_bins)) ** 2
            energy[0] = np.inf
        profiles = (tones * self._range_weights(valid, tones)) @ self.range_matrices[0]
        if not zero_doppler_filter:
            # Keep the full matched filter for stationary echoes. Adaptive
            # spectral notches create range sidelobes around strong walls.
            profiles += (stationary @ self.range_matrices[0])[..., None, :]
        profiles *= weight[:, None]
        return profiles, energy

    def _doppler(self, profiles, energy):
        power = abs(fft.fft(np.ascontiguousarray(profiles.T), n=self.doppler_bins, axis=-1)) ** 2
        power /= energy
        power[self.ranges < self.blind_range] = 0
        return power

    def _window_maps(self, valid, tones, zero_doppler_filter):
        profiles, energy = self._profiles(valid, tones, zero_doppler_filter)
        # Sum coherently at boresight before the Doppler FFT. For each
        # range estimate azimuth at the strongest velocity in this beam.
        # This avoids maximizing over unrelated noise at every angle.
        rd = self._doppler(profiles.mean(axis=0), energy)
        peaks = rd.argmax(axis=1)
        phases = self.doppler_phases[np.outer(np.arange(self.history), peaks) % self.doppler_bins]
        paths = np.einsum("ptr,tr->pr", profiles, phases)
        columns = np.zeros((len(self.ranges), self.aperture_shape[1]), np.complex64)
        np.add.at(columns.T, self.aperture_x, paths / self.receiver_count)
        ra = abs(fft.fft(columns, n=len(self.angles), axis=1)) ** 2
        ra /= energy[peaks, None]
        ra[self.ranges < self.blind_range] = 0
        return np.fft.fftshift(rd, axes=1), np.fft.fftshift(ra, axes=1)


class AzimuthSweep:
    """One coherent burst per direction, timed entirely by the array clock."""

    def __init__(self, processor, step, limit=60):
        self.p = p = processor
        self.angles = np.arange(-limit, limit + 1, step)
        self.weights = steering_vector(p.virtual_positions, p.frequency, np.sin(np.deg2rad(self.angles)), 0).T.astype(np.complex64)
        self.weights /= p.receiver_count
        # Steering timestamps use the DAC clock for every RX sample rate
        # and pulse repetition period.
        self.chunk_samples = SAMPLES * p.sampling.sample_step
        self.window_samples = p.interval_chunks * self.chunk_samples
        self.dwell_samples = (p.history + 2) * self.window_samples
        self.burst = np.zeros((p.history, p.masks[0].sum()), np.complex64)
        self.valid = np.zeros(p.history, bool)
        self.empty = np.full((len(p.ranges), p.doppler_bins), -200.0, np.float32)
        self.doppler = (self.empty,) * len(self.angles)
        # The polar plot samples uniform sin(azimuth). Paint only the
        # measured sector and keep each bin centred on its actual pointing.
        azimuth = np.rad2deg(np.arcsin(np.arange(-256, 256) / 256))
        self.sector = abs(azimuth) <= limit
        position = (azimuth[self.sector] + limit) / step
        self.left = np.floor(position).astype(int)
        self.right = np.minimum(self.left + 1, len(self.angles) - 1)
        self.fraction = (position - self.left).astype(np.float32)
        self.peaks = np.full((len(self.angles), len(p.ranges)), -200.0, np.float32)
        self.polar = np.full((len(p.ranges), len(azimuth)), -200.0, np.float32)
        self.number = -1
        self.angle = None
        self.filter_enabled = None

    def start(self, sample):
        self.start_sample = sample
        self.chunk = sample // self.chunk_samples

    def push(self, index, channels, zero_doppler_filter):
        # Extend the 32-bit accumulation counter near the last known
        # position. Packet arrival order cannot advance the scan cursor.
        half = COUNTER_MODULUS // 2
        chunk = self.chunk + ((index - self.chunk + half) % COUNTER_MODULUS - half)
        self.chunk = max(self.chunk, chunk)
        elapsed = chunk * self.chunk_samples - self.start_sample
        # The TX start need not align with an accumulation boundary.
        # Leave at least half a window on both sides of each switch.
        number, offset = divmod(elapsed - self.window_samples // 2, self.dwell_samples)
        if number < 0 or number < self.number:
            return None
        result = None
        if self.filter_enabled != zero_doppler_filter:
            self.doppler = (self.empty,) * len(self.angles)
            self.peaks.fill(-200)
            self.filter_enabled = zero_doppler_filter
        if number != self.number:
            if self.number >= 0:
                result = self._finish(number)
            self.number = number
            self.valid.fill(False)
        slot = offset // self.window_samples
        if slot < self.p.history:
            self.burst[slot] = self.weights[number % len(self.angles)] @ channels[:, self.p.masks[0]]
            self.valid[slot] = True
        return result

    def _finish(self, next_number):
        p = self.p
        beam = self.number % len(self.angles)
        skipped = next_number - self.number - 1
        p.missing += p.history * (1 + skipped) - int(self.valid.sum())
        # Replace one map at a time. The GUI can safely inspect the
        # previous tuple while the next burst is being processed.
        maps = list(self.doppler)
        if self.valid.mean() >= 0.8 and skipped < len(maps):
            profiles, energy = p._profiles(self.valid, self.burst, self.filter_enabled)
            power = np.fft.fftshift(p._doppler(profiles, energy), axes=1)
            reference = p.background_power(power)
            maps[beam] = 10 * np.log10(np.maximum(power[:, ::-1] / reference, 1e-20))
            self.angle = int(self.angles[beam])
        else:
            maps[beam] = self.empty
            self.angle = None

        # Erase skipped pointings instead of leaving old echoes.
        for n in range(self.number, min(next_number, self.number + len(maps))):
            i = n % len(maps)
            if i != beam:
                maps[i] = self.empty
            self.peaks[i] = maps[i].max(axis=1)

        # Smooth only the displayed profile between two measured directions.
        # Leave missing sectors dark and keep the cursor on actual data.
        left, right = self.peaks[self.left], self.peaks[self.right]
        fraction = self.fraction[:, None]
        blend = left + fraction * (right - left)
        nearest = np.where(fraction < 0.5, left, right)
        self.polar[:, self.sector] = np.where((left > -200) & (right > -200), blend, nearest).T

        rd = self.empty.copy()
        for values in maps:
            if values is not self.empty:
                np.maximum(rd, values, out=rd)
        self.doppler = tuple(maps)
        return rd, self.polar

    def inspect(self, polar, distance, coordinate, velocity_width=0):
        """Look up the third coordinate of a point in either projection."""
        p = self.p
        if not p.blind_range <= distance <= p.ranges[-1]:
            return {}
        maps = self.doppler
        r = round(distance / p.ranges[-1] * (len(p.ranges) - 1))
        velocities = p.velocities[::-1]
        if polar:
            if abs(coordinate) > self.angles[-1]:
                return {}
            beam = np.argmin(abs(self.angles - coordinate))
            d = maps[beam][r].argmax()
        else:
            # Match the shader when several velocity bins share one pixel.
            lo, hi = np.searchsorted(velocities, [coordinate - velocity_width / 2, coordinate + velocity_width / 2])
            if hi <= lo:
                lo = np.argmin(abs(velocities - coordinate))
                hi = lo + 1
            powers = np.stack([values[r, lo:hi] for values in maps])
            beam, offset = np.unravel_index(powers.argmax(), powers.shape)
            d = lo + offset
        level = maps[beam][r, d]
        if level <= -200:
            return {}
        return dict(distance=float(p.ranges[r]), velocity=float(velocities[d]), angle=int(self.angles[beam]), level=float(level))
