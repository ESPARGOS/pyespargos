"""Beamforming and camera presentation shared by CSI receivers."""

import logging
import signal
import sys
import time

import numpy as np
import PyQt6.QtCore

import espargos
from demos.common.application import CombinedArrayMixin
from demos.common.camera.paths import render_estimate
from demos.common.camera.video import CameraUnavailableError
from demos.common.camera.view import CameraView
from demos.wifi.common.application import CSIBacklogMixin, SingleCSIFormatMixin
from demos.wifi.common.beamforming import MatchedBeamformingMixin, direction_grid
from demos.wifi.common.polarization import csi_frequencies

from .csi_overlay import CSIOverlay


def _ellipse_components(fields, power, equal_sizes):
    """Average polarization over subcarriers while retaining phase between directions."""
    horizontal, vertical = fields
    reference = vertical if (abs(vertical) ** 2).sum() > (abs(horizontal) ** 2).sum() else horizontal
    # Each tone has an arbitrary scalar phase. Align it to the dominant
    # component before averaging, then restore that component's center-tone
    # phase. This preserves a sign difference between two directions.
    components = np.einsum("fuvs,uvs->fuv", fields, reference.conj())
    components /= np.maximum(np.linalg.norm(components, axis=0), 1e-12)
    components *= np.exp(1j * np.angle(reference[..., reference.shape[-1] // 2]))
    # Use one phase origin for the entire image. Keep the complex vertical
    # component at every pixel so elliptical polarization stays elliptical.
    components *= np.exp(-1j * np.angle(np.sum(components[1] * power)))
    if not equal_sizes:
        components *= np.sqrt(power / max(power.max(), 1e-12))
    return components[1], components[0]


class CSICamera(MatchedBeamformingMixin, CSIBacklogMixin, CombinedArrayMixin, SingleCSIFormatMixin):
    """Display CSI supplied by the receiver selected by the application."""

    DEFAULT_CONFIG = {
        "receiver": {"mac_list_enabled": False, "additional_calibration": "", "min_antennas": 2},
        "camera": CameraView.DEFAULT_CONFIG,
        "beamformer": {
            "type": "Bartlett",
            "resolve_multiple_arrivals": True,
            "colorize_delay": False,
            "polarization_mode": "incorporate",
            "grid_spacing": 64,
            "polarization_speed": 4.0,
            "normalize_polarization": False,
            "max_delay": 0.2,
            "max_age": 0.0,
            "resolution_azimuth": 64,
            "resolution_elevation": 32,
        },
        "visualization": {
            "space": "camera",
            "overlay": "Default",
            "manual_exposure": False,
            "exposure": 0.5,
            "azimuth_correction": 0.0,
            "elevation_correction": 0.0,
        },
    }

    def _add_argparse_arguments(self, parser):
        super()._add_argparse_arguments(parser)
        parser.add_argument("--no-camera", action="store_true", help="Show the radio overlay without a video camera")

    def __init__(self, argv):
        self._last_read = None
        self._window_expires = 0.0
        self._has_image = False
        CameraView.configure_rendering()
        super().__init__(argv)
        if self.appconfig.get("beamformer", "type") == "FFT":
            self.appconfig.set({"beamformer": {"type": "Bartlett"}})
        if self.args.no_camera:
            self.appconfig.set({"camera": {"enable": False}})

        self.additional_calibration = None
        if self.appconfig.get("receiver", "additional_calibration"):
            self.additional_calibration = np.load(self.appconfig.get("receiver", "additional_calibration"))

        # Check video input before opening hardware connections or starting workers.
        self.camera_view = CameraView(self.appconfig, parent=self, update_signal=self.appConfigChanged)
        video_camera = self.camera_view.initialize()
        self.initialize_pool(backlog_cb_predicate=self._cb_predicate)
        root_music_available = espargos.DirectionEstimator.root_music_shape(self.pool.geometry.occupancy_mask) is not None
        if not root_music_available and self.appconfig.get("beamformer", "type") == "Root-MUSIC":
            self.appconfig.set({"beamformer": {"type": "MUSIC"}})
        self.overlay = CSIOverlay(self.appconfig, parent=self, update_signal=self.appConfigChanged)
        self.overlay.attach_to_engine(self.engine)
        self.initialize_qml(
            self.qml_file,
            {
                "CameraView": self.camera_view,
                "overlayModel": self.overlay,
                "WebCam": video_camera,
                "rootMusicAvailable": root_music_available,
            },
        )

    def normalize_channel(self, csi, levels):
        return csi

    def exec(self):
        self.camera_view.start()
        return super().exec()

    def _clear_measurements(self):
        self.overlay.set_polarization_available(False)
        if not self._has_image:
            return
        self._has_image = False
        width, height = self.steering_vectors_2d.shape[-2:]
        self.overlay.publish_image("spatial", np.zeros((height, width, 4), np.uint8))
        self.overlay.publish_receiver_statistics(-np.inf, self.power_unit, 0)
        self.overlay.publish_mac_addresses(())

    def _snapshot_beamformer(self, method):
        shape = self.steering_vectors_2d.shape[-2:]
        multiple = method in ("MUSIC", "Root-MUSIC") and self.appconfig.get("beamformer", "resolve_multiple_arrivals")
        key = (method, self.pool.geometry, shape, multiple)
        if key != getattr(self, "_snapshot_key", None):
            self._snapshot_scan = espargos.DirectionEstimator(self.pool.geometry, method=method, resolution=shape, source_count=None if multiple else 1, spatial_smoothing=False)
            self._snapshot_key = key
        return self._snapshot_scan

    @PyQt6.QtCore.pyqtSlot()
    def updateSpatialSpectrum(self):
        if not hasattr(self, "backlog"):
            return
        # A late antenna report increments the version even when the packet's
        # timestamp stays the same. Between revisions, an age cutoff is the
        # only reason for the displayed window to change on a timer tick.
        now = time.time()
        window = (self.backlog.version, self.csiconfig.get("preamble_format"))
        if self._last_read == window and now < self._window_expires:
            return
        self._last_read = window
        self._window_expires = np.inf
        result = self.get_backlog_csi("host_timestamp", "mac", "rf_switch_state", *self.level_fields, allow_incomplete=True, remove_global_sto=False, return_format=True)
        if result is None:
            self._clear_measurements()
            return
        csi_format, csi, timestamps, macs, receiver_state, *levels = result
        max_age = self.appconfig.get("beamformer", "max_age")
        if max_age > 0:
            recent = timestamps > now - max_age
            if not np.any(recent):
                self._clear_measurements()
                return
            csi, timestamps, macs, receiver_state, *levels = (field[recent] if field is not None else None for field in (csi, timestamps, macs, receiver_state, *levels))
            self._window_expires = np.min(timestamps) + max_age
        rssi = self.received_power(csi, levels)
        mean_power = 10 * np.log10(np.nanmean(10 ** (rssi / 10)) + 1e-15)
        active_receivers = np.isfinite(rssi).sum() / len(rssi)
        self.overlay.publish_receiver_statistics(mean_power, self.power_unit, active_receivers)

        if self.appconfig.get("receiver", "mac_list_enabled"):
            self.overlay.publish_mac_addresses("{:02x}:{:02x}:{:02x}:{:02x}:{:02x}:{:02x}".format(*mac) for mac in macs)

        beamformer_type = self.appconfig.get("beamformer", "type")
        use_covariance = beamformer_type in ("MUSIC", "MVDR", "Root-MUSIC")
        if not use_covariance:
            espargos.wifi.processing.remove_mean_sto(csi)
        if self.additional_calibration is not None:
            csi = np.einsum(
                "dbrcs,brcs->dbrcs",
                csi,
                np.exp(-1.0j * np.angle(self.additional_calibration)),
            )
        csi = self.normalize_channel(csi, levels)
        dual_feed = False
        if receiver_state is not None and np.any(receiver_state == 2) and np.any(receiver_state == 3):
            present = np.any(np.isfinite(csi) & (csi != 0), axis=-1)
            dual_feed = np.any(present & (receiver_state == 2)) and np.any(present & (receiver_state == 3))
        self.overlay.set_polarization_available(dual_feed)
        if not use_covariance:
            csi = np.nan_to_num(csi, nan=0.0)
            csi = espargos.wifi.processing.shift_to_firstpeak_sync(csi, peak_threshold=0.4 if csi_format == "lltf" else 0.1)
        center = self._center_frequency(csi_format)
        self.steering_vectors_2d = direction_grid(self.n_rows, self.n_cols, self.appconfig.get("beamformer", "resolution_azimuth"), self.appconfig.get("beamformer", "resolution_elevation"), center)
        occupied = self.pool.geometry.occupancy_mask
        beam_frequency_space = None
        match beamformer_type:
            case "MUSIC" | "MVDR" | "Root-MUSIC":
                samples = self.pool.geometry.in_grid_order(csi)
                scan = self._snapshot_beamformer(beamformer_type)
                if receiver_state is None:
                    # Without feed metadata, only the scalar channel is available.
                    axes = espargos.MeasurementAxes(np.flatnonzero(occupied), (center,), self.pool.clock_groups[0])
                    estimate = espargos.SpatialMeasurement.from_samples(axes, samples.transpose(1, 0, 2).reshape(1, occupied.sum(), -1))
                    result = scan.estimate(estimate)
                else:
                    routes = self.pool.geometry.in_grid_order(receiver_state)
                    frequencies = csi_frequencies(csi_format, *self._polarization_channels())
                    result = scan.estimate_packets(samples.swapaxes(1, 2), feeds=routes, frequencies_hz=frequencies, return_polarization=self.overlay.polarizationVisible)
                if result.spectrum is None and not len(result.directions):
                    self._clear_measurements()
                    return
                shape = self.steering_vectors_2d.shape[-2:]
                self.beamspace_power, field = render_estimate(result, shape, path_polarization=self.overlay.polarizationVisible and beamformer_type == "Root-MUSIC")
                if self.overlay.polarizationVisible:
                    if field is None:
                        field = np.zeros((*shape, 2), complex)
                    if not self.appconfig.get("beamformer", "normalize_polarization"):
                        field = field * np.sqrt(self.beamspace_power)[..., None]
                    self.overlay.publish_polarization(field[..., 1], field[..., 0])

            case "Bartlett":
                beams = self.matched_beams(csi, receiver_state, csi_format, self.steering_vectors_2d, delay_taps=33)
                if beams is None:
                    self._clear_measurements()
                    return
                beam_frequency_space, self.beamspace_power, polarized = beams
                if self.overlay.polarizationVisible:
                    if not polarized:
                        blank = np.zeros(self.beamspace_power.shape, complex)
                        self.overlay.publish_polarization(blank, blank)
                    else:
                        self.overlay.publish_polarization(*_ellipse_components(beam_frequency_space, self.beamspace_power, self.appconfig.get("beamformer", "normalize_polarization")))

        self.overlay.publish_spatial_spectrum(self.beamspace_power, beam_frequency_space)
        self._has_image = True

    def _cb_predicate(self, cluster):
        return cluster.completion.sum() >= self.appconfig.get("receiver", "min_antennas")

    @PyQt6.QtCore.pyqtSlot(dict)
    def _on_update_app_state(self, newcfg):
        self._last_read = None
        super()._on_update_app_state(newcfg)

    def onAboutToQuit(self):
        if hasattr(self, "camera_view"):
            self.camera_view.stop()
        super().onAboutToQuit()


def run_camera(application, argv):
    try:
        app = application(sys.argv if argv is None else argv)
    except CameraUnavailableError as error:
        logging.getLogger(application.__name__).error("%s", error)
        return 1
    signal.signal(signal.SIGINT, lambda *_: PyQt6.QtCore.QMetaObject.invokeMethod(app, "quit", PyQt6.QtCore.Qt.ConnectionType.QueuedConnection))
    return app.exec()
