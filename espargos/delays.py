"""Path delay estimation from calibrated frequency-domain channel measurements."""

from dataclasses import dataclass, field

import numpy as np

from .algorithms.beamforming import TAPERS, mdl_source_count, taper_window
from .algorithms.delay_estimation import capon_spectrum, delay_steering, frequency_runs, path_powers, root_music_delays, subband_covariance

__all__ = ["DelayEstimator", "DelayEstimate"]


@dataclass(frozen=True)
class DelayEstimate:
    """A delay spectrum or fitted paths.

    ``spectrum`` follows :attr:`DelayEstimator.delay_axis`. ``delays`` are
    in seconds with the strongest path first, and ``strengths`` are their
    powers in the units of the squared input.
    """

    spectrum: np.ndarray | None = None
    delays: np.ndarray = field(default_factory=lambda: np.empty(0))
    strengths: np.ndarray = field(default_factory=lambda: np.empty(0))


class DelayEstimator:
    """Estimate path delays from a channel measured at several frequencies.

    ``frequencies_hz`` are the frequencies of the last axis of the input,
    absolute or relative. Leave unused subcarriers out of both. ``method``
    is ``"Bartlett"``, ``"MVDR"``, ``"MUSIC"`` or ``"Root-MUSIC"``. The
    first three scan ``resolution`` delays across ``delay_range_s``, by
    default the whole unambiguous range around zero. ``source_count=None``
    estimates the number of paths and treats components more than 20 dB
    below the strongest one as noise. ``window`` is the number of neighbouring
    frequencies in one sub-band, see
    :func:`~espargos.algorithms.delay_estimation.subband_covariance`.
    ``taper`` lowers the sidelobes of the Bartlett spectrum.
    """

    def __init__(self, frequencies_hz, *, method="MUSIC", resolution=256, delay_range_s=None, source_count=None, window=None, taper=None, sidelobe_db=30.0):
        if method not in ("Bartlett", "MUSIC", "MVDR", "Root-MUSIC"):
            raise ValueError("Unknown delay estimation method")
        if taper is not None and (method != "Bartlett" or taper not in TAPERS):
            raise ValueError("A chebyshev or hamming taper applies to the Bartlett method only")
        if source_count is not None and (int(source_count) != source_count or source_count < 1):
            raise ValueError("source_count must be a positive integer or None")
        self._frequencies = np.array(frequencies_hz, dtype=float)
        self._spacing, self._runs = frequency_runs(self._frequencies)
        longest = max((r.stop - r.start for r in self._runs), default=0)
        uniform = len(self._runs) == 1 and longest == len(self._frequencies)
        if window is None:
            # Bartlett has the best resolution on the whole band. The other methods need several sub-bands.
            window = (len(self._frequencies) if uniform else 0) if method == "Bartlett" else (round(0.6 * longest) if longest >= 4 else 0)
        window = int(window)
        if window and not 2 <= window <= longest:
            raise ValueError(f"window must lie between 2 and the longest run of {longest} uniformly spaced frequencies")
        if not window and method == "Root-MUSIC":
            raise ValueError("Root-MUSIC needs uniformly spaced frequencies")
        self._method = method
        self._window = window
        self._source_count = None if source_count is None else int(source_count)
        # Without a window, each look is one sample of the whole frequency axis.
        self._offsets = self._spacing * np.arange(window) if window else self._frequencies - self._frequencies[0]
        span = 1 / self._spacing
        low, high = (-span / 2, span / 2) if delay_range_s is None else map(float, delay_range_s)
        if not low < high:
            raise ValueError("delay_range_s must be (earliest, latest)")
        self._delays = low + (np.arange(int(resolution)) + 0.5) * (high - low) / int(resolution)
        self._steering = delay_steering(self._offsets, self._delays)
        if taper is not None:
            if not window:
                raise ValueError("A taper needs uniformly spaced frequencies")
            shape = taper_window(np.column_stack((np.arange(window), np.zeros(window))), taper, sidelobe_db)
            self._steering = self._steering * (shape / shape.mean())[:, None]

    @property
    def delay_axis(self):
        """Delays in seconds of the spectrum samples."""
        return self._delays

    @property
    def window(self):
        """Number of frequencies in one sub-band, or 0 if the whole axis is used at once."""
        return self._window

    def _covariance(self, response):
        if self._window:
            return subband_covariance(response, self._runs, self._window)
        looks = response[np.isfinite(response).all(axis=1)]
        return (looks.T @ looks.conj() / len(looks) if len(looks) else None), len(looks)

    def estimate(self, response) -> DelayEstimate:
        """Estimate delays from ``response`` with shape (looks, frequencies) or (frequencies,).

        Each look is an independent view of the same paths, for example one
        antenna of an array. Looks must share their timing: remove packet
        timing offsets before combining packets. NaN marks missing values.
        """
        response = np.atleast_2d(np.asarray(response))
        if response.ndim != 2 or response.shape[1] != len(self._frequencies):
            raise ValueError("Expected one value per frequency in each look")
        covariance, samples = self._covariance(response)
        if not samples or not np.any(covariance):
            return DelayEstimate()
        size = len(covariance)
        if self._method == "Bartlett":
            power = np.real(np.einsum("fd,fd->d", self._steering.conj(), covariance @ self._steering)) / size**2
            return DelayEstimate(spectrum=np.maximum(power, 0))
        if self._method == "MVDR":
            return DelayEstimate(spectrum=capon_spectrum(covariance, self._steering))
        # One decomposition serves both the path count and the noise subspace.
        values, vectors = np.linalg.eigh((covariance + covariance.conj().T) / 2)
        count = self._source_count
        if count is None:
            count = int(mdl_source_count(values, samples, dynamic_range_db=20))
        count = min(count, size - 1)
        if count < 1:
            return DelayEstimate()
        noise = vectors[:, : size - count]
        if self._method == "Root-MUSIC":
            delays, spectrum = root_music_delays(covariance, self._spacing, count, noise=noise), None
        else:
            spectrum = 1 / np.maximum(np.linalg.norm(noise.conj().T @ self._steering, axis=0), 1e-12)
            spectrum = spectrum - spectrum.min() + 1e-6
            spectrum = spectrum / spectrum.max()
            delays = self._peaks(spectrum, count)
        strengths = path_powers(response, self._frequencies, delays)
        order = np.argsort(strengths)[::-1]
        return DelayEstimate(spectrum=spectrum, delays=delays[order], strengths=strengths[order])

    def _peaks(self, spectrum, count):
        """The highest local maxima, refined between grid points with a parabola."""
        inner = np.flatnonzero((spectrum[1:-1] > spectrum[:-2]) & (spectrum[1:-1] >= spectrum[2:])) + 1
        inner = inner[np.argsort(spectrum[inner])[::-1][:count]]
        left, centre, right = spectrum[inner - 1], spectrum[inner], spectrum[inner + 1]
        curvature = left - 2 * centre + right
        shift = np.where(curvature < 0, 0.5 * (left - right) / np.where(curvature < 0, curvature, 1), 0)
        return self._delays[inner] + shift * (self._delays[1] - self._delays[0])
