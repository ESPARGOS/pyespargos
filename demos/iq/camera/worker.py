"""Persistent camera DSP, isolated from packet acquisition and Qt's interpreter.

The process boundary carries only arrays and plain configuration. There are no
board connections, Qt objects or callbacks in the processor's state.
"""

from functools import reduce
import time
import numpy as np
from demos.iq.camera.processing import SPATIAL_BANDWIDTH_HZ, FrequencyBand, NoiseFloor, combine_emissions, channelize, detect_emissions, direction_grid, locate, flash_image, spatial_noise_power
from demos.iq.common.iq_waterfall import power_db_row


def render_emissions(emissions, bins_per_band, segments, shape, frequencies, min_bins, beamformer, visualization):
    """Sum direction maps across frequency within each emission."""
    image = strongest = None
    mode = visualization["display_mode"]
    render_roots = beamformer["type"] == "MUSIC" and mode == "flashes"
    for bands in emissions:
        first, last = bands[0].first_bin, bands[-1].last_bin
        width = last - first + 1
        if width < min_bins:
            continue
        # A narrow signal straddling a subband edge still gets a single estimate.
        if len(bands) > 1 and width <= bins_per_band:
            bands = [reduce(FrequencyBand.merged, bands)]
        result = None
        for band in bands:
            if band.snapshots < 2:
                continue
            frequency = (frequencies[band.first_bin] + frequencies[band.last_bin]) / 2
            grid = direction_grid(*shape, frequency, beamformer["resolution_azimuth"], beamformer["resolution_elevation"])
            spectrum, purity = locate(band.covariance, grid, beamformer["type"], snapshots=band.snapshots, dynamic_range_db=beamformer.get("source_dynamic_range_db", 12.0), marker_width_deg=visualization["flash_width_deg"] if render_roots else None)
            if purity < beamformer["min_purity"]:
                continue
            if mode in ("flashes", "azimuth") and not render_roots:
                spectrum = flash_image(spectrum, visualization["flash_width_deg"], azimuth_only=mode == "azimuth", array_rows=shape[0])
            # Compare received energy per time segment across the entire capture.
            # A brief spectral peak should not outweigh a sustained wideband signal.
            weight = band.power * purity**2 * band.snapshots / segments
            contribution = np.asarray(weight * spectrum, dtype=np.float32)
            if result is None:
                result = contribution
            else:
                result += contribution
            if strongest is None or weight > strongest[0]:
                strongest = (weight, band.power, frequencies[band.first_bin] / 1e6, frequencies[band.last_bin] / 1e6, purity)
        if result is not None:
            if image is None:
                image = result
            else:
                np.maximum(image, result, out=image)
    return image, strongest


class CaptureProcessor:
    def __init__(self):
        self.noise_key = None
        self.noise = None
        self.backlog_key = None
        self.events = {}

    def process(self, samples, correction, window, shape, center, sample_rate, noise_key, beamformer, visualization, now, backlog_key=None, event_id=None, event_count=1):
        started = time.perf_counter()
        bins = samples.shape[-1]
        frequencies = center + np.fft.fftshift(np.fft.fftfreq(bins, d=1 / sample_rate))
        spectra = channelize(samples, window, beamformer["reject_dc"]) * correction
        power = np.mean(np.abs(spectra) ** 2, axis=0)
        rows = power_db_row(10 * np.log10(np.maximum(power, 1e-12)), bins) if visualization["waterfall"] else None
        bins_per_band = max(1, round(SPATIAL_BANDWIDTH_HZ * bins / sample_rate))
        image = strongest = None
        if noise_key != self.noise_key:
            self.noise = NoiseFloor(spectra.shape[0])
            self.noise_key = noise_key
        if self.noise.needs_update(now):
            self.noise.update(power, now, spatial_noise=spatial_noise_power(spectra))
        if not 1 <= event_count <= 100:
            raise ValueError("Beamforming backlog must contain 1 to 100 events")
        key = (noise_key, backlog_key, event_count)
        if key != self.backlog_key:
            self.events.clear()
            self.backlog_key = key
        if self.noise.power is not None:
            segments = spectra.shape[1]
            min_bins = beamformer["min_bandwidth_mhz"] * 1e6 * bins / sample_rate
            allowed = np.ones(bins, dtype=bool)
            if beamformer["reject_dc"]:
                allowed[bins // 2 - 2 : bins // 2 + 3] = False
            if beamformer["band_limit"]:
                allowed &= (frequencies >= beamformer["band_low_mhz"] * 1e6) & (frequencies <= beamformer["band_high_mhz"] * 1e6)
            emissions = detect_emissions(spectra, self.noise.power, beamformer["threshold_db"], allowed, power=power, bins_per_band=bins_per_band, min_cells=1 if event_id is not None else 2)
            if event_id is not None:
                # Interval chunks from one hardware burst share an ID. A complete
                # signal capture arrives in one call. Keep only the covariance
                # and occupied bins, so long captures do not retain raw spectra.
                new_bands = [band for emission in emissions for band in emission]
                if event_id in self.events:
                    previous, previous_segments = self.events[event_id]
                    new_bands = [band for group in combine_emissions(previous + new_bands, bins_per_band) for band in group]
                    segments += previous_segments
                self.events[event_id] = (new_bands, segments)
                if len(self.events) > event_count:
                    del self.events[min(self.events)]
                segments = sum(length for _, length in self.events.values())
                emissions = combine_emissions((band for event, _ in self.events.values() for band in event), bins_per_band)
            image, strongest = render_emissions(emissions, bins_per_band, segments, shape, frequencies, min_bins, beamformer, visualization)
        return dict(rows=rows, image=image, strongest=strongest, noise=self.noise.power, span=(frequencies[0] / 1e6, frequencies[-1] / 1e6), dsp_ms=(time.perf_counter() - started) * 1000)


_processor = None


def process_capture(*args):
    global _processor
    if _processor is None:
        _processor = CaptureProcessor()
    return _processor.process(*args)


def initialize_processor():
    """Start the worker during receiver initialization, before captures arrive."""
    global _processor
    if _processor is None:
        _processor = CaptureProcessor()
