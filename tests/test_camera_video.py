from types import SimpleNamespace
import pytest

pytest.importorskip("PyQt6")
from PyQt6.QtMultimedia import QVideoFrameFormat
from demos.common.camera.video import VideoCamera, format_name


def test_resolution_selector_prefers_jpeg_but_explicit_format_wins():
    class Format:
        def __init__(self, pixel):
            self.pixel = pixel

        def pixelFormat(self):
            return self.pixel

        def resolution(self):
            return SimpleNamespace(width=lambda: 1920, height=lambda: 1080)

        def maxFrameRate(self):
            return 60.0

    yuyv = Format(QVideoFrameFormat.PixelFormat.Format_YUYV)
    jpeg = Format(QVideoFrameFormat.PixelFormat.Format_Jpeg)
    camera = SimpleNamespace(cameraDevice=lambda: SimpleNamespace(videoFormats=lambda: [yuyv, jpeg]))
    assert VideoCamera._find_format(camera, "1920x1080") is jpeg
    assert VideoCamera._find_format(camera, "1920x1080 @ 60.00 FPS (YUYV)") is yuyv
    assert format_name(yuyv) != format_name(jpeg)
    with pytest.raises(ValueError):
        VideoCamera._find_format(camera, "999x999")


@pytest.mark.parametrize("requested,supported", [("1080p JPEG", True), ("missing format", False)])
def test_device_and_format_changes_report_the_applied_video_mode(requested, supported):
    from unittest.mock import Mock
    from demos.common.camera.view import CameraView

    settings = {"device": "camera A", "format": "720p JPEG"}
    camera = Mock()
    camera.getDevice.side_effect = lambda: settings["device"]
    camera.getFormat.side_effect = lambda: settings["format"]
    camera.setDevice.side_effect = lambda name: settings.update(device=name, format="480p YUYV")
    camera.setFormat.side_effect = (lambda fmt: settings.update(format=fmt)) if supported else ValueError("unsupported format")
    view = SimpleNamespace(enabled=True, video_camera=camera, appconfig=Mock())
    CameraView._on_update_app_state(view, {"camera": {"device": "camera B", "format": requested}})
    view.appconfig.set.assert_called_once_with({"camera": {"device": "camera B", "format": requested if supported else "480p YUYV"}})
    assert view.appconfig.emitShowError.called != supported


@pytest.mark.parametrize("answer", ["Granted", "Denied"])
def test_macos_asks_for_the_camera_before_it_starts(monkeypatch, answer):
    from unittest.mock import Mock
    from PyQt6.QtCore import QCoreApplication, Qt
    from demos.common.camera.view import CameraView

    status = Qt.PermissionStatus
    application = Mock()
    application.checkPermission.return_value = status.Undetermined
    monkeypatch.setattr(QCoreApplication, "instance", lambda: application)
    camera = Mock()
    view = SimpleNamespace(enabled=True, video_camera=camera)
    view.start = lambda: CameraView.start(view)
    view.start()
    camera.start.assert_not_called()
    application.checkPermission.return_value = status[answer]
    application.requestPermission.call_args.args[1](None)
    application.requestPermission.assert_called_once()
    camera.start.assert_called_once()  # without permission, Qt explains it
