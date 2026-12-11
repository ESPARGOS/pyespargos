"""Calibrated IQ spectra, spatial covariance and direction finding for the IQ camera."""

from __future__ import annotations

from functools import lru_cache

import numpy as np

try:
    from scipy.fft import fft as _fft
except ImportError:
    from numpy.fft import fft as _fft

from demos.common.camera.paths import path_marker
from espargos.algorithms.beamforming import beamspace_axis, root_music_2d, bartlett_fft_2d, mdl_source_count, music_spectrum, mvdr_spectrum, steering_vectors_2d
from espargos import constants

__all__ = ["NoiseFloor", "channelize", "covariance_bands", "locate", "peak_directions", "flash_image", "spatial_noise_power"]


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


# Wideband sources can have different spatial channels a few MHz apart.
SPATIAL_BANDWIDTH_HZ = 3e6


def covariance_bands(spectra, allowed, bins_per_band):
    """Sum every snapshot outer product within each contiguous frequency band."""
    indices = np.flatnonzero(allowed)
    if not indices.size:
        return (), np.empty((0, spectra.shape[0], spectra.shape[0]), np.complex128)
    splits = np.flatnonzero((np.diff(indices) != 1) | (np.diff(indices // bins_per_band) != 0)) + 1
    bands = tuple((int(group[0]), int(group[-1]) + 1) for group in np.split(indices, splits))
    widths = np.array([stop - first for first, stop in bands])
    starts = np.array([first for first, _ in bands])
    covariances = np.empty((len(bands), spectra.shape[0], spectra.shape[0]), np.complex128)
    # Bands of one width are evaluated together. There are only a few widths.
    for width in np.unique(widths):
        group = np.flatnonzero(widths == width)
        # (band, antenna, segment and bin)
        data = spectra[:, :, starts[group, None] + np.arange(width)].transpose(2, 0, 1, 3).reshape(len(group), spectra.shape[0], -1)
        covariances[group] = data @ data.conj().swapaxes(1, 2)
    return bands, covariances


@lru_cache(maxsize=64)
def detection_grid(rows, columns, frequency, cells):
    # Two look directions per nominal beamwidth along each array axis.
    u, v, outside = _display_grid(2 * columns, 2 * rows)
    r, c = np.indices((rows, columns))
    positions = np.arange(rows * columns) if cells is None else list(cells)
    delay = c.ravel()[positions, None, None] * u[:, None] + r.ravel()[positions, None, None] * v
    phase = 2 * np.pi * frequency * constants.ANTENNA_SEPARATION / constants.SPEED_OF_LIGHT
    return np.exp(1j * phase * delay[:, ~outside])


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


@lru_cache(maxsize=16)
def _display_grid(azimuth, elevation):
    u, v = beamspace_axis(azimuth), beamspace_axis(elevation)
    return u, v, u[:, None] ** 2 + v[None, :] ** 2 > 1


def locate(covariance, aperture, resolution, frequency_hz, method="Root-MUSIC", *, snapshots=1024, source_count=None, dynamic_range_db=12.0, marker_width_deg=None, cells=None, min_purity=0.0):
    """Estimate arrival directions and weight the image by received power.

    Root-MUSIC pixels are Gaussian markers of estimated roots, not a sampled
    pseudospectrum or a confidence interval. Purity measures plane-wave fit;
    a reflection may fit just as well as a direct arrival.
    """
    u, v, outside = _display_grid(*resolution)
    if method == "Root-MUSIC":
        if cells is not None:
            raise ValueError("2-D root-MUSIC requires a filled rectangle. Select Bartlett for this layout.")
        directions, powers, purity = root_music_2d(covariance, *aperture, frequency_hz=frequency_hz, snapshots=snapshots, source_count=source_count, dynamic_range_db=dynamic_range_db)
        if purity < min_purity:
            return None, purity
        spectrum = np.zeros(resolution)
        # Render only after solving directions. Width is a display choice.
        sigma = max(2 / min(resolution), 0.025)
        if marker_width_deg is not None:
            sigma = max(np.sin(np.radians(marker_width_deg)), 0.01)
        for (x, y), power in zip(directions, powers):
            np.maximum(spectrum, power * path_marker(u, v, (x, y), sigma), out=spectrum)
    elif method in ("MUSIC", "MVDR"):
        values = np.linalg.eigvalsh(covariance)
        total = values.sum()
        if total <= 0 or len(values) < 2:
            return np.zeros(resolution), 0.0
        grid = steering_vectors_2d(*aperture, *resolution, frequency_hz=frequency_hz, pixel_centers=True).reshape(-1, *resolution)
        if cells is not None:
            grid = grid[list(cells)]
        if method == "MUSIC":
            count = mdl_source_count(values, snapshots, dynamic_range_db=dynamic_range_db) if source_count is None else source_count
            if count == 0:
                return np.zeros(resolution), 0.0
            spectrum = music_spectrum(covariance, grid, source_count=count)
        else:
            spectrum = mvdr_spectrum(covariance / total, grid)
        spectrum[outside] = 0
        peak = np.unravel_index(spectrum.argmax(), spectrum.shape)
        steering = grid[:, peak[0], peak[1]]
        # Adaptive peak heights have arbitrary scale. Measure the directional
        # power at the peak so independent frequency bands add in power units.
        n = len(steering)
        peak_power = max(0.0, (np.vdot(steering, covariance @ steering).real / n - values[0]) / n)
        purity = n * peak_power / total
        spectrum *= peak_power / spectrum[peak]
    elif method == "Bartlett":
        spectrum = bartlett_fft_2d(covariance, *aperture, *resolution, frequency_hz=frequency_hz, cells=cells)
        spectrum /= len(covariance) ** 2  # Unit gain for a plane wave.
        i, j = np.unravel_index(np.argmax(spectrum), spectrum.shape)
        r, c = np.indices(aperture)
        scale = 2 * np.pi * constants.ANTENNA_SEPARATION * frequency_hz / constants.SPEED_OF_LIGHT
        a = np.exp(1j * scale * (c.ravel() * u[i] + r.ravel() * v[j]))
        if cells is not None:
            a = a[list(cells)]
        values, vectors = np.linalg.eigh(covariance)
        purity = float(abs(a.conj() @ vectors[:, -1]) ** 2 / len(a) * values[-1] / max(values.sum(), 1e-30))
    else:
        raise ValueError(f"Unknown beamforming method {method!r}")
    spectrum[outside] = 0
    return spectrum, purity


def peak_directions(spectrum: np.ndarray, minimum: float, limit: int = 4, separation: float = 0.3, *, array_rows: int = 2) -> list[tuple[float, float]]:
    """Normalized beamspace coordinates ``(u, v)`` of the strongest maxima of a beamspace spectrum.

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
    peaks = peak_directions(spectrum, 0.1 * np.max(spectrum), limit=4, array_rows=2 if azimuth_only else array_rows)
    result = np.zeros_like(spectrum)
    x, y, _ = _display_grid(*spectrum.shape)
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
