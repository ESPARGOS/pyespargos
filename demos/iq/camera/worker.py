"""Persistent camera DSP, isolated from packet acquisition and Qt's interpreter.

The process boundary carries only arrays and plain configuration. There are no
board connections, Qt objects or callbacks in the processor's state.
"""

import time
import numpy as np
from espargos import CHUNK_SAMPLES
from demos.iq.camera.processing import SPATIAL_BANDWIDTH_HZ, NoiseFloor, covariance_bands, channelize, direction_grid, locate, flash_image, resolved_signal_covariance, spatial_noise_power
from demos.iq.common.iq_waterfall import power_db_row


def render_bands(bands, covariances, segments, shape, frequencies, min_bins, beamformer, visualization, squared_powers, cells=None):
    """Estimate directions per band after integrating the entire capture backlog."""
    image = strongest = None
    mode = visualization["display_mode"]
    render_roots = beamformer["type"] == "MUSIC" and mode == "flashes"
    # Apply the optional contiguous bandwidth requirement to fitted directions.
    contributions = []
    total_power = np.trace(covariances, axis1=-2, axis2=-1).real
    # Plane-wave fit cannot exceed the largest eigenvalue divided by trace.
    # After averaging, skip direction solves that cannot pass the display cutoff.
    possible = total_power > 0
    if beamformer["min_purity"] > 0:
        possible &= np.linalg.eigvalsh(covariances)[:, -1] >= beamformer["min_purity"] * total_power
    for index in np.flatnonzero(total_power > 0 if squared_powers.size else possible):
        first, stop = bands[index]
        covariance = covariances[index]
        snapshots = segments * (stop - first)
        if snapshots < 2:
            continue
        frequency = (frequencies[first] + frequencies[stop - 1]) / 2
        grid = direction_grid(*shape, frequency, beamformer["resolution_azimuth"], beamformer["resolution_elevation"])
        options = dict(cells=cells, snapshots=snapshots, dynamic_range_db=beamformer.get("source_dynamic_range_db", 12.0), marker_width_deg=visualization["flash_width_deg"] if render_roots else None)
        power = total_power[index] / (len(covariance) * snapshots)
        signal_power = power
        purity = 0.0
        if possible[index]:
            spectrum, purity = locate(covariance, grid, beamformer["type"], **options)
        if purity <= 0 or purity < beamformer["min_purity"]:
            if not squared_powers.size:
                continue
            # Uneven power across time or frequency reduces the independent
            # evidence. Adjacent Hann-windowed bins also share noise.
            effective = total_power[index] ** 2 / max(squared_powers[index], 1e-300) / min(2, stop - first)
            resolved = resolved_signal_covariance(covariance, effective, len(bands))
            if resolved is None:
                continue
            signal, rank = resolved
            spectrum, purity = locate(signal, grid, beamformer["type"], source_count=rank, **options)
            if purity <= 0 or purity < beamformer["min_purity"]:
                continue
            signal_power = signal.trace().real / (len(signal) * snapshots)
        if not np.any(spectrum):
            continue
        if mode in ("flashes", "azimuth") and not render_roots:
            spectrum = flash_image(spectrum, visualization["flash_width_deg"], azimuth_only=mode == "azimuth", array_rows=shape[0])
        weight = signal_power * purity**2 * (stop - first)
        if not contributions or contributions[-1][-1][1] != first:
            contributions.append([])
        contributions[-1].append((first, stop, weight * spectrum, (weight, power, frequencies[first] / 1e6, frequencies[stop - 1] / 1e6, purity)))
    for group in contributions:
        if group[-1][1] - group[0][0] < min_bins:
            continue
        for _, _, contribution, stats in group:
            if image is None:
                image = contribution.astype(np.float32)
            else:
                image += contribution
            if strongest is None or stats[0] > strongest[0]:
                strongest = stats
    return image, strongest


class CovarianceBacklog:
    """Keep per-event totals so changing the display window can reuse past captures."""

    def __init__(self):
        self.key = None
        self.events = {}

    def integrate(self, key, event_id, statistics, count, capacity):
        if not 1 <= count <= capacity:
            raise ValueError(f"Beamforming backlog must contain 1 to {capacity} events")
        if key != self.key:
            self.events.clear()
            self.key = key
        if event_id is None:
            return statistics  # A preview must not also count toward the completed capture.

        matrices, rows, powers = statistics
        if event_id in self.events:
            # Chunks of one interval burst share an ID. Weight every FFT row equally.
            previous, previous_rows, previous_powers = self.events[event_id]
            matrices += previous
            rows += previous_rows
            powers += previous_powers
        self.events[event_id] = matrices, rows, powers
        if len(self.events) > capacity:
            del self.events[min(self.events)]

        # Late interval chunks can arrive out of acquisition order.
        newest = sorted(self.events, reverse=True)[:count]
        matrices, rows, powers = self.events[newest[0]]
        if len(newest) == 1:
            return matrices, rows, powers
        matrices = matrices.copy()
        powers = powers.copy()
        for identifier in newest[1:]:
            event_matrices, event_rows, event_powers = self.events[identifier]
            matrices += event_matrices
            rows += event_rows
            powers += event_powers
        return matrices, rows, powers


class CaptureProcessor:
    def __init__(self):
        self.noise_key = None
        self.noise = None
        self.backlog = CovarianceBacklog()

    def process(self, samples, correction, window, shape, center, sample_rate, noise_key, beamformer, visualization, now, backlog_key=None, event_id=None, event_count=1, cells=None):
        started = time.perf_counter()
        bins = samples.shape[-1]
        frequencies = center + np.fft.fftshift(np.fft.fftfreq(bins, d=1 / sample_rate))
        spectra = channelize(samples, window, beamformer["reject_dc"]) * correction
        # Only the automatic hardware signal trigger needs a noise-floor estimate.
        signal_trigger = noise_key[0] == "signal"
        continuous = noise_key[0] == "stream"
        power = np.mean(np.abs(spectra) ** 2, axis=0) if continuous or visualization["waterfall"] or signal_trigger else None
        rows = power_db_row(10 * np.log10(np.maximum(power, 1e-12)), CHUNK_SAMPLES) if visualization["waterfall"] else None
        bins_per_band = max(1, round(SPATIAL_BANDWIDTH_HZ * bins / sample_rate))
        if noise_key != self.noise_key:
            self.noise = NoiseFloor(spectra.shape[0]) if signal_trigger else None
            self.noise_key = noise_key
        if self.noise is not None and self.noise.needs_update(now):
            self.noise.update(power, now, spatial_noise=spatial_noise_power(spectra))
        capacity = {"signal": 16, "stream": 512}.get(noise_key[0], 100)
        allowed = np.ones(bins, dtype=bool)
        if beamformer["reject_dc"]:
            allowed[bins // 2 - 2 : bins // 2 + 3] = False
        if beamformer["band_limit"]:
            allowed &= (frequencies >= beamformer["band_low_mhz"] * 1e6) & (frequencies <= beamformer["band_high_mhz"] * 1e6)
        bands, covariances = covariance_bands(spectra, allowed, bins_per_band)
        squared_powers = np.empty(0)
        if continuous:
            bin_power_squared = np.sum(np.square(power, dtype=np.float64), axis=0) * spectra.shape[0] ** 2
            squared_powers = np.array([bin_power_squared[first:stop].sum() for first, stop in bands])
        segments = spectra.shape[1]
        key = (noise_key, backlog_key, shape, cells, bands, beamformer["reject_dc"])
        covariances, segments, squared_powers = self.backlog.integrate(key, event_id, (covariances, segments, squared_powers), event_count, capacity)
        min_bins = beamformer["min_bandwidth_mhz"] * 1e6 * bins / sample_rate
        image, strongest = render_bands(bands, covariances, segments, shape, frequencies, min_bins, beamformer, visualization, squared_powers, cells)
        return dict(rows=rows, image=image, strongest=strongest, noise=self.noise.power if self.noise is not None else None, span=(frequencies[0] / 1e6, frequencies[-1] / 1e6), dsp_ms=(time.perf_counter() - started) * 1000)


_processor = None


def process_capture(*args):
    initialize_processor()
    return _processor.process(*args)


def initialize_processor():
    """Start the worker during receiver initialization, before captures arrive."""
    global _processor
    if _processor is None:
        _processor = CaptureProcessor()
