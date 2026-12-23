"""Pulse compression and coherent integration."""

import math

import numpy as np
from scipy import fft

from espargos.algorithms.beamforming import steering_vector
from espargos.iq.tx.waveforms import NLFM
from demos.iq.radar.processing import C, COUNTER_MODULUS, DOPPLER_OVERSAMPLING, RATE, SAMPLES, RadarProcessor, Sampling

# Half-power edges relative to the chirp. Isolate RX before connecting TX.
RX_LEAD_NS = 650
TX_LEAD_NS = 500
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


def _spur_basis(samples, listen):
    """Find narrow tones coherent across consecutive TX-muted captures."""
    # A clock spur can have any apparent velocity. Use slow time only to
    # find it, then fit its fast-time sinusoid independently on each RX.
    slow = fft.fft(samples, axis=0)
    lengths = listen.sum(axis=1, keepdims=True)
    basis = []
    # Bound both the calibration cost and the number of lost signal dimensions.
    size = 64 * SAMPLES
    for _ in range(6):
        power = np.mean(abs(fft.fft(slow, axis=-1)) ** 2, axis=1)
        floor = np.maximum(np.median(power, axis=0), np.median(power) * 0.1)
        contrast = (power / np.maximum(floor, 1e-20)).max(axis=1)
        peak = contrast.argmax()
        if contrast[peak] < 16:
            break

        # Refine the frequency between FFT bins. Reject broadband bursts
        # unless a single tone explains at least 16% of their energy.
        spectrum = np.sum(abs(fft.fft(slow[peak], n=size, axis=-1)) ** 2, axis=0)
        index = spectrum.argmax()
        if spectrum[index] < 0.16 * lengths.mean() * np.sum(abs(slow[peak]) ** 2):
            slow[peak] = 0
            continue
        tone = np.exp(2j * np.pi * index / size * np.arange(SAMPLES)) * listen
        for other in basis:
            tone -= np.sum(tone * other.conj(), axis=-1, keepdims=True) * other
        norm = np.linalg.norm(tone, axis=-1, keepdims=True)
        if np.any(norm < 0.1 * np.sqrt(lengths)):
            break
        tone = (tone / norm).astype(np.complex64)
        slow -= np.sum(slow * tone.conj(), axis=-1, keepdims=True) * tone
        basis.append(tone)
    return np.stack(basis, axis=1) if basis else None


def _switch_response(mean):
    """Keep the repeatable part of the receiver's recovery after switching."""
    # A decaying exponential has rank one in a matrix of delayed copies.
    # Retain strong components and average the overlapping estimates. Simply
    # subtracting the measured mean would add coherent noise at zero Doppler.
    width = min(32, len(mean) // 3)
    windows = np.lib.stride_tricks.sliding_window_view(mean, width)
    u, s, vh = np.linalg.svd(windows, full_matrices=False)
    keep = s > 1.5 * (1 + np.sqrt(width / len(windows))) * np.median(s)
    filtered = (u[:, keep] * s[keep]) @ vh[keep]
    indices = np.add.outer(np.arange(len(windows)), np.arange(width))
    response = np.zeros_like(mean)
    np.add.at(response, indices, filtered)
    return response / np.bincount(indices.ravel())


class _ReceiverBackground:
    """Receiver-only reference at the current gain, timing and RF input."""

    def __init__(self, iq, listen, period):
        # Exclude intermittent radio traffic without closing gaps in slow time.
        power = np.mean(abs(iq) ** 2, axis=(1, 2))
        good = (power > 0) & (power <= 4 * np.median(power))
        self.tones = None
        self.response = np.zeros_like(iq[0])
        length = int(listen.sum(axis=1).min())
        if good.sum() < len(iq) // 2 or length < 32:
            return

        mean = iq[good].mean(axis=0)
        for row, mask, result in zip(mean, listen, self.response):
            result[mask] = _switch_response(row[mask])

        residual = np.zeros_like(iq)
        residual[good] = iq[good] - mean
        tones = _spur_basis(residual, listen)
        if tones is None:
            return
        # Fit the sinusoids jointly with the unknown 200 ns pattern.
        # Removing the mean of each phase from the design matrix makes
        # the amplitude estimates independent of that pattern.
        mask = listen.reshape(len(listen), 1, -1, period)
        cycles = tones.reshape(*tones.shape[:2], -1, period)
        centered = cycles - mask * cycles.sum(axis=-2, keepdims=True) / mask.sum(axis=-2, keepdims=True)
        design = centered.reshape(tones.shape)
        # Skip tones indistinguishable from the periodic pattern.
        keep = np.all(np.linalg.norm(design, axis=-1) > 0.1, axis=0)
        if not keep.any():
            return
        fit = np.linalg.pinv(design[:, keep], rcond=0.1)
        self.fit = fit.transpose(0, 2, 1).astype(np.complex64)
        self.tones = tones[:, keep]
        self.middle = SAMPLES - length // 2

    def project(self, iq):
        amplitudes = np.einsum("...rs,rks->...rk", iq, self.fit)
        return np.einsum("...rk,rks->...rs", amplitudes, self.tones)


class PulseProcessor(RadarProcessor):
    pulse = True
    background = None
    range_gain = np.ones(1, np.float32)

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
        return Sampling(rate, True, stop, config["short_windows"])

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
            # Leave out ranges that retain less than a quarter of the echo
            # energy. The few remaining samples cannot tell a weak echo
            # from narrowband interference, which then looks like a target.
            usable = norm >= 0.5 * norm.max()
            self.range_gain = np.where(usable, norm.max() / np.maximum(norm, 0.5 * norm.max()), 0).astype(np.float32)
            self.range_matrices[0][:] *= self.range_gain

    def _setup_aperture(self, positions, sample_rate):
        self.tx_indices, self.rx_indices = panel_halves(positions)
        # Keep pulse duty cycle and recovery time in RX samples constant.
        # The transmitter always replays at 80 MSa/s for kit calibration.
        length = self.pulse_samples * self.sampling.sample_step
        self.pulse_ns = length * 1e9 / RATE
        self.period_ns = round(self.tx_samples * 1e9 / RATE)
        edge = self.sampling.rate / 2
        # Constant amplitude uses the full TX power, and the nonlinear sweep
        # keeps range sidelobes low.
        # Each pulse disturbs the receivers for microseconds. That response
        # follows its power and looks like static echoes hundreds of meters
        # away. Unlike an echo, it keeps its sign when the pulse is inverted.
        # The sensors subtract every second pulse, which cancels it.
        self.waveforms = [NLFM(-edge, edge, duration_s=length / RATE, alternate=self.alternating)]
        self.virtual_positions = positions[self.rx_indices].copy()
        self.virtual_positions[:, 1] = 0

    def _setup_filter(self):
        # Suppress the first Doppler sidelobes of stronger moving echoes.
        # A modest taper keeps the peak narrow for short sweep dwells.
        self.slow_window = np.kaiser(self.history, 3.0)
        # DC is already removed in the time domain. Notching a single bin
        # here spreads a strong short echo over the entire range profile.
        self.masks = np.ones_like(self.pilots, dtype=bool)
        pilot = self.pilots[0]
        self.matched = pilot.conj() / np.vdot(pilot, pilot).real
        self._setup_doppler()

    def _setup_doppler(self):
        """Prepare a chirp-z transform with its own Doppler scale per frequency.

        Doppler shift grows with frequency across the chirp, which is how
        motion through range shows up in this domain. Scaling the Doppler
        axis of each frequency by (carrier + offset) / carrier keeps every
        echo in place for the whole window at any velocity.
        """
        bins, history = self.doppler_bins, self.history
        scale = 1 + self.offsets / self.frequency
        t, k = np.arange(history), np.arange(-(bins // 2), bins - bins // 2)
        lags = np.arange(k[0] - history + 1, k[-1] + 1)

        def chirp(n):
            return np.exp(-1j * np.pi / bins * np.outer(n.astype(float) ** 2, scale))

        # FFT over the last axis, where the samples are contiguous.
        self.czt_length = fft.next_fast_len(len(lags))
        self.czt_input = chirp(t).T.astype(np.complex64)
        self.czt_filter = fft.fft(chirp(lags).conj().T, n=self.czt_length, axis=-1).astype(np.complex64)
        center = np.exp(2j * np.pi / bins * (history - 1) / 2 * np.outer(k, scale - 1))
        self.czt_output = (chirp(k) * center).T.astype(np.complex64)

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

    def measure_background(self, captures, correction):
        residual = self._remove_interference(captures, correction)
        return _ReceiverBackground(residual, self._listen, self._pattern_indices.shape[-1])

    def channels(self, iq, correction):
        bg = self.background
        if bg is not None:
            iq = iq - bg.response
            if bg.tones is not None:
                # A strong short echo biases the tone fit, spreading it over
                # all ranges. Refine once with the echo samples excluded.
                iq -= bg.project(iq)
                residual = self._remove_interference(iq, correction)
                level = abs(residual)
                # Blanked samples are zero. Count from the upper end.
                median = np.partition(level, bg.middle, axis=-1)[..., bg.middle, None]
                iq += bg.project(np.where(level > 4 * median, residual, 0))

        iq = self._remove_interference(iq, correction)
        spectrum = fft.fft(iq, axis=-1) * correction
        return (spectrum * self.matched).astype(np.complex64)

    def capture_window(self, zero_doppler_filter=True, full_velocity_range=True):
        window = super().capture_window()
        if window is None:
            return None
        valid, bands = window
        return valid, bands[0], zero_doppler_filter, full_velocity_range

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
        """Weight each frequency on each receiver by its noise power.

        Receivers pick up different interference. Weighting them separately
        keeps a noisy one from raising the floor of the whole beam. The
        weights are real, so they leave the direction of an echo unchanged.
        """
        # Aim for 16 independent pairs. With gaps, also require at least
        # 16 actual adjacent differences before estimating noise power.
        min_pairs = 16
        if valid.sum() < 2 * min_pairs:
            return 1
        # Differences cancel stationary echoes. Ignore gaps and undo the
        # matched filter's spectral shape before comparing noise power.
        pairs = valid[1:] & valid[:-1]
        if pairs.sum() < min_pairs:
            return 1
        changes = np.diff(tones, axis=-2)[..., pairs, :]
        pilot = abs(self.matched[self.masks[0]]) ** 2
        power = np.mean(abs(changes) ** 2, axis=-2, keepdims=True)
        # Bound division near spectral nulls, 60 dB below peak pilot power.
        noise = power / np.maximum(pilot, pilot.max() * 1e-6)
        # The lower quartile stays representative when interference
        # occupies much of one side of the chirp. Count each frequency by
        # its pulse energy. Otherwise the quiet edges of a narrow analog
        # filter set the reference and the center of the pulse loses weight.
        # Do not reward estimates below it, which are mostly chance.
        order = np.argsort(noise, axis=None)
        energy = np.cumsum(np.broadcast_to(pilot, noise.shape).ravel()[order])
        floor = noise.ravel()[order[np.searchsorted(energy, 0.25 * energy[-1])]]
        if floor <= 0:
            return 1
        weights = floor / np.maximum(floor, noise)
        # Keep the response to a delayed copy of the transmitted pulse at
        # unity after averaging over the receivers.
        response = np.mean(weights @ pilot) / pilot.sum()
        return (weights / response).astype(np.float32)

    def _weighted_tones(self, valid, tones, zero_doppler_filter):
        """Apply slow-time and noise weights to a stack of receiver histories."""
        weight = self.slow_window * valid
        weight /= weight.sum()
        energy = np.ones(self.doppler_bins)
        # Keep a single range filter for all velocities. Filtering only
        # moving returns lowers the estimated noise floor relative to DC
        # and makes stationary noise look like a target. With DC visible,
        # keep the full bandwidth to avoid sidelobes around strong walls.
        if zero_doppler_filter:
            stationary = np.einsum("t,...tf->...f", weight, tones)
            tones = (tones - stationary[..., None, :]).astype(np.complex64)
            # Normalize each Doppler template by its remaining energy
            # after subtracting the mean, including near-stationary echoes.
            energy -= abs(fft.fft(weight, n=self.doppler_bins)) ** 2
            energy[0] = np.inf
            tones *= self._range_weights(valid, tones)
        return tones * weight[:, None].astype(np.float32), energy

    def _doppler_spectrum(self, tones):
        """Doppler spectrum of each frequency, following echoes through range.

        An echo at 15 m/s crosses eight range cells in two seconds.
        """
        spectrum = fft.fft(tones.T * self.czt_input, n=self.czt_length, axis=-1)
        spectrum *= self.czt_filter
        spectrum = fft.ifft(spectrum, axis=-1)[:, self.history - 1 : self.history - 1 + self.doppler_bins]
        return fft.ifftshift(spectrum * self.czt_output, axes=1)

    def _range_doppler(self, spectrum, energy):
        """Range-Doppler power of one beam from its Doppler spectrum."""
        # Padding to twice the length gives two range points per sample.
        # Power is independent of the phase ramp left by the frequency shift.
        size = 2 * SAMPLES
        profile = fft.ifft(fft.fftshift(spectrum, axes=0), n=size, axis=0, norm="forward")
        profile = profile[np.arange(len(self.ranges)) % size]
        power = profile.real**2 + profile.imag**2
        power *= self.range_gain[:, None] ** 2
        power /= energy
        power[self.ranges < self.blind_range] = 0
        return power

    def _window_maps(self, valid, tones, zero_doppler_filter, full_velocity_range=True):
        tones, energy = self._weighted_tones(valid, tones, zero_doppler_filter)
        # Sum coherently at boresight before searching for a peak. For each
        # range estimate azimuth at the strongest velocity in this beam.
        # This avoids maximizing over unrelated noise at every angle.
        spectra = np.stack([self._doppler_spectrum(path) for path in tones])
        rd = self._range_doppler(spectra.mean(axis=0), energy)
        # Select only visible velocities, retaining the full spectrum for
        # the noise estimate. The bins are in native FFT order here.
        if full_velocity_range:
            peaks = rd.argmax(axis=1)
        else:
            visible = np.fft.ifftshift(self.walking_bins)
            peaks = np.where(visible, rd, -1).argmax(axis=1)
        paths = np.einsum("pfr,fr->pr", spectra[:, :, peaks], self.range_matrices[0])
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
        # Steering timestamps use the DAC clock for every RX sample rate
        # and pulse repetition period.
        self.chunk_samples = SAMPLES * p.sampling.sample_step
        self.window_samples = p.interval_chunks * self.chunk_samples
        self.dwell_samples = (p.history + 2) * self.window_samples
        # Keep the receivers apart until their noise is known.
        self.burst = np.zeros((p.receiver_count, p.history, p.masks[0].sum()), np.complex64)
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
        self.view = None

    def start(self, sample):
        self.start_sample = sample
        self.chunk = sample // self.chunk_samples

    def push(self, index, channels, zero_doppler_filter, full_velocity_range=True):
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
        if self.view != (zero_doppler_filter, full_velocity_range):
            self.doppler = (self.empty,) * len(self.angles)
            self.peaks.fill(-200)
            self.view = zero_doppler_filter, full_velocity_range
        if number != self.number:
            if self.number >= 0:
                result = self._finish(number)
            self.number = number
            self.valid.fill(False)
        slot = offset // self.window_samples
        if slot < self.p.history:
            self.burst[:, slot] = self.weights[number % len(self.angles), :, None] * channels[:, self.p.masks[0]]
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
            zero_doppler_filter, full_velocity_range = self.view
            tones, energy = p._weighted_tones(self.valid, self.burst, zero_doppler_filter)
            power = np.fft.fftshift(p._range_doppler(p._doppler_spectrum(tones.mean(axis=0)), energy), axes=1)
            reference = p.background_power(power)
            maps[beam] = 10 * np.log10(np.maximum(power[:, ::-1] / reference, 1e-20))
            if not full_velocity_range:
                maps[beam][:, ~p.walking_bins[::-1]] = -200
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
