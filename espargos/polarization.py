"""ESPARGOS One antenna response and complex polarization estimation."""

import numpy as np

from .hardware.espargos_one.antenna import antenna_response


def dominant_jones_vector(vectors: np.ndarray) -> np.ndarray:
    """Return the dominant polarization of complex vectors with shape (..., 2).

    Average coherency matrices, rather than complex fields, so propagation
    phase differences between antennas cannot cancel a common polarization.
    The returned amplitude is the RMS amplitude of the dominant component.
    Its largest component is made real and nonnegative to fix common phase.
    For mixed polarizations this represents only the dominant component.
    """
    vectors = np.asarray(vectors, dtype=np.complex128)
    if vectors.ndim < 1 or vectors.shape[-1] != 2 or vectors.size == 0:
        raise ValueError("Expected a nonempty array of Jones vectors with shape (..., 2)")
    points = vectors.reshape(-1, 2)
    coherency = np.einsum("ip,iq->pq", points, points.conj()) / len(points)
    eigenvalues, eigenvectors = np.linalg.eigh(coherency)
    estimate = eigenvectors[:, -1] * np.sqrt(max(float(eigenvalues[-1]), 0.0))
    estimate *= np.exp(-1j * np.angle(estimate[np.argmax(np.abs(estimate))]))
    return estimate


def _rotations(orientations):
    orientations = np.asarray(orientations)
    if orientations.ndim != 2:
        raise ValueError("Expected a two-dimensional array of antenna orientations")
    rotations = np.zeros((*orientations.shape, 2, 2))
    for index, orientation in np.ndenumerate(orientations):
        if orientation is not None:
            rotations[index] = orientation.rotation_matrix()
    return rotations


def jones_response(orientations, frequencies) -> np.ndarray:
    """Forward response (rows, columns, frequency, R/L feed, global H/V)."""
    return np.einsum("sfo,mnpo->mnsfp", antenna_response(frequencies), _rotations(orientations))


def inverse_jones_response(orientations, frequencies) -> np.ndarray:
    """Inverse response (rows, columns, frequency, global H/V, R/L feed)."""
    return np.einsum("mnpo,sof->mnspf", _rotations(orientations), np.linalg.inv(antenna_response(frequencies)))


def polarization_ellipse(coherency, previous=None) -> np.ndarray:
    """Dominant Jones vectors with a continuous animation phase.

    Independent sources are represented by their summed 2x2 coherency matrices.
    Vector lengths encode the square root of the degree of polarization. The
    arbitrary common phase is transported from the previous frame, rather than
    changing whenever H and V exchange which component is strongest.
    """
    coherency = np.asarray(coherency)
    values, vectors = np.linalg.eigh(coherency)
    power = np.maximum(values.sum(axis=-1), 0)
    field = vectors[..., :, -1]
    seed = field.reshape(-1, 2)[np.argmax(power)]
    seed = seed * np.exp(-1j * np.angle(seed[np.argmax(abs(seed))]))
    overlap = np.einsum("p,...p->...", seed.conj(), field)
    if previous is not None and np.shape(previous) == field.shape:
        old_overlap = np.sum(np.asarray(previous).conj() * field, axis=-1)
        overlap = np.where(abs(old_overlap) > 1e-6, old_overlap, overlap)
    # At a polarization orthogonal to the seed the common phase is undefined.
    # Only those new/unsupported pixels need a local initial phase convention.
    fallback = np.take_along_axis(field, np.argmax(abs(field), axis=-1)[..., None], axis=-1)[..., 0]
    overlap = np.where(abs(overlap) > 1e-6, overlap, fallback)
    field = field * np.exp(-1j * np.angle(overlap))[..., None]
    degree = np.divide(values[..., -1] - values[..., 0], power, out=np.zeros_like(power), where=power > 0)
    return field * np.sqrt(np.clip(degree, 0, 1))[..., None]
