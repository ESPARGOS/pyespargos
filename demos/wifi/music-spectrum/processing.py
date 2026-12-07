"""One-dimensional MUSIC scan along the columns of a rectangular array."""

import numpy as np

from espargos.constants import ANTENNA_SEPARATION, SPEED_OF_LIGHT


def steering_vectors(columns, angles, frequency_hz):
    """Steering vectors for angles in radians, measured from boresight."""
    positions = np.arange(columns) * ANTENNA_SEPARATION
    return np.exp(-2j * np.pi * frequency_hz / SPEED_OF_LIGHT * np.outer(positions, np.sin(angles)))


def music_spectrum_db(csi, steering, source_count=1, *, occupied=None):
    """Return a peak-normalized spectrum, or None for empty/invalid input.

    CSI has shape (packets, rows, columns, subcarriers). Each row and subcarrier
    supplies a separate snapshot, so a common phase slope across subcarriers
    cannot cancel the signal. Steering uses the channel's center frequency:
    this is a narrowband approximation, not a joint angle/delay estimator.
    """
    if occupied is not None and not np.all(occupied):
        # Rows with the same physical columns supply snapshots for one covariance.
        patterns, group = np.unique(occupied, axis=0, return_inverse=True)
        spectra = []
        weights = []
        for i, columns_used in enumerate(patterns):
            if columns_used.sum() <= source_count:
                continue
            rows = group == i
            samples = np.asarray(csi[:, rows][:, :, columns_used])
            spectrum = music_spectrum_db(samples, steering[columns_used], source_count)
            if spectrum is not None:
                spectra.append(10 ** (spectrum / 10))
                weights.append(rows.sum())
        if not spectra:
            return None
        power = np.average(spectra, axis=0, weights=weights)
        return 10 * np.log10(power / power.max())
    columns = csi.shape[2]
    if not 1 <= source_count < columns:
        raise ValueError("Source count must be at least one and smaller than the number of array columns")
    if csi.size == 0 or not np.isfinite(csi).all():
        return None
    snapshots = np.moveaxis(csi, 2, 0).reshape(columns, -1)
    covariance = snapshots @ snapshots.conj().T / snapshots.shape[1]
    if np.trace(covariance).real <= 0:
        return None
    covariance = (covariance + covariance.conj().T) / 2
    _, eigenvectors = np.linalg.eigh(covariance)
    noise = eigenvectors[:, : columns - source_count]
    denominator = np.sum(np.abs(noise.conj().T @ steering) ** 2, axis=0)
    # Normalize steering-vector energy and cap exact noise-subspace nulls.
    denominator /= np.sum(np.abs(steering) ** 2, axis=0)
    spectrum = -10 * np.log10(np.maximum(denominator, 1e-12))
    return spectrum - spectrum.max()
