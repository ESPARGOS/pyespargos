"""Project measured baselines onto normalized beamspace coordinates and fit the incident polarization."""

from functools import lru_cache

import numpy as np

from espargos import constants


class AngularCost:
    """Sum the measured frequency bands before fitting one incident polarization."""

    def __init__(self):
        self.scalar = 0.0
        self.joint = 0.0
        self.gram = np.zeros((2, 2), complex)
        self.scalar_weight = self.joint_weight = 0.0
        self.rank = 0

    def accumulate(self, scan, project):
        self.rank = max(self.rank, scan.rank)
        scalar, joint = scan.scalar_weight.sum(), scan.joint_weight.sum()
        gram = scan.gram.sum(axis=0)
        scalar_kernel = scan.scalar
        kernel = None
        if joint:
            response = scan.response
            kernel = response.conj().swapaxes(-1, -2)[:, :, None] @ scan.kernel @ response[:, None]

        for bands, cells, metric in scan.coherent_subarrays():
            weight = scan.scalar_weight[bands] + scan.joint_weight[bands]
            # In these bands the translated H/V aperture replaces the
            # original measurements. Their total statistical weight is kept.
            if kernel is None:
                kernel = np.zeros_like(scan.kernel)
            kernel[bands] = 0
            kernel[np.ix_(bands, cells, cells)] = metric * weight[:, None, None, None, None]
            if scalar_kernel is scan.scalar:
                scalar_kernel = scan.scalar.copy()
            scalar_kernel[bands] = 0
            gram += np.eye(2) * weight.sum() / 2 - scan.gram[bands].sum(axis=0)
            moved = scan.scalar_weight[bands].sum()
            scalar = max(0, scalar - moved)
            joint += moved
            self.rank = max(self.rank, 2)

        if scalar:
            self.scalar += project(scalar_kernel[..., None])[..., 0].real
            self.scalar_weight += scalar
        if joint:
            # Three independent coefficients describe the Hermitian H/V cost.
            self.joint += project(kernel[..., (0, 0, 1), (0, 1, 1)])
            self.gram += gram
            self.joint_weight += joint

    def finish(self, visible=None, *, return_polarization=True):
        total = self.scalar_weight + self.joint_weight
        if not total or not self.rank:
            return None, None, None
        cost = self.scalar
        jones = None
        if self.joint_weight:
            # Normalize the two feed sensitivities once. This triangular
            # change of basis turns the generalized eigenproblem Q p = λ G p
            # into an ordinary Hermitian matrix at every look direction.
            chol = np.linalg.cholesky(self.gram)
            l, m, n = chol[0, 0].real, chol[1, 0], chol[1, 1].real
            projected = self.joint
            a = projected[..., 0].real / l**2
            b = (projected[..., 1] / l - m.conj() * a) / n
            d = (projected[..., 2].real - abs(m) ** 2 * a - 2 * n * (m * b).real) / n**2
            half_gap = np.hypot((a - d) / 2, abs(b))
            loss = (a + d) / 2 - half_gap
            cost = cost + self.joint_weight * loss
            if return_polarization:
                # Take the longer column of (largest eigenvalue * I - normalized).
                # Both columns point along the minimum-cost polarization.
                diagonal = half_gap + abs((a - d) / 2)
                jones = np.stack((np.where(a <= d, diagonal, -b), np.where(a <= d, -b.conj(), diagonal)), axis=-1)
                jones[..., 1] /= n
                jones[..., 0] = (jones[..., 0] - m.conj() * jones[..., 1]) / l
                norm = np.linalg.norm(jones, axis=-1, keepdims=True)
                jones /= np.where(norm > 0, norm, 1)
                jones[half_gap < 5e-9] = 0
        # Equal sensor noise gives unit cost in every direction. Only display
        # contrast supported by the measurements, inside the physical disk.
        cost = np.maximum(cost / total, 1e-10)
        physical = cost if visible is None else cost[visible]
        if not physical.size or np.ptp(physical) <= 1e-10 * max(1.0, physical.max()):
            return None, None, None
        power = np.maximum(1 / cost - 1, 0)
        if visible is not None:
            power = np.where(visible, power, 0)
        if not power.max():
            return None, None, None
        return power / power.max(), jones, cost


class PlanarGrid:
    """Group identical baselines once for all frequency bands on a planar aperture."""

    def __init__(self, positions, u, v):
        self.u, self.v = np.asarray(u), np.asarray(v)
        differences = positions[None] - positions[:, None]
        # Round picometres only to collect identical translated baselines.
        # Sorting by vertical separation makes every row a contiguous slice.
        baselines, groups = np.unique(np.round(differences.reshape(-1, 2)[:, ::-1], 12), axis=0, return_inverse=True)
        self.order = np.argsort(groups)
        self.starts = np.r_[0, 1 + np.flatnonzero(np.diff(groups[self.order]))]
        y, first = np.unique(baselines[:, 0], return_index=True)
        self.rows = []
        for dy, start, stop in zip(y, first, (*first[1:], len(baselines))):
            self.rows.append((slice(start, stop), tuple(baselines[start:stop, 1]), dy))
        # Rows on a rectangular array share a horizontal phase table. Zero
        # vertical separation has no elevation dependence and needs no table.
        horizontal = sum(map(len, {dx for _, dx, _ in self.rows})) * len(u)
        vertical = np.count_nonzero(y) * len(v)
        self.bytes_per_band = (horizontal + vertical) * np.dtype(complex).itemsize

    def projector(self, frequencies):
        k = (2j * np.pi / constants.SPEED_OF_LIGHT) * np.asarray(frequencies)[:, None, None]
        horizontal_tables = {}
        projections = []
        for lags, dx, dy in self.rows:
            if dx not in horizontal_tables:
                horizontal_tables[dx] = np.exp(k * self.u[None, :, None] * dx)
            vertical = np.exp(k[:, 0] * dy * self.v).T.copy() if dy else None
            projections.append((lags, horizontal_tables[dx], vertical))

        def project(kernel):
            bands, n, _, terms = kernel.shape
            sums = np.add.reduceat(kernel.reshape(bands, n * n, terms)[:, self.order], self.starts, axis=1)
            result = np.zeros((len(self.u), len(self.v), terms), complex)
            for lags, horizontal, vertical in projections:
                row = horizontal @ sums[:, lags]
                if vertical is None:
                    result += row.sum(axis=0)[:, None]
                else:
                    # Small products per vertical separation avoid dispatching
                    # the entire image to a multithreaded matrix multiply.
                    result += vertical @ np.ascontiguousarray(row.swapaxes(0, 1))
            return result

        return project


@lru_cache(maxsize=2)
def planar_scan(positions, frequencies, u, v):
    """Share the direction grid across estimators and repeated one-shot calls."""
    layout = PlanarGrid(np.asarray(positions).reshape(-1, 2), u, v)
    # Limit both the per-band matrices of the feed scan and the phase tables.
    # Regular panels usually fit the entire band's tables in memory. Long
    # irregular apertures can generate a batch at a time instead.
    budget = 16 << 20
    working_bytes = 9 * len(positions) ** 2 * np.dtype(complex).itemsize
    batch = max(1, budget // max(1, working_bytes, layout.bytes_per_band))
    cache = None if len(frequencies) * layout.bytes_per_band <= budget else 0
    return batch, lru_cache(maxsize=cache)(layout.projector)
