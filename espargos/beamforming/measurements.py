"""Calibrated spatial measurements and bounded integration across acquisitions."""

from dataclasses import dataclass
from functools import cached_property
import math

import numpy as np


@dataclass(frozen=True)
class MeasurementAxes:
    """Ordered antenna identities and RF bands in one calibrated phase domain.

    Use a distinct coherence key for independent clocks or a new calibration.
    Frequency values are band centers in Hz. Geometry and steering vectors use
    the same antenna order as the measurements.
    """

    antennas: tuple
    frequencies_hz: tuple
    coherence: object

    def __post_init__(self):
        antennas = tuple(self.antennas)
        frequencies = tuple(map(float, self.frequencies_hz))
        if not antennas or len(set(antennas)) != len(antennas):
            raise ValueError("Antenna identifiers must be nonempty and unique")
        if not frequencies or not all(math.isfinite(f) and f > 0 for f in frequencies):
            raise ValueError("Expected positive RF frequencies in Hz")
        object.__setattr__(self, "antennas", antennas)
        object.__setattr__(self, "frequencies_hz", frequencies)


def _readonly(value):
    array = np.array(value, copy=True)
    array.setflags(write=False)
    return array


def _pairwise_covariance(sums, counts):
    """Estimate a PSD covariance when antenna pairs have unequal sample support."""
    covariance = np.divide(sums, counts, out=np.zeros_like(sums, dtype=np.result_type(sums, np.float32)), where=counts > 0)
    if np.min(counts) != np.max(counts):
        # Independent means for each pair need not form a positive matrix.
        values, vectors = np.linalg.eigh(covariance)
        if values[0] < 0:
            covariance = (vectors * np.maximum(values, 0)) @ vectors.conj().T
    return covariance


@dataclass(frozen=True, eq=False)
class ComplexField:
    """One coherent field with shape (frequency, antenna). Missing values are NaN.

    Feeds are the effective RF inputs in antenna order, e.g. 2 and 3 for the
    two ESPARGOS antenna feeds. Absolute phase may differ between captures.
    """

    axes: MeasurementAxes
    values: np.ndarray
    feeds: np.ndarray | None = None

    def __post_init__(self):
        values = _readonly(self.values)
        if values.shape != (len(self.axes.frequencies_hz), len(self.axes.antennas)) or values.dtype.kind not in "fciu":
            raise ValueError("Expected numeric field values with one row per band and one column per antenna")
        object.__setattr__(self, "values", values)
        if self.feeds is not None:
            feeds = _readonly(self.feeds)
            if feeds.shape != values.shape[1:] or feeds.dtype.kind not in "iu":
                raise ValueError("Expected one integer RF input per antenna")
            present = np.isfinite(values).any(axis=0)
            if not np.isin(feeds[present], (0, 1, 2, 3)).all():
                raise ValueError("Field measurements must identify each effective RF input")
            object.__setattr__(self, "feeds", feeds)

    @cached_property
    def covariance(self):
        """One outer product per band, retaining the feed identity and missing pairs."""
        return CovarianceEstimate.from_samples(self.axes, self.values[..., None], feeds=self.feeds)


@dataclass(frozen=True, eq=False)
class CovarianceEstimate:
    """Unnormalized sums of x xᴴ, with sample support for each antenna pair.

    Counts can be scalar, per band (bands, 1, 1), or per pair. Optional
    squared_power_sum accumulates squared snapshot powers per band. A producer
    can weight them for correlated observations when estimating sample support.
    """

    axes: MeasurementAxes
    sums: np.ndarray
    counts: np.ndarray
    squared_power_sum: np.ndarray | None = None
    feeds: tuple | None = None

    def __post_init__(self):
        n = len(self.axes.antennas)
        sums, counts = _readonly(self.sums), _readonly(self.counts)
        bands = len(self.axes.frequencies_hz)
        if sums.shape != (bands, n, n) or counts.shape not in ((), (bands, 1, 1), (n, n), (bands, n, n)):
            raise ValueError("Covariance sums and counts must match the measurement axes")
        if sums.dtype.kind not in "fci" or not np.isfinite(sums).all():
            raise ValueError("Covariance sums must be finite numeric values")
        if counts.dtype.kind not in "fiu" or not np.all(np.isfinite(counts)) or np.any(counts < 0):
            raise ValueError("Sample counts must be nonnegative and finite")
        object.__setattr__(self, "sums", sums)
        object.__setattr__(self, "counts", counts)
        if self.feeds is not None:
            raw_feeds = np.asarray(self.feeds)
            if raw_feeds.shape != (n,) or raw_feeds.dtype.kind not in "iu":
                raise ValueError("Expected integer feed identifiers per antenna")
            feeds = tuple(map(int, raw_feeds))
            object.__setattr__(self, "feeds", feeds)
        if self.squared_power_sum is not None:
            power = _readonly(self.squared_power_sum)
            if power.shape != sums.shape[:1] or power.dtype.kind not in "fiu" or not np.isfinite(power).all() or np.any(power < 0):
                raise ValueError("Expected one finite nonnegative squared power sum per band")
            object.__setattr__(self, "squared_power_sum", power)

    @classmethod
    def from_iq(cls, samples, *, frequency_hz, coherence, antennas=None, feeds=None):
        """Summarize one aligned burst in (antenna, sample) order at one RF frequency."""
        samples = np.asarray(samples)
        if samples.ndim != 2:
            raise ValueError("Expected IQ in antenna, sample order")
        axes = MeasurementAxes(range(len(samples)) if antennas is None else antennas, (frequency_hz,), coherence)
        return cls.from_samples(axes, samples[None], feeds=feeds)

    @classmethod
    def from_samples(cls, axes, samples, *, feeds=None):
        """Form second moments from (band, antenna, sample) aligned complex values."""
        x = np.asarray(samples)
        if x.dtype.kind not in "fciu":
            raise ValueError("Expected numeric samples")
        if x.dtype.kind in "iu":
            x = x.astype(float)
        if x.ndim != 3 or x.shape[:2] != (len(axes.frequencies_hz), len(axes.antennas)):
            raise ValueError("Expected samples in band, antenna, sample order")
        valid = np.isfinite(x)
        if valid.all():
            counts = x.shape[-1]
        else:
            x = np.where(valid, x, 0)
            valid = valid.astype(np.int64)
            counts = valid @ valid.swapaxes(-1, -2)
        return cls(axes, x @ x.conj().swapaxes(-1, -2), counts, feeds=feeds)

    @classmethod
    def from_switched_samples(cls, axes, samples, feeds):
        """Scalar spatial covariance when antennas can switch RF inputs.

        Samples have shape (band, antenna, ...). Feeds broadcast to
        (antenna, ...) and identify the physical input for each snapshot.
        Only pairs on the same antenna feed contribute. For a polarization
        estimate, retain the original complex fields and their feed IDs.
        """
        x = np.asarray(samples)
        if x.ndim < 3 or x.shape[:2] != (len(axes.frequencies_hz), len(axes.antennas)):
            raise ValueError("Expected a band and an antenna axis before the snapshots")
        feeds = np.asarray(feeds)
        if feeds.dtype.kind not in "iu":
            raise ValueError("Expected integer RF input identifiers")
        routes = np.broadcast_to(feeds, x.shape[1:])
        shape = (*x.shape[:2], -1)
        if routes.size and (routes.flat[0] in (2, 3)) and np.all(feeds == routes.flat[0]):
            return cls.from_samples(axes, x.reshape(shape))
        estimates = []
        for feed in (2, 3):
            if np.any(feeds == feed):
                routed = np.where(routes == feed, x, np.nan)
                estimates.append(cls.from_samples(axes, routed.reshape(shape)))
        if not estimates:
            n = len(axes.antennas)
            return cls(axes, np.zeros((len(axes.frequencies_hz), n, n), complex), 0)
        return cls.combine(estimates)

    @classmethod
    def combine(cls, estimates):
        """Add independent observations, weighting each pair by its sample support."""
        estimates = iter(estimates)
        first = next(estimates, None)
        if first is None:
            raise ValueError("Supply at least one covariance estimate")
        sums = None
        counts = first.counts
        power = first.squared_power_sum
        for other in estimates:
            if other.axes != first.axes or other.feeds != first.feeds:
                raise ValueError("Covariances must share axes and feeds. Use by_feed() when feed assignments change.")
            if sums is None:
                # Bursts can contain thousands of low-precision snapshots.
                # Accumulate independently of the input ADC or counter width.
                sums = first.sums.astype(np.complex128)
                counts = counts.astype(np.float64 if counts.dtype.kind == "f" else np.int64)
                power = None if power is None else power.astype(np.float64)
            sums += other.sums
            counts = counts + other.counts
            if other.squared_power_sum is None:
                power = None
            elif power is not None:
                power += other.squared_power_sum
        return first if sums is None else cls(first.axes, sums, counts, power, first.feeds)

    @property
    def pair_counts(self):
        """Read-only sample counts in (band, antenna, antenna) order."""
        return np.broadcast_to(self.counts, self.sums.shape)

    def mean(self):
        """Pairwise means. Unobserved pairs are NaN."""
        return np.divide(self.sums, self.counts, out=np.full_like(self.sums, np.nan, dtype=np.result_type(self.sums, np.float64)), where=self.counts > 0)

    def same_feed(self):
        """Keep spatial pairs that observed the same antenna feed in this acquisition."""
        if self.feeds is None:
            return self
        routes = np.asarray(self.feeds)
        if routes[0] in (2, 3) and np.all(routes == routes[0]):
            return CovarianceEstimate(self.axes, self.sums, self.counts, self.squared_power_sum)
        antenna = np.isin(routes, (2, 3))
        same = (routes[:, None] == routes) & antenna[:, None] & antenna
        return CovarianceEstimate(self.axes, self.sums * same, self.counts * same)

    def by_feed(self):
        """Use separate R/L channels per antenna, preserving measured cross-feed phases.

        Only the observed pairs carry support. Isolation and reference inputs
        do not measure antenna polarization.
        """
        if self.feeds is None:
            raise ValueError("Effective feed identifiers are required")
        axes = MeasurementAxes(tuple((ant, feed) for ant in self.axes.antennas for feed in (2, 3)), self.axes.frequencies_hz, self.axes.coherence)
        feeds = np.asarray(self.feeds)
        ant = np.flatnonzero(np.isin(feeds, (2, 3)))
        dest = 2 * ant + feeds[ant] - 2
        n = len(axes.antennas)
        sums = np.zeros((len(axes.frequencies_hz), n, n), self.sums.dtype)
        counts = np.zeros(sums.shape, self.counts.dtype)
        sums[:, dest[:, None], dest] = self.sums[:, ant[:, None], ant]
        counts[:, dest[:, None], dest] = self.pair_counts[:, ant[:, None], ant]
        return CovarianceEstimate(axes, sums, counts)
