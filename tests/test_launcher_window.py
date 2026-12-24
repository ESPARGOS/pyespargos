"""Click through the launcher window with simulated controllers.

Without a display, the arrays appear as a drawing. Run this on a desktop, or a
virtual one, with QT_QPA_PLATFORM=wayland or xcb to test the 3D view too.
"""

import gc
import ipaddress
import os
import sys
import time
import traceback

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "Material")
pytest.importorskip("PyQt6")
from PyQt6 import QtCore, QtGui, QtQuick
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from demos.launcher import main as launcher_main
from demos.launcher.catalog import Demo, load_demos
from demos.launcher.setups import LauncherFile, Setup, assemble_kit, kit_presets
from espargos import discovery
from fake_controller import FakeController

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
        self.resize(*size)

    def resize(self, *size):
        self.window.resize(*size)
        self.pump(0.2)

    def pump(self, seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.005)

    def wait_for(self, condition, seconds=20):
        deadline = time.monotonic() + seconds
        while not condition():
            assert time.monotonic() < deadline, "timed out"
            self.pump(0.02)
        self.pump(0.05)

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
        item = self.item(target) if isinstance(target, str) else target
        point = item.mapToScene(QtCore.QPointF(item.width() * x, item.height() * y)).toPoint()
        assert self.window.contentItem().contains(QtCore.QPointF(point)), f"{target} is outside the window"
        QTest.mouseMove(self.window, point)
        self.pump(0.05)
        QTest.mouseClick(self.window, QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier, point)
        self.pump(0.35)

    def scroll_to(self, name):
        flickable, card = self.item("demoList"), next(item for item in self.items() if item.objectName() == name)
        y = card.mapToItem(flickable, QtCore.QPointF(0, 0)).y() + flickable.property("contentY")
        flickable.setProperty("contentY", max(0, min(y - 60, flickable.property("contentHeight") - flickable.height())))
        self.pump(0.1)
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
def make_window():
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
    ui.click("Close")
    # The list in the window follows without choosing anything in the dialog. The rows stay, so that no click is lost.
    network(first, second)
    first.name = "renamed"
    ui.click("Find arrays")
    ui.wait_for(lambda: ui.launcher.setupNames == ["renamed", "second"] and not ui.launcher.searching)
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
    ui.click("demo:wifi/phases-by-antenna")
    assert ui.launcher.running["name"] == "Antenna Phases"
    # The simulated controller has no sensors, so the demo has to give up.
    ui.wait_for(lambda: not ui.launcher.running, 50)
    dialog = ui.window.findChild(QtCore.QObject, "errorDialog")
    ui.wait_for(lambda: dialog.property("visible"))
    assert dialog.property("title") == "Antenna Phases stopped unexpectedly"
    assert dialog.property("message") and "\x1b" not in dialog.property("log")


def test_tapping_the_board_lets_it_blink(make_window, controllers):
    controller = controllers("array")
    ui = make_window(LauncherFile([Setup.single(controller.host)]))
    ui.wait_for(lambda: ui.launcher.online)
    view = next(item for item in ui.items() if item.property("is3d") is not None)
    assert not controller.blinked
    ui.click(view, 0.5, 0.5 + view.property("offsetY") / view.height())
    ui.wait_for(lambda: controller.blinked)


def test_kiosk_offers_only_the_array(make_window, controllers):
    controller = controllers("array")
    ui = make_window(LauncherFile([Setup.single(controller.host)]), kiosk=True)
    ui.wait_for(lambda: ui.launcher.online)
    assert ui.shown("Web interface") and not ui.shown("Find arrays") and not ui.shown("Copy YAML")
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
    for name in ("Find arrays", "Web interface", "Copy YAML"):
        button = ui.item(name)
        assert button.mapToScene(QtCore.QPointF(button.width(), button.height())).y() <= size[1]


def test_keyboard_reaches_every_demo(make_window, controllers):
    controller = controllers("array")
    ui = make_window(LauncherFile([Setup.single(controller.host)]))
    ui.wait_for(lambda: ui.launcher.online)
    ui.window.requestActivate()
    ui.pump(0.3)
    reached = set()
    flickable = ui.item("demoList")
    for _ in range(40):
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
