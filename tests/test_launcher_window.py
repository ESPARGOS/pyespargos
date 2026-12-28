"""Click through the launcher window with simulated controllers.

Without a display, the arrays appear as a drawing. Run this on a desktop, or a
virtual one, with QT_QPA_PLATFORM=wayland or xcb to test the 3D view too.
"""

import gc
import ipaddress
import os
import sys
import threading
import time
import traceback
from types import SimpleNamespace

import numpy as np
import pytest
import yaml

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "Material")
# As on most screens. With the "basic" loop, all animations can stop for good after another test had a window.
os.environ.setdefault("QSG_RENDER_LOOP", "threaded")
pytest.importorskip("PyQt6")
from PyQt6 import QtCore, QtGui, QtQuick
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from demos.launcher import firmware
from demos.launcher import main as launcher_main
from demos.launcher.catalog import Demo, load_demos
from demos.launcher.setups import LauncherFile, Setup, assemble_kit, kit_presets
from espargos import discovery
from fake_controller import OLD_FIRMWARE, FakeController, FakeUpdateServer

HAS_DISPLAY = os.environ["QT_QPA_PLATFORM"] != "offscreen"
SLEEPING_DEMO = "import sys, time\nprint('started', flush=True)\ntime.sleep(60)\n"


class Window:
    def __init__(self, content, *, size=(1280, 820), **options):
        self.app = QApplication.instance() or QApplication([])
        self.launcher = launcher_main.Launcher(content, **options)
        self.warnings = []
        previous = QtCore.qInstallMessageHandler(lambda kind, context, text: self.warnings.append(text))
        self.restore = lambda: QtCore.qInstallMessageHandler(previous)
        # Without this, an error in a slot ends the test run
        self.errors = []
        self.hook, sys.excepthook = sys.excepthook, lambda kind, error, trace: self.errors.append("".join(traceback.format_exception(error)))
        self.engine = launcher_main.open_window(self.launcher)
        self.window = self.engine.rootObjects()[0]
        if self.launcher.kiosk and HAS_DISPLAY:  # The system chooses the size of a full screen, which takes a Mac a second
            self.wait_for(lambda: self.window.size() == self.window.screen().size())
        else:
            self.resize(*size)

    def resize(self, *size):
        self.window.resize(*size)
        self.pump(0.2)

    def pump(self, seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.005)

    def wait_for(self, condition, seconds=60):
        deadline = time.monotonic() + seconds
        while not condition():
            assert time.monotonic() < deadline, "timed out"
            self.pump(0.02)
        self.pump(0.05)

    def settle(self):
        """Wait for everything that is opening or closing. Meanwhile, clicks would get lost or hit something else."""
        popups = [popup for popup in self.window.findChildren(QtCore.QObject) if popup.property("opened") is not None]
        running = self.window.findChild(QtCore.QObject, "runningView")
        self.wait_for(lambda: all(popup.property("visible") == popup.property("opened") for popup in popups) and running.property("opacity") == self.window.property("demoRunning"))

    def items(self, root=None):
        for item in (root or self.window.contentItem()).childItems():
            if item.isVisible():
                yield item
                yield from self.items(item)

    def shown(self, name):
        """The visible items with this object name or text."""
        return [item for item in self.items() if name in (item.objectName(), item.property("text"))]

    def item(self, name):
        found = self.shown(name)
        assert found, f"{name} is not visible"
        # The label inside a button has the same text
        return next((item for item in found if isinstance(item, QtQuick.QQuickItem) and item.property("pressed") is not None), found[0])

    def click(self, target, x=0.5, y=0.5):
        self.settle()
        item = self.item(target) if isinstance(target, str) else target
        points = []
        # On a Mac, the window can still be changing its size
        self.wait_for(lambda: points.append(item.mapToScene(QtCore.QPointF(item.width() * x, item.height() * y)).toPoint()) or points[-4:] == points[-1:] * 4)
        point = points[-1]
        assert self.window.contentItem().contains(QtCore.QPointF(point)), f"{target} is outside the window"
        QTest.mouseMove(self.window, point)
        self.pump(0.05)
        QTest.mouseClick(self.window, QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier, point)
        self.pump(0.15)
        self.settle()

    def scroll_to(self, name):
        flickable, card = self.item("demoList"), next(item for item in self.items() if item.objectName() == name)

        def wanted():
            y = card.mapToItem(flickable, QtCore.QPointF(0, 0)).y() + flickable.property("contentY")
            return max(0, min(y - 60, flickable.property("contentHeight") - flickable.height()))

        def there():
            flickable.setProperty("contentY", wanted())
            self.pump(0.1)
            return abs(flickable.property("contentY") - wanted()) < 1  # otherwise, something has changed its size

        self.wait_for(there)
        return card

    def row(self, name):
        """The array with this name in the dialog. The list in the window has it too."""
        return next(item for item in self.items(self.item("foundList")) if str(item.property("text")).endswith(name))

    def picture(self, item=None):
        image = self.window.grabWindow().convertToFormat(QtGui.QImage.Format.Format_RGBA8888)
        pixels = np.frombuffer(image.constBits().asstring(image.sizeInBytes()), np.uint8).reshape(image.height(), image.bytesPerLine() // 4, 4)
        if item is None:
            return pixels
        scale = image.width() / self.window.width()
        corner = item.mapToScene(QtCore.QPointF(0, 0))
        return pixels[int(corner.y() * scale) : int((corner.y() + item.height()) * scale), int(corner.x() * scale) : int((corner.x() + item.width()) * scale)]

    def close(self):
        self.window.close()
        self.pump(0.1)
        self.window = self.engine = None
        self.launcher.close()
        # The next window must not share its animations with the remains of this one
        gc.collect()
        self.app.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
        self.pump(0.05)
        self.restore()
        ours = [text for text in self.warnings if "demos/launcher" in text or "QML" in text or "QSSG" in text]
        sys.excepthook = self.hook
        assert not ours and not self.errors, "\n".join(ours + self.errors)


@pytest.fixture
def make_window(monkeypatch):
    monkeypatch.setattr(launcher_main, "POLL_INTERVAL_MS", 1000)
    windows = []

    def make(content=None, **options):
        windows.append(Window(content or LauncherFile(), **options))
        return windows[-1]

    yield make
    for window in windows:
        window.close()


@pytest.fixture
def controllers():
    running = []

    def start(*args, **kwargs):
        running.append(FakeController(*args, **kwargs))
        return running[-1]

    yield start
    for controller in running:
        controller.close()


@pytest.fixture
def network(monkeypatch):
    """Limit searches to the given simulated controllers."""

    def limit(*controllers):
        search = discovery.discover
        monkeypatch.setattr(launcher_main, "local_networks", lambda: [ipaddress.IPv4Network("10.0.0.0/24")])
        monkeypatch.setattr(discovery, "FACTORY_ADDRESS", "127.0.0.1")
        monkeypatch.setattr(discovery, "discover", lambda hosts=(), **options: search([*hosts, *(c.host for c in controllers)], **{**options, "networks": []}))

    return limit


def circuit_board(pixels):
    """Share of the picture that is green, or dark green for boards that are not connected."""
    r, g, b = (pixels[..., i].astype(int) for i in range(3))
    return np.mean((g > r + 12) & (g > b + 12))


def glow(pixels):
    """Share of the picture as bright yellow as a lit antenna. Texts are white."""
    r, g, b = (pixels[..., i].astype(int) for i in range(3))
    return np.mean((r > 215) & (g > 170) & (r > b + 60))


def gold(pixels):
    """Share of the picture with the colour of lit antennas."""
    r, g, b = (pixels[..., i].astype(int) for i in range(3))
    return np.mean((r > 150) & (g > 120) & (r > b + 40))


def test_find_boards_and_build_a_kit(make_window, controllers, network):
    boards = [controllers(f"kit-{i}", "master" if i == 1 else "slave", legacy=i == 2) for i in range(3)]
    network(*boards)
    ui = make_window()
    assert ui.shown("Let's find your array")
    ui.click("Find arrays")
    ui.wait_for(lambda: not ui.launcher.searching and len(ui.launcher.found) == 3)
    ui.pump(0.3)
    ui.click("Build a kit")
    ui.wait_for(lambda: ui.shown("kitView"))
    ui.pump(0.5)
    assert ui.shown("3 boards to go"), "the kit with three boards should be selected"
    view = ui.item("kitView")
    assert view.property("is3d") == HAS_DISPLAY

    # Place the boards from right to left
    wanted = dict(zip(("ba3", "ba2", "ba1"), boards))
    for x, board in zip((0.8, 0.5, 0.2), wanted.values()):
        ui.click(ui.row(board.name))
        ui.click(view, x)
    assert gold(ui.picture(view)) > 0.03
    ui.click("Use kit")
    ui.wait_for(lambda: ui.launcher.status == "Ready")
    assert {name: b["host"] for name, b in ui.launcher.setup.layout["boards"].items()} == {name: b.host for name, b in wanted.items()}

    ui.click("Web interface")
    assert len(ui.launcher.webInterfaces) == 3 and ui.window.findChild(QtCore.QObject, "webMenu").property("visible")


def test_scanning_from_the_dialog(make_window, controllers, monkeypatch):
    monkeypatch.setattr(launcher_main, "local_networks", lambda: [ipaddress.IPv4Network("10.9.8.0/24")])
    first, second = controllers("first"), controllers("second")
    monkeypatch.setattr(discovery, "FACTORY_ADDRESS", "127.0.0.1")
    probe = discovery.probe
    monkeypatch.setattr(discovery, "probe", lambda host, **options: probe(host) if ":" in host else time.sleep(0.2))
    ui = make_window()
    ui.click("Find arrays")
    ui.wait_for(lambda: ui.item("where").property("text") == "10.9.8.0/24")
    assert "Scanning 10.9.8.0/24" in ui.item("scanText").property("text")
    ui.click("Stop")
    ui.wait_for(lambda: ui.shown("Scan network"))
    assert "stopped" in ui.item("scanText").property("text")

    def scan(text):
        ui.click("where")
        ui.item("where").setProperty("text", "")
        for character in text:
            QTest.keyClick(ui.window, character)
        QTest.keyClick(ui.window, QtCore.Qt.Key.Key_Return)
        ui.pump(0.1)
        ui.wait_for(lambda: not ui.launcher.searching)
        ui.pump(0.2)

    scan("10.0.0.0/8")
    assert "too much" in ui.item("scanText").property("text")
    scan(f"{first.host} {second.host}")
    assert {b["name"] for b in ui.launcher.found} == {"first", "second"}
    ui.click("Use")
    assert ui.launcher.setup.hosts == [first.host]
    ui.click("Find arrays")
    assert ui.shown("Selected") and ui.item("where").property("text") == f"{first.host} {second.host}"  # what was typed stays


@pytest.mark.parametrize("size", [(560, 560), (560, 900), (1280, 820)])
def test_several_arrays_side_by_side(make_window, controllers, network, monkeypatch, tmp_path, size):
    boards = [controllers(f"array-{i}") for i in range(5)]
    network(*boards)
    ui = make_window(size=size)
    ui.click("Find arrays")
    ui.wait_for(lambda: len(ui.launcher.found) == 5 and not ui.launcher.searching)
    ui.pump(0.3)
    ui.click("find:array-0")
    ui.click("find:array-1")
    assert ui.launcher.title == "array-0 + array-1" and not ui.shown("Selected")
    ui.click("Use 2 arrays")
    ui.wait_for(lambda: ui.launcher.status == "Ready")
    ui.pump(0.4)

    # The list of arrays stays clear of the rest
    top, bottom = (item.mapRectToScene(QtCore.QRectF(0, 0, item.width(), item.height())) for item in (ui.item("arrayList"), ui.item("array-0 + array-1")))
    assert top.bottom() <= bottom.top()
    assert ui.shown("Each array has its own clock") and ui.shown("Needs a shared clock")
    ui.click("sharedClock", x=0.1)
    assert ui.launcher.sharedClock and not ui.shown("Needs a shared clock")
    assert ui.launcher.setup.layout["clock_groups"] == [{"boards": ["array", "array-2"]}]
    ui.click("sharedClock", x=0.1)

    # The demo gets both arrays, each with its own clock
    script = tmp_path / "main.py"
    script.write_text(SLEEPING_DEMO)
    layouts = []
    monkeypatch.setattr(Demo, "command", lambda _, layout, *args, **__: layouts.append(layout.read_text()) or (sys.executable, [str(script)]))
    ui.scroll_to("demo:wifi/instantaneous-csi")
    ui.click("demo:wifi/instantaneous-csi", y=0.15)
    ui.launcher.stop()
    ui.wait_for(lambda: not ui.launcher.running)
    ui.pump(0.3)
    assert [len(yaml.safe_load(layout)[key]) for layout in layouts for key in ("boards", "clock_groups")] == [2, 2]

    # The box adds and removes, the name leaves only this one
    ui.click("tick:array-0")
    assert ui.launcher.setup.hosts == [boards[1].host]
    ui.click("tick:array-0")
    assert len(ui.launcher.setup.hosts) == 2
    ui.click("array-0")
    assert ui.launcher.setup.hosts == [boards[0].host] and not ui.item("sharedClock").isEnabled()


@pytest.mark.parametrize("size", [(560, 900), (1280, 820)])
def test_labels_in_the_kit_do_not_overlap(make_window, controllers, network, size):
    boards = [controllers(f"kit-{i}", "slave") for i in range(4)]
    network(*boards)
    ui = make_window(size=size)
    ui.click("Find arrays")
    ui.wait_for(lambda: len(ui.launcher.found) == 4 and not ui.launcher.searching)
    ui.click("Build a kit")
    dialog = ui.window.findChild(QtCore.QObject, "findDialog")
    ui.pump(0.8)
    for kit in range(len(ui.launcher.kits)):
        QtCore.QMetaObject.invokeMethod(dialog, "chooseKit", QtCore.Q_ARG("QVariant", kit))
        for slot in (None, *(tile["board"] for tile in ui.launcher.kits[kit]["tiles"])):
            if slot is not None:  # the next board is chosen by itself
                QtCore.QMetaObject.invokeMethod(dialog, "place", QtCore.Q_ARG("QVariant", slot))
            ui.pump(0.3)
            labels = [item for item in ui.items(ui.item("kitView")) if item.property("label")]
            areas = [label.mapRectToScene(QtCore.QRectF(0, 0, label.width(), label.height())) for label in labels]
            assert len(areas) == (len(ui.launcher.kits[kit]["tiles"]) if HAS_DISPLAY else 0)
            assert not any(a.intersects(b) for i, a in enumerate(areas) for b in areas[:i])
        assert ui.shown("Use kit")


def test_moving_and_removing_boards_in_a_kit(make_window, controllers, network):
    boards = [controllers(f"kit-{i}", "slave") for i in range(3)]
    network(*boards)
    ui = make_window()
    ui.click("Find arrays")
    ui.wait_for(lambda: len(ui.launcher.found) == 3 and not ui.launcher.searching)
    ui.click("Build a kit")
    ui.pump(0.5)
    dialog, view = ui.window.findChild(QtCore.QObject, "findDialog"), ui.item("kitView")
    places = lambda: dialog.property("places").toVariant()
    ui.click(ui.row("kit-0"))
    ui.click(view, 0.2)
    assert places() == {"ba1": boards[0].host}
    ui.click(ui.row("kit-0"))
    ui.click(view, 0.8)
    assert places() == {"ba3": boards[0].host}  # moved
    ui.click(ui.row("kit-0"))
    ui.click(view, 0.8)
    assert places() == {}  # removed
    ui.click(ui.window.contentItem(), 0.99, 0.02)  # beside the dialog
    assert dialog.property("opened")
    ui.click("Use kit" if ui.shown("Use kit") else "3 boards to go")
    assert ui.launcher.setup is None  # an incomplete kit cannot be used


def test_clicks_on_a_dialog_stay_in_it(make_window, controllers, network):
    boards = [controllers(f"kit-{i}", "slave" if i else "master") for i in range(4)]
    network(*boards)
    ui = make_window(LauncherFile([Setup.single(boards[0].host)]))
    ui.wait_for(lambda: ui.launcher.online)
    behind = []
    for card in [item for item in ui.items() if item.objectName().startswith("demo:")]:
        card.launched.connect(lambda name=card.objectName(): behind.append(name))
        card.explained.connect(lambda name=card.objectName(): behind.append(name))
    ui.click("Find arrays")
    ui.wait_for(lambda: len(ui.launcher.found) == 4 and not ui.launcher.searching)
    ui.click("Build a kit")
    dialog = ui.window.findChild(QtCore.QObject, "findDialog")
    # Without the row of buttons at the bottom
    left, top, width, height = (int(dialog.property(name)) for name in ("x", "y", "width", "height"))
    for y in range(top + 6, top + height - 60, 23):
        for x in range(left + 6, left + width, 47):
            point = QtCore.QPoint(x, y)
            QTest.mouseClick(ui.window, QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier, point)
            ui.pump(0.005)
    assert dialog.property("opened") and dialog.property("kitMode")
    assert not behind and not ui.launcher.running
    ui.click("Back")
    dialog.close()
    ui.pump(0.3)
    ui.click("demo:wifi/camera", 0.5, 0.3)  # the dialog is gone, and the card reacts again
    assert behind == ["demo:wifi/camera"]


def test_find_arrays_again(make_window, controllers, network):
    first, second = controllers("first"), controllers("second")
    network(first)
    ui = make_window()
    ui.click("Find arrays")
    ui.wait_for(lambda: ui.launcher.setupNames == ["first"] and not ui.launcher.searching)
    assert ui.shown("Build a kit") and not ui.item("buildKit").property("enabled")  # needs a second array, but does not hide
    ui.click("Close")
    # The list in the window follows without choosing anything in the dialog. The rows stay, so that no click is lost.
    network(first, second)
    first.name = "renamed"
    ui.click("Find arrays")
    ui.wait_for(lambda: ui.launcher.setupNames == ["renamed", "second"] and not ui.launcher.searching)
    assert ui.item("buildKit").property("enabled")
    row = ui.row("second")
    ui.click("Scan network")
    ui.wait_for(lambda: ui.launcher.setupNames == ["renamed", "second"] and not ui.launcher.searching)
    assert ui.row("second") is row and row.isVisible()
    ui.click("Close")
    ui.click("second")
    assert ui.launcher.setup.hosts == [second.host]


@pytest.mark.skipif(not HAS_DISPLAY, reason="requires a display with GPU support")
def test_dragging_turns_the_array(make_window, controllers):
    ui = make_window(LauncherFile([Setup.single(controllers().host)]))
    ui.wait_for(lambda: ui.launcher.online)
    scene = next(item for item in ui.items() if item.property("yaw") is not None)
    left, none = QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier
    start = scene.mapToScene(QtCore.QPointF(scene.width() / 2, scene.height() / 2)).toPoint()
    QTest.mousePress(ui.window, left, none, start)
    for step in range(1, 11):
        QTest.mouseMove(ui.window, start + QtCore.QPoint(8 * step, 0))
        ui.pump(0.01)
    QTest.mouseRelease(ui.window, left, none, start + QtCore.QPoint(80, 0))
    ui.pump(0.1)
    assert scene.property("yaw") == pytest.approx(32, abs=1)
    QTest.mouseDClick(ui.window, left, none, start)
    ui.pump(0.8)
    assert abs(scene.property("yaw")) < 1


def test_locked_demo_explains_itself_and_unlocks(make_window, controllers, monkeypatch, tmp_path):
    script = tmp_path / "main.py"
    script.write_text(SLEEPING_DEMO)
    monkeypatch.setattr(Demo, "command", lambda *_, **__: (sys.executable, [str(script)]))
    controller = controllers("array", authorized=False)
    ui = make_window(LauncherFile([Setup.single(controller.host, "Array")]))
    ui.wait_for(lambda: ui.launcher.online)
    ui.click(ui.scroll_to("demo:iq/mimo-radar"))
    assert not ui.launcher.running and ui.window.findChild(QtCore.QObject, "hintDialog").property("visible")
    assert ui.shown("Needs transmit authorization") and not ui.item("Start").isEnabled()

    controller.authorized = True
    ui.launcher.poll()
    ui.wait_for(lambda: ui.item("Start").isEnabled())
    ui.click("Start")
    assert ui.launcher.running["name"] == "MIMO Radar"
    ui.wait_for(lambda: b"started" in ui.launcher._output)
    ui.pump(0.3)
    ui.click("stopButton")
    ui.wait_for(lambda: not ui.launcher.running)
    assert not ui.window.findChild(QtCore.QObject, "errorDialog").property("visible")


def test_asks_before_interrupting_somebody(make_window, controllers, monkeypatch, tmp_path):
    script = tmp_path / "main.py"
    script.write_text(SLEEPING_DEMO)
    monkeypatch.setattr(Demo, "command", lambda *_, **__: (sys.executable, [str(script)]))
    controller = controllers("array")
    controller.stream = {"transport": "udp", "address": "10.0.0.9", "port": 1234}
    ui = make_window(LauncherFile([Setup.single(controller.host)]))
    ui.wait_for(lambda: ui.shown("In use by 10.0.0.9"))
    ui.click("demo:wifi/camera")
    assert not ui.launcher.running and ui.shown("The array is in use")
    ui.click("Cancel")
    assert not ui.launcher.running
    ui.click("demo:wifi/camera")
    ui.click("Start anyway")
    assert ui.launcher.running["name"] == "WiFi Camera"
    controller.stream = {"transport": "none", "address": "", "port": 0}
    ui.wait_for(lambda: b"started" in ui.launcher._output)
    ui.pump(0.3)
    ui.click("stopButton")
    ui.wait_for(lambda: not ui.launcher.running)
    ui.wait_for(lambda: ui.launcher.status == "Ready")
    ui.pump(0.3)
    ui.click("demo:wifi/camera")  # free now, so nothing to ask
    assert ui.launcher.running


def test_a_real_demo_starts_and_its_error_is_shown(make_window, controllers, monkeypatch):
    controller = controllers("array")
    ui = make_window(LauncherFile([Setup.single(controller.host)]))
    ui.wait_for(lambda: ui.launcher.online)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")  # for the demo
    started = []
    ui.launcher.changed.connect(lambda: started.append(ui.launcher.running.get("name")))
    ui.click("demo:wifi/phases-by-antenna")
    assert "Antenna Phases" in started  # it can already be over
    # The simulated controller has no sensors, so the demo has to give up.
    ui.wait_for(lambda: not ui.launcher.running)
    dialog = ui.window.findChild(QtCore.QObject, "errorDialog")
    ui.wait_for(lambda: dialog.property("visible"))
    assert dialog.property("title") == "Antenna Phases stopped unexpectedly"
    assert dialog.property("message") and "\x1b" not in dialog.property("log")


class SettingsWindow:
    """A window with the settings of one demo, and the starts that it leads to."""

    def __init__(self, ui, monkeypatch, tmp_path, demo="wifi/camera"):
        script = tmp_path / "main.py"
        script.write_text(SLEEPING_DEMO)
        self.ui, self.demo, self.started = ui, demo, []
        monkeypatch.setattr(Demo, "command", lambda _, layout, options, **__: self.started.append(options) or (sys.executable, [str(script)]))
        ui.wait_for(lambda: ui.launcher.online)

    def open(self):
        self.ui.scroll_to("demo:" + self.demo)
        self.ui.click("settings:" + self.demo)
        self.ui.wait_for(lambda: self.ui.shown("settingsView") and self.ui.shown("Most important"))
        self.ui.pump(0.3)

    def row(self, name):
        view, row = self.ui.item("settingsView").property("contentItem"), next(item for item in self.ui.items() if item.objectName() == name)
        y = row.mapToItem(view, QtCore.QPointF(0, 0)).y() + view.property("contentY")
        view.setProperty("contentY", max(0, min(y - 40, view.property("contentHeight") - view.height())))
        self.ui.pump(0.1)
        return row

    def control(self, name):
        return next(item for item in self.ui.items(self.row(name)) if item.objectName() == "control")

    def pick(self, name, text):
        self.ui.click(self.control(name))
        self.ui.click(next(item for item in self.ui.items() if item.property("highlighted") is not None and str(item.property("text")).split(" (")[0] == text))

    def stop(self):
        self.ui.launcher.stop()
        self.ui.wait_for(lambda: not self.ui.launcher.running)
        self.ui.pump(0.3)


def test_settings_dialog(make_window, controllers, monkeypatch, tmp_path):
    ui = make_window(LauncherFile([Setup.single(controllers("array").host)]))
    settings = SettingsWindow(ui, monkeypatch, tmp_path)
    settings.open()
    assert not ui.launcher.running  # the card behind the button did not notice the click
    assert settings.control("receiver.channel").property("displayText") == "As set on the array"
    assert not ui.item("resetSettings").property("enabled")
    settings.pick("receiver.channel", "6")
    settings.pick("beamformer.method", "MUSIC")
    ui.click(settings.control("generic.kiosk_mode"), x=0.1)
    chosen = {"receiver.channel": 6, "beamformer.method": "MUSIC", "generic.kiosk_mode": True}
    assert ui.launcher.settingsOf("wifi/camera").chosen == chosen

    # They are still there after closing the dialog, also for a click on the card
    ui.click("Close")
    assert ui.item("demo:wifi/camera").property("customized")
    ui.click("demo:wifi/camera")
    assert settings.started == [chosen]
    settings.stop()
    settings.open()
    assert settings.control("receiver.channel").property("displayText").startswith("6 (")
    ui.click("startWithSettings")
    assert settings.started == [chosen, chosen]
    settings.stop()

    settings.open()
    ui.click("resetSettings")
    assert settings.control("receiver.channel").property("displayText") == "As set on the array"
    assert settings.control("beamformer.method").property("displayText") == "Bartlett"
    ui.click("startWithSettings")
    assert settings.started[-1] == {}
    settings.stop()


def test_settings_of_one_demo_do_not_show_up_in_another(make_window, controllers, monkeypatch, tmp_path):
    ui = make_window(LauncherFile([Setup.single(controllers("array").host)]))
    camera = SettingsWindow(ui, monkeypatch, tmp_path)
    camera.open()
    camera.pick("receiver.channel", "6")
    ui.click("Close")
    channel = SettingsWindow(ui, monkeypatch, tmp_path, "wifi/azimuth-delay")
    channel.open()
    assert channel.control("receiver.channel").property("displayText") == "As set on the array"
    channel.pick("receiver.channel", "3")
    ui.click("Close")
    camera.open()
    assert camera.control("receiver.channel").property("displayText").startswith("6 (")
    assert ui.launcher.settingsOf("wifi/camera").chosen == {"receiver.channel": 6}
    assert ui.launcher.settingsOf("wifi/azimuth-delay").chosen == {"receiver.channel": 3}


def test_settings_in_kiosk_mode_are_for_one_start(make_window, controllers, monkeypatch, tmp_path):
    controller = controllers("array")
    ui = make_window(LauncherFile([Setup.single(controller.host)], options={"wifi/camera": {"receiver.channel": 11}}), kiosk=True)
    settings = SettingsWindow(ui, monkeypatch, tmp_path)
    settings.open()
    assert not ui.item("copyDemo").isEnabled()
    kiosk = settings.row("generic.kiosk_mode")
    assert kiosk.property("reason") == "Set by the launcher" and kiosk.property("value") is True
    assert settings.control("receiver.channel").property("displayText").startswith("11 (")
    settings.pick("receiver.channel", "6")
    ui.click("startWithSettings")
    settings.stop()
    # Also when the array is in use, where the start waits for an answer
    controller.stream = {"transport": "websocket", "address": "10.1.2.3", "port": 1}
    ui.launcher.poll()
    ui.wait_for(lambda: ui.launcher.usedBy)
    settings.open()
    settings.pick("receiver.channel", "3")
    ui.click("startWithSettings")
    ui.click("Start anyway")
    settings.stop()
    ui.wait_for(lambda: ui.launcher.usedBy)
    settings.open()
    settings.pick("receiver.channel", "4")
    ui.click("Close")
    ui.click("demo:wifi/camera")
    ui.click("Start anyway")
    assert [options["receiver.channel"] for options in settings.started] == [6, 3, 11]


@pytest.mark.parametrize("size", [(1280, 820), (560, 560), (600, 960)])
def test_settings_fit_into_the_window(make_window, controllers, monkeypatch, tmp_path, size):
    ui = make_window(LauncherFile([Setup.single(controllers("array").host)]), size=size)
    settings = SettingsWindow(ui, monkeypatch, tmp_path)
    settings.open()
    view = ui.item("settingsView")
    left = view.mapToScene(QtCore.QPointF(0, 0)).x()
    ui.click("showAllSettings", x=0.1)
    ui.pump(0.3)
    controls = [item for item in ui.items(view) if item.objectName() in ("control", "none") and item.width() > 0]
    assert len(controls) > 25
    for control in controls:
        x = control.mapToScene(QtCore.QPointF(0, 0)).x()
        assert left <= x and x + control.width() <= left + view.width() + 1, control.parentItem()
    footer = [ui.item(name) for name in ("resetSettings", "copyDemo", "Close", "startWithSettings")]
    for first, second in zip(footer, footer[1:]):
        assert first.mapToScene(QtCore.QPointF(first.width(), 0)).x() <= second.mapToScene(QtCore.QPointF(0, 0)).x()


def test_tapping_the_board_lets_it_blink(make_window, controllers):
    controller = controllers("array")
    ui = make_window(LauncherFile([Setup.single(controller.host)]))
    ui.wait_for(lambda: ui.launcher.online)
    view = next(item for item in ui.items() if item.property("is3d") is not None)
    assert not controller.blinked
    ui.click(view, 0.5, 0.5 + view.property("offsetY") / view.height())
    ui.wait_for(lambda: controller.blinked)


def test_what_does_not_apply_is_greyed_out_but_stays(make_window, controllers, monkeypatch, tmp_path):
    ui = make_window(LauncherFile([Setup.single(controllers("array", authorized=False).host)]))
    settings = SettingsWindow(ui, monkeypatch, tmp_path)
    assert ui.shown("arrayList") and not ui.item("sharedClock").isEnabled()

    # A demo that needs the permission to transmit
    ui.scroll_to("demo:iq/pulse-radar")
    assert not ui.item("settings:iq/pulse-radar").isEnabled()
    ui.click("settings:iq/pulse-radar")
    assert ui.window.findChild(QtCore.QObject, "hintDialog").property("visible")
    assert not ui.item("Switch to network").isEnabled() and not ui.item("Start").isEnabled()
    ui.click("Close")

    settings.open()
    ui.click("showAllSettings", x=0.1)
    gain = settings.row("receiver.rx_gain")
    assert not gain.isEnabled() and gain.property("reason") == "Only if “Gain” is Manual"
    # Options that the channel rules out stay in the list
    settings.pick("receiver.channel", "1")
    secondary = settings.control("receiver.secondary_channel")
    blocked = [option["text"] for option in secondary.property("options").toVariant() if option.get("blocked")]
    assert blocked and len(blocked) < secondary.property("count")


def test_kiosk_offers_only_the_array(make_window, controllers):
    controller = controllers("array")
    ui = make_window(LauncherFile([Setup.single(controller.host)]), kiosk=True)
    ui.wait_for(lambda: ui.launcher.online)
    assert ui.item("Web interface").isEnabled() and not ui.item("Find arrays").isEnabled()
    ui.click("✕")
    assert ui.shown("Close launcher")


@pytest.mark.parametrize("size", [(1280, 820), (1920, 1080), (1280, 853), (853, 1280), (560, 900), (1000, 600)])
def test_texts_fit_and_cards_do_not_overlap(make_window, controllers, size):
    controller = controllers("array", authorized=False)  # with locked cards, which have the most text
    ui = make_window(LauncherFile([Setup.single(controller.host, "My array")]), size=size)
    ui.wait_for(lambda: ui.launcher.online)
    if (ui.window.width(), ui.window.height()) != size:
        pytest.skip("the desktop is too small")
    cards = [item for item in ui.items() if item.objectName().startswith("demo:")]
    assert len(cards) == len(load_demos())
    for card in cards:
        for text in ui.items(card):
            if text.property("truncated") is not None:
                assert not text.property("truncated"), text.property("text")
                bottom = text.mapToItem(card, QtCore.QPointF(0, text.height())).y()
                assert bottom <= card.height(), text.property("text")
    areas = [card.mapRectToScene(QtCore.QRectF(0, 0, card.width(), card.height())) for card in cards]
    assert not any(a.intersects(b) for i, a in enumerate(areas) for b in areas[:i])
    assert all(area.left() >= 0 and area.right() <= size[0] for area in areas)
    # The buttons stay below the texts of the panel, inside the window
    for name in ("Find arrays", "Web interface", "firmware"):
        button = ui.item(name)
        assert button.mapToScene(QtCore.QPointF(button.width(), button.height())).y() <= size[1]


def test_keyboard_reaches_every_demo(make_window, controllers):
    controller = controllers("array")
    ui = make_window(LauncherFile([Setup.single(controller.host)]))
    if QtGui.QGuiApplication.styleHints().tabFocusBehavior() != QtCore.Qt.TabFocusBehavior.TabFocusAllControls:
        pytest.skip('Tab skips buttons in all apps unless "Keyboard navigation" is on in the settings of macOS')
    ui.wait_for(lambda: ui.launcher.online)
    ui.window.requestActivate()
    ui.pump(0.3)
    reached = set()
    flickable = ui.item("demoList")
    for _ in range(60):
        QTest.keyClick(ui.window, QtCore.Qt.Key.Key_Tab)
        ui.pump(0.02)
        item = ui.window.activeFocusItem()
        if item is not None and item.objectName().startswith("demo:"):
            top = item.mapToItem(flickable, QtCore.QPointF(0, 0)).y()
            assert -1 <= top and top + item.height() <= flickable.height() + 1, f"{item.objectName()} has the focus but is out of view"
            reached.add(item.objectName())
    assert len(reached) == len(load_demos())


def test_drawing_without_qt_quick_3d(make_window, controllers, monkeypatch):
    monkeypatch.setattr(launcher_main, "load_scene", lambda launcher: None)
    controller = controllers("array")
    ui = make_window(LauncherFile([Setup.single(controller.host)]))
    ui.wait_for(lambda: ui.launcher.online)
    view = next(item for item in ui.items() if item.property("is3d") is not None)
    assert not view.property("is3d")
    ui.pump(0.3)
    assert gold(ui.picture(view)) > 0.01


@pytest.mark.skipif(not HAS_DISPLAY, reason="requires a display with GPU support")
@pytest.mark.parametrize("kit", [None, *(name for name, _ in kit_presets())])
def test_3d_view_shows_every_board(make_window, controllers, kit):
    if kit is None:
        boards = [controllers("array")]
        setup = Setup.single(boards[0].host)
    else:
        layout = dict(kit_presets())[kit]
        boards = [controllers(name, "slave" if i else "master") for i, name in enumerate(layout["boards"])]
        setup = assemble_kit(kit, layout, {b.name: b.host for b in boards})
    ui = make_window(LauncherFile([setup]))
    view = next(item for item in ui.items() if item.property("is3d") is not None)
    assert view.property("is3d")
    ui.wait_for(lambda: ui.launcher.status == "Ready")
    ui.pump(1.2)
    lit = ui.picture(view)
    assert gold(lit) > 0.02
    assert circuit_board(lit) > 0.02
    # The glow of a board that goes away ends, but the board keeps its colours.
    brightest = lambda: max(glow(ui.picture(view)) for _ in range(12) if not ui.pump(0.15))
    connected = brightest()
    for board in boards:
        board.answer = lambda *_: None
    ui.launcher.poll()
    ui.wait_for(lambda: not ui.launcher.online)
    ui.pump(1.2)
    assert brightest() < 0.2 * connected
    assert circuit_board(ui.picture(view)) > 0.02 and gold(ui.picture(view)) > 0.02


@pytest.mark.skipif(not HAS_DISPLAY, reason="requires a display with GPU support")
def test_3d_view_survives_switching(make_window, controllers, network):
    boards = [controllers(f"kit-{i}", "slave" if i else "master") for i in range(4)]
    network(*boards)
    layouts = dict(kit_presets())
    setups = [Setup.single(boards[0].host, "Single")] + [assemble_kit(name, layouts[name], dict(zip(layouts[name]["boards"], (b.host for b in boards)))) for name in ("6 × 4 kit", "8 × 4 kit")]
    ui = make_window(LauncherFile(setups))
    view = next(item for item in ui.items() if item.property("is3d") is not None)
    for name in ("8 × 4 kit", "Single", "6 × 4 kit", "8 × 4 kit", "Single"):
        ui.click(name)
        ui.wait_for(lambda: ui.launcher.online)
        ui.pump(1)
        assert circuit_board(ui.picture(view)) > 0.02 and gold(ui.picture(view)) > 0.02, name

    ui.click("Find arrays")
    ui.wait_for(lambda: len(ui.launcher.found) == 4 and not ui.launcher.searching)
    ui.click("Build a kit")
    dialog = ui.window.findChild(QtCore.QObject, "findDialog")
    for index in (0, 1, 2, 0, 1):
        QtCore.QMetaObject.invokeMethod(dialog, "chooseKit", QtCore.Q_ARG("QVariant", index))
        ui.pump(1)
        assert circuit_board(ui.picture(ui.item("kitView"))) > 0.1, index
    # Going back and forth creates the view again
    ui.click("Back")
    ui.click("Build a kit")
    ui.pump(1)
    assert circuit_board(ui.picture(ui.item("kitView"))) > 0.1


@pytest.mark.parametrize("size", [(1280, 820), (900, 600), (560, 900)])
def test_update_state_is_always_shown(make_window, monkeypatch, size):
    opened, checks = [], []
    monkeypatch.setattr(launcher_main.QtGui.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    ui = make_window(size=size)
    reply = SimpleNamespace(finished=SimpleNamespace(connect=lambda _: None))
    ui.launcher._network = SimpleNamespace(get=lambda request: checks.append(request.url().toString()) or reply)
    button = ui.item("update")
    logo = next(item for item in ui.items(button.parentItem()) if "espargos_logo" in str(item.property("source")))
    panel = button.parentItem().parentItem()
    for state, text in (("", "Checking …"), ("checking", "Checking …"), ("current", "Up to date ✓"), ("unknown", "No update info"), ("available", "Update available")):
        ui.launcher._set_update(state, "12.10.3")
        ui.pump(0.1)
        assert button.isVisible() and button.property("text") == text
        assert button.isEnabled() == (state not in ("", "checking"))
        left, right = button.mapToScene(QtCore.QPointF(0, 0)).x(), button.mapToScene(QtCore.QPointF(button.width(), 0)).x()
        assert left >= logo.mapToScene(QtCore.QPointF(logo.property("paintedWidth"), 0)).x()
        assert right <= panel.mapToScene(QtCore.QPointF(panel.width(), 0)).x() + 1
        assert button.width() >= button.property("implicitContentWidth") + 20
    ui.click("update")
    assert opened == [launcher_main.DOWNLOAD_PAGE] and not checks
    ui.launcher._set_update("unknown")
    ui.click("update")
    assert len(opened) == 1 and checks == [launcher_main.NEWEST_VERSION] and ui.launcher.update["state"] == "checking"


def test_kiosk_shows_updates_without_the_link(make_window, controllers):
    ui = make_window(LauncherFile([Setup.single(controllers("array").host)]), kiosk=True)
    ui.launcher._set_update("available", "12.10.3")
    ui.pump(0.1)
    button = ui.item("update")
    assert button.property("text") == "Update available" and not button.isEnabled()


@pytest.fixture
def update_server(monkeypatch):
    server = FakeUpdateServer()
    monkeypatch.setattr(firmware, "SERVER", server.url)
    monkeypatch.setattr(firmware, "RESTART_DELAY", 0.3)  # longer than FakeController needs
    yield server
    server.close()


@pytest.mark.parametrize("size", [(1280, 820), (900, 600), (560, 900), (560, 560)])
def test_updating_the_firmware_of_two_arrays(make_window, controllers, update_server, monkeypatch, size):
    opened = []
    monkeypatch.setattr(launcher_main.QtGui.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    arrays = [controllers("first"), controllers("second")]
    for array in arrays:
        array.firmware = dict(OLD_FIRMWARE)
    ui = make_window(LauncherFile([Setup.single(array.host, name) for array, name in zip(arrays, ("first", "second"))]), size=size)
    ui.launcher._choose([0, 1])
    ui.wait_for(lambda: [entry["state"] for entry in ui.launcher.firmware["boards"]] == ["available"] * 2)
    assert ui.item("firmware").property("text") == "Firmware update"
    ui.click("firmware")
    dialog = ui.window.findChild(QtCore.QObject, "firmwareDialog")
    assert dialog.property("opened") and 0 <= dialog.property("y") and dialog.property("y") + dialog.property("height") <= size[1]
    ui.click("updatePage:first")
    assert opened == [f"http://{arrays[0].host}/#update"]

    # Until the first array has everything, nothing can be closed
    install = arrays[0].install
    proceed = threading.Event()
    monkeypatch.setattr(arrays[0], "install", lambda path, image: (proceed.wait(30), install(path, image)))
    ui.click("installFirmware")
    ui.wait_for(lambda: "Installing the sensor firmware" in ui.item("firmwareText").property("text"))
    ui.window.close()
    QTest.keyClick(ui.window, QtCore.Qt.Key.Key_Escape)
    QTest.mouseClick(ui.window, QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier, QtCore.QPoint(3, 3))
    ui.pump(0.3)
    assert ui.window.isVisible() and dialog.property("opened")
    assert not any(ui.item(name).isEnabled() for name in ("installFirmware", "Close", "Check again", "updatePage:first"))
    proceed.set()
    ui.wait_for(lambda: ui.launcher.installing == {} and ui.launcher.firmware["state"] == "current")
    assert [len(array.uploads) for array in arrays] == [3, 3]
    ui.click("Close")
    assert ui.item("firmware").property("text") == "Firmware up to date"

    # The same firmware can be installed again
    ui.click("firmware")
    ui.settle()
    assert dialog.property("y") >= 0 and dialog.property("y") + dialog.property("height") <= size[1]
    button = ui.item("installFirmware")
    assert button.property("text") == "Install again" and button.isEnabled() and not button.property("highlighted")
    ui.click("installFirmware")
    ui.wait_for(lambda: ui.launcher.installing != {})
    ui.wait_for(lambda: ui.launcher.installing == {} and ui.launcher.firmware["state"] == "current")
    assert [len(array.uploads) for array in arrays] == [6, 6]


@pytest.mark.parametrize("size", [(1280, 820), (560, 560)])
def test_going_back_to_the_published_firmware(make_window, controllers, update_server, size):
    array = controllers("array")
    array.firmware = {"controller": ("own", "2026-12-24 14:10:39"), "sensors": [("own", "2026-12-24 14:10:39")] * 8}
    ui = make_window(LauncherFile([Setup.single(array.host)]), size=size)
    ui.wait_for(lambda: ui.item("firmware").property("text") == "Firmware up to date")
    ui.click("firmware")
    dialog, button = ui.window.findChild(QtCore.QObject, "firmwareDialog"), ui.item("installFirmware")
    assert 0 <= dialog.property("y") and dialog.property("y") + dialog.property("height") <= size[1]
    assert button.property("text") == "Downgrade" and button.isEnabled() and not button.property("highlighted")
    assert "may reset settings" in ui.item("firmwareText").property("text")
    assert ui.item("channel:array").property("text") == "Channel: stable"
    ui.click("installFirmware")
    ui.wait_for(lambda: ui.launcher.installing == {} and ui.launcher.firmware["state"] == "current")
    assert len(array.uploads) == 3 and ui.item("installFirmware").property("text") == "Install again"


def test_firmware_state_is_always_shown(make_window, controllers, update_server):
    array = controllers("array")
    ui = make_window(LauncherFile([Setup.single(array.host)]))
    ui.wait_for(lambda: ui.item("firmware").property("text") == "No firmware info")
    ui.click("firmware")
    assert ui.item("Does not report its firmware") and not ui.item("installFirmware").isEnabled() and ui.item("updatePage:array").isEnabled()
    array.firmware = dict(OLD_FIRMWARE)
    ui.click("Check again")
    ui.wait_for(lambda: ui.item("installFirmware").isEnabled())


def test_firmware_without_an_array(make_window):
    button = make_window().item("firmware")
    assert button.property("text") == "No firmware info" and not button.isEnabled()


def test_kiosk_updates_the_firmware(make_window, controllers, update_server):
    array = controllers("array")
    array.firmware = dict(OLD_FIRMWARE)
    ui = make_window(LauncherFile([Setup.single(array.host)]), kiosk=True)
    ui.wait_for(lambda: ui.item("firmware").property("text") == "Firmware update")
    ui.click("firmware")
    ui.click("installFirmware")
    ui.wait_for(lambda: ui.launcher.installing == {} and ui.launcher.firmware["state"] == "current")
    assert len(array.uploads) == 3 and ui.item("installFirmware").property("text") == "Install again"
