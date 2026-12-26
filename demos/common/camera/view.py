"""Composable video-camera state for QML demos."""

from __future__ import annotations

import PyQt6.QtCore
from PyQt6.QtGui import QSurfaceFormat
import PyQt6.QtMultimedia

from . import video as video_camera


class CameraView(PyQt6.QtCore.QObject):
    """Own video input and camera-only presentation state.

    The object has no knowledge of receivers, measurements, overlays, or
    spatial processing. Applications expose it to QML through composition.
    """

    enabledChanged = PyQt6.QtCore.pyqtSignal()
    flipCameraChanged = PyQt6.QtCore.pyqtSignal()
    flipOverlayChanged = PyQt6.QtCore.pyqtSignal()
    fovAzimuthChanged = PyQt6.QtCore.pyqtSignal()
    fovElevationChanged = PyQt6.QtCore.pyqtSignal()

    @staticmethod
    def configure_rendering():
        """Call before constructing the application to keep video responsive.

        Waiting for compositor swaps can back-pressure QML's VideoOutput all
        the way to camera delivery (observed at 1 Hz on an idle XWayland
        display). Acquisition and the overlay timer already pace our updates.
        """
        surface = QSurfaceFormat.defaultFormat()
        surface.setSwapInterval(0)
        QSurfaceFormat.setDefaultFormat(surface)

    def __init__(self, appconfig, parent=None, update_signal=None):
        super().__init__(parent)
        self.appconfig = appconfig
        self.video_camera = None
        signal = self.appconfig.updateAppState if update_signal is None else update_signal
        signal.connect(self._on_update_app_state)

    def initialize(self):
        """Create the configured camera object and return it for QML."""

        if self.enabled:
            self.video_camera = video_camera.VideoCamera(
                self.appconfig.get("camera", "device"),
                self.appconfig.get("camera", "format"),
            )
            self.appconfig.set(
                {
                    "camera": {
                        "device": self.video_camera.getDevice(),
                        "format": self.video_camera.getFormat(),
                    }
                }
            )
        else:
            self.video_camera = video_camera.DummyVideoCamera()
        return self.video_camera

    def start(self):
        if self.enabled and self.video_camera is not None:
            application = PyQt6.QtCore.QCoreApplication.instance()
            permission = PyQt6.QtCore.QCameraPermission()
            if application.checkPermission(permission) == PyQt6.QtCore.Qt.PermissionStatus.Undetermined:
                application.requestPermission(permission, lambda _: self.start())  # macOS asks the user once
                return
            self.video_camera.setFocusMode(PyQt6.QtMultimedia.QCamera.FocusMode.FocusModeManual)
            self.video_camera.start()

    def stop(self):
        if self.video_camera is not None:
            self.video_camera.stop()

    @PyQt6.QtCore.pyqtSlot(dict)
    def _on_update_app_state(self, newcfg):
        camera_cfg = newcfg.get("camera", {}) if isinstance(newcfg, dict) else {}
        if not isinstance(camera_cfg, dict):
            return

        if "enable" in camera_cfg:
            self.enabledChanged.emit()
        camera = self.video_camera
        if self.enabled and camera is not None and ("device" in camera_cfg or "format" in camera_cfg):
            try:
                if "device" in camera_cfg and camera_cfg["device"] != camera.getDevice():
                    camera.setDevice(camera_cfg["device"])
                if "format" in camera_cfg and camera_cfg["format"] != camera.getFormat():
                    camera.setFormat(camera_cfg["format"])
            except (ValueError, video_camera.CameraUnavailableError) as error:
                self.appconfig.emitShowError("Could not change video input", str(error))
            self.appconfig.set({"camera": {"device": camera.getDevice(), "format": camera.getFormat()}})
        if "flip_camera" in camera_cfg:
            self.flipCameraChanged.emit()
        if "flip_overlay" in camera_cfg:
            self.flipOverlayChanged.emit()
        if "fov_azimuth" in camera_cfg:
            self.fovAzimuthChanged.emit()
        if "fov_elevation" in camera_cfg:
            self.fovElevationChanged.emit()

    @PyQt6.QtCore.pyqtProperty(bool, constant=False, notify=enabledChanged)
    def enabled(self):
        return bool(self.appconfig.get("camera", "enable"))

    @PyQt6.QtCore.pyqtProperty(bool, constant=False, notify=flipCameraChanged)
    def flipCamera(self):
        return bool(self.appconfig.get("camera", "flip_camera"))

    @PyQt6.QtCore.pyqtProperty(bool, constant=False, notify=flipOverlayChanged)
    def flipOverlay(self):
        return bool(self.appconfig.get("camera", "flip_overlay"))

    @PyQt6.QtCore.pyqtProperty(int, constant=False, notify=fovAzimuthChanged)
    def fovAzimuth(self):
        return int(self.appconfig.get("camera", "fov_azimuth"))

    @PyQt6.QtCore.pyqtProperty(int, constant=False, notify=fovElevationChanged)
    def fovElevation(self):
        return int(self.appconfig.get("camera", "fov_elevation"))
