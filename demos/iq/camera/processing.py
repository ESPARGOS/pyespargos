"""Emission detection and rectangular-array direction finding for IQ demos.

Raw IQ is processed per capture event: a short-time spectrum of every antenna,
a per-bin noise floor that adapts to the receiver (including its spurs), and
antenna covariance estimates across each detected emission. Summing the covariance over the
time-frequency cells of a single emission keeps emitters apart that merely
share a band, which no long-term average can do.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

try:
    from scipy.fft import fft as _fft
except ImportError:
    from numpy.fft import fft as _fft

from espargos.array_processing import root_music_2d, bartlett_fft_2d
from espargos import constants

__all__ = ["FrequencyBand", "NoiseFloor", "channelize", "detect_emissions", "direction_grid", "locate", "peak_directions", "flash_image", "spatial_noise_power"]


def channelize(samples, window, reject_dc=True):
    """Windowed spectra of (antennas, segments, samples) IQ blocks.

    DC removal is optional: a carrier exactly at the receiver center is a
    constant complex signal too, so subtracting the mean would erase it.
    """
    samples = np.asarray(samples)
    if reject_dc:
        samples = samples - np.mean(samples, axis=-1, keepdims=True)
    return np.fft.fftshift(_fft(samples * window, axis=-1), axes=-1)


class NoiseFloor:
    """Per-bin noise power, tracked as a low quantile over recent events.

    Intermittent signals occupy a bin only part of the time and therefore do
    not raise the estimate. Spectral and optional spatial noise estimates
    cap the temporal estimate, so persistent emitters remain detectable.
    ``hold_s`` spaces stored spectra; ``antennas`` is the number of receivers
    averaged in the offered power.
    """

    def __init__(self, antennas: int, history: int = 48, quantile: float = 0.25, hold_s: float = 0.25):
        self.history = int(history)
        self.quantile = float(quantile)
        self.hold_s = float(hold_s)
        # The quantile of noise power lies below its mean by a known factor
        self._bias = np.quantile(np.random.default_rng(0).gamma(antennas, 1.0 / antennas, 1 << 14), self.quantile)
        self._spectra = []
        self._last_update = -np.inf
        self.power = None

    def needs_update(self, now):
        """Whether a new spectrum will be used (also gates spatial estimation)."""
        return len(self._spectra) < self.history or now - self._last_update >= self.hold_s

    def update(self, power: np.ndarray, now: float, spatial_noise=None):
        """Offer the ``(segments, bins)`` array-mean power of one event."""

        if not self.needs_update(now):
            return
        self._last_update = now
        self._spectra.append(np.quantile(power, self.quantile, axis=0))
        del self._spectra[: -self.history]
        if len(self._spectra) >= 8 or power.shape[0] >= 8:
            temporal = np.quantile(self._spectra, self.quantile, axis=0) / self._bias
            # A persistent narrowband emitter must not become its own noise floor.
            # Use the quiet part of the sampled band as a conservative ceiling.
            # The spatial estimate supplies the ceiling when an emitter occupies
            # the full band continuously; no WiFi-specific structure is assumed.
            background = np.quantile(temporal, 0.2)
            ceiling = background * 4.0 if spatial_noise is None else 4.0 * np.asarray(spatial_noise)
            ceiling = np.where(np.isfinite(ceiling) & (ceiling > 0), ceiling, temporal)
            self.power = np.minimum(temporal, np.maximum(ceiling, 1e-20))


@dataclass(frozen=True)
class FrequencyBand:
    first_bin: int
    last_bin: int
    covariance: np.ndarray  # Sum of outer products over the active cells.
    snapshots: int

    @property
    def power(self):
        return self.covariance.trace().real / (len(self.covariance) * self.snapshots)

    def merged(self, other):
        return FrequencyBand(min(self.first_bin, other.first_bin), max(self.last_bin, other.last_bin), self.covariance + other.covariance, self.snapshots + other.snapshots)


MAX_BIN_GAP = 6
# Estimate directions locally in frequency. A wide signal can have very
# different spatial channels a few MHz apart even on a stationary array.
SPATIAL_BANDWIDTH_HZ = 3e6


def combine_emissions(bands, bins_per_band):
    """Combine bursts at matching frequencies, keeping distinct emissions apart."""
    emissions = []
    end = -MAX_BIN_GAP - 1
    for band in sorted(bands, key=lambda b: b.first_bin):
        if band.first_bin - end > MAX_BIN_GAP:
            emissions.append([band])
        elif emissions[-1][-1].first_bin // bins_per_band == band.first_bin // bins_per_band:
            emissions[-1][-1] = emissions[-1][-1].merged(band)
        else:
            emissions[-1].append(band)
        end = max(end, band.last_bin)
    return emissions


def detect_emissions(spectra, floor, threshold_db, allowed, min_cells=2, *, power=None, bins_per_band=None):
    """Return one list of spatial covariance bands per time-frequency emission."""
    if power is None:
        power = np.mean(np.abs(spectra) ** 2, axis=0)
    if bins_per_band is None:
        bins_per_band = spectra.shape[-1]
    cells = (power > floor * 10.0 ** (threshold_db / 10.0)) & allowed
    busy = np.any(cells, axis=1)
    edges = np.flatnonzero(np.diff(np.concatenate(([False], busy, [False])).astype(np.int8)))
    emissions = []
    for start, stop in zip(edges[::2], edges[1::2]):
        mask = cells[start:stop]
        occupied = np.flatnonzero(np.any(mask, axis=0))
        groups = np.split(occupied, np.flatnonzero(np.diff(occupied) > MAX_BIN_GAP) + 1)
        for group in groups:
            bands = []
            for part in np.split(group, np.flatnonzero(np.diff(group // bins_per_band)) + 1):
                first, last = int(part[0]), int(part[-1])
                active = spectra[:, start:stop, first : last + 1][:, mask[:, first : last + 1]]
                bands.append(FrequencyBand(first, last, active @ active.conj().T, active.shape[1]))
            if sum(b.snapshots for b in bands) >= min_cells:
                emissions.append(bands)
    return emissions


class DirectionHistory:
    """Average independent power maps and expire the last observation in a quiet scene."""

    def __init__(self):
        self.power = None
        self.received = None
        self.level = 0.0

    def add(self, power, received, persistence):
        peak = float(np.max(power))
        if peak <= 0 or not np.isfinite(peak) or (self.received is not None and received <= self.received):
            return
        relative = power / peak
        dt = np.inf if self.received is None else received - self.received
        if self.power is None or self.power.shape != power.shape or dt >= 3.5 * persistence:
            self.power = relative
            self.level = peak
        else:
            # Weak incidental arrivals have less influence, while a single loud
            # packet must not suppress a moving transmitter for several seconds.
            # With a continuous interval stream, four or five independent
            # observations arrive much sooner than one signal-trigger event.
            # Let fresh measurements replace history at either cadence.
            alpha = max(0.2, -np.expm1(-dt / persistence))
            weight = alpha * np.clip(peak / self.level, 0.25, 4.0)
            fraction = weight / (1 - alpha + weight)
            self.power = (1 - fraction) * self.power + fraction * relative
            self.level += alpha * (np.clip(peak, self.level / 4, self.level * 4) - self.level)
        self.received = received

    def opacity(self, now, persistence):
        if self.received is None:
            return 0.0
        # Preserve burst brightness between captures. Only fade after a gap.
        age = max(0.0, now - self.received)
        return float(np.clip((3.5 * persistence - age) / persistence, 0, 1))


@dataclass(frozen=True)
class DirectionGrid:
    """Array geometry and display dimensions; contains no steering-vector scan."""

    rows: int
    columns: int
    frequency_hz: float
    resolution_azimuth: int
    resolution_elevation: int

    @property
    def shape(self):
        return (self.resolution_azimuth, self.resolution_elevation, self.rows * self.columns)


def direction_grid(rows, columns, frequency_hz, resolution_azimuth, resolution_elevation):
    return DirectionGrid(rows, columns, frequency_hz, resolution_azimuth, resolution_elevation)


def locate(covariance, steering, method="MUSIC", *, snapshots=1024, dynamic_range_db=12.0, marker_width_deg=None):
    """Locate using algebraic roots or a spatial FFT, then render the result.

    MUSIC pixels are Gaussian markers of estimated roots, not a sampled
    pseudospectrum or a confidence interval. Purity measures plane-wave fit;
    a reflection may fit just as well as a direct arrival.
    """
    g = steering
    u = (2 * np.arange(g.resolution_azimuth) + 1) / g.resolution_azimuth - 1
    v = (2 * np.arange(g.resolution_elevation) + 1) / g.resolution_elevation - 1
    if method == "MUSIC":
        directions, powers, purity = root_music_2d(covariance, g.rows, g.columns, frequency_hz=g.frequency_hz, snapshots=snapshots, dynamic_range_db=dynamic_range_db)
        spectrum = np.zeros(g.shape[:2])
        # Render only after solving directions. Width is a display choice.
        sigma = max(2 / min(g.shape[:2]), 0.025)
        if marker_width_deg is not None:
            sigma = max(np.sin(np.radians(marker_width_deg)), 0.01)
        for (x, y), power in zip(directions, powers):
            horizontal = np.exp(-0.5 * ((u - x) / sigma) ** 2)
            vertical = np.exp(-0.5 * ((v - y) / sigma) ** 2)
            np.maximum(spectrum, power * horizontal[:, None] * vertical, out=spectrum)
    else:
        spectrum = bartlett_fft_2d(covariance, g.rows, g.columns, *g.shape[:2], frequency_hz=g.frequency_hz)
        i, j = np.unravel_index(np.argmax(spectrum), spectrum.shape)
        r, c = np.indices((g.rows, g.columns))
        scale = 2 * np.pi * constants.ANTENNA_SEPARATION * g.frequency_hz / constants.SPEED_OF_LIGHT
        a = np.exp(1j * scale * (c.ravel() * u[i] + r.ravel() * v[j]))
        values, vectors = np.linalg.eigh(covariance)
        purity = float(abs(a.conj() @ vectors[:, -1]) ** 2 / len(a) * values[-1] / max(values.sum(), 1e-30))
    spectrum[u[:, None] ** 2 + v[None, :] ** 2 > 1] = 0
    return spectrum / max(float(np.max(spectrum)), 1e-30), purity


def peak_directions(spectrum: np.ndarray, minimum: float, limit: int = 4, separation: float = 0.3, *, array_rows: int = 2) -> list[tuple[float, float]]:
    """Direction cosines ``(u, v)`` of the strongest maxima of a :func:`direction_grid` spectrum.

    Refine local maxima between pixels. Suppress nearby azimuths on two-row
    boards. A taller aperture can distinguish arrivals at the same azimuth
    when separated vertically by at least one nominal beamwidth.
    """

    def refine(values, index):
        offset = 0.0
        if 0 < index < len(values) - 1:
            below, peak, above = values[index - 1 : index + 2]
            curvature = below - 2.0 * peak + above
            if curvature < 0:
                offset = 0.5 * (below - above) / curvature
        return (2.0 * (index + offset) + 1.0) / len(values) - 1.0

    # Only pick maxima in the original spectrum. Masking around a broad
    # Bartlett lobe and searching again otherwise labels its slopes as sources.
    padded = np.pad(spectrum, 1, mode="edge")
    nx, ny = spectrum.shape
    maxima = (spectrum >= minimum) & (spectrum > 0)
    for i, j in ((0, 0), (0, 1), (0, 2), (1, 0), (1, 2), (2, 0), (2, 1), (2, 2)):
        maxima &= spectrum >= padded[i : i + nx, j : j + ny]
    remaining = np.where(maxima, spectrum, 0)
    columns = max(1, int(round(separation * remaining.shape[0] / 2.0)))
    vertical = ny if array_rows <= 2 else int(np.ceil(ny / array_rows))
    directions = []
    while len(directions) < limit:
        i, j = np.unravel_index(np.argmax(remaining), remaining.shape)
        if not remaining[i, j] >= minimum or remaining[i, j] <= 0:
            break
        directions.append((refine(spectrum[:, j], i), refine(spectrum[i, :], j)))
        remaining[max(0, i - columns) : i + columns + 1, max(0, j - vertical) : j + vertical + 1] = 0.0
    return directions


def flash_image(spectrum, width_degrees=4.0, azimuth_only=False, *, array_rows=2):
    """Compact visual markers at the estimated directions, not an uncertainty map.

    A low-purity spectrum can have a broad pedestal across the whole view.
    The default display marks the estimated peak; the spectrum remains available
    as a separate diagnostic display. Marker width is a presentation setting.
    """
    peaks = peak_directions(spectrum, 0.1, limit=4, array_rows=2 if azimuth_only else array_rows)
    result = np.zeros_like(spectrum)
    x = (2 * np.arange(spectrum.shape[0]) + 1) / spectrum.shape[0] - 1
    y = (2 * np.arange(spectrum.shape[1]) + 1) / spectrum.shape[1] - 1
    z2 = 1 - x[:, None] ** 2 - y[None, :] ** 2
    for u, v in peaks:
        if azimuth_only:
            azimuth = np.arctan2(u, np.sqrt(max(1 - u * u - v * v, 0)))
            angles = np.arctan2(x[:, None], np.sqrt(np.maximum(z2, 0)))
            distance = ((angles - azimuth) / max(np.radians(width_degrees), 0.01)) ** 2
        else:
            sigma = max(np.sin(np.radians(width_degrees)), 0.01)
            distance = ((x[:, None] - u) ** 2 + (y[None, :] - v) ** 2) / sigma**2
        i = np.argmin(abs(x - u))
        j = np.argmin(abs(y - v))
        flash = np.where((z2 >= 0) & (distance < 9), spectrum[i, j] * np.exp(-0.5 * distance), 0)
        np.maximum(result, flash, out=result)
    return result


def spatial_noise_power(spectra):
    """Per-bin spatial noise estimate, retaining continuous and colored signals.

    Weak array covariance modes estimate noise independently of temporal duty
    cycle. Short captures pool neighboring frequency bins to obtain enough
    observations; long captures estimate each bin separately. This assumes
    fewer independent signal modes than receivers, not any waveform format.
    """
    antennas, segments, bins = spectra.shape
    # Interval captures supply only about 24 independent observations after
    # pooling bins. A 32-sensor covariance would be rank deficient even for
    # pure noise. Estimate the floor on groups and use the full aperture only
    # for direction finding.
    if antennas > 8:
        groups = np.array_split(spectra, (antennas + 7) // 8)
        return np.average([spatial_noise_power(group) for group in groups], axis=0, weights=[len(group) for group in groups])
    covariance = np.einsum("atf,btf->fab", spectra, spectra.conj(), optimize=True) / segments
    if segments < 16:
        width = min(bins, max(3, int(np.ceil(24 / segments))))
        left, right = width // 2, width - 1 - width // 2
        # FFT bins wrap at Nyquist. Repeating the end bin would count the
        # same snapshot many times, artificially lowering the noise estimate
        # and producing directional flashes at both edges of an empty band.
        padded = np.pad(covariance, ((left, right), (0, 0), (0, 0)), mode="wrap")
        sums = np.concatenate([np.zeros_like(padded[:1]), np.cumsum(padded, axis=0, dtype=np.complex128)])
        covariance = (sums[width:] - sums[:-width]) / width
    values = np.linalg.eigvalsh(covariance)
    return np.maximum(np.mean(values[:, : max(1, antennas // 2)], axis=1), 1e-20)
