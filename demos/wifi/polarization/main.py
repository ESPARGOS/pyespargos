#!/usr/bin/env python

import pathlib
import sys

sys.path.append(str(pathlib.Path(__file__).absolute().parents[3]))

from demos.wifi.common.application import ESPARGOSWiFiApplication, CSIBacklogMixin, SingleCSIFormatMixin
from demos.common.application import CombinedArrayMixin
from demos.common.settings import Group, Switch
from demos.common.shared_settings import feed

from demos.wifi.common.polarization import PolarizationMixin

import espargos.wifi.processing
import espargos.polarization
import numpy as np
import argparse

import PyQt6.QtCore


def ellipse_points(jones, count=100):
    """Trace the field over one period as (x, y), pointing right and up as seen from behind the array.

    H points right seen from the antenna side. The camera and azimuth displays
    look out from behind the array, where H points left.
    """
    horizontal, vertical = jones
    rotation = np.exp(1j * np.linspace(0, 2 * np.pi, count))
    return -np.real(horizontal * rotation), np.real(vertical * rotation)


class EspargosDemoPolarization(PolarizationMixin, CSIBacklogMixin, CombinedArrayMixin, SingleCSIFormatMixin, ESPARGOSWiFiApplication):
    # Signal to update constellation diagrams:
    # (feed_L_points, feed_R_points, linear_H_points, linear_V_points, axis_scale)
    # Each points list contains [[i1, q1], [i2, q2], ...]
    updateConstellation = PyQt6.QtCore.pyqtSignal(list, list, list, list, float)

    # Signal to update polarization ellipse: list of [x, y] points tracing the ellipse, as seen from behind the array,
    # and rotation direction (1=LHCP, clockwise in this view, -1=RHCP, counterclockwise, 0=linear)
    updatePolarizationEllipse = PyQt6.QtCore.pyqtSignal(list, int)

    SETTINGS = {
        "receiver": Group(feed=feed("random")),  # Both feeds in turn. This demo does not make sense with only one of them
        "display": Group(
            "Display",
            show_mean=Switch(True, "Average over antennas", "Show one point for all antennas instead of one point per antenna"),
        ),
    }

    # Smoothed axis scale (exponential moving average)
    _smoothed_axis_scale = None
    _axis_scale_smoothing = 0.1  # Lower = smoother (0.1 means 10% new value, 90% old value)

    def __init__(self, argv):
        parser = argparse.ArgumentParser(
            description="ESPARGOS Demo: Measure dominant polarization of incoming signals",
            add_help=False,
        )
        super().__init__(
            argv,
            argparse_parent=parser,
        )

        self._missing_feed = False

        # Set up ESPARGOS pool, backlog and QML UI
        self.initialize_pool()

        self.initialize_qml(pathlib.Path(__file__).resolve().parent / "Main.qml")

    @PyQt6.QtCore.pyqtSlot()
    def update(self):
        if (result := self.get_backlog_csi("rx_gain", "fft_gain", "rf_switch_state", return_format=True)) is None:
            return

        csi_format, csi_backlog, rx_gain_backlog, fft_gain_backlog, rfswitch_state = result
        csi_backlog = espargos.wifi.processing.scale_csi_by_reported_gain(csi_backlog, rx_gain_backlog, fft_gain_backlog)

        separated = espargos.wifi.processing.separate_feeds(csi_backlog, rfswitch_state)
        if separated is None:
            if not self._missing_feed:
                self.logger.warning("Waiting for packets on both feeds of the antennas. Select the random polarization as RF input to receive them")
            self._missing_feed = True
            return
        self._missing_feed = False
        csi_by_feed = self.pool.geometry.to_grid(separated, fill=0)
        occupied = self.pool.geometry.occupancy_mask

        # Apply per-antenna Jones correction to convert R/L feeds to global H/V polarization,
        # accounting for the physical rotation of each sub-array in the combined array.
        # csi_by_feed: (D, B=1, M, N, S, 2) where last dim is R/L
        # The inverse response maps R/L to global H/V, per subcarrier.
        # Keep actual feed measurements for the R/L constellation display.
        raw = np.moveaxis(csi_by_feed[:, occupied], -2, 0)
        raw = raw.reshape(raw.shape[0], raw.shape[1], -1)
        raw_covariance = np.einsum("sdi,sdj->ij", raw, raw.conj())
        _, raw_vectors = np.linalg.eigh(raw_covariance)
        feed_csi = raw_vectors[:, -1].reshape(-1, 2)
        csi_by_feed = self.correct_polarization(csi_by_feed, csi_format)

        # Move subcarrier axis to the very front for covariance computation
        csi_by_feed = np.moveaxis(csi_by_feed[:, occupied], -2, 0)  # (S, D, B, M, N, 2)

        # Flatten over all axes (including feeds) except subcarriers and datapoints (the first two)
        csi_by_feed = np.reshape(
            csi_by_feed,
            (csi_by_feed.shape[0], csi_by_feed.shape[1], -1),
        )  # (S, D, B*M*N*2)

        # Compute covariance matrix
        R = np.einsum("sdi,sdj->ij", csi_by_feed, np.conj(csi_by_feed))
        w, v = np.linalg.eigh(R)
        dominant_eigenvector = v[:, np.argmax(np.abs(w))]

        # Each measured antenna contributes one H/V pair.
        # Data is already in global H/V basis (per-antenna Jones correction applied before covariance)
        dominant_eigenvector = dominant_eigenvector.reshape(-1, 2)

        mean_jones = espargos.polarization.dominant_jones_vector(dominant_eigenvector)

        # Get constellation points for L/R feeds
        feed_R_points = feed_csi[..., 0].flatten()
        feed_L_points = feed_csi[..., 1].flatten()

        if self.appconfig.get("display", "show_mean"):
            mean_feeds = espargos.polarization.dominant_jones_vector(feed_csi)
            feed_R_points = mean_feeds[0:1].copy()
            feed_L_points = mean_feeds[1:2].copy()

        # All phases are relative to the phase of the "stronger" (higher-magnitude) feed for each antenna
        reference_phase = np.angle(np.where(np.abs(feed_R_points) >= np.abs(feed_L_points), feed_R_points, feed_L_points))
        feed_R_points *= np.exp(-1j * reference_phase)
        feed_L_points *= np.exp(-1j * reference_phase)

        # np.set_printoptions(precision=3, suppress=True)
        # mean_jones = np.asarray([np.mean(feed_R_points), np.mean(feed_L_points)])
        # if not hasattr(self, "mean_jones_smooth"):
        #    self.mean_jones_smooth = mean_jones
        # else:
        #    self.mean_jones_smooth = 0.05 * mean_jones + 0.95 * self.mean_jones_smooth
        #    print(self.mean_jones_smooth)

        # Convert complex points to [I, Q] lists for QML
        feed_L_list = [[float(p.real), float(p.imag)] for p in feed_L_points]
        feed_R_list = [[float(p.real), float(p.imag)] for p in feed_R_points]

        # The dominant eigenvector is already in global H/V basis (per-antenna Jones correction
        # was applied before covariance computation), so convert directly
        csi_linear_pol = dominant_eigenvector

        # Determine power ratio between both polarizations
        linear_H_points = csi_linear_pol[..., 0].flatten()
        linear_V_points = csi_linear_pol[..., 1].flatten()

        # Compute mean over points if enabled in config
        if self.appconfig.get("display", "show_mean"):
            linear_H_points = mean_jones[0:1].copy()
            linear_V_points = mean_jones[1:2].copy()

        # All phases are relative to the phase of the "stronger" (higher-magnitude) polarization for each antenna
        reference_phase_linear = np.angle(np.where(np.abs(linear_V_points) >= np.abs(linear_H_points), linear_V_points, linear_H_points))
        linear_H_points *= np.exp(-1j * reference_phase_linear)
        linear_V_points *= np.exp(-1j * reference_phase_linear)

        # Compute unified axis scale to fit all points from both diagrams with some margin
        max_abs_all = max(np.max(np.abs(feed_R_points)), np.max(np.abs(feed_L_points)), np.max(np.abs(linear_H_points)), np.max(np.abs(linear_V_points)))
        target_axis_scale = max_abs_all * 1.2 if max_abs_all > 0 else 1.5

        # Apply exponential moving average smoothing to axis scale
        if self._smoothed_axis_scale is None:
            self._smoothed_axis_scale = target_axis_scale
        else:
            self._smoothed_axis_scale = self._axis_scale_smoothing * target_axis_scale + (1 - self._axis_scale_smoothing) * self._smoothed_axis_scale

        # Convert complex points to [I, Q] lists for QML
        linear_H_list = [[float(p.real), float(p.imag)] for p in linear_H_points]
        linear_V_list = [[float(p.real), float(p.imag)] for p in linear_V_points]

        # Emit constellation data to QML
        self.updateConstellation.emit(feed_L_list, feed_R_list, linear_H_list, linear_V_list, float(self._smoothed_axis_scale))

        # Compute mean H and V components of polarization for displaying polarization as ellipse
        mean_H, mean_V = mean_jones

        # Compute polarization ellipse by sampling the parametric curve:
        # x(t) = -Re(mean_H * e^(i*t)), y(t) = Re(mean_V * e^(i*t))
        # This traces out the polarization ellipse as t goes from 0 to 2*pi
        ellipse_x, ellipse_y = ellipse_points(mean_jones)

        # Normalize by the maximum radius of the ellipse (semi-major axis)
        # This ensures the largest dimension always matches the reference circle
        ellipse_radius = np.sqrt(ellipse_x**2 + ellipse_y**2)
        max_radius = np.max(ellipse_radius)
        if max_radius > 0:
            ellipse_x = ellipse_x / max_radius
            ellipse_y = ellipse_y / max_radius

        # Determine rotation direction (handedness) from the phase relationship
        # Im(mean_H * conj(mean_V)) > 0 means H leads V (LHCP, clockwise when looking at the source)
        # Im(mean_H * conj(mean_V)) < 0 means V leads H (RHCP, counterclockwise when looking at the source)
        cross_product = np.imag(mean_H * np.conj(mean_V))
        threshold = 0.1 * np.abs(mean_H) * np.abs(mean_V)  # Threshold for considering it linear
        if cross_product > threshold:
            rotation_direction = 1  # LHCP
        elif cross_product < -threshold:
            rotation_direction = -1  # RHCP
        else:
            rotation_direction = 0  # Linear (no rotation)

        # Convert to list of [x, y] points for QML
        points = [[float(x), float(y)] for x, y in zip(ellipse_x, ellipse_y)]
        self.updatePolarizationEllipse.emit(points, int(rotation_direction))


if __name__ == "__main__":
    app = EspargosDemoPolarization(sys.argv)
    sys.exit(app.exec())
