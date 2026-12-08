"""Polarimetric MUSIC and Capon spectra from simultaneous, switched-feed measurements."""

from functools import lru_cache
from typing import NamedTuple

import numpy as np

from espargos.algorithms.beamforming import mdl_source_count


def _spatial_metric(covariance, counts, method, source_count):
    """A noise-space metric per measured aperture, in units of its noise floor."""
    if np.all(counts == 1):
        # For a single sample R = xxᴴ. Its signal projector is R / ||x||².
        # The loaded inverse has the same rank-one update (Sherman–Morrison).
        n = covariance.shape[-1]
        power = covariance.trace(axis1=-2, axis2=-1).real
        divisor = power * (1 + 0.1 / n if method == "MVDR" else 1)
        projector = np.divide(covariance, divisor[:, None, None], out=np.zeros_like(covariance), where=divisor[:, None, None] > 0)
        return np.eye(n) - projector, power, np.ones(len(power), int)
    values, vectors = np.linalg.eigh(covariance)
    values = np.maximum(values, 0)
    n = values.shape[-1]
    strength = values[:, -1]
    rank = np.ones(len(values), int)
    if source_count is None:
        enough = counts >= n
        if enough.any():
            rank[enough] = mdl_source_count(values[enough], counts[enough], dynamic_range_db=10)
    else:
        rank = np.minimum(counts, min(source_count, n - 1)).astype(int)
    if method == "MVDR":
        loading = np.maximum(values.mean(axis=1) * 0.1, np.finfo(float).tiny)
        # Scale the loaded inverse so isotropic noise has unit cost.
        weights = (values[:, :1] + loading[:, None]) / (values + loading[:, None])
        rank = np.maximum(rank, 1)
    else:
        weights = np.arange(n) < (n - rank[:, None])
    metric = (vectors * weights[:, None, :]) @ vectors.conj().swapaxes(-1, -2)
    return metric, strength, rank


@lru_cache(maxsize=256)
def _translated_pairs(positions):
    # A shift with the most overlap retains the largest usable aperture.
    cells = np.array(positions)
    if len(np.unique(cells, axis=0)) < len(cells):
        return None
    differences = np.round(cells[None] - cells[:, None], 12)
    lags, counts = np.unique(differences.reshape(-1, 2), axis=0, return_counts=True)
    dimension = np.linalg.matrix_rank(cells - cells[0])
    for i in np.argsort(-counts):
        if not np.any(lags[i]) or counts[i] < max(3, len(cells) // 2 + 1):
            continue
        left, right = np.where(np.all(differences == lags[i], axis=2))
        if np.linalg.matrix_rank(cells[left] - cells[left[0]]) == dimension:
            return left, right
    return None


def _translated_covariance(positions, response, covariance, counts):
    """Average two equivalent subarrays when translating them resolves an echo."""
    pair = _translated_pairs(positions)
    if pair is None:
        return None
    left, right = pair
    # Translation must preserve both array geometry and the polarization
    # response. Otherwise a feed change would masquerade as an extra path.
    if not np.allclose(response[:, left], response[:, right], rtol=1e-8, atol=1e-12):
        return None
    sub = (covariance[:, left[:, None], left] + covariance[:, right[:, None], right]) / 2
    values = np.linalg.eigvalsh(sub)
    # A single noisy snapshot cannot identify the rank gained by translation.
    # Require repeated measurements and a second mode above the noise floor.
    noise = np.median(values[:, : max(1, len(left) // 2)], axis=1)
    significant = (counts >= len(left)) & (values[:, -2] > noise + 0.1 * (values[:, -1] - noise))
    if significant.any():
        # Keep the full aperture when the original covariance already
        # distinguishes independent arrivals.
        full = np.linalg.eigvalsh(covariance[significant])
        floor = np.median(full[:, : max(1, full.shape[1] // 2)], axis=1)
        significant[significant] = full[:, -2] < floor + 0.1 * (full[:, -1] - floor)
    return (left, sub, significant) if significant.any() else None


class _WindowCache:
    """Reuse unchanged feed groups from the immediately preceding window."""

    def __init__(self, previous):
        self.previous = previous
        self.current = {}
        self.remaining = 16 << 20

    def fit(self, compute, offset, bands, antennas, feeds, counts, samples):
        # The effective feeds uniquely identify a group within a frequency
        # batch. Compare the samples too: late reports can revise a packet
        # without changing its timestamp or window size.
        key = offset, antennas.tobytes(), feeds.tobytes()
        measured = bands.tobytes(), counts.tobytes(), samples.dtype.str, samples.tobytes()
        entry = self.previous.get(key)
        if entry is None or measured != entry[0]:
            fit = compute(bands, antennas, feeds, counts, samples)
            size = sum(map(len, measured)) + fit.nbytes
            entry = measured, fit, size
        if entry[2] <= self.remaining:
            self.current[key] = entry
            self.remaining -= entry[2]
        return entry[1]


class _ApertureMetric(NamedTuple):
    bands: np.ndarray
    antennas: np.ndarray
    feeds: np.ndarray | None
    metric: np.ndarray
    weight: np.ndarray
    gram: np.ndarray | None
    rank: int


class _ApertureFit(NamedTuple):
    terms: tuple
    covariance_sum: np.ndarray | None

    @property
    def nbytes(self):
        size = sum(value.nbytes for term in self.terms for value in term if isinstance(value, np.ndarray))
        return size + (self.covariance_sum.nbytes if self.covariance_sum is not None else 0)


def _aperture_terms(method, source_count, spatial_smoothing, bands, antennas, feeds, covariance, counts, response, positions=None):
    """Yield the weighted spatial metrics on each usable (sub)aperture."""
    if method == "MUSIC" and spatial_smoothing and positions is not None and np.max(counts) >= 3:
        smoothed = _translated_covariance(positions, response, covariance, counts)
        if smoothed is not None:
            left, subarray, use = smoothed
            yield from _aperture_terms(method, source_count, spatial_smoothing, bands[use], antennas[left], feeds[left], subarray[use], counts[use], response[use][:, left])
            if use.all():
                return
            bands, covariance, counts, response = bands[~use], covariance[~use], counts[~use], response[~use]
    metric, strength, rank = _spatial_metric(covariance, counts, method, source_count)
    weight = counts * strength
    # A rank-one Jones response measures just one polarization component.
    # Its directional evidence is independent of the unknown polarization.
    gram = response.conj().swapaxes(-1, -2) @ response
    sensitivity = gram.trace(axis1=-2, axis2=-1).real
    det = gram[:, 0, 0].real * gram[:, 1, 1].real - abs(gram[:, 0, 1]) ** 2
    usable = (sensitivity > 0) & (weight > 0)
    joint = usable & (det > 1e-8 * sensitivity**2)
    single = usable & ~joint
    if single.any():
        j = response[single]
        sensitivity_pairs = j.conj() @ j.swapaxes(-1, -2)
        weighted = metric[single] * sensitivity_pairs * (weight[single] / sensitivity[single])[:, None, None]
        yield _ApertureMetric(bands[single], antennas, None, weighted, weight[single], None, int(rank[single].max()))
    # Normalize the overall sensitivity of each configuration. Retain the
    # relative gain and phase of its two measured Jones components.
    if not joint.any():
        return
    scale = weight[joint] / sensitivity[joint]
    # Accumulate in the physical feed basis. Transform to H/V once
    # after all packets, instead of repeating it for every switch pattern.
    yield _ApertureMetric(bands[joint], antennas, feeds, metric[joint] * scale[:, None, None], weight[joint], gram[joint] * scale[:, None, None], int(rank[joint].max()))


class FeedScan:
    """Accumulate the H/V quadratic cost before scanning any directions.

    Each aperture supplies a constraint on the same incident polarization.
    Unknown complex packet gains disappear in the sample outer products.
    Antennas on unlike feeds retain their simultaneous phase differences.
    """

    def __init__(self, response, positions, method, source_count, spatial_smoothing):
        bands, antennas = response.shape[:2]
        self.response = response
        self.positions = positions
        self.method = method
        self.source_count = source_count
        self.spatial_smoothing = spatial_smoothing
        self.kernel = np.zeros((bands, antennas, antennas, 2, 2), complex)
        self.gram = np.zeros((bands, 2, 2), complex)
        self.scalar = np.zeros((bands, antennas, antennas), complex)
        self.scalar_weight = np.zeros(bands)
        self.joint_weight = np.zeros(bands)
        self.rank = 0
        self.translation = _translated_pairs(tuple(map(tuple, positions))) if positions is not None and spatial_smoothing and source_count != 1 else None
        self.virtual_covariance = None
        self.exposure = np.zeros((bands, 2 * antennas))
        self.samples = np.zeros(bands)

    def observe_snapshots(self, samples, feeds, cache=None, band_offset=0):
        """Accumulate sample covariances grouped by observed inputs and frequency.

        samples is (packet, frequency, antenna). Missing antenna samples, isolated
        inputs and reference inputs do not participate in that snapshot.
        """
        _, bands, n = samples.shape
        valid = np.isfinite(samples) & ((feeds == 2) | (feeds == 3))[:, None]
        common = np.all(valid == valid[:, :1])
        # Usually every tone in a packet has the same receivers. In that case
        # sort once per packet and form all subcarrier covariances together.
        patterns = valid[:, :1] if common else valid
        routes = np.where(patterns, feeds[:, None], 0).astype(np.uint8).reshape(-1, n)
        flat = None if common else samples.reshape(-1, n)
        keys = np.ascontiguousarray(routes).view(f"V{n}").ravel()
        order = np.argsort(keys, kind="stable")
        groups = np.split(order, 1 + np.flatnonzero(keys[order[1:]] != keys[order[:-1]]))
        if common:
            single = [g[0] for g in groups if len(g) == 1 and np.count_nonzero(routes[g[0]]) >= 2]
            if len(single) >= 4:
                # Bound the temporary dual-feed fields for long histories.
                batch = max(1, (4 << 20) // (bands * 2 * n * np.dtype(complex).itemsize))
                for start in range(0, len(single), batch):
                    packets = single[start : start + batch]
                    self._observe_singletons(samples[packets], routes[packets])
                groups = [g for g in groups if len(g) > 1]
        for group in groups:
            antennas = np.flatnonzero(routes[group[0]])
            if len(antennas) < 2:
                continue
            selected = routes[group[0], antennas] - 2
            if common:
                x = samples[group[:, None], :, antennas].transpose(2, 0, 1)
                indices = np.arange(bands)
                counts = np.full(bands, len(group))
            else:
                band = group % bands
                perm = np.argsort(band, kind="stable")
                group, band = group[perm], band[perm]
                start = np.r_[0, 1 + np.flatnonzero(np.diff(band))]
                indices = band[start]
                counts = np.diff(np.r_[start, len(group)])
                x = flat[group[:, None], antennas]

            group = indices, antennas, selected, counts, x
            fitted = self._fit_samples(*group) if cache is None else cache.fit(self._fit_samples, band_offset, *group)
            self._accumulate(indices, antennas, selected, counts, fitted)

    def _fit_samples(self, bands, antennas, feeds, counts, samples):
        samples = np.asarray(samples, dtype=complex)
        if samples.ndim == 3 or np.all(counts == counts[0]):
            fields = samples.reshape(len(bands), counts[0], len(antennas))
            sums = fields.swapaxes(1, 2) @ fields.conj()
        else:
            starts = np.r_[0, np.cumsum(counts[:-1])]
            sums = np.add.reduceat(samples[:, :, None] * samples[:, None, :].conj(), starts, axis=0)
        return self._fit(bands, antennas, feeds, sums / counts[:, None, None], counts, sums)

    def observe(self, bands, antennas, feeds, covariance, counts):
        sums = covariance * counts[:, None, None] if self.translation is not None else None
        self._accumulate(bands, antennas, feeds, counts, self._fit(bands, antennas, feeds, covariance, counts, sums))

    def _fit(self, bands, antennas, feeds, covariance, counts, sums):
        response = self.response[bands[:, None], antennas, feeds]
        geometry = tuple(map(tuple, self.positions[antennas])) if self.positions is not None else None
        terms = tuple(_aperture_terms(self.method, self.source_count, self.spatial_smoothing, bands, antennas, feeds, covariance, counts, response, geometry))
        return _ApertureFit(terms, sums if self.translation is not None else None)

    def _accumulate(self, bands, antennas, feeds, counts, fitted):
        for indices, cells, selected, metric, weights, gram, rank in fitted.terms:
            ij = np.ix_(indices, cells, cells)
            if selected is None:
                self.scalar[ij] += metric
                self.scalar_weight[indices] += weights
            else:
                self.kernel[(*ij, selected[None, :, None], selected[None, None, :])] += metric
                self.gram[indices] += gram
                self.joint_weight[indices] += weights
            self.rank = max(self.rank, rank)
        if self.translation is not None:
            # Treat each antenna/feed as a distinct channel when checking for
            # a field which stays coherent across packets. This is separate
            # from the covariances of the individual observed apertures.
            if self.virtual_covariance is None:
                b, channels = self.exposure.shape
                self.virtual_covariance = np.zeros((b, channels, channels), complex)
            virtual = 2 * antennas + feeds
            sums = fitted.covariance_sum
            self.virtual_covariance[np.ix_(bands, virtual, virtual)] += sums
            self.exposure[np.ix_(bands, virtual)] += sums.trace(axis1=-2, axis2=-1).real[:, None]
            self.samples[bands] += counts

    def _observe_singletons(self, samples, routes):
        """Sum exact single-snapshot MUSIC projectors or loaded inverses in a batch."""
        # One physical antenna contributes to at most one feed channel per packet.
        packets, bands, n = samples.shape
        selected_feeds = routes[..., None] == (2, 3)
        active = selected_feeds.reshape(packets, 2 * n)
        field = np.where(selected_feeds[:, None], samples[..., None], 0)
        x = field.astype(complex, copy=False).reshape(packets, bands, 2 * n).transpose(1, 2, 0)
        power = np.einsum("bkt,bkt->bt", x.conj(), x).real
        joint_response = self.response.reshape(bands, 2 * n, 2)
        responses = joint_response[..., :, None].conj() * joint_response[..., None, :]
        gram = (active @ responses.reshape(bands, 2 * n, 4)).reshape(bands, packets, 2, 2)
        sensitivity = gram.trace(axis1=-2, axis2=-1).real
        det = gram[..., 0, 0].real * gram[..., 1, 1].real - abs(gram[..., 0, 1]) ** 2
        joint = det > 1e-8 * sensitivity**2
        usable = (sensitivity > 0) & (power > 0)
        if usable.any():
            self.rank = max(self.rank, 1)
        if self.translation is not None:
            raw = x @ x.conj().swapaxes(1, 2)
            if self.virtual_covariance is None:
                self.virtual_covariance = raw
            else:
                self.virtual_covariance += raw
            self.exposure += power @ active
            self.samples += packets
        loading = 1 + 0.1 / active.sum(axis=1) if self.method == "MVDR" else 1
        diagonal = np.arange(2 * n)
        for coupled in (True, False):
            selected = usable & (joint == coupled)
            if not selected.any():
                continue
            scale = np.divide(1, sensitivity, out=np.zeros_like(sensitivity), where=selected)
            weights = power * scale
            fields = x * np.sqrt(scale / loading)[:, None, :]
            metric = -(fields @ fields.conj().swapaxes(1, 2))
            metric[:, diagonal, diagonal] += weights @ active
            kernel = metric.reshape(bands, n, 2, n, 2).swapaxes(2, 3)
            if coupled:
                self.kernel += kernel
                self.gram += np.einsum("bt,btij->bij", weights, gram)
                self.joint_weight += (power * selected).sum(axis=1)
            else:
                response = self.response
                self.scalar += np.einsum("biph,bijpq,bjqh->bij", response.conj(), kernel, response, optimize=True)
                self.scalar_weight += (power * selected).sum(axis=1)

    def coherent_subarrays(self):
        """Find translated, dual-feed apertures among the antennas heard in each band."""
        if self.virtual_covariance is None:
            return
        exposure = (self.exposure > 0).reshape(len(self.samples), -1, 2)
        paired = exposure.all(axis=2)
        # A missing antenna leaves a smaller aperture. A measured single feed
        # still contains directional information, so keep its original metric.
        bands = np.flatnonzero((paired == exposure.any(axis=2)).all(axis=1) & (paired.sum(axis=1) >= 4) & (self.samples >= 2))
        if not len(bands):
            return
        masks = paired[bands]
        if masks.all():
            yield from self._coherent_metric(bands, None, self.translation)
            return
        masks, groups = np.unique(masks, axis=0, return_inverse=True)
        for group, mask in enumerate(masks):
            cells = np.flatnonzero(mask)
            pair = _translated_pairs(tuple(map(tuple, self.positions[cells])))
            if pair is not None:
                yield from self._coherent_metric(bands[groups == group], cells, pair)

    def _coherent_metric(self, bands, cells, translation):
        # A common field f must satisfy x ∥ f[active] separately for each
        # snapshot x, regardless of packet gain or phase. The normalized
        # sum of its rank-one projectors has eigenvalue one for an exact fit.
        # Two disconnected feed groups give two such eigenvalues.
        if cells is None:
            exposure = self.exposure[bands]
            covariance = self.virtual_covariance[bands]
        else:
            feeds = (2 * cells[:, None] + np.arange(2)).ravel()
            exposure = self.exposure[np.ix_(bands, feeds)]
            covariance = self.virtual_covariance[np.ix_(bands, feeds, feeds)]
        scale = 1 / np.sqrt(exposure)
        normalized = covariance * scale[:, :, None] * scale[:, None, :]
        values, vectors = np.linalg.eigh(normalized)
        stable = (values[:, -1] > 0.95) & (values[:, -1] - values[:, -2] > 0.05)
        bands = bands[stable]
        if not len(bands):
            return
        measured = (vectors[stable, :, -1] * scale[stable]).reshape(len(bands), -1, 2)
        response = self.response[bands] if cells is None else self.response[np.ix_(bands, cells)]
        # For a 2-by-2 response, |det J| / ||J||²_F = k / (1 + k²),
        # where k is the condition number. Reject ill-conditioned feed pairs.
        det = response[..., 0, 0] * response[..., 1, 1] - response[..., 0, 1] * response[..., 1, 0]
        norm2 = np.sum(abs(response) ** 2, axis=(-1, -2))
        invertible = (abs(det) > norm2 * (1e4 / (1 + 1e8))).all(axis=1)
        bands = bands[invertible]
        if not len(bands):
            return
        response = response[invertible]
        x, y = measured[invertible].transpose(2, 0, 1)
        field = np.stack((response[..., 1, 1] * x - response[..., 0, 1] * y, response[..., 0, 0] * y - response[..., 1, 0] * x), axis=-1)
        field /= det[invertible, :, None]
        left, right = translation
        a, b = (field[:, cells].reshape(len(field), -1) for cells in (left, right))
        # The two translated fields span at most two dimensions. Their
        # 2-by-2 Gram matrix has the same nonzero eigenvalues as the full
        # covariance, so a single arrival needs no second eigendecomposition.
        aa = np.einsum("bi,bi->b", a.conj(), a).real
        bb = np.einsum("bi,bi->b", b.conj(), b).real
        ab = np.einsum("bi,bi->b", a.conj(), b)
        gap = np.hypot(aa - bb, 2 * abs(ab))
        use = (aa + bb - gap) > 0.1 * (aa + bb + gap)
        bands = bands[use]
        if not len(bands):
            return
        # X contains the two translated fields. MUSIC projects out their
        # span with I - X (XᴴX)⁻¹ Xᴴ. The loaded Capon inverse has the same
        # form with its diagonal load added to the 2-by-2 Gram matrix.
        fields = np.stack((a[use], b[use]), axis=-1)
        adjoint = fields.conj().swapaxes(-1, -2)
        gram = adjoint @ fields
        m = len(left)
        if self.method == "MVDR":
            loading = 0.1 * (aa[use] + bb[use]) / (2 * m)
            gram[:, (0, 1), (0, 1)] += loading[:, None]
        metric = np.eye(2 * m) - fields @ np.linalg.solve(gram, adjoint)
        yield bands, left if cells is None else cells[left], metric.reshape(len(bands), m, 2, m, 2).swapaxes(2, 3) / (2 * m)
