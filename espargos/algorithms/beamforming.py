#!/usr/bin/env python

"""Spatial array processing.

Steering vectors and spatial pseudo-spectra (MUSIC, MVDR) computed from a
caller-provided covariance matrix. Independent of any measurement format.
"""

from functools import lru_cache

import numpy as np
from espargos import constants

__all__ = [
    "estimate_signal_count",
    "music_spectrum",
    "mvdr_spectrum",
    "mvdr_weights",
    "steering_vector",
    "focus_vector",
    "steering_vectors_2d",
    "taper_window",
    "chebyshev_window",
    "array_pattern",
    "grid_beamspace_coordinates",
    "beamspace_axis",
    "plane_wave_power_bound",
    "mdl_source_count",
    "root_music_2d",
    "bartlett_fft_2d",
    "spatial_smoothing_2d",
    "resolved_signal_covariance",
]


def beamspace_axis(count) -> np.ndarray:
    """Normalized beamspace coordinates at the centers of equally spaced spectrum pixels."""
    return (2 * np.arange(count) + 1) / count - 1


def steering_vector(positions, frequency_hz, u, v) -> np.ndarray:
    """Unit-magnitude weights that add up in phase in direction (u, v).

    ``positions`` holds the horizontal and vertical antenna positions in
    metres, shape (antennas, 2). ``frequency_hz`` is one frequency or one
    per antenna. ``u`` and ``v`` may be arrays that broadcast against each
    other. The result then has shape ``(antennas, *broadcast shape)``.
    """
    positions = np.asarray(positions, dtype=float)
    if positions.ndim != 2 or positions.shape[1] < 2 or not np.isfinite(positions[:, :2]).all():
        raise ValueError("Expected finite horizontal and vertical antenna positions in metres")
    u, v = np.asarray(u, dtype=float), np.asarray(v, dtype=float)
    shape = (len(positions),) + (1,) * np.broadcast(u, v).ndim
    delay = (positions[:, 0].reshape(shape) * u + positions[:, 1].reshape(shape) * v) / constants.SPEED_OF_LIGHT
    frequency = np.broadcast_to(np.asarray(frequency_hz, dtype=float), (len(positions),)).reshape(shape)
    return np.exp(-2j * np.pi * frequency * delay)


def focus_vector(positions, frequency_hz, points) -> np.ndarray:
    """Unit-magnitude weights that add up in phase at a point in the near field.

    ``positions`` holds the antenna positions in metres, shape (antennas, 2)
    in the array plane or (antennas, 3). ``points`` has shape ``(..., 3)`` in
    the same coordinate system. The result has shape ``(antennas, ...)``.
    Phases are relative to an antenna at the coordinate origin, so a distant
    point gives the same weights as :func:`steering_vector` for its direction.
    """
    positions = np.asarray(positions, dtype=float)
    if positions.ndim != 2 or positions.shape[1] not in (2, 3) or not np.isfinite(positions).all():
        raise ValueError("Expected finite antenna positions in metres")
    if positions.shape[1] == 2:
        positions = np.column_stack((positions, np.zeros(len(positions))))
    points = np.asarray(points, dtype=float)
    if points.shape[-1:] != (3,) or not np.isfinite(points).all():
        raise ValueError("Expected points with three finite coordinates")
    shape = (len(positions),) + (1,) * (points.ndim - 1)
    distance = np.linalg.norm(points[None] - positions.reshape(*shape, 3), axis=-1)
    if np.any(distance <= 0):
        raise ValueError("A focus point must not coincide with an antenna")
    frequency = np.broadcast_to(np.asarray(frequency_hz, dtype=float), (len(positions),)).reshape(shape)
    return np.exp(2j * np.pi * frequency * (distance - np.linalg.norm(points, axis=-1)[None]) / constants.SPEED_OF_LIGHT)


TAPERS = ("chebyshev", "hamming")


def chebyshev_window(count, sidelobe_db) -> np.ndarray:
    """Dolph-Chebyshev window with all sidelobes ``sidelobe_db`` below the main lobe, peak one."""
    count = int(count)
    if count < 2:
        return np.ones(max(count, 0))
    order = count - 1
    beta = np.cosh(np.arccosh(10 ** (abs(sidelobe_db) / 20)) / order)
    x = beta * np.cos(np.pi * np.arange(count) / count)
    p = np.zeros(count)
    p[x > 1] = np.cosh(order * np.arccosh(x[x > 1]))
    p[x < -1] = (2 * (count % 2) - 1) * np.cosh(order * np.arccosh(-x[x < -1]))
    inside = np.abs(x) <= 1
    p[inside] = np.cos(order * np.arccos(x[inside]))
    if count % 2:
        w = np.real(np.fft.fft(p))
        n = (count + 1) // 2
        w = np.concatenate((w[n - 1 : 0 : -1], w[:n]))
    else:
        w = np.real(np.fft.fft(p * np.exp(1j * np.pi / count * np.arange(count))))
        n = count // 2 + 1
        w = np.concatenate((w[n - 1 : 0 : -1], w[1:n]))
    return w / np.max(w)


def _axis_taper(coordinates, taper, sidelobe_db):
    offsets = coordinates - coordinates.min()
    steps = np.diff(np.unique(np.round(offsets, 6)))
    if not len(steps):
        return np.ones(len(coordinates))
    index = offsets / steps.min()
    if not np.allclose(index, np.rint(index), atol=1e-3):
        raise ValueError("A taper needs antennas on a regular grid")
    index = np.rint(index).astype(int)
    count = index.max() + 1
    return (chebyshev_window(count, sidelobe_db) if taper == "chebyshev" else np.hamming(count))[index]


def taper_window(positions, taper, sidelobe_db=30.0) -> np.ndarray:
    """Amplitude per antenna that lowers the sidelobes of a conventional beam, peak one.

    ``positions`` are the horizontal and vertical antenna positions on a
    regular grid, in any unit. The window is the product of one window per
    axis. ``"chebyshev"`` holds all sidelobes ``sidelobe_db`` below the main
    lobe, ``"hamming"`` is a Hamming window. ``None`` returns ones.
    """
    positions = np.asarray(positions, dtype=float)
    if taper is None:
        return np.ones(len(positions))
    if taper not in TAPERS:
        raise ValueError("taper must be None, chebyshev or hamming")
    if not np.isfinite(sidelobe_db) or sidelobe_db <= 0:
        raise ValueError("sidelobe_db must be positive")
    window = _axis_taper(positions[:, 0], taper, sidelobe_db) * _axis_taper(positions[:, 1], taper, sidelobe_db)
    return window / window.max()


def array_pattern(weights, positions, frequency_hz, u, v):
    """Relative power of a beam formed with these weights in direction (u, v), ignoring the element pattern.

    One means that all antennas at full amplitude add up in phase.
    """
    weights = np.asarray(weights, dtype=complex)
    field = np.tensordot(weights, steering_vector(positions, frequency_hz, u, v).conj(), axes=(0, 0))
    return np.abs(field / len(weights)) ** 2


def steering_vectors_2d(n_rows, n_columns, resolution_azimuth, resolution_elevation, *, frequency_hz=None, pixel_centers=False, taper=None, sidelobe_db=30.0) -> np.ndarray:
    """Return a rectangular-array steering grid in (rows, columns, azimuths, elevations) order.

    The legacy default spans phase increments -pi..pi. With frequency_hz,
    use the physical element spacing and normalized beamspace coordinates -1..1. Camera
    textures should use pixel_centers=True so sampled directions coincide
    with their texel centers, rather than the outer texture boundaries.
    ``taper`` scales the antennas with :func:`taper_window`, normalized to a
    mean of one, for a Bartlett spectrum with lower sidelobes.
    """
    scale = np.pi if frequency_hz is None else 2 * np.pi * constants.ANTENNA_SEPARATION * frequency_hz / constants.SPEED_OF_LIGHT

    def axis(count):
        return beamspace_axis(count) if pixel_centers else np.linspace(-1, 1, count)

    phase_columns = np.outer(np.arange(n_columns), scale * axis(resolution_azimuth))
    phase_rows = np.outer(np.arange(n_rows), scale * axis(resolution_elevation))
    grid = np.exp(1.0j * (phase_columns[np.newaxis, :, :, np.newaxis] + phase_rows[:, np.newaxis, np.newaxis, :]))
    if taper is not None:
        rows, columns = np.indices((n_rows, n_columns))
        window = taper_window(np.column_stack((columns.ravel(), rows.ravel())), taper, sidelobe_db)
        grid = grid * (window / window.mean()).reshape(n_rows, n_columns, 1, 1)
    return grid


def grid_beamspace_coordinates(steering, frequency_hz):
    """Normalized horizontal and vertical beamspace coordinates from neighboring ESPARGOS grid elements."""
    scale = 2 * np.pi * constants.ANTENNA_SEPARATION * frequency_hz / constants.SPEED_OF_LIGHT
    reference = steering[0, 0].conj()
    u = np.angle(steering[0, 1] * reference)
    v = np.angle(steering[1, 0] * reference)
    if scale > np.pi:
        # Above half-wavelength spacing, edge pixels cross the phase branch
        # cut. Follow their grid coordinates outward from broadside.
        def unwrap_axis(phase, axis):
            middle = np.take(phase, [phase.shape[axis] // 2], axis=axis)
            continuous = np.unwrap(phase, axis=axis)
            return continuous + middle - np.take(continuous, [phase.shape[axis] // 2], axis=axis)

        u, v = unwrap_axis(u, 0), unwrap_axis(v, 1)
    return u / scale, v / scale


def estimate_signal_count(eigenvalues, *, dynamic_range_db=None) -> int:
    """Conservative signal rank from ascending covariance eigenvalues.

    Assumes at least half the spatial modes contain receiver noise. Modes
    must exceed the upper edge of that noise group by 6 dB. The relative
    floor avoids counting numerical residue in noiseless covariances.
    Optional dynamic_range_db excludes weak model-error modes from the signal
    subspace. This cannot separate perfectly coherent paths or a full-rank scene.
    """
    values = np.maximum(np.sort(np.real(eigenvalues)), 0)
    n = len(values)
    ceiling = max(4 * values[max(0, n // 2 - 1)], values[-1] * 1e-5, 1e-30)
    if dynamic_range_db is not None:
        noise = np.median(values[: max(1, n // 2)])
        ceiling = max(ceiling, noise + (values[-1] - noise) * 10 ** (-float(dynamic_range_db) / 10))
    return min(max(1, int(np.count_nonzero(values > ceiling))), max(1, n // 2))


def _steering_columns(steering):
    """Batch directions by image column for small spatial matrix products."""
    return steering.reshape(-1, *steering.shape[-2:]).swapaxes(0, 1)


def _steering_forms(steering, matrices):
    """Yield aᴴ M a on the supplied grid for each spatial matrix M."""
    columns = _steering_columns(steering)
    conjugate = columns.conj()
    for matrix in matrices:
        yield np.einsum("uav,uav->uv", conjugate, np.ascontiguousarray(matrix) @ columns)


def music_spectrum(covariance, steering_vectors, source_count=1):
    """Compute a MUSIC spectrum for a caller-provided covariance matrix."""

    covariance = (covariance + np.conj(covariance.T)) / 2
    eigenvalues, eigenvectors = np.linalg.eigh(covariance)
    if source_count is None:
        source_count = estimate_signal_count(eigenvalues)
    noise = eigenvectors[:, ::-1][:, int(source_count) :]
    projection = np.ascontiguousarray(noise.conj().T) @ _steering_columns(steering_vectors)
    denominator = np.linalg.norm(projection, axis=1)
    spectrum = 1 / np.maximum(denominator, 1e-12)
    return spectrum - np.min(spectrum) + 1e-6


def _loaded_inverse(covariance, diagonal_loading):
    """Inverse of a covariance after adding ``diagonal_loading`` times its mean antenna power to the diagonal."""
    covariance = (covariance + np.conj(covariance.T)) / 2
    n = covariance.shape[0]
    power = np.real(np.trace(covariance)) / n
    loaded = covariance + float(diagonal_loading) * (power if power > 0 else 1.0) * np.eye(n)
    if diagonal_loading > 0:
        # With loading the matrix is positive definite, and a plain inverse is several times faster.
        try:
            return np.linalg.inv(loaded)
        except np.linalg.LinAlgError:
            pass
    return np.linalg.pinv(loaded)


def mvdr_spectrum(covariance, steering_vectors, diagonal_loading=0.1):
    """Compute an MVDR spectrum for a caller-provided covariance matrix."""

    (denominator,) = _steering_forms(steering_vectors, (_loaded_inverse(covariance, diagonal_loading),))
    spectrum = 1.0 / np.maximum(np.real(denominator), 1e-12)
    return spectrum - np.min(spectrum) + 1e-6


def mvdr_weights(covariance, steering_vector, diagonal_loading=0.1) -> np.ndarray:
    """Weights with unit response to ``steering_vector`` and minimum output power for this covariance.

    The response of weights ``w`` to a vector ``a`` is ``a.conj() @ w``.
    The loading is the same as in :func:`mvdr_spectrum`. A zero covariance
    gives the conventional weights ``a / len(a)``.
    """
    solved = _loaded_inverse(covariance, diagonal_loading) @ steering_vector
    return solved / (np.conj(steering_vector) @ solved)


@lru_cache(maxsize=32)
def _baseline_pairs(rows, columns, cells):
    """Group antenna pairs by their displacement in the aperture."""
    positions = np.arange(rows * columns) if cells is None else np.asarray(cells)
    r, c = np.divmod(positions, columns)
    left, right = np.triu_indices(len(positions), 1)
    # Choose one orientation for each baseline and count its conjugate later.
    reverse = positions[left] > positions[right]
    left, right = np.where(reverse, right, left), np.where(reverse, left, right)
    lag = (r[right] - r[left]) * (2 * columns - 1) + c[right] - c[left]
    order = np.argsort(lag)
    boundaries = np.r_[0, np.flatnonzero(np.diff(lag[order])) + 1]
    return left[order], right[order], boundaries


def plane_wave_power_bound(covariances, rows, columns, *, cells=None):
    """Upper bound on power in the strongest covariance mode fitted by a plane wave.

    Equal baselines have identical steering phase at every direction. Summing
    those pairs before taking magnitudes bounds the fit without an angle search.
    Divide by total received power to bound the fraction attributable to a plane wave.
    """
    values, vectors = np.linalg.eigh(covariances)
    field = vectors[..., -1]
    if field.shape[-1] == 1:
        return values[..., -1]
    left, right, boundaries = _baseline_pairs(rows, columns, None if cells is None else tuple(cells))
    cross = field[..., left] * field[..., right].conj()
    lags = np.add.reduceat(cross, boundaries, axis=-1)
    # The normalized eigenvector supplies the unit zero-lag coefficient.
    match = (1 + 2 * np.sum(abs(lags), axis=-1)) / field.shape[-1]
    return values[..., -1] * match


def resolved_signal_covariance(covariance, effective_samples, band_count, *, steering=None) -> tuple[np.ndarray, int] | None:
    """Estimate coherent signal power above independent receiver noise.

    Optional steering columns (antenna, direction) test for a single plane
    wave when the unconstrained eigenvalue test cannot resolve a mode.
    """
    n = len(covariance)
    if effective_samples < 2 * n:
        return None
    powers = covariance.diagonal().real
    if np.any(powers <= 0):
        return None
    # Receivers have different noise powers. Under uncorrelated noise the
    # correlation matrix has unit diagonal and an identity population matrix.
    scale = 1 / np.sqrt(powers)
    correlation = scale[:, None] * covariance * scale
    values, vectors = np.linalg.eigh(correlation)
    # Upper sample eigenvalue under independent Gaussian noise, with a
    # margin for searching several bands. The effective count is approximate.
    edge = (1 + (np.sqrt(n) + np.sqrt(np.log(100 * band_count))) / np.sqrt(effective_samples)) ** 2
    keep = values > edge
    if not np.any(keep):
        if steering is None:
            return None
        # The mean beam power of independent whitened complex Gaussian noise
        # is one. Account for all tested bands and directions in its upper
        # tail. As above, effective_samples approximates the independent count.
        beams = scale[:, None] * steering
        norms = np.sum(abs(beams) ** 2, axis=0)
        power = np.einsum("ad,ad->d", beams.conj(), correlation @ beams).real
        t = np.log(100 * band_count * beams.shape[1]) / effective_samples
        if not np.any(power > norms * (1 + np.sqrt(2 * t) + t)):
            return None
        keep[-1] = True
    noise = np.mean(values[~keep])
    signal = (vectors[:, keep] * (values[keep] - noise)) @ vectors[:, keep].conj().T
    # Return to the original sensor power scale for beamforming and weighting.
    return signal / (scale[:, None] * scale), int(np.count_nonzero(keep))


def mdl_source_count(eigenvalues, snapshots, *, dynamic_range_db=None) -> int | np.ndarray:
    """Wax–Kailath/Rissanen MDL for a complex sample covariance.

    ``snapshots`` counts the observations used in the covariance, not the
    display pixels. White spatial noise and independent snapshots are the
    model assumptions. Correlated multipath can reduce the observable rank.
    """
    # The last axis holds one eigenspectrum. CSI subcarriers can be
    # evaluated together, each with its own number of snapshots.
    values = np.sort(np.maximum(np.real(eigenvalues), 0), axis=-1)[..., ::-1]
    n = values.shape[-1]
    values = np.maximum(values, np.maximum(values[..., :1] * 1e-12, 1e-30))
    samples = np.maximum(np.asarray(snapshots, dtype=float), n + 1)[..., None]
    k = np.arange(n)
    remaining = n - k
    ascending = values[..., ::-1]
    arithmetic = np.cumsum(ascending, axis=-1)[..., ::-1] / remaining
    log_geometric = np.cumsum(np.log(ascending), axis=-1)[..., ::-1] / remaining
    scores = samples * remaining * (np.log(arithmetic) - log_geometric) + 0.5 * k * (2 * n - k) * np.log(samples)
    count = np.argmin(scores, axis=-1)
    if dynamic_range_db is not None:
        # Calibration residue can look significant after a long integration.
        # Limit the signal subspace to the useful range below the strongest mode.
        noise = np.median(values[..., -max(1, n // 2) :], axis=-1, keepdims=True)
        floor = noise + (values[..., :1] - noise) * 10 ** (-float(dynamic_range_db) / 10)
        count = np.minimum(count, np.count_nonzero(values > floor, axis=-1))
    return int(count) if count.ndim == 0 else count


def _noise_polynomial(projector):
    """Ascending coefficients of z**(M-1) a(z)^H P a(z)."""
    size = len(projector)
    return np.asarray([np.trace(projector, offset=k) for k in range(1 - size, size)])


def _inside_roots(coefficients):
    coefficients = np.asarray(coefficients)
    tolerance = max(float(np.max(np.abs(coefficients))) * 1e-12, 1e-30)
    nonzero = np.flatnonzero(np.abs(coefficients) > tolerance)
    if len(nonzero) < 2:
        return np.empty(0, complex)
    roots = np.roots(coefficients[nonzero[0] : nonzero[-1] + 1][::-1])
    roots = roots[(np.abs(roots) < 1) & (np.abs(roots) > 1e-10)]
    return roots[np.argsort(1 - np.abs(roots))]


def _polynomial_determinant(matrix):
    """Small polynomial determinant by subset expansion (no angle sampling)."""
    n = len(matrix)
    if n == 2:
        return np.convolve(matrix[0, 0], matrix[1, 1]) - np.convolve(matrix[0, 1], matrix[1, 0])
    terms = {0: np.ones(1, complex)}
    for mask in range(1 << n):
        if mask not in terms or mask == (1 << n) - 1:
            continue
        row = mask.bit_count()
        for col in range(n):
            if mask & (1 << col):
                continue
            term = np.convolve(terms[mask], matrix[row, col])
            if (mask >> (col + 1)).bit_count() % 2:
                term = -term
            target = mask | (1 << col)
            terms[target] = terms[target] + term if target in terms else term
    return terms[(1 << n) - 1]


def root_music_2d(covariance, rows, columns, *, frequency_hz, snapshots=1024, source_count=None, dynamic_range_db=None) -> tuple[np.ndarray, np.ndarray, float]:
    """Paired beamspace coordinates and source powers from a uniform rectangular array.

    Reduced-dimension root-MUSIC: root the determinant of the polynomial
    noise matrix along the longer axis, then root its nullspace along the
    other axis. No angular grid is evaluated. The smaller array dimension
    determines the polynomial matrix size (2 for a 2x4, 4 for a 6x4 array).

    Returns ``(directions[K,2], powers[K], purity)``. Directions are front-view
    right/down cosines. Purely coherent paths need additional diversity to
    become separately identifiable. Two rows cannot resolve two arrivals
    sharing the same horizontal cosine. MDL estimates observable signal rank,
    not a guaranteed number of physical transmitters.

    Optional ``dynamic_range_db`` limits automatic rank to covariance modes
    within this power range of the strongest noise-subtracted eigenvalue.
    It guards against high-SNR model errors being treated as weak sources.
    Omit it for the ideal white-noise MDL model. Explicit source_count wins.
    """
    n = rows * columns
    original = np.asarray(covariance).reshape(n, n)
    if rows < 2 or columns < 2:
        raise ValueError("2-D root-MUSIC requires at least two rows and columns")
    transposed = rows > columns
    if transposed:
        order = np.arange(n).reshape(rows, columns).T.ravel()
        covariance = original[np.ix_(order, order)]
        rows, columns = columns, rows
    else:
        covariance = original
    covariance = (covariance + covariance.conj().T) * 0.5
    values, vectors = np.linalg.eigh(covariance)
    count = mdl_source_count(values, snapshots, dynamic_range_db=dynamic_range_db) if source_count is None else int(source_count)
    count = min(max(count, 0), n - rows)
    empty = (np.empty((0, 2)), np.empty(0), 0.0)
    if count == 0:
        return empty
    if count == 1:
        # With one signal eigenvector the noise projector is I - vvᴴ.
        # Contracting its column axis gives columns*I - bbᴴ, where b
        # is the field steered along columns. The determinant lemma
        # reduces the horizontal polynomial to columns - ||b||².
        principal = vectors[:, -1].reshape(rows, columns)
        # Coefficients of ||b||² are the autocorrelations of the rows.
        polynomial = -sum(np.correlate(row, row, mode="full") for row in principal)[::-1]
        polynomial[columns - 1] += columns
    else:
        noise = vectors[:, : n - count]
        projector = (noise @ noise.conj().T).reshape(rows, columns, rows, columns)
        coefficients = np.stack([projector.trace(offset=k, axis1=1, axis2=3) for k in range(1 - columns, columns)], axis=-1)
        polynomial = _polynomial_determinant(coefficients)
    roots = _inside_roots(polynomial)
    scale = 2 * np.pi * constants.ANTENNA_SEPARATION * frequency_hz / constants.SPEED_OF_LIGHT
    roots = roots[np.abs(np.angle(roots)) <= scale + 1e-7][:count]
    groups = []
    for root in roots:
        phase = np.angle(root)
        for group in groups:
            if abs(np.angle(np.exp(1j * (phase - group[0])))) < 0.005:
                group[1] += 1
                break
        else:
            groups.append([phase, 1])
    directions = []
    for phase, multiplicity in groups:
        a = np.exp(1j * phase * np.arange(columns))
        if count == 1:
            b = principal @ a.conj()
            conditional = columns * np.eye(rows) - np.outer(b, b.conj())
        else:
            conditional = np.einsum("c,rcsd,d->rs", a.conj(), projector, a)
        if rows == 2:
            # The quadratic root's phase has a closed form for two sensors.
            # Avoid a second eigendecomposition and polynomial solve per root.
            vertical_roots = [np.exp(1j * np.angle(-conditional[0, 1].conjugate()))]
        else:
            _, basis = np.linalg.eigh(conditional)
            rank = min(multiplicity, rows - 1)
            conditional_noise = basis[:, rank:] @ basis[:, rank:].conj().T
            vertical_roots = _inside_roots(_noise_polynomial(conditional_noise))[:rank]
        for root in vertical_roots:
            u, v = phase / scale, np.angle(root) / scale
            if u * u + v * v > 1 + 1e-7:
                continue
            directions.append((v, u) if transposed else (u, v))
    if not directions:
        return empty
    directions = np.asarray(directions)
    original_rows, original_columns = (columns, rows) if transposed else (rows, columns)
    r, c = np.indices((original_rows, original_columns))
    manifold = np.exp(1j * scale * (c.ravel()[:, None] * directions[:, 0] + r.ravel()[:, None] * directions[:, 1]))
    # Fit nonnegative covariance contributions, not inverse-manifold amplitudes.
    # Nearly coincident roots made the latter explode and render a weak/spurious
    # pair brighter than the measured signal itself.
    rhs = np.real(np.einsum("ai,ab,bi->i", manifold.conj(), original, manifold))
    if len(directions) == 1:
        # A unit-modulus steering vector has squared norm n. The scalar
        # nonnegative covariance fit has a closed-form solution.
        powers = np.maximum(rhs / n**2, 0)
    else:
        gram = np.abs(manifold.conj().T @ manifold) ** 2
        powers = np.maximum(np.linalg.lstsq(gram, rhs, rcond=1e-6)[0], 0)
        for _ in range(32):
            previous = powers.copy()
            for i in range(len(powers)):
                powers[i] = max(0.0, powers[i] + (rhs[i] - gram[i] @ powers) / gram[i, i])
            if np.max(np.abs(powers - previous)) <= 1e-6 * max(np.max(powers), 1e-30):
                break
    # Fit quality is evaluated only at algebraically estimated directions.
    principal = vectors[:, -1]
    if transposed:
        principal = principal.reshape(rows, columns).T.ravel()
    match = np.abs(manifold.conj().T @ principal) ** 2 / n
    purity = float(np.max(match) * max(values[-1], 0) / max(np.trace(original).real, 1e-30))
    order = np.argsort(powers)[::-1]
    return directions[order], powers[order], purity


def bartlett_fft_2d(covariance, rows, columns, resolution_azimuth, resolution_elevation, *, frequency_hz, cells=None, taper=None, sidelobe_db=30.0) -> np.ndarray:
    """Bartlett power via one 2-D FFT of the summed spatial covariance lags.

    Equivalent to averaging squared 2-D FFTs of the antenna snapshots, without
    FFTing every snapshot separately. Interpolate FFT phase bins onto physical
    normalized beamspace coordinates using the actual element spacing in wavelengths.
    ``taper`` scales the antennas with :func:`taper_window`, normalized to a mean of one.
    """
    r, c = np.indices((rows, columns))
    r, c = r.ravel(), c.ravel()
    if cells is not None:
        r, c = r[list(cells)], c[list(cells)]
    if taper is not None:
        window = taper_window(np.column_stack((c, r)), taper, sidelobe_db)
        window = window / window.mean()
        covariance = np.asarray(covariance) * np.outer(window, window)
    # Twice the display grid reduces interpolation error, not angular resolution.
    na, ne = 2 * resolution_azimuth, 2 * resolution_elevation
    # Only antenna row differences carry covariance. For a two-row array
    # these are -1, 0 and +1, regardless of the display resolution.
    lag_rows = min(2 * rows - 1, ne)
    row_offset = rows - 1
    row_index = (r[:, None] - r[None, :] + row_offset) % lag_rows
    indices = row_index * na + (c[:, None] - c[None, :]) % na
    covariance = np.asarray(covariance).ravel()
    lags = np.bincount(indices.ravel(), weights=covariance.real, minlength=lag_rows * na) + 1j * np.bincount(indices.ravel(), weights=covariance.imag, minlength=lag_rows * na)
    # Transform these rows before padding vertically. Place negative row
    # differences at the end of the grid, as required by FFT ordering.
    horizontal = np.zeros((ne, na), dtype=complex)
    horizontal[(np.arange(lag_rows) - row_offset) % ne] = np.fft.fft(lags.reshape(lag_rows, na), axis=1)
    power = np.fft.fft(horizontal, axis=0).real
    scale = constants.ANTENNA_SEPARATION * frequency_hz / constants.SPEED_OF_LIGHT
    u = beamspace_axis(resolution_azimuth)
    v = beamspace_axis(resolution_elevation)
    x, y = (u * scale * na) % na, (v * scale * ne) % ne
    x0, y0 = x.astype(int), y.astype(int)
    wx, wy = x - x0, y - y0
    along_x = power[:, x0] * (1 - wx) + power[:, (x0 + 1) % na] * wx
    result = (along_x[y0] * (1 - wy[:, None]) + along_x[(y0 + 1) % ne] * wy[:, None]).T
    return np.where(u[:, None] ** 2 + v[None, :] ** 2 <= 1, np.maximum(result, 0), 0)


def spatial_smoothing_2d(covariance, rows, columns):
    """Forward/backward smoothed covariance of overlapping rectangular subarrays.

    Shorten the longer dimension by one element when possible. This sacrifices
    some angular resolution to restore rank for coherent multipath. A 2x4 array
    produces a 2x3 covariance. Returns covariance and its new row/column counts.
    """
    sub_rows = rows - 1 if rows > columns and rows > 2 else rows
    sub_columns = columns - 1 if columns >= rows and columns > 2 else columns
    indices = np.arange(rows * columns).reshape(rows, columns)
    blocks = []
    for r in range(rows - sub_rows + 1):
        for c in range(columns - sub_columns + 1):
            selection = indices[r : r + sub_rows, c : c + sub_columns].ravel()
            blocks.append(np.asarray(covariance)[np.ix_(selection, selection)])
    result = np.mean(blocks, axis=0)
    result = 0.5 * (result + result[::-1, ::-1].conj())
    return result, sub_rows, sub_columns
