"""The exit button of the kiosk mode."""

import pytest

pytest.importorskip("PyQt6")
from PyQt6 import QtCore, QtQml
from PyQt6.QtWidgets import QApplication
from demos.common.application import ESPARGOSApplication
from demos.common.settings import Schema
from test_note import COMMON, Backend


@pytest.mark.parametrize("allow_shutdown", [True, False])
def test_exit_button_asks_only_if_there_is_a_choice(allow_shutdown):
    class Kiosk(Backend):
        kioskMode = QtCore.pyqtProperty(bool, lambda self: True, constant=True)
        kioskModeAllowShutdown = QtCore.pyqtProperty(bool, lambda self: allow_shutdown, constant=True)

    app = QApplication.instance() or QApplication([])
    engine, backend = QtQml.QQmlApplicationEngine(), Kiosk()
    engine.rootContext().setContextProperty("backend", backend)
    engine.loadData(b'import QtQuick\nimport "."\nESPARGOSApplication { }', QtCore.QUrl.fromLocalFile(str(COMMON / "Kiosk.qml")))
    (window,) = engine.rootObjects()
    try:
        (button,) = [item for item in window.findChildren(QtCore.QObject) if item.inherits("QQuickButton") and item.property("text") == "✕ Exit"]
        (dialog,) = [popup for popup in window.findChildren(QtCore.QObject) if popup.inherits("QQuickDialog") and popup.property("title") == "Exit Application"]
        QtCore.QMetaObject.invokeMethod(button, "clicked")
        app.processEvents()
        assert dialog.property("visible") == allow_shutdown
        assert window.isVisible() == allow_shutdown
    finally:
        window.close()
        engine.deleteLater()
        app.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)  # otherwise, its timers disturb later tests


def test_the_computer_can_be_shut_down_unless_somebody_forbids_it():
    assert Schema.of(ESPARGOSApplication).defaults()["generic"] == {"kiosk_mode": False, "kiosk_mode_allow_shutdown": True}
