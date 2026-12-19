"""Receive beamforming on an ESPARGOS aperture."""

from operator import index

import numpy as np

from espargos.hardware.espargos_one.antenna import supports_frequency
from espargos.algorithms.beamforming import beamspace_axis, steering_vectors_2d, taper_window
from espargos.array_geometry import AntennaOrientation, ArrayGeometry
from espargos.constants import ANTENNA_SEPARATION
from espargos.polarization import jones_response
from .estimator import DirectionEstimate, _PacketScan, _estimate_window, _validate_source_count, beamform
from .measurements import SpatialMeasurement, MeasurementAxes


def _shape(value):
    rows, columns = map(index, value)
    if min(rows, columns) < 1:
        raise ValueError("Both dimensions must be positive")
    return rows, columns


class DirectionEstimator:
    """Estimate arrival directions on a pool geometry or upright (rows, columns) grid.

    Supply calibrated samples in occupied grid order from one clock group.
    For a rectangular shape, orientations can specify the mounting orientation
    of each antenna. Resolution is (horizontal pixels, vertical pixels). With the
    Bartlett method, ``taper`` lowers the sidelobes at the cost of a wider main
    lobe, see :func:`~espargos.algorithms.beamforming.taper_window`. Reuse one instance
    per processing worker to reuse the steering grid and packet calculations.
    """

    def __init__(self, geometry, *, method="MUSIC", resolution=(64, 32), source_count=None, spatial_smoothing=True, orientations=None, taper=None, sidelobe_db=30.0):
        if method not in ("Bartlett", "MUSIC", "MVDR", "Root-MUSIC"):
            raise ValueError("Unknown beamforming method")
        if taper is not None and method != "Bartlett":
            raise ValueError("A taper applies to the Bartlett method only")
        if isinstance(geometry, ArrayGeometry):
            if orientations is not None:
                raise ValueError("Pool geometry already specifies antenna orientations")
            if geometry.indices is None or not geometry.occupancy_mask.any():
                raise ValueError("Beamforming requires an aperture with known antenna positions")
            self._occupied = geometry.occupancy_mask
            self._orientations = geometry.orientations.copy()
        else:
            self._occupied = np.ones(_shape(geometry), dtype=bool)
            self._orientations = np.full(self._occupied.shape, AntennaOrientation.N, dtype=object) if orientations is None else np.array(orientations, dtype=object, copy=True)
            if self._orientations.shape != self._occupied.shape:
                raise ValueError("Supply one antenna orientation per grid cell")
        if method == "Root-MUSIC":
            shape = self.root_music_shape(self._occupied)
            if shape is None:
                raise ValueError("2-D Root-MUSIC requires a filled rectangle with at least two rows and columns")
            self._orientations = self._orientations[self._occupied].reshape(shape)
            self._occupied = np.ones(shape, dtype=bool)
        self._method = method
        self._resolution = _shape(resolution)
        self._source_count = _validate_source_count(source_count)
        self._spatial_smoothing = spatial_smoothing
        rows, columns = np.nonzero(self._occupied)
        window = taper_window(np.column_stack((columns, rows)), taper, sidelobe_db)
        # A mean of one keeps the power of the main lobe.
        self._window = None if taper is None else window / window.mean()
        self._grid_frequency = self._packet_frequencies = None

    @staticmethod
    def root_music_shape(occupied):
        """Dimensions of the filled rectangular aperture, or None if Root-MUSIC cannot use it."""
        rows, cols = np.nonzero(occupied)
        if not len(rows):
            return None
        height, width = np.ptp(rows) + 1, np.ptp(cols) + 1
        return (height, width) if min(height, width) >= 2 and height * width == len(rows) else None

    @property
    def beamspace_axes(self) -> tuple[np.ndarray, np.ndarray]:
        """Normalized horizontal and vertical beamspace axes at the spectrum pixel centers."""
        return tuple(beamspace_axis(n) for n in self._resolution)

    def _steering(self, frequency):
        if self._grid_frequency != frequency:
            grid = steering_vectors_2d(*self._occupied.shape, *self._resolution, frequency_hz=frequency, pixel_centers=True)
            if self._window is not None:
                grid[self._occupied] *= self._window[:, None, None]
            self._grid = grid if self._occupied.all() else grid[self._occupied]
            self._grid_frequency = frequency
        return self._grid

    def estimate(self, measurement, *, count=None, band=0, return_polarization=True) -> DirectionEstimate:
        """Scan one spatial measurement or the last count acquisitions in a history."""
        orientations = self._orientations if self._occupied.all() else self._orientations[self._occupied]
        # Selecting occupied cells flattens the steering grid. Keep its known
        # angular coordinates so a sparse scan can still report bearings.
        axes = None if self._occupied.all() else self.beamspace_axes
        return beamform(
            measurement, self._steering, direction_axes=axes, method=self._method, band=band, count=count, orientations=orientations, source_count=self._source_count, spatial_smoothing=self._spatial_smoothing, return_polarization=return_polarization
        )

    def estimate_packets(self, csi, *, feeds, frequencies_hz, return_polarization=True) -> DirectionEstimate:
        """Scan one packet (frequency, antenna) or a window (packet, frequency, antenna).

        Supply one feed per antenna in each packet. MUSIC and MVDR scan the
        individual subcarriers. Root-MUSIC fits the pooled spatial covariance
        at the band's mean RF frequency and returns directions and strengths.
        Use a narrow enough band for one steering model across the aperture.
        """
        frequencies = np.asarray(frequencies_hz, dtype=float)
        if frequencies.ndim != 1 or not np.isfinite(frequencies).all() or np.any(frequencies <= 0):
            raise ValueError("Supply one positive RF frequency per CSI band")
        samples, feeds = np.asarray(csi), np.asarray(feeds)
        if samples.ndim == 2:
            samples, feeds = samples[None], feeds[None]
        if samples.ndim != 3 or samples.shape[1] != frequencies.size:
            raise ValueError("Expected one CSI row per frequency in each packet")
        if self._method == "Root-MUSIC":
            if samples.shape[2] != self._occupied.size or feeds.shape != (len(samples), samples.shape[2]) or feeds.dtype.kind not in "ui" or samples.dtype.kind not in "fciu":
                raise ValueError("Expected one CSI value and integer feed per occupied antenna")
            covered = supports_frequency(frequencies)
            if not covered.any():
                raise ValueError("No CSI frequencies fall within the measured antenna response")
            if not covered.all():
                samples, frequencies = samples[:, covered], frequencies[covered]
            return self._root_packets(samples, feeds, frequencies, return_polarization)
        key = tuple(frequencies)
        if self._packet_frequencies != key:
            covered = supports_frequency(frequencies)
            if not covered.any():
                raise ValueError("No CSI frequencies fall within the measured antenna response")
            selected = slice(None) if covered.all() else covered
            bands = frequencies[selected]
            rows, columns = np.nonzero(self._occupied)
            positions = np.column_stack((columns, rows)) * ANTENNA_SEPARATION
            response = jones_response(self._orientations, bands)[self._occupied].swapaxes(0, 1)
            u, v = self.beamspace_axes
            self._packets = _PacketScan(positions, bands, response, u, v, method=self._method, source_count=self._source_count, spatial_smoothing=self._spatial_smoothing)
            self._bands = selected
            self._packet_frequencies = key
        return self._packets.estimate(samples[:, self._bands], feeds, return_polarization=return_polarization)

    def _root_packets(self, samples, feeds, frequencies, return_polarization):
        # A common timing offset rotates every antenna on a subcarrier equally.
        # Its phase cancels in the outer product before we combine subcarriers.
        valid = np.isfinite(samples) & (samples != 0) & np.isin(feeds[:, None], (2, 3))
        coverage = valid.sum(axis=(0, 2))
        if not coverage.any():
            return DirectionEstimate()
        center = np.average(frequencies, weights=coverage)
        axes = MeasurementAxes(range(samples.shape[2]), [center], phase_reference_id=None)
        if np.all(feeds == feeds[:, :1]) and np.all(self._orientations == self._orientations.flat[0]):
            values = np.where(valid, samples, np.nan).transpose(2, 0, 1)
            covariance = SpatialMeasurement.from_samples(axes, values.reshape(1, samples.shape[2], -1))
            return self.estimate(covariance, return_polarization=return_polarization)
        # One measured field provides the phase reference between packets for
        # feed reconstruction. Skip null tones, including the OFDM DC carrier.
        candidates = np.flatnonzero(coverage == coverage.max())
        anchor = candidates[np.argmin(abs(frequencies[candidates] - center))]
        measurements = []
        for packet, mask, routes in zip(samples, valid, feeds):
            values = np.where(mask, packet, np.nan)
            measurements.append(SpatialMeasurement.from_samples(axes, values.T[None], feeds=routes, channel_response=values[anchor : anchor + 1]))
        return _estimate_window(measurements, self._steering, self._method, 0, self._orientations, self._source_count, self._spatial_smoothing, return_polarization)
