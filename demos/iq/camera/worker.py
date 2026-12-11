"""Persistent camera DSP, isolated from packet acquisition and Qt's interpreter.

The process boundary carries only arrays and plain configuration. There are no
board connections, Qt objects or callbacks in the processor's state.
"""

import time
import numpy as np
from espargos import CHUNK_SAMPLES
from espargos.algorithms.beamforming import plane_wave_power_bound, resolved_signal_covariance
from espargos.beamforming import BeamformingHistory, SpatialMeasurement, MeasurementAxes
from demos.iq.camera.processing import SPATIAL_BANDWIDTH_HZ, NoiseFloor, covariance_bands, locate, flash_image, spatial_noise_power, detection_grid
from demos.iq.common.iq_waterfall import power_db_row


def _squared_snapshot_power(spectra, power, bands, covariances):
    """Sum squared snapshot powers, accounting for correlation across FFT bins."""
    bin_power_squared = np.sum(np.square(power, dtype=np.float64), axis=0) * spectra.shape[0] ** 2
    squared_powers = np.array([bin_power_squared[first:stop].sum() for first, stop in bands])
    # Neighboring bins can share much more than the Hann taper, e.g.
    # when one short broadband burst illuminates the entire aperture.
    # Within each tile compare the cross-power of an FFT row to the sum
    # expected if the frequency bins supplied independent observations.
    antennas = np.arange(spectra.shape[0])
    widths = np.array([stop - first for first, stop in bands])
    starts = np.array([first for first, _ in bands])
    # Bands of one width are evaluated together. There are only a few widths.
    for width in np.unique(widths):
        group = np.flatnonzero(widths == width)
        # (band, segment, antenna, bin)
        selected = spectra[:, :, starts[group, None] + np.arange(width)].transpose(2, 1, 0, 3)
        row_covariance = covariances[group][:, None] if selected.shape[1] == 1 else selected @ selected.conj().swapaxes(2, 3)
        pair_power = abs(row_covariance) ** 2
        pair_power[:, :, antennas, antennas] = 0
        individual = abs(selected) ** 2
        independent = np.sum(individual.sum(axis=2) ** 2 - np.square(individual).sum(axis=2), axis=(1, 2), dtype=np.float64)
        correlated = pair_power.sum(axis=(1, 2, 3), dtype=np.float64)
        positive = independent > 0
        squared_powers[group[positive]] *= np.maximum(1, correlated[positive] / (2 * independent[positive]))
    return squared_powers


def _subbands(tiles, covariances):
    """Stagger the frequency bands, splitting at gaps and changes in spatial covariance."""
    trace = covariances.trace(axis1=-2, axis2=-1).real
    normalized = np.divide(covariances, trace[:, None, None], where=trace[:, None, None] > 0, out=np.zeros_like(covariances))
    # For unit-norm antenna fields, the mean projector is the normalized
    # covariance and its mean squared scatter is 1 - ||covariance||².
    # Split if mixing the two means adds more scatter than exists within
    # the tiles. Two distinct pure arrivals should retain their own powers.
    scatter = np.maximum(0, 1 - np.einsum("bij,bij->b", normalized, normalized.conj()).real)
    differences = np.diff(normalized, axis=0)
    between = np.einsum("bij,bij->b", differences, differences.conj()).real / 4
    separate = between > (scatter[:-1] + scatter[1:]) / 2
    start = 0
    for end in range(1, len(tiles) + 1):
        if end < len(tiles) and tiles[end - 1][1] == tiles[end][0] and not separate[end - 1]:
            continue
        if end - start <= 2:
            yield start, end, 1.0
        else:
            # Two half-offset partitions. Every FFT bin has total weight one.
            yield start, start + 1, 0.5
            for i in range(start, end - 1):
                yield i, i + 2, 0.5
            yield end - 1, end, 0.5
        start = end


def render_bands(tiles, covariances, segments, shape, frequencies, min_bins, beamformer, visualization, squared_powers, cells=None):
    """Estimate directions per band after integrating the entire capture backlog."""
    if not tiles:
        return None, None
    method = beamformer["type"]
    multiple = method in ("MUSIC", "Root-MUSIC") and beamformer.get("resolve_multiple_arrivals", True)
    mode = visualization["display_mode"]
    render_roots = method == "Root-MUSIC" and mode == "flashes"
    resolution = beamformer["resolution_azimuth"], beamformer["resolution_elevation"]
    min_purity = beamformer["min_purity"]
    options = dict(cells=cells, min_purity=min_purity, dynamic_range_db=beamformer.get("source_dynamic_range_db", 12.0), marker_width_deg=visualization["flash_width_deg"] if render_roots else None)

    def summed(matrices, start, end):
        return matrices[start] if end == start + 1 else matrices[start:end].sum(axis=0)

    windows = list(_subbands(tiles, covariances))
    matrices = np.stack([summed(covariances, start, end) for start, end, _ in windows])
    totals = matrices.trace(axis1=-2, axis2=-1).real
    possible = totals > 0
    if min_purity > 0:
        possible &= plane_wave_power_bound(matrices, *shape, cells=cells) >= min_purity * totals
    groups = []
    for (start, end, share), covariance, total, direct in zip(windows, matrices, totals, possible):
        first, stop = tiles[start][0], tiles[end - 1][1]
        snapshots = segments * (stop - first)
        if total <= 0 or snapshots < 2:
            continue
        frequency = (frequencies[first] + frequencies[stop - 1]) / 2
        spectrum, purity = None, 0.0
        if direct:
            spectrum, purity = locate(covariance, shape, resolution, frequency, method, snapshots=snapshots, source_count=None if multiple else 1, **options)
        if purity <= 0 or purity < min_purity:
            # A few much louder samples carry less independent evidence.
            # Neighboring frequency bins of the Hann window also share noise.
            fourth = summed(squared_powers, start, end)
            effective = total**2 / max(fourth, 1e-300) / min(2, stop - first)
            steering = detection_grid(*shape, frequency, cells)
            resolved = resolved_signal_covariance(covariance, effective, len(windows), steering=steering)
            if resolved is None:
                continue
            signal, rank = resolved
            spectrum, purity = locate(signal, shape, resolution, frequency, method, snapshots=snapshots, source_count=rank if multiple else 1, **options)
            if purity <= 0 or purity < min_purity:
                continue
        if not np.any(spectrum):
            continue
        # Fitted power already sums over frequency. Only average over time.
        contribution = spectrum * (share / segments)
        weight = float(np.max(contribution))
        power = total / (len(covariance) * snapshots)
        stats = (weight, power, frequencies[first] / 1e6, frequencies[stop - 1] / 1e6, purity)
        if not groups or groups[-1][-1][1] < first:
            groups.append([])
        groups[-1].append((first, stop, contribution, stats))

    image = strongest = None
    for group in groups:
        if group[-1][1] - group[0][0] < min_bins:
            continue
        for _, _, contribution, stats in group:
            if image is None:
                image = contribution.astype(np.float32)
            else:
                image += contribution
            if strongest is None or stats[0] > strongest[0]:
                strongest = stats
    if image is not None and mode in ("azimuth", "flashes") and not render_roots:
        image = flash_image(image, visualization["flash_width_deg"], azimuth_only=mode == "azimuth", array_rows=shape[0])
    return image, strongest


class CaptureProcessor:
    def __init__(self):
        self.noise_key = None
        self.noise = None
        self.backlog = None
        self.axes = None
        self.backlog_key = None

    def process(self, spectra, shape, center, sample_rate, noise_key, beamformer, visualization, now, backlog_key=None, event_id=None, event_count=1, cells=None, part_id=None, render=True):
        started = time.perf_counter()
        bins = spectra.shape[-1]
        frequencies = center + np.fft.fftshift(np.fft.fftfreq(bins, d=1 / sample_rate))
        # Only the automatic hardware signal trigger needs a noise-floor estimate.
        signal_trigger = noise_key[0] == "signal"
        power = np.mean(np.abs(spectra) ** 2, axis=0)
        rows = power_db_row(10 * np.log10(np.maximum(power, 1e-12)), CHUNK_SAMPLES) if visualization["waterfall"] else None
        bins_per_band = max(1, round(SPATIAL_BANDWIDTH_HZ * bins / (2 * sample_rate)))
        if noise_key != self.noise_key:
            self.noise = NoiseFloor(spectra.shape[0]) if signal_trigger else None
            self.noise_key = noise_key
        if self.noise is not None and self.noise.needs_update(now):
            self.noise.update(power, now, spatial_noise=spatial_noise_power(spectra))
        capacity = {"signal": 16, "stream": 512}.get(noise_key[0], 100)
        if not 1 <= event_count <= capacity:
            raise ValueError(f"Beamforming backlog must contain 1 to {capacity} events")
        allowed = np.ones(bins, dtype=bool)
        if beamformer["reject_dc"]:
            allowed[bins // 2 - 2 : bins // 2 + 3] = False
        if beamformer["band_limit"]:
            allowed &= (frequencies >= beamformer["band_low_mhz"] * 1e6) & (frequencies <= beamformer["band_high_mhz"] * 1e6)
        bands, covariances = covariance_bands(spectra, allowed, bins_per_band)
        squared_powers = _squared_snapshot_power(spectra, power, bands, covariances)
        segments = spectra.shape[1]
        key = (noise_key, backlog_key, shape, cells, bands, beamformer["reject_dc"])
        if bands and event_id is not None:
            if key != self.backlog_key:
                self.backlog = BeamformingHistory(capacity)
                antennas = tuple(range(spectra.shape[0])) if cells is None else tuple(cells)
                centers = tuple((frequencies[first] + frequencies[stop - 1]) / 2 for first, stop in bands)
                self.axes = MeasurementAxes(antennas, centers, noise_key)
                self.backlog_key = key
            widths = np.array([stop - first for first, stop in bands])
            estimate = SpatialMeasurement.from_covariance_sums(self.axes, covariances, (segments * widths)[:, None, None], squared_powers)
            if part_id is None:
                self.backlog.put(event_id, estimate, acquired_at=event_id)
            else:
                self.backlog.add_chunk(event_id, part_id, estimate, acquired_at=event_id)
            if not render:
                # The capture joined the backlog. A later capture renders the image.
                return self._result(rows, None, None, frequencies, started)
            estimate = self.backlog.covariance(event_count)
            covariances = estimate.covariance_sums
            segments = int(estimate.sample_counts[0, 0, 0]) // widths[0]
            squared_powers = estimate.squared_power_sum
        min_bins = beamformer["min_bandwidth_mhz"] * 1e6 * bins / sample_rate
        image, strongest = render_bands(bands, covariances, segments, shape, frequencies, min_bins, beamformer, visualization, squared_powers, cells)
        return self._result(rows, image, strongest, frequencies, started)

    def _result(self, rows, image, strongest, frequencies, started):
        return dict(rows=rows, image=image, strongest=strongest, noise=self.noise.power if self.noise is not None else None, span=(frequencies[0] / 1e6, frequencies[-1] / 1e6), dsp_ms=(time.perf_counter() - started) * 1000)


_processor = None


def process_capture(*args):
    initialize_processor()
    return _processor.process(*args)


def process_captures(batch):
    """Process captures in acquisition order in one call."""
    initialize_processor()
    return [_processor.process(*args) for args in batch]


def initialize_processor():
    """Start the worker during receiver initialization, before captures arrive."""
    global _processor
    if _processor is None:
        _processor = CaptureProcessor()
