"""Interleaved OFDM waveforms and MIMO clutter rejection."""

from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor
import os
import numpy as np
from scipy import fft
from scipy.signal import resample
from espargos.iq.tx.waveforms import IQSamples
from demos.iq.radar.processing import (
    C,
    DOPPLER_WINDOWS,
    COUNTER_MODULUS,
    DOPPLER_OVERSAMPLING,
    EDGE_BINS,
    INTERVAL,
    RATE,
    SAMPLES,
    SAMPLE_RATES,
    RadarProcessor,
    Sampling,
    render_maps,
)


def corner_transmitters(positions):
    """Select opposite corners of the antenna grid."""
    positions = np.asarray(positions)
    if positions.ndim != 2 or positions.shape[1] != 2 or len(positions) < 3 or not np.all(np.isfinite(positions)):
        raise ValueError("Radar needs at least three antenna positions")

    order = np.lexsort((positions[:, 0], positions[:, 1]))
    return np.array([order[-1], order[0]])


@lru_cache(maxsize=len(SAMPLE_RATES))
def pilots(sample_rate=RATE):
    """Band-limited pilots whose period divides one 256-sample RX capture.

    At 8/4 MSa/s only every fifth RX bin fits the firmware's power-of-two
    replay buffers. Generate that common period, then repeat it exactly.
    """
    sampling = Sampling(sample_rate)
    period, stride = sampling.pilot_period, sampling.bin_stride
    edge = (SAMPLES // 2 - EDGE_BINS) // stride
    bins = np.arange(-edge, edge + 1)
    # Optimize on a finer time grid to catch peaks between DAC samples.
    # All supported replay periods divide this grid.
    grid = 8 * SAMPLES
    result = []
    for parity in range(2):
        active = bins[bins % 2 == parity]
        magnitude = 1 + 0.5 * (2 * active * stride / SAMPLES) ** 2
        # The receiver rejects DC. Keep its slot in the phase calculation
        # so the frequency spacing across the gap stays correct.
        magnitude[active == 0] = 0

        # Schroeder phases spread the tone energy over one period. The
        # phase increment between tones follows the power up to that tone.
        power = magnitude**2
        increments = np.cumsum(power) - power
        phase = 2 * np.pi * np.cumsum(increments) / power.sum()
        spectrum = np.zeros(grid, complex)
        spectrum[active] = magnitude * np.exp(1j * phase)

        # Alternate peak limiting and restoring the desired tone amplitudes.
        # Parseval gives the same RMS on every iteration.
        limit = 1.1 * np.sqrt(power.sum()) / grid
        for _ in range(256):
            samples = np.fft.ifft(spectrum)
            clipped = samples * np.minimum(1, limit / np.maximum(abs(samples), 1e-20))
            spectrum[active] = magnitude * np.exp(1j * np.angle(np.fft.fft(clipped)[active]))

        samples = np.fft.ifft(spectrum)[:: grid // period]
        # Both envelopes repeat twice per period. Stagger them so that the
        # strongest parts of the two filtered signals arrive at different times.
        if parity:
            samples = np.roll(samples, period // 4)
        result.append(IQSamples(np.tile(samples / np.max(abs(samples)), sampling.tx_samples // period)))
    return result


class MIMOProcessor(RadarProcessor):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Translating a row changes its beam phase but preserves its power.
        # Batch rows of equal width so the lag sums skip unused aperture cells.
        rows_by_width = {}
        for row in np.unique(self.aperture_y):
            ids = np.flatnonzero(self.aperture_y == row)
            x = self.aperture_x[ids]
            x = x - x.min()
            rows_by_width.setdefault(int(x.max() + 1), []).append((x, ids))
        self.row_groups = []
        for width, rows in rows_by_width.items():
            x = np.concatenate([cols for cols, _ in rows])
            y = np.repeat(np.arange(len(rows)), [len(ids) for _, ids in rows])
            ids = np.concatenate([ids for _, ids in rows])
            self.row_groups.append(((width, len(rows)), (x, y), ids))
        self.has_coincident_paths = len(np.unique(np.column_stack((self.aperture_x, self.aperture_y)), axis=0)) < self.path_count

    def _setup_aperture(self, positions, sample_rate):
        self.tx_indices = corner_transmitters(positions)
        self.rx_indices = np.array([i for i in range(len(positions)) if i not in self.tx_indices])
        self.waveforms = pilots(sample_rate)
        self.virtual_positions = (positions[self.tx_indices, None, :] + positions[None, self.rx_indices, :]).reshape(-1, 2)

    def _setup_filter(self):
        sample_rate, history = self.sample_rate, self.history
        self.slow_time = np.linspace(-1, 1, history)
        # The modest taper of the pulse radar, about 1 dB more sensitive than Hann.
        self.slow_window = np.kaiser(history, 3.0)
        # Low far sidelobes keep echoes out of the leakage noise estimate.
        self.leakage_window = np.hanning(history)
        self.clutter_basis = np.polynomial.polynomial.polyvander(self.slow_time, 2)
        self._complete_window_terms = self._slow_time_terms(self.slow_window)

        bins = np.rint(self.offsets / (sample_rate / SAMPLES)).astype(int)
        stride = self.sampling.bin_stride
        n = len(self.waveforms)
        self.masks = np.stack([(bins % stride == 0) & ((bins // stride) % n == i) for i in range(n)])
        self.masks[:, abs(bins) > SAMPLES // 2 - EDGE_BINS] = False

        # Discard DC: receiver offset drift would appear at every range.
        self.masks[:, 0] = False
        self.channel_weights = np.zeros_like(self.pilots, dtype=np.complex64)
        for t, mask in enumerate(self.masks):
            pilot = self.pilots[t, mask]
            # Estimate the channel, including removal of the pilot envelope.
            # The clutter and range templates model a flat transmitted spectrum.
            self.channel_weights[t, mask] = ((SAMPLES / 2) / np.count_nonzero(mask)) / pilot

    def set_range_response(self, reference):
        """Compensate smooth band-edge rolloff, with at most 3.5 dB boost."""
        mask = np.repeat(self.masks, self.receiver_count, axis=0)
        amplitude = np.sqrt(np.sum(abs(reference) ** 2, axis=0) / np.maximum(mask.sum(axis=0), 1))
        order = np.fft.fftshift(np.arange(SAMPLES))
        valid = mask.any(axis=0)[order]
        bins = np.arange(SAMPLES)
        amplitude = np.interp(bins, bins[valid], amplitude[order][valid])

        # Smooth over one eighth of the receive band to avoid boosting narrow multipath nulls.
        amplitude = np.convolve(np.pad(amplitude, 16, mode="edge"), np.ones(33) / 33, mode="valid")
        peak = amplitude.max()
        self.range_weights = np.fft.ifftshift(np.clip(peak / np.maximum(amplitude, 1e-20), 1, 1.5))

    def channels(self, iq, correction):
        spectrum = fft.fft(iq, axis=-1) * correction
        result = np.empty((len(self.waveforms), self.receiver_count, SAMPLES), np.complex64)
        np.multiply(spectrum[None], self.channel_weights[:, None], out=result)
        return result.reshape(self.path_count, SAMPLES)

    def _slow_time_terms(self, weight):
        """Clutter fit and Doppler normalization for one capture-coverage mask."""
        basis = self.clutter_basis
        weighted_basis = basis.T * weight
        gram = weighted_basis @ basis
        fit = np.linalg.solve(gram, weighted_basis)
        # Each unit-amplitude Doppler tone has total weighted power one.
        # Subtract its projection onto the polynomial clutter basis. The FFT
        # evaluates the three fit coefficients for every tone simultaneously.
        coefficients = fft.fft(fit, n=self.doppler_bins, axis=-1)
        projected_energy = (coefficients.conj() * (gram @ coefficients)).sum(axis=0).real
        response = 1 - projected_energy / weight.sum()
        scale = np.divide(1, response, out=np.zeros_like(response), where=response > 1e-6)
        return fit, scale

    def _window_maps(self, valid, bands):
        weight = self.slow_window * valid
        # The usual complete window has fixed terms. Missing captures need a
        # fresh fit and normalization, without changing the cached full window.
        fit, doppler_scale = self._complete_window_terms if valid.all() else self._slow_time_terms(weight)
        # The two pilot bands and the disjoint range blocks are independent.
        # Bound parallelism so live IQ reception still gets CPU time.
        with ThreadPoolExecutor(max_workers=min(3, os.cpu_count() or 1)) as workers:
            jobs = [workers.submit(self._range_profile, tx, tones, weight, fit) for tx, tones in enumerate(bands)]
            profiles, energies, clutter_weights = zip(*(job.result() for job in jobs))
            self._clutter_weights = np.concatenate(clutter_weights)
            doppler = self._doppler(np.concatenate(profiles), np.concatenate(energies), weight)
            return self._display_power(doppler, doppler_scale, workers)

    def _doppler(self, profiles, energy, weight):
        # Match the range template normalization to the filtered signal, using
        # one power normalization per virtual row to preserve its beam shape.
        template_energy = np.repeat(self.masks @ self.range_weights, self.receiver_count)
        row_total = np.bincount(self.aperture_y, weights=template_energy, minlength=self.aperture_shape[0])
        row_energy = np.zeros((len(row_total), len(self.ranges)))
        np.add.at(row_energy, self.aperture_y, energy * template_energy[:, None])
        path_scale = np.sqrt(row_total[self.aperture_y, None] / row_energy[self.aperture_y])
        # Interpolation at the clutter notch needs a double-precision Doppler FFT.
        windowed = np.ascontiguousarray(profiles.transpose(0, 2, 1), dtype=np.complex128)
        windowed *= weight / weight.sum()
        windowed *= path_scale[:, :, None]
        return fft.fft(windowed, n=self.processing_doppler_bins, axis=-1).transpose(2, 0, 1)

    def _range_profile(self, tx, tones, weight, fit):
        """Filter one transmitter's active tones and match them to range templates."""
        mask, matrix = self.masks[tx], self.range_matrices[tx]
        band = np.sqrt(self.range_weights[mask])
        # Subtract the stationary return in double precision before casting
        # the much smaller residual. Split the band weighting around whitening.
        reference = np.einsum("t,ptf->pf", weight / weight.sum(), tones)
        data = (tones - reference[:, None]).astype(np.complex64)
        data *= band
        reference *= band
        basis, alpha = self._suppress_leakage(data, reference, self.offsets[mask], weight)
        data *= band
        # Reject the remaining smooth slow-time drift before matching ranges.
        data -= self.clutter_basis.astype(np.float32) @ (fit.astype(np.float32) @ data)

        projection = (basis * band) @ matrix
        energy = 1 - np.sum(alpha[..., None] * abs(projection) ** 2, axis=1) / self.range_weights[mask].sum()
        return data @ matrix, energy, alpha

    def _suppress_leakage(self, data, reference, offsets, weight):
        """Suppress fluctuations parallel to the stationary return and its delay derivative."""
        q0 = reference / np.maximum(np.linalg.norm(reference, axis=-1, keepdims=True), 1e-20)
        q1 = q0 * (offsets / self.sample_rate)
        q1 -= q0 * np.sum(q1 * q0.conj(), axis=-1, keepdims=True)
        q1 /= np.maximum(np.linalg.norm(q1, axis=-1, keepdims=True), 1e-20)
        basis = np.stack((q0, q1), axis=1).astype(np.complex64)
        coefficients = data @ basis.conj().transpose(0, 2, 1)

        # A hardware clock shift has an imaginary slope. Moving echoes rotate
        # through both quadratures. Regress out jitter only if it dominates by 10 dB.
        slope = coefficients[..., 1]
        delay = slope.imag
        power = np.einsum("pt,t,pt->p", delay, weight, delay)
        quadrature_power = np.einsum("pt,t,pt->p", slope.real, weight, slope.real)
        confidence = np.clip(1 - 10 * quadrature_power / np.maximum(power, 1e-30), 0, 1)
        if confidence.any():
            drift_fit = np.einsum("t,pt,ptk->pk", weight, delay, coefficients)
            drift_fit *= (confidence / np.maximum(power, 1e-30))[:, None]
            drift = (delay[..., None] * drift_fit[:, None]).astype(np.complex64)
            data -= drift @ basis
            coefficients -= drift

        # A fixed basis commutes with the temporal FFT. Transform the two
        # coefficients directly instead of projecting every Doppler bin again.
        outer = abs(np.fft.fftfreq(self.history, self.dt) * C / (2 * self.frequency)) > 2.5
        taper = self.leakage_window * (weight > 0)
        taper = (taper / np.linalg.norm(taper)).astype(np.float32)[None, :, None]
        spectrum = fft.fft(data * taper, axis=1)[:, outer]
        projected = fft.fft(coefficients * taper, axis=1)[:, outer]
        projected_power = abs(projected) ** 2
        variance = np.median(projected_power, axis=1) / np.log(2)
        residual_power = np.sum(abs(spectrum) ** 2, axis=-1) - projected_power.sum(axis=-1)
        white_noise = np.median(residual_power, axis=1) / (len(offsets) - 2)
        # Bound suppression to 40 dB and keep a relative floor for quiet inputs.
        floor = np.maximum(white_noise, 1e-10 * np.sum(abs(reference) ** 2, axis=-1))
        alpha = np.clip(1 - floor[:, None] / np.maximum(variance, 1e-30), 0, 0.9999)
        data -= (coefficients * alpha.astype(np.float32)[:, None]) @ basis
        return basis, alpha

    def _display_power(self, doppler, doppler_scale, workers):
        rd = np.empty((len(self.ranges), self.doppler_bins), np.float32)
        ra = np.empty((len(self.ranges), len(self.angles)), np.float32)
        scale = doppler_scale / self.path_count**2
        # The visible angles straddle the wrap in the unshifted FFT.
        positive_end = self.visible_beams.stop - len(self.angles) // 2
        negative_start = self.visible_beams.start + len(self.angles) // 2

        # Eight ranges at the default integration time, fewer for longer FFTs
        # so each thread's beamspace cube still fits in cache.
        cells_per_block = 8 * DOPPLER_WINDOWS * DOPPLER_OVERSAMPLING
        block_size = max(2, min(16, cells_per_block // self.doppler_bins))

        def render_block(start):
            ranges = slice(start, start + block_size)
            block = doppler[:, :, ranges].transpose(0, 2, 1)
            power = self._beam_power(block, self.doppler_bins, scale)
            rd[ranges] = np.maximum(power[..., :positive_end].max(axis=-1), power[..., negative_start:].max(axis=-1)).T
            ra[ranges] = power.max(axis=0)

        list(workers.map(render_block, range(0, len(self.ranges), block_size)))
        return np.fft.fftshift(rd, axes=1), np.fft.fftshift(ra, axes=1)

    def _beam_power(self, block, doppler_bins=None, scale=None):
        # Correlate antennas within each row, then add row powers.
        # Interpolation near the clutter notch subtracts nearly equal terms.
        # Double precision keeps normalization from magnifying roundoff there.
        n_doppler, n_range, _ = block.shape
        paths = block.transpose(2, 1, 0)
        correlations = np.zeros((self.aperture_shape[1], n_range, n_doppler), np.complex128)
        for shape, cells, path_ids in self.row_groups:
            width = shape[0]
            grid = np.zeros((*shape, n_range, n_doppler), np.complex128)
            if self.has_coincident_paths:
                np.add.at(grid, cells, paths[path_ids])
            else:
                grid[cells] = paths[path_ids]
            conjugate = grid.conj()
            for lag in range(width):
                correlations[lag] += np.einsum("xyrd,xyrd->rd", grid[lag:], conjugate[: width - lag])

        # N captures have correlation lags from -(N-1) to N-1. The 2N
        # Doppler grid retains all of them, so interpolate before the angle FFT.
        if doppler_bins is not None and doppler_bins != n_doppler:
            correlations = resample(correlations, doppler_bins, axis=-1)
        if scale is not None:
            correlations *= scale
        angular = np.ascontiguousarray(correlations.transpose(2, 1, 0), dtype=np.complex64)
        return np.maximum(fft.hfft(angular, n=self.spatial_fft_shape[1], axis=-1), 0)
