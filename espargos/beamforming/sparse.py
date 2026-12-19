"""Fit one polarized plane wave to the feeds actually measured by an array."""

from dataclasses import dataclass

import numpy as np

from .measurements import SpatialMeasurement


@dataclass(frozen=True)
class PolarizedWaveFit:
    """Measured power explained by the fit, and its horizontal/vertical coefficients.

    peak is a grid index, or None for an unresolved direction or spatial alias.
    residual is the fraction of measured energy unexplained by the best direction.
    The Jones vectors retain the phase convention of the input.
    """

    power: np.ndarray
    jones: np.ndarray
    peak: tuple | None
    residual: float


def _phase_steps(grid, peak):
    """Change in phase per grid cell around one direction."""
    slopes = []
    for axis, size in enumerate(grid.shape[1:]):
        if size == 1:
            continue
        left, right = list(peak), list(peak)
        left[axis] = max(peak[axis] - 1, 0)
        right[axis] = min(peak[axis] + 1, size - 1)
        center = grid[(slice(None), *peak)]
        # Take adjacent phase increments separately. A long baseline can
        # rotate more than half a turn across two neighboring pixels.
        phase_step = np.angle(grid[(slice(None), *right)] * center.conj()) + np.angle(center * grid[(slice(None), *left)].conj())
        slopes.append(phase_step / (right[axis] - left[axis]))
    return np.stack(slopes, axis=-1) if slopes else None


def _perpendicular(basis, values):
    return values - basis @ (basis.conj().swapaxes(-1, -2) @ values)


def _direction_is_identifiable(grid, basis, peak, expected):
    """Can a small direction change be absorbed by changing the Jones vectors?"""
    steps = _phase_steps(grid, peak)
    if steps is None:
        return True
    derivatives = 1j * expected[..., None] * steps
    # Each band has two complex nuisance amplitudes. Only changes outside
    # their column space constrain the real direction parameters.
    jacobian = _perpendicular(basis, derivatives).reshape(-1, steps.shape[-1])
    singular = np.linalg.svd(np.vstack((jacobian.real, jacobian.imag)), compute_uv=False)
    return len(singular) == steps.shape[-1] and singular[-1] > 1e-6 * np.linalg.norm(derivatives)


def _direction_is_ambiguous(grid, basis, peak, expected, visible):
    """Test other local maxima for an indistinguishable field between grid points."""
    # Sampling the two lobes at slightly different positions can break an
    # exact continuous tie. Compare their antenna measurements, including a
    # subpixel adjustment, before accepting one as the unique direction.
    if grid.ndim != 3 or min(grid.shape[1:]) < 3:
        return False
    steps = _phase_steps(grid, peak)
    # A sampled steering grid cannot resolve phase differences that rotate
    # more than half a turn per cell. Measure the shortest arc containing
    # all antenna phase increments, independent of their common phase.
    angles = np.sort(steps, axis=0)
    gaps = np.diff(np.vstack((angles, angles[:1] + 2 * np.pi)), axis=0)
    if np.any(2 * np.pi - gaps.max(axis=0) > np.pi):
        return True

    # Compare against the fitted field. Noise or an off-grid source can
    # move a competing peak several pixels in the observed power map.
    target = expected * grid[(slice(None), *peak)]
    projection = (basis.conj().swapaxes(-1, -2) * target[:, None, :]).reshape(-1, len(grid))
    grid_vectors = grid.reshape(len(grid), -1).conj()
    # Contract over all measured frequencies before scanning directions.
    gram = projection.conj().T @ projection
    power = np.sum(grid_vectors.conj() * (gram @ grid_vectors), axis=0).real.reshape(grid.shape[1:])
    if visible is not None:
        power = np.where(visible, power, 0)
    phase_span = np.ptp(steps, axis=0).sum() / 2
    threshold = np.cos(min(phase_span, np.pi / 2)) ** 2 * power[peak]
    candidates = power >= max(threshold, 0.02 * power[peak])
    padded = np.pad(power, 1, constant_values=-np.inf)
    for i, j in np.ndindex(3, 3):
        candidates &= power >= padded[i : i + power.shape[0], j : j + power.shape[1]]
    candidates[max(0, peak[0] - 1) : peak[0] + 2, max(0, peak[1] - 1) : peak[1] + 2] = False
    tolerance = 1e-6 * np.linalg.norm(expected)
    for other in np.argwhere(candidates):
        cell = tuple(other)
        steps = _phase_steps(grid, cell)
        # Refit H/V at this candidate and solve for the small change in
        # direction that would reproduce the field at the strongest pixel.
        field = target * grid[(slice(None), *cell)].conj()
        offset = np.zeros(2)
        for _ in range(10):
            residual = _perpendicular(basis, field[..., None])
            if np.linalg.norm(residual) < tolerance:
                position = other + offset
                if np.all(position >= 0) and np.all(position <= np.asarray(power.shape) - 1):
                    if visible is None or visible[tuple(np.rint(position).astype(int))]:
                        return True
                break
            jacobian = _perpendicular(basis, 1j * field[..., None] * steps).reshape(-1, 2)
            residual = residual.ravel()
            delta = np.linalg.lstsq(np.vstack((jacobian.real, jacobian.imag)), np.r_[residual.real, residual.imag], rcond=1e-8)[0]
            offset += delta
            if np.max(abs(offset)) > 5 or np.max(abs(delta)) < 1e-7:
                break
            field *= np.exp(-1j * (steps @ delta))
    return False


def fit_polarized_wave(field: SpatialMeasurement, steering, response, *, band=0, visible=None, weights=None) -> PolarizedWaveFit | None:
    """Scan a coherent field for a single source of unknown direction and polarization.

    steering has shape ``(antenna, *direction_grid)`` and unit-magnitude entries.
    The forward response has shape (antenna, 2 feeds, 2 Jones components) or
    one such matrix per frequency. Include the orientation of each antenna.
    weights are relative inverse noise variances per antenna.

    Set band=None for a joint fit across frequencies that share a steering grid.
    The direction is common. Each frequency retains its own complex H/V vector
    in the result's final (frequency, 2) axes. This preserves relative delays.
    Returns None if too few feeds were observed to fit a polarized wave.
    """
    if field.channel_response is None:
        raise ValueError("Polarization fitting requires a channel response")
    if field.feeds is None:
        raise ValueError("Polarization fitting requires effective feed identifiers")
    grid = np.asarray(steering)
    bands, n = field.channel_response.shape
    if grid.ndim < 2 or grid.shape[0] != n or not all(grid.shape[1:]):
        raise ValueError("Steering must match the field's antenna order")
    response = np.broadcast_to(response, (bands, n, 2, 2))
    if band is not None and not 0 <= band < bands:
        raise ValueError("Band index outside the measurement")
    selection = slice(None) if band is None else slice(band, band + 1)
    values = field.channel_response[selection]
    weights = np.ones(n) if weights is None else np.asarray(weights, dtype=float)
    if weights.shape != (n,) or np.any(weights < 0) or not np.isfinite(weights).all():
        raise ValueError("Expected finite nonnegative weights per antenna")
    select = np.flatnonzero(np.isfinite(values).any(axis=0) & np.isin(field.feeds, (2, 3)) & (weights > 0))
    if len(select) <= 2:
        return None  # Two complex coefficients could fit every tested direction.
    values = values[:, select]
    valid = np.isfinite(values)
    scale = np.sqrt(weights[select]) * valid
    rows = response[selection][:, select, field.feeds[select].astype(int) - 2] * scale[..., None]
    if not np.isfinite(rows).all():
        raise ValueError("The measured feeds need a finite calibrated response")
    u, singular, vh = np.linalg.svd(rows, full_matrices=False)
    supported = (singular[:, 1] > 1e-6 * singular[:, 0]) & (valid.sum(axis=1) > 2)
    if not supported.any():
        return None
    y = np.where(valid & supported[:, None], values, 0) * scale
    energy = float(np.vdot(y, y).real)
    if energy == 0:
        return None

    # Each direction only changes the phase at each antenna. Factor the
    # two-column response once per frequency, then scan all grid points.
    waves = grid[select]
    projection = u.conj().swapaxes(-1, -2) * y[:, None, :]
    points = waves.reshape(len(select), -1).conj()
    projected = (projection.reshape(-1, len(select)) @ points).reshape(len(y), 2, -1)
    explained = np.sum(abs(projected) ** 2, axis=(0, 1)).reshape(grid.shape[1:])
    if visible is not None:
        if np.shape(visible) != explained.shape:
            raise ValueError("Visibility mask must match the direction grid")
        explained = np.where(visible, explained, 0)
    maximum = explained.max()
    if maximum <= 0:
        return None
    divided = np.divide(projected, singular[..., None], out=np.zeros_like(projected), where=supported[:, None, None])
    fitted = vh.conj().swapaxes(-1, -2) @ divided
    fitted = fitted.transpose(2, 0, 1).reshape(*explained.shape, len(y), 2)
    tied = np.argwhere(np.isclose(explained, maximum, rtol=1e-8, atol=0))
    peak = np.unravel_index(explained.argmax(), explained.shape) if np.all(np.ptp(tied, axis=0) <= 1) else None
    if peak is not None:
        expected = np.einsum("bnp,bp->bn", rows, fitted[peak])
        if not _direction_is_identifiable(waves, u, peak, expected) or _direction_is_ambiguous(waves, u, peak, expected, visible):
            peak = None
    jones = fitted if band is None else fitted[..., 0, :]
    return PolarizedWaveFit(explained / np.sum(scale[supported] ** 2), jones, peak, max(0.0, 1 - maximum / energy))
