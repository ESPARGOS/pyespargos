"""Matched-field projection shared by the WiFi cameras and radiation pattern."""

from functools import lru_cache
from typing import NamedTuple

import numpy as np

import espargos
from .polarization import PolarizationMixin


@lru_cache(maxsize=1)
def direction_grid(rows, columns, azimuth, elevation, frequency):
    return espargos.algorithms.beamforming.steering_vectors_2d(rows, columns, azimuth, elevation, frequency_hz=frequency, pixel_centers=True)


def _delay_window(aperture):
    """Keep the 33 central delay taps used for the camera's fast CSI display."""
    if aperture.shape[2] <= 33:
        return aperture
    # Short indoor channels need few delay taps. Keeping those taps reduces
    # the number of frequency responses projected onto the camera grid.
    csi_tdomain = np.fft.ifftshift(
        np.fft.ifft(np.fft.fftshift(aperture, axes=2), axis=2),
        axes=2,
    )
    tap_count = csi_tdomain.shape[2]
    csi_tdomain_cut = csi_tdomain.take(range(tap_count // 2 + 1 - 16, tap_count // 2 + 1 + 17), axis=2)
    csi_fdomain_cut = np.fft.ifftshift(
        np.fft.fft(np.fft.fftshift(csi_tdomain_cut, axes=2), axis=2),
        axes=2,
    )

    return csi_fdomain_cut


def _project_field(aperture, steering, *, centered=False):
    """Complex Fourier projection at the camera's normalized beamspace coordinates."""
    rows, cols = aperture.shape[:2]
    # A 2-row, 4-column array has just four measured columns even when
    # displaying 64 horizontal directions. Project the four columns first,
    # then the two rows. No zero-padded antenna columns need transforming.
    horizontal = steering[0, :, :, 0].conj().T
    vertical = steering[:, 0, 0, :].conj().T
    if centered:
        # Keep the delay-window display's phase origin at the central antenna.
        horizontal *= steering[0, cols // 2, :, 0, None]
        vertical *= steering[rows // 2, 0, 0, :, None]
    by_row = horizontal @ aperture.swapaxes(0, 1).reshape(cols, -1)
    beams = vertical @ by_row.reshape(len(horizontal), rows, -1)
    return beams.reshape(len(horizontal), len(vertical), *aperture.shape[2:])


def _single_feed_beams(csi, routes, geometry, steering, centered):
    """Beamform packets on a common feed, including boards mounted upside down.

    Opposite board orientations reverse both H/V components. Correct that sign
    before adding antenna voltages. R and L packets have no common phase, so
    retain a separate field for each feed when the entire array switches.
    """
    occupied = geometry.occupancy_mask
    orientations = geometry.orientations[occupied]
    rotations = np.array([orientation.stride_row for orientation in orientations])
    signs = rotations @ rotations[0]
    if routes is None:
        groups = [np.ones(len(csi), bool)]
        if np.any(signs == 0):
            signs = np.ones_like(signs)
    else:
        if np.any(signs == 0):
            return None
        by_packet = routes.reshape(len(csi), -1)
        if np.all(by_packet == by_packet[:, :1]):
            used = by_packet[:, 0] == np.array([[2], [3]])
        else:
            measured = np.any(csi != 0, axis=-1)
            used = np.stack([np.any(measured & (routes == feed), axis=(1, 2, 3)) for feed in (2, 3)])
            if np.any(used.all(axis=0)):
                return None
        groups = [packets for packets in used if packets.any()]
    signs_grid = np.zeros(occupied.shape)
    signs_grid[occupied] = signs
    fields = []
    for packets in groups:
        observations = csi if packets.all() else csi[packets]
        average = espargos.csi_processing.coherent_average_csi(observations, iterations=5)
        aperture = geometry.to_grid(average[None], fill=0)[0] * signs_grid[..., None]
        if centered:
            aperture = _delay_window(aperture)
        beam = _project_field(aperture, steering, centered=centered)
        beam *= np.sqrt(packets.sum() / len(csi)) / occupied.sum()
        fields.append(beam)
    if len(fields) == 1:
        return fields[0][None]
    return np.stack(fields) if fields else None


class MatchedBeams(NamedTuple):
    # Component, azimuth, elevation, subcarrier. Only H/V components share phase.
    fields: np.ndarray
    power: np.ndarray
    polarized: bool


class MatchedBeamformingMixin(PolarizationMixin):
    def matched_beams(self, csi, routes, csi_format, steering, *, centered=False):
        geometry = self.pool.geometry
        if routes is not None:
            antenna_inputs = (routes == 2) | (routes == 3)
            if not antenna_inputs.all():
                csi = np.where(antenna_inputs[..., None], csi, 0)
        if not np.any(csi):
            return None
        scalar = _single_feed_beams(csi, routes, geometry, steering, centered)
        if scalar is not None:
            return MatchedBeams(scalar, np.mean(abs(scalar) ** 2, axis=-1).sum(axis=0), False)

        averaged = espargos.csi_processing.estimate_channel_by_feed(csi, routes)
        if averaged is None:
            fit = self._fit_sparse_packet(csi, routes, csi_format, steering)
            if fit is None or fit.peak is None:
                return None
            return MatchedBeams(np.moveaxis(fit.jones, -1, 0), fit.power, True)

        field = self.correct_polarization(geometry.to_grid(averaged[None], fill=0), csi_format)[0]
        if centered:
            field = _delay_window(field)
        beams = _project_field(field, steering, centered=centered) / geometry.occupancy_mask.sum()
        return MatchedBeams(np.moveaxis(beams, -1, 0), np.mean(abs(beams) ** 2, axis=(-2, -1)), True)

    def _fit_sparse_packet(self, csi, receiver_state, csi_format, steering):
        """Use the best-covered packet when the two feeds cannot be paired across packets."""
        geometry = self.pool.geometry
        fields = geometry.in_grid_order(csi)
        routes = geometry.in_grid_order(receiver_state)
        present = np.any(fields != 0, axis=-1) & np.isin(routes, (2, 3))
        best = int(np.argmax(present.sum(axis=1)))
        if np.count_nonzero(present[best]) < 3:
            return None
        frequencies, response = self._jones_response(csi_format, inverse=False)
        occupied = geometry.occupancy_mask
        field = espargos.SpatialMeasurement.from_frequency_response(
            np.where(present[best, :, None], fields[best], np.nan).T,
            frequencies_hz=frequencies,
            antennas=np.flatnonzero(occupied),
            phase_reference_id=self.pool.clock_groups[0],
            feeds=routes[best],
        )
        response = response[occupied].swapaxes(0, 1)
        u, v = espargos.algorithms.beamforming.grid_beamspace_coordinates(steering, np.mean(frequencies))
        return espargos.fit_polarized_wave(field, steering[occupied], response, band=None, visible=u**2 + v**2 <= 1)
