"""Shared QML camera-overlay interface, independent of radio acquisition."""

import numpy as np
from PyQt6 import QtCore
from .images import OverlayImages


class CameraOverlayModel(QtCore.QObject):
    polarization_methods = ("FFT",)
    imageRevisionChanged = QtCore.pyqtSignal()
    visualizationSpaceChanged = QtCore.pyqtSignal()
    resolutionAzimuthChanged = QtCore.pyqtSignal()
    resolutionElevationChanged = QtCore.pyqtSignal()
    azimuthCorrectionChanged = QtCore.pyqtSignal()
    elevationCorrectionChanged = QtCore.pyqtSignal()
    polarizationAvailableChanged = QtCore.pyqtSignal()
    polarizationVisibleChanged = QtCore.pyqtSignal()
    gridSpacingChanged = QtCore.pyqtSignal()
    polarizationSpeedChanged = QtCore.pyqtSignal()
    markersChanged = QtCore.pyqtSignal()

    # Number of directions (horizontal, vertical), unless it is a setting
    resolution = None
    # Point to directions outside of the view
    edge_markers = False

    def __init__(self, appconfig, parent=None, update_signal=None):
        super().__init__(parent)
        self.appconfig = appconfig
        self._polarization_available = False
        self._markers = []
        self._images = OverlayImages()
        self._image_revision = {"spatial": 0, "polarization": 0}
        signal = appconfig.updateAppState if update_signal is None else update_signal
        signal.connect(self._shared_update)

    def attach_to_engine(self, engine):
        engine.addImageProvider("radio-overlay", self._images)

    def publish_image(self, name, rgba):
        self._images.publish(name, rgba)
        self._image_revision[name] += 1
        self.imageRevisionChanged.emit()

    @QtCore.pyqtProperty(str, notify=imageRevisionChanged)
    def spatialImageSource(self):
        return f"image://radio-overlay/spatial?{self._image_revision['spatial']}"

    @QtCore.pyqtProperty(str, notify=imageRevisionChanged)
    def polarizationImageSource(self):
        return f"image://radio-overlay/polarization?{self._image_revision['polarization']}"

    def publish_polarization(self, vertical, horizontal):
        # Two opaque RGB tiles retain all four Jones components without using
        # alpha for data (Qt Canvas textures use premultiplied alpha).
        components = np.concatenate([horizontal.T, vertical.T], axis=1)
        image = np.empty((*components.shape, 4), dtype=np.uint8)
        image[..., 0] = np.rint(np.clip((components.real + 1) / 2, 0, 1) * 255)
        image[..., 1] = np.rint(np.clip((components.imag + 1) / 2, 0, 1) * 255)
        image[..., 2] = 0
        image[..., 3] = 255
        self.publish_image("polarization", image)

    def publish_markers(self, directions, labels=None):
        """Mark emitter directions, given as normalized beamspace coordinates ``(u, v)``, in the view."""
        camera = self.appconfig.get("camera")
        azimuth, elevation = np.radians(camera["azimuth_correction"]), np.radians(camera["elevation_correction"])
        markers = []
        for index, (u, v) in enumerate(directions):
            # The view is from behind the array, so its right side appears on the left
            x, y, z = -u, v, np.sqrt(max(1.0 - u * u - v * v, 0.0))
            label = f"{np.degrees(np.arctan2(u, z)):+.0f}° / {-np.degrees(np.arcsin(np.clip(v, -1.0, 1.0))):+.0f}°"
            if labels is not None:
                label = labels[index] + " · " + label
            if self.visualizationSpace == "camera":
                # Inverse of the overlay shader: undo the alignment rotations, then project
                x, z = np.cos(azimuth) * x - np.sin(azimuth) * z, np.sin(azimuth) * x + np.cos(azimuth) * z
                y, z = np.cos(elevation) * y - np.sin(elevation) * z, np.sin(elevation) * y + np.cos(elevation) * z
                if z <= 1e-6:
                    continue
                x = x / z / np.tan(np.radians(camera["fov_azimuth"]) / 2.0)
                y = y / z / np.tan(np.radians(camera["fov_elevation"]) / 2.0)
            x, y = 0.5 + 0.5 * x, 0.5 + 0.5 * y
            if camera["flip_overlay"]:
                x = 1.0 - x
            if 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0:
                markers.append({"x": round(float(x), 3), "y": round(float(y), 3), "label": label, "offscreen": False, "rotation": 0.0})
            elif self.edge_markers:
                markers.append({"x": round(float(np.clip(x, 0.035, 0.965)), 3), "y": round(float(np.clip(y, 0.035, 0.965)), 3), "label": "Outside view · " + label, "offscreen": True, "rotation": float(np.degrees(np.arctan2(y - 0.5, x - 0.5)))})
        if markers != self._markers:
            self._markers = markers
            self.markersChanged.emit()

    def _shared_update(self, changes):
        groups = {
            "beamformer": {
                "method": self.polarizationVisibleChanged,
                "resolution_azimuth": self.resolutionAzimuthChanged,
                "resolution_elevation": self.resolutionElevationChanged,
            },
            "display": {
                "space": self.visualizationSpaceChanged,
                "polarization": self.polarizationVisibleChanged,
                "ellipse_spacing": self.gridSpacingChanged,
                "ellipse_speed": self.polarizationSpeedChanged,
            },
            "camera": {
                "azimuth_correction": self.azimuthCorrectionChanged,
                "elevation_correction": self.elevationCorrectionChanged,
            },
        }
        for group, fields in groups.items():
            for key, signal in fields.items():
                if key in changes.get(group, {}):
                    signal.emit()

    @QtCore.pyqtProperty(int, notify=resolutionAzimuthChanged)
    def resolutionAzimuth(self):
        return self.resolution[0] if self.resolution else self.appconfig.get("beamformer", "resolution_azimuth")

    @QtCore.pyqtProperty(int, notify=resolutionElevationChanged)
    def resolutionElevation(self):
        return self.resolution[1] if self.resolution else self.appconfig.get("beamformer", "resolution_elevation")

    @QtCore.pyqtProperty(str, notify=visualizationSpaceChanged)
    def visualizationSpace(self):
        return str(self.appconfig.get("display", "space"))

    @QtCore.pyqtProperty(float, notify=azimuthCorrectionChanged)
    def azimuth_correction(self):
        return float(self.appconfig.get("camera", "azimuth_correction"))

    @QtCore.pyqtProperty(float, notify=elevationCorrectionChanged)
    def elevation_correction(self):
        return float(self.appconfig.get("camera", "elevation_correction"))

    def set_polarization_available(self, available):
        if self._polarization_available != available:
            self._polarization_available = bool(available)
            self.polarizationAvailableChanged.emit()
            self.polarizationVisibleChanged.emit()

    @QtCore.pyqtProperty(bool, notify=polarizationAvailableChanged)
    def polarizationAvailable(self):
        return self._polarization_available

    @QtCore.pyqtProperty(bool, notify=polarizationVisibleChanged)
    def polarizationVisible(self):
        return bool(self._polarization_available and self.appconfig.get("beamformer", "method") in self.polarization_methods and self.appconfig.get("display", "polarization"))

    @QtCore.pyqtProperty(float, notify=gridSpacingChanged)
    def gridSpacing(self):
        return float(self.appconfig.get("display", "ellipse_spacing") or 24)

    @QtCore.pyqtProperty(float, notify=polarizationSpeedChanged)
    def polarizationSpeed(self):
        return float(self.appconfig.get("display", "ellipse_speed") or 0)

    @QtCore.pyqtProperty(list, notify=markersChanged)
    def markers(self):
        return self._markers

    @QtCore.pyqtProperty(int, constant=True)
    def renderStyle(self):
        return 0
