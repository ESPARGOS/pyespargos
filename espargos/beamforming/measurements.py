"""Calibrated spatial measurements and bounded integration across acquisitions."""

from dataclasses import dataclass
from functools import cached_property
import math

import numpy as np


@dataclass(frozen=True)
class MeasurementAxes:
    """Ordered antenna identities and RF bands in one calibrated phase domain.

    Use a distinct phase_reference_id key for independent clocks or a new calibration.
    Frequency values are band centers in Hz. Geometry and steering vectors use
    the same antenna order as the measurements.
    """

    antennas: tuple
    frequencies_hz: tuple
    phase_reference_id: object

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


def _sample_products(x):
    if x.dtype.kind in "iu":
        x = x.astype(float)
    valid = np.isfinite(x)
    if valid.all():
        counts = x.shape[-1]
    else:
        x = np.where(valid, x, 0)
        valid = valid.astype(np.int64)
        counts = valid @ valid.swapaxes(-1, -2)
    return x @ x.conj().swapaxes(-1, -2), counts


@dataclass(frozen=True, eq=False, init=False)
class SpatialMeasurement:
    """A calibrated array measurement with a channel response, spatial covariance, or both.

    The optional channel_response has shape (frequency, antenna). Missing antenna
    values are NaN. Covariance sums and sample counts describe simultaneous
    measurements of antenna pairs. When only a response is supplied, its outer
    products are computed on first use.
    """

    axes: MeasurementAxes
    channel_response: np.ndarray | None
    feeds: np.ndarray | None
    squared_power_sum: np.ndarray | None
    _moments: tuple | None

    def __init__(self, axes, sums=None, counts=None, squared_power_sum=None, feeds=None, *, channel_response=None):
        n, bands = len(axes.antennas), len(axes.frequencies_hz)
        if (sums is None) != (counts is None) or (sums is None and channel_response is None):
            raise ValueError("Provide a channel response or both covariance sums and counts")
        if channel_response is not None:
            channel_response = _readonly(channel_response)
            if channel_response.shape != (bands, n) or channel_response.dtype.kind not in "fciu":
                raise ValueError("Expected numeric channel response in frequency, antenna order")
        if feeds is not None:
            feeds = _readonly(feeds)
            if feeds.shape != (n,) or feeds.dtype.kind not in "iu":
                raise ValueError("Expected integer feed identifiers per antenna")
            if channel_response is not None and not np.isin(feeds[np.isfinite(channel_response).any(axis=0)], (0, 1, 2, 3)).all():
                raise ValueError("Measured antennas must identify their effective RF inputs")
        moments = None
        if sums is not None:
            sums, counts = _readonly(sums), _readonly(counts)
            if sums.shape != (bands, n, n) or counts.shape not in ((), (bands, 1, 1), (n, n), (bands, n, n)):
                raise ValueError("Covariance sums and counts must match the measurement axes")
            if sums.dtype.kind not in "fci" or not np.isfinite(sums).all():
                raise ValueError("Covariance sums must be finite numeric values")
            if counts.dtype.kind not in "fiu" or not np.isfinite(counts).all() or np.any(counts < 0):
                raise ValueError("Sample counts must be nonnegative and finite")
            moments = sums, counts
        if squared_power_sum is not None:
            squared_power_sum = _readonly(squared_power_sum)
            if moments is None or squared_power_sum.shape != (bands,) or squared_power_sum.dtype.kind not in "fiu" or not np.isfinite(squared_power_sum).all() or np.any(squared_power_sum < 0):
                raise ValueError("Expected one finite nonnegative squared power sum per measured covariance band")
        object.__setattr__(self, "axes", axes)
        object.__setattr__(self, "channel_response", channel_response)
        object.__setattr__(self, "feeds", feeds)
        object.__setattr__(self, "squared_power_sum", squared_power_sum)
        object.__setattr__(self, "_moments", moments)

    @classmethod
    def from_covariance_sums(cls, axes, covariance_sums, sample_counts, squared_power_sum=None, *, feeds=None, channel_response=None) -> "SpatialMeasurement":
        """Use accumulated antenna-pair products and their sample counts."""
        return cls(axes, covariance_sums, sample_counts, squared_power_sum, feeds, channel_response=channel_response)

    @classmethod
    def from_frequency_response(cls, response, *, frequencies_hz, antennas=None, phase_reference_id=None, feeds=None) -> "SpatialMeasurement":
        """Use complex channel estimates in (frequency, antenna) order."""
        response = np.asarray(response)
        if response.ndim != 2:
            raise ValueError("Expected channel response in frequency, antenna order")
        axes = MeasurementAxes(range(response.shape[1]) if antennas is None else antennas, frequencies_hz, phase_reference_id)
        return cls(axes, channel_response=response, feeds=feeds)

    @cached_property
    def _covariance_terms(self):
        if self._moments is not None:
            return self._moments
        sums, counts = _sample_products(self.channel_response[..., None])
        return _readonly(sums), _readonly(counts)

    @property
    def covariance_sums(self) -> np.ndarray:
        return self._covariance_terms[0]

    @property
    def sample_counts(self) -> np.ndarray:
        return self._covariance_terms[1]

    @classmethod
    def from_iq(cls, samples, *, frequency_hz, phase_reference_id=None, antennas=None, feeds=None, channel_response=None) -> "SpatialMeasurement":
        """Summarize aligned (antenna, sample) IQ at one RF frequency.

        Supply channel_response in (1, antenna) order when the burst also
        has an independently estimated channel. Covariance uses all IQ samples.
        """
        samples = np.asarray(samples)
        if samples.ndim != 2:
            raise ValueError("Expected IQ in antenna, sample order")
        axes = MeasurementAxes(range(len(samples)) if antennas is None else antennas, (frequency_hz,), phase_reference_id)
        return cls.from_samples(axes, samples[None], feeds=feeds, channel_response=channel_response)

    @classmethod
    def from_samples(cls, axes, samples, *, feeds=None, channel_response=None) -> "SpatialMeasurement":
        """Form second moments from (band, antenna, sample) aligned complex values."""
        x = np.asarray(samples)
        if x.dtype.kind not in "fciu":
            raise ValueError("Expected numeric samples")
        if x.ndim != 3 or x.shape[:2] != (len(axes.frequencies_hz), len(axes.antennas)):
            raise ValueError("Expected samples in band, antenna, sample order")
        sums, counts = _sample_products(x)
        return cls(axes, sums, counts, feeds=feeds, channel_response=channel_response)

    @classmethod
    def from_switched_samples(cls, axes, samples, feeds) -> "SpatialMeasurement":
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
    def combine(cls, estimates) -> "SpatialMeasurement":
        """Add independent observations, weighting each pair by its sample support."""
        estimates = iter(estimates)
        first = next(estimates, None)
        if first is None:
            raise ValueError("Supply at least one covariance estimate")
        sums = None
        counts = first.sample_counts
        power = first.squared_power_sum
        for other in estimates:
            if other.axes != first.axes or not np.array_equal(other.feeds, first.feeds):
                raise ValueError("Covariances must share axes and feeds. Use by_feed() when feed assignments change.")
            if sums is None:
                # Bursts can contain thousands of low-precision snapshots.
                # Accumulate independently of the input ADC or counter width.
                sums = first.covariance_sums.astype(np.complex128)
                counts = counts.astype(np.float64 if counts.dtype.kind == "f" else np.int64)
                power = None if power is None else power.astype(np.float64)
            sums += other.covariance_sums
            counts = counts + other.sample_counts
            if other.squared_power_sum is None:
                power = None
            elif power is not None:
                power += other.squared_power_sum
        return first if sums is None else cls(first.axes, sums, counts, power, first.feeds)

    @property
    def pair_counts(self) -> np.ndarray:
        """Read-only sample counts in (band, antenna, antenna) order."""
        return np.broadcast_to(self.sample_counts, self.covariance_sums.shape)

    def covariance(self) -> np.ndarray:
        """Pairwise means. Unobserved pairs are NaN."""
        return np.divide(self.covariance_sums, self.sample_counts, out=np.full_like(self.covariance_sums, np.nan, dtype=np.result_type(self.covariance_sums, np.float64)), where=self.sample_counts > 0)

    def same_feed(self) -> "SpatialMeasurement":
        """Keep spatial pairs that observed the same antenna feed in this acquisition."""
        if self.feeds is None:
            return self
        return self._same_feed_covariance

    @cached_property
    def _same_feed_covariance(self):
        routes = np.asarray(self.feeds)
        if routes[0] in (2, 3) and np.all(routes == routes[0]):
            return SpatialMeasurement.from_covariance_sums(self.axes, self.covariance_sums, self.sample_counts, self.squared_power_sum)
        antenna = np.isin(routes, (2, 3))
        same = (routes[:, None] == routes) & antenna[:, None] & antenna
        return SpatialMeasurement.from_covariance_sums(self.axes, self.covariance_sums * same, self.sample_counts * same)

    def by_feed(self) -> "SpatialMeasurement":
        """Use separate R/L channels per antenna, preserving measured cross-feed phases.

        Only the observed pairs carry support. Isolation and reference inputs
        do not measure antenna polarization.
        """
        if self.feeds is None:
            raise ValueError("Effective feed identifiers are required")
        axes = MeasurementAxes(tuple((ant, feed) for ant in self.axes.antennas for feed in (2, 3)), self.axes.frequencies_hz, self.axes.phase_reference_id)
        feeds = np.asarray(self.feeds)
        ant = np.flatnonzero(np.isin(feeds, (2, 3)))
        dest = 2 * ant + feeds[ant] - 2
        n = len(axes.antennas)
        sums = np.zeros((len(axes.frequencies_hz), n, n), self.covariance_sums.dtype)
        counts = np.zeros(sums.shape, self.sample_counts.dtype)
        sums[:, dest[:, None], dest] = self.covariance_sums[:, ant[:, None], ant]
        counts[:, dest[:, None], dest] = self.pair_counts[:, ant[:, None], ant]
        return SpatialMeasurement.from_covariance_sums(axes, sums, counts)
