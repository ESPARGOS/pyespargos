"""Combine random-feed observations while retaining measured pair coverage."""

import numpy as np

from .measurements import _pairwise_covariance


def _connected_packets(mask):
    """Group packets whose phase references are linked by shared antenna/feed samples."""
    remaining = mask.any(axis=1)
    while remaining.any():
        feeds = mask[remaining.argmax()]
        while True:
            packets = (mask & feeds).any(axis=1)
            expanded = mask[packets].any(axis=0)
            if np.array_equal(expanded, feeds):
                break
            feeds = expanded
        yield packets, feeds.reshape(-1, 2).all(axis=1)
        remaining &= ~packets


def _paired_packet_group(mask):
    """Packets on one phase reference and antennas with both feeds in that group."""
    group = max(_connected_packets(mask), key=lambda g: (g[1].sum(), g[0].sum()), default=None)
    return group if group is not None and group[1].sum() >= 2 else None


def _align_fields(data, mask, *, fit_gain, iterations):
    """Fit one field to connected packets with unknown common phase or complex gain."""
    if data.dtype.kind in "iu":
        data = data.astype(float)
    counts = mask.sum(axis=0)
    observed = counts > 0
    field = data[np.argmax(mask.sum(axis=1))].copy()
    # Start with a measured packet. Opposite packet phases can cancel in a
    # raw average; shared measurements propagate the reference to other packets.
    for iteration in range(iterations + len(data)):
        correlation = np.einsum("nd,d->n", data, field.conj())
        denominator = mask @ (abs(field) ** 2) if fit_gain else abs(correlation)
        scales = np.divide(correlation, denominator, out=np.zeros_like(correlation), where=denominator > 0)
        # Unit phase factors leave the sample counts unchanged once every
        # packet overlaps the reference. Reuse those counts across iterations.
        weights = counts if not fit_gain and np.all(denominator > 0) else np.einsum("n,nd->d", abs(scales) ** 2, mask)
        numerator = np.einsum("n,nd->d", scales.conj(), data)
        updated = np.divide(numerator, weights, out=np.zeros_like(numerator), where=weights > 0)
        if fit_gain:
            updated /= max(float(np.linalg.norm(updated)), 1e-30)
        converged = np.linalg.norm(updated - field) <= 1e-8 * np.linalg.norm(updated)
        field = updated
        if converged or (iteration + 1 >= iterations and np.all(weights[observed] > 0)):
            break
    if fit_gain:
        # The last normalization changes the fitted packet gains.
        scales = np.einsum("nd,d->n", data, field.conj()) / np.maximum(mask @ (abs(field) ** 2), 1e-30)
    return field, scales


def reconstruct_feeds(fields, *, band=0, partial=False):
    """Reconstruct a common complex field over both antenna feeds.

    Each packet has an unknown common phase and amplitude. Mixed-feed
    observations connect the two feed domains through shared sensor/feed
    samples across packets. Disconnected coverage (including merely
    alternating whole-array R/L) cannot determine relative feed phase.
    Returns a sensor-by-feed matrix, or None while coverage is
    insufficient. Partial mode allows antennas missing a feed to be omitted
    and returns zeros at their positions. The fitted packet gains have unit
    RMS and the largest field coefficient sets the common phase reference.
    """
    fields = tuple(fields)
    if fields:
        axes = fields[0].axes
        if any(f.axes != axes for f in fields):
            raise ValueError("Fields must share antenna order, frequencies and phase domain")
        if any(f.channel_response is None for f in fields):
            raise ValueError("Feed reconstruction requires measured channel responses")
        if any(f.feeds is None for f in fields):
            raise ValueError("Reconstructing both feeds requires effective RF inputs")
        if not 0 <= band < len(axes.frequencies_hz):
            raise ValueError("Band index outside the measurement")
    if len(fields) < 2:
        return None
    n = fields[0].channel_response.shape[1]
    data = np.zeros((len(fields), n * 2), complex)
    mask = np.zeros(data.shape, bool)
    for i, field in enumerate(fields):
        values, inputs = field.channel_response[band], field.feeds
        valid = np.isfinite(values) & (abs(values) > 0) & np.isin(inputs, (2, 3))
        columns = np.flatnonzero(valid) * 2 + inputs[valid].astype(int) - 2
        data[i, columns] = values[valid]
        mask[i, columns] = True
    if partial:
        # Choose the connected group with the most dual-feed antennas. A
        # packet heard only on unpaired antennas can still link two others.
        group = _paired_packet_group(mask)
        if group is None:
            return None
        use, paired = group
        mask, data = mask[use], data[use]
    elif np.any(mask.sum(axis=0) < 2) or not next(_connected_packets(mask))[1].all():
        return None
    field, scales = _align_fields(data, mask, fit_gain=True, iterations=24)
    error = np.sum(abs((data - scales[:, None] * field) * mask) ** 2)
    if error > 0.15 * np.sum(abs(data) ** 2):
        return None
    field *= np.sqrt(np.mean(abs(scales[mask.any(axis=1)]) ** 2))
    if partial:
        field.reshape(n, 2)[~paired] = 0
    field *= np.exp(-1j * np.angle(field[np.argmax(abs(field))]))
    return field.reshape(n, 2)


def polarized_covariance(measurements, feeds, inverse, *, band=0):
    """Transfer measured pair covariances to the reconstructed Jones basis.

    Feed reconstruction supplies the cross-feed phase gauge. Within each
    observed pair the full waveform covariance, including incoherent energy,
    is retained. Weak feed nulls are excluded from this division.
    """
    feeds = np.asarray(feeds)
    field = np.einsum("npq,nq->np", inverse.reshape(-1, 2, 2), feeds)
    n = len(feeds)
    total, counts = np.zeros((n, n), complex), np.zeros((n, n))
    for estimate in measurements:
        vector, inputs = estimate.channel_response[band], estimate.feeds
        selected = feeds[np.arange(n), np.clip(inputs - 2, 0, 1).astype(int)]
        valid = np.isin(inputs, (2, 3)) & np.isfinite(vector) & (abs(selected) > np.max(abs(feeds)) * 0.02)
        transform = np.divide(field, selected[:, None], out=np.zeros_like(field), where=valid[:, None])
        mask = np.outer(valid, valid)
        total += estimate.covariance_sums[band] * (transform @ transform.conj().T) * mask
        counts += estimate.pair_counts[band] * mask
    paired = np.any(abs(feeds) > 0, axis=1)
    pairs = np.ix_(paired, paired)
    if np.any(counts[pairs] == 0):
        return None
    return _pairwise_covariance(total[pairs], counts[pairs])
