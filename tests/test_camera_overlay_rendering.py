"""Render the shared camera overlay and check on which side of the picture everything appears.

Needs a display with GPU support (or a virtual one). Select the graphics API with QSG_RHI_BACKEND.
"""

import itertools
import os
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("PyQt6.QtMultimedia")
from PyQt6 import QtCore, QtGui, QtMultimedia, QtQml, QtQuick, QtWidgets
from demos.common.camera.overlay import CameraOverlayModel
from demos.common.camera.view import CameraView
from demos.common.config_manager import ConfigManager

if os.environ.get("QT_QPA_PLATFORM") == "offscreen" or not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
    pytest.skip("requires a display with GPU support", allow_module_level=True)

CAMERA = Path(__file__).resolve().parents[1] / "demos" / "common" / "camera"
WIDTH, HEIGHT = 960, 720
FOV = (64, 50)
GRID = 48
FLIPS = list(itertools.product((False, True), repeat=2))
SPACES = ("camera", "beamspace")


class Backend(QtCore.QObject):
    @QtCore.pyqtProperty(bool, constant=True)
    def initializing(self):
        return True


class Scene:
    def __init__(self):
        self.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.config = ConfigManager(
            {
                "camera": dict(CameraView.DEFAULT_CONFIG, fov_azimuth=FOV[0], fov_elevation=FOV[1]),
                "beamformer": {"type": "FFT", "polarization_mode": "incorporate", "grid_spacing": GRID, "polarization_speed": 0, "resolution_azimuth": 128, "resolution_elevation": 128},
                "visualization": {"space": "camera", "azimuth_correction": 0, "elevation_correction": 0},
            }
        )
        self.overlay = CameraOverlayModel(self.config)
        self.camera = CameraView(self.config)
        self.backend = Backend()
        self.view = QtQuick.QQuickView()
        self.view.setResizeMode(QtQuick.QQuickView.ResizeMode.SizeRootObjectToView)
        self.overlay.attach_to_engine(self.view.engine())
        context = self.view.rootContext()
        for name, value in (("overlayModel", self.overlay), ("CameraView", self.camera), ("backend", self.backend), ("WebCam", None)):
            context.setContextProperty(name, value)
        self.view.setSource(QtCore.QUrl.fromLocalFile(str(CAMERA / "CameraOverlay.qml")))
        assert self.view.status() == QtQuick.QQuickView.Status.Ready, [e.toString() for e in self.view.errors()]
        self.view.resize(WIDTH, HEIGHT)
        self.view.show()
        self.video = self.view.rootObject().findChild(QtQuick.QQuickItem, "cameraVideo")
        self.shader = next(item for item in self.view.rootObject().childItems() if item.property("rawBeamspace") is not None)

    def configure(self, space="camera", flips=(False, False), shift=(0, 0), polarization=False):
        self.config.set(
            {
                "camera": {"flip_camera": flips[0], "flip_overlay": flips[1]},
                "visualization": {"space": space, "azimuth_correction": shift[0], "elevation_correction": shift[1]},
                "beamformer": {"polarization_mode": "show" if polarization else "incorporate"},
            }
        )
        for signal in (self.camera.flipCameraChanged, self.camera.flipOverlayChanged, self.overlay.visualizationSpaceChanged, self.overlay.azimuthCorrectionChanged, self.overlay.elevationCorrectionChanged, self.overlay.polarizationVisibleChanged):
            signal.emit()
        self.overlay.set_polarization_available(polarization)
        self.overlay.publish_markers([])

    def picture(self, spot=None):
        """Show a black video frame, optionally with a red spot at normalized coordinates."""
        image = QtGui.QImage(WIDTH, HEIGHT, QtGui.QImage.Format.Format_RGBA8888)
        image.fill(QtGui.QColor("black"))
        if spot is not None:
            painter = QtGui.QPainter(image)
            painter.setBrush(QtGui.QColor("red"))
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.drawEllipse(QtCore.QPointF(spot[0] * WIDTH, spot[1] * HEIGHT), 14, 14)
            painter.end()
        self.video.property("videoSink").setVideoFrame(QtMultimedia.QVideoFrame(image))

    def spectrum(self, direction=None):
        """Show a uniform green overlay, or a spot at normalized array coordinates (u, v)."""
        rgba = np.zeros((128, 128, 4), np.uint8)
        rgba[..., 3] = 255
        if direction is None:
            rgba[..., 1] = 200
        else:
            axis = (2 * np.arange(128) + 1) / 128 - 1
            rgba[..., 1] = 255 * np.exp(-((axis - direction[0]) ** 2 + (axis[:, None] - direction[1]) ** 2) / (2 * 0.02**2))
        self.overlay.publish_image("spatial", rgba)

    def grab(self):
        for _ in range(6):
            self.app.processEvents(QtCore.QEventLoop.ProcessEventsFlag.AllEvents, 20)
            QtCore.QThread.msleep(8)
        image = self.view.grabWindow().convertToFormat(QtGui.QImage.Format.Format_RGBA8888)
        assert not image.isNull()
        bits = image.constBits()
        bits.setsize(image.sizeInBytes())
        return np.frombuffer(bits, np.uint8).reshape(image.height(), image.bytesPerLine() // 4, 4)[:, : image.width(), :3].astype(float).copy()


@pytest.fixture(scope="module")
def scene():
    scene = Scene()
    if scene.app.platformName() == "offscreen":
        pytest.skip("requires a display with GPU support")
    scene.picture()
    scene.grab()
    yield scene
    scene.view.close()


def centroid(weight):
    weight = np.where(weight > 0.5 * weight.max(), weight, 0)
    assert weight.max() > 20, "spot is not visible"
    y, x = np.indices(weight.shape)
    return np.array([(weight * (x + 0.5)).sum() / weight.shape[1], (weight * (y + 0.5)).sum() / weight.shape[0]]) / weight.sum()


def array_direction(pixel, shift):
    """Array coordinates (u, v), seen from the antenna side, of a direction in the unflipped camera picture."""
    x, y, z = np.r_[2 * (np.asarray(pixel) - 0.5) * np.tan(np.radians(FOV) / 2), 1.0]
    a, e = np.radians(shift)
    y, z = np.cos(e) * y + np.sin(e) * z, -np.sin(e) * y + np.cos(e) * z
    x, z = np.cos(a) * x + np.sin(a) * z, -np.sin(a) * x + np.cos(a) * z
    return np.array([-x, y]) / np.sqrt(x * x + y * y + z * z)


@pytest.mark.parametrize("shift", [(0, 0), (12, -8), (-10, 6)])
@pytest.mark.parametrize("flips", FLIPS, ids=lambda f: f"camera{int(f[0])}-overlay{int(f[1])}")
@pytest.mark.parametrize("space", SPACES)
def test_picture_spectrum_and_markers_line_up(scene, space, flips, shift):
    flip_camera, flip_overlay = flips
    pixel = np.array([0.30, 0.36])
    # With only one of the flips set, the user states that the picture is mirrored relative to the array.
    direction = array_direction([1 - pixel[0], pixel[1]] if flip_camera != flip_overlay else pixel, shift)
    scene.configure(space, flips, shift)
    scene.picture(pixel)
    scene.spectrum([5, 5])
    axes = scene.view.rootObject().findChild(QtQuick.QQuickItem, "beamspaceAxes")
    axes.setProperty("opacity", 0)
    seen = centroid(scene.grab()[..., 0])
    scene.picture()
    scene.spectrum(direction)
    overlay = centroid(scene.grab()[..., 1])
    axes.setProperty("opacity", 1)
    scene.overlay.publish_markers([direction])
    marker = [scene.overlay.markers[0]["x"], scene.overlay.markers[0]["y"]]
    np.testing.assert_allclose(overlay, seen, atol=0.012)
    np.testing.assert_allclose(marker, seen, atol=0.012)
    if space == "camera":
        np.testing.assert_allclose(seen, [1 - pixel[0] if flip_camera else pixel[0], pixel[1]], atol=0.005)


@pytest.mark.parametrize("flip_overlay", [False, True])
@pytest.mark.parametrize("flip_camera", [False, True])
def test_switching_space_keeps_the_picture_orientation(scene, flip_camera, flip_overlay):
    order = {}
    for space in SPACES:
        scene.configure(space, (flip_camera, flip_overlay))
        scene.view.rootObject().findChild(QtQuick.QQuickItem, "beamspaceAxes").setProperty("opacity", 0)
        scene.spectrum([5, 5])
        spots = []
        for x in (0.3, 0.7):
            scene.picture([x, 0.4])
            spots.append(centroid(scene.grab()[..., 0]))
        order[space] = spots[1][0] > spots[0][0], spots[0][1] < 0.5
    assert order["camera"] == order["beamspace"] == (not flip_camera, True)


def folded_cell(frame):
    """Average all polarization cells, with the symbol in the middle, as (offset right, offset up) weights."""
    size = GRID
    green = frame[..., 1]
    y, x = np.indices(green.shape)
    margin = 0.25
    keep = (abs(x / green.shape[1] - 0.5) < margin) & (abs(y / green.shape[0] - 0.5) < margin)
    dx, dy = (x[keep] + size // 2) % size - size // 2, (y[keep] + size // 2) % size - size // 2
    total = np.zeros((size, size))
    np.add.at(total, (dy + size // 2, dx + size // 2), green[keep])
    count = np.zeros((size, size))
    np.add.at(count, (dy + size // 2, dx + size // 2), 1)
    cell = total / count
    offsets = np.arange(size) - size // 2 + 0.5
    return np.clip(cell - np.median(cell) - 2, 0, None), offsets, -offsets[:, None] * np.ones(size)


def show_field(scene, right, up, time):
    """Publish a field given as seen from behind the array, in the direction of the camera."""
    # The library defines H and V as right and up seen from the antenna side.
    horizontal, vertical = -right, up
    scene.overlay.publish_polarization(np.full((128, 128), vertical), np.full((128, 128), horizontal))
    scene.shader.setProperty("time", time)


@pytest.mark.parametrize("tilt", [0, 30, 60, 90, 120, 150])
@pytest.mark.parametrize("flips", FLIPS, ids=lambda f: f"camera{int(f[0])}-overlay{int(f[1])}")
@pytest.mark.parametrize("space", SPACES)
def test_linear_polarization_has_the_physical_tilt(scene, space, flips, tilt):
    scene.configure(space, flips, polarization=True)
    scene.view.rootObject().findChild(QtQuick.QQuickItem, "beamspaceAxes").setProperty("opacity", 0)
    scene.picture()
    scene.spectrum()
    angle = np.radians(tilt)
    show_field(scene, 0.7 * np.cos(angle), 0.7 * np.sin(angle), 0.0)
    weight, x, y = folded_cell(scene.grab())
    seen = 0.5 * np.degrees(np.arctan2(2 * (weight * x * y).sum(), (weight * (x**2 - y**2)).sum()))
    expected = 180 - tilt if flips[1] else tilt
    assert abs((seen - expected + 90) % 180 - 90) < 6, f"tilt {seen % 180:.0f}, expected {expected % 180}"


@pytest.mark.parametrize("sense", [1, -1], ids=["counterclockwise", "clockwise"])
@pytest.mark.parametrize("flips", FLIPS, ids=lambda f: f"camera{int(f[0])}-overlay{int(f[1])}")
@pytest.mark.parametrize("space", SPACES)
def test_circular_polarization_turns_the_right_way(scene, space, flips, sense):
    scene.configure(space, flips, polarization=True)
    scene.view.rootObject().findChild(QtQuick.QQuickItem, "beamspaceAxes").setProperty("opacity", 0)
    scene.picture()
    scene.spectrum()
    angles = []
    for time in (0.0, np.pi / 8):  # the dot advances by 2 * time, here 45 degrees
        # Re((x, y) exp(jwt)) with y = -j * sense turns counterclockwise for sense = 1.
        show_field(scene, 0.6, -0.6j * sense, time)
        weight, x, y = folded_cell(scene.grab())
        weight = np.where(weight > 0.8 * weight.max(), weight, 0)
        angles.append(np.arctan2((weight * y).sum(), (weight * x).sum()))
    turned = np.degrees((angles[1] - angles[0] + np.pi) % (2 * np.pi) - np.pi)
    expected = 45 * sense * (-1 if flips[1] else 1)
    assert abs(turned - expected) < 12, f"turned {turned:.0f}, expected {expected}"
