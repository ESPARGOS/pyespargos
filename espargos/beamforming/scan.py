"""Receive beamforming on an ESPARGOS aperture."""

from operator import index

import numpy as np

from .._antenna_response import FREQUENCIES
from ..algorithms.beamforming import steering_vectors_2d
from ..array_geometry import AntennaOrientation, ArrayGeometry
from ..constants import ANTENNA_SEPARATION
from ..polarization import jones_response
from .estimator import SnapshotBeamformer, beamform


def _shape(value):
    rows, columns = map(index, value)
    if min(rows, columns) < 1:
        raise ValueError("Both dimensions must be positive")
    return rows, columns


class Beamformer:
    """Estimate arrival directions on a pool geometry or upright (rows, columns) grid.

    Supply calibrated samples in occupied grid order from one clock group.
    For a rectangular shape, orientations can specify the mounting orientation
    of each antenna. Resolution is (horizontal pixels, vertical pixels). Reuse one instance
    per processing worker to reuse the steering grid and packet calculations.
    """

    def __init__(self, geometry, *, method="MUSIC", resolution=(64, 32), multipath=True, orientations=None):
        if method not in ("Bartlett", "MUSIC", "MVDR", "Root-MUSIC"):
            raise ValueError("Unknown beamforming method")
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
        self._method = method
        self._resolution = _shape(resolution)
        self._multipath = multipath
        self._grid_frequency = self._packet_frequencies = None

    @property
    def direction_cosines(self):
        """Horizontal and vertical coordinates of the spectrum pixel centers."""
        return tuple((2 * np.arange(n) + 1) / n - 1 for n in self._resolution)

    def _steering(self, frequency):
        if self._grid_frequency != frequency:
            grid = steering_vectors_2d(*self._occupied.shape, *self._resolution, frequency_hz=frequency, pixel_centers=True)
            self._grid = grid if self._occupied.all() else grid[self._occupied]
            self._grid_frequency = frequency
        return self._grid

    def estimate(self, measurement, *, count=None, band=0, return_polarization=True):
        """Scan a field, covariance or the last count acquisitions in a history."""
        orientations = self._orientations if self._occupied.all() else self._orientations[self._occupied]
        return beamform(measurement, self._steering, method=self._method, band=band, count=count, orientations=orientations, multipath=self._multipath, return_polarization=return_polarization)

    def estimate_packets(self, csi, *, feeds, frequencies_hz, return_polarization=True):
        """Scan one packet (frequency, antenna) or a window (packet, frequency, antenna).

        Supply one feed per antenna in each packet. MUSIC and MVDR combine
        subcarriers within the measured frequency range of the antenna model.
        """
        frequencies = np.asarray(frequencies_hz, dtype=float)
        if frequencies.ndim != 1 or not np.isfinite(frequencies).all() or np.any(frequencies <= 0):
            raise ValueError("Supply one positive RF frequency per CSI band")
        samples, feeds = np.asarray(csi), np.asarray(feeds)
        if samples.ndim == 2:
            samples, feeds = samples[None], feeds[None]
        if samples.ndim != 3 or samples.shape[1] != frequencies.size:
            raise ValueError("Expected one CSI row per frequency in each packet")
        key = tuple(frequencies)
        if self._packet_frequencies != key:
            covered = (frequencies >= FREQUENCIES[0]) & (frequencies <= FREQUENCIES[-1])
            if not covered.any():
                raise ValueError("No CSI frequencies fall within the measured antenna response")
            selected = slice(None) if covered.all() else covered
            bands = frequencies[selected]
            rows, columns = np.nonzero(self._occupied)
            positions = np.column_stack((columns, rows)) * ANTENNA_SEPARATION
            response = jones_response(self._orientations, bands)[self._occupied].swapaxes(0, 1)
            u, v = self.direction_cosines
            self._packets = SnapshotBeamformer(positions, bands, response, u, v, method=self._method, multipath=self._multipath)
            self._bands = selected
            self._packet_frequencies = key
        return self._packets.estimate(samples[:, self._bands], feeds, return_polarization=return_polarization)
