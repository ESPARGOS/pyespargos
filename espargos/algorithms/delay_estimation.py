"""Path delay estimation from frequency-domain channel measurements.

A path with delay ``t`` contributes the phase ``exp(-2j * pi * f * t)`` at
frequency ``f``. Over a uniform frequency grid this is the same model as a
plane wave over a uniform linear array, so the methods are those of
:mod:`espargos.algorithms.beamforming` with frequency in place of position.
:class:`espargos.delays.DelayEstimator` wraps these functions.
"""

import numpy as np

from .beamforming import _inside_roots, _loaded_inverse, _noise_polynomial

__all__ = ["frequency_runs", "delay_steering", "subband_covariance", "root_music_delays", "path_powers"]


def frequency_runs(frequencies_hz) -> tuple[float, list[slice]]:
    """Split a frequency axis into uniformly spaced runs.

    Returns the grid spacing in Hz and one slice per run of at least two
    neighbouring frequencies. Gaps, such as unused subcarriers that were
    removed from the axis, separate the runs.
    """
    frequencies = np.asarray(frequencies_hz, dtype=float)
    if frequencies.ndim != 1 or len(frequencies) < 2 or not np.isfinite(frequencies).all():
        raise ValueError("Expected at least two finite frequencies")
    steps = np.diff(frequencies)
    if np.any(steps <= 0):
        raise ValueError("Frequencies must increase")
    spacing = steps.min()
    breaks = np.flatnonzero(~np.isclose(steps, spacing, rtol=1e-6, atol=0)) + 1
    edges = np.r_[0, breaks, len(frequencies)]
    return float(spacing), [slice(a, b) for a, b in zip(edges[:-1], edges[1:]) if b - a >= 2]


def delay_steering(offsets_hz, delays_s) -> np.ndarray:
    """Phases of a path at the given frequency offsets, shape (frequencies, delays)."""
    return np.exp(-2j * np.pi * np.outer(np.asarray(offsets_hz, dtype=float), np.asarray(delays_s, dtype=float)))


def subband_covariance(response, runs, window, *, forward_backward=True) -> tuple[np.ndarray, int]:
    """Covariance of all sub-bands of ``window`` neighbouring frequencies.

    ``response`` has shape (looks, frequencies). Every look and every
    position of the window inside a run gives one sample of the covariance,
    which is what lets a single look resolve several paths. Windows that
    contain NaN are skipped. Returns the covariance and the sample count.
    """
    response = np.asarray(response)
    covariance = np.zeros((window, window), complex)
    count = 0
    for run in runs:
        block = response[:, run]
        if block.shape[1] < window:
            continue
        windows = np.lib.stride_tricks.sliding_window_view(block, window, axis=1).reshape(-1, window)
        complete = np.isfinite(windows).all(axis=1)
        if not complete.all():
            windows = windows[complete]
        covariance += windows.T @ windows.conj()
        count += len(windows)
    if not count:
        return covariance, 0
    covariance /= count
    if forward_backward:
        covariance = (covariance + covariance[::-1, ::-1].conj()) / 2
    return covariance, count


def root_music_delays(covariance, spacing_hz, source_count, *, noise=None) -> np.ndarray:
    """Delays in seconds of ``source_count`` paths from a sub-band covariance, best fit first.

    Delays are unambiguous within ``±1 / (2 * spacing_hz)``. ``noise`` passes
    the noise eigenvectors as columns when the caller already has them.
    """
    if noise is None:
        covariance = (covariance + covariance.conj().T) / 2
        _, vectors = np.linalg.eigh(covariance)
        noise = vectors[:, : len(covariance) - int(source_count)]
    roots = _inside_roots(_noise_polynomial(noise @ noise.conj().T))[: int(source_count)]
    # A root z = exp(-2j pi spacing t) lies on the unit circle for a noise-free path.
    return -np.angle(roots) / (2 * np.pi * spacing_hz)


def capon_spectrum(covariance, steering, diagonal_loading=0.1) -> np.ndarray:
    """MVDR (Capon) power for each column of ``steering``, in the units of the covariance."""
    inverse = _loaded_inverse(covariance, diagonal_loading)
    return 1.0 / np.maximum(np.real(np.einsum("fd,fd->d", steering.conj(), inverse @ steering)), 1e-30)


def path_powers(response, frequencies_hz, delays_s) -> np.ndarray:
    """Least-squares power of each path, averaged over the looks.

    ``response`` has shape (looks, frequencies). Frequencies with NaN in any
    look are left out.
    """
    response = np.atleast_2d(np.asarray(response))
    delays = np.asarray(delays_s, dtype=float)
    if not len(delays):
        return np.empty(0)
    usable = np.isfinite(response).all(axis=0)
    frequencies = np.asarray(frequencies_hz, dtype=float)
    model = delay_steering(frequencies[usable] - frequencies[0], delays)
    amplitudes, *_ = np.linalg.lstsq(model, response[:, usable].T, rcond=None)
    return np.mean(np.abs(amplitudes) ** 2, axis=1)
