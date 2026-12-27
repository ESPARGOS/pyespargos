"""The note at the bottom of a demo, for example about arrays that had different settings."""

import os
from pathlib import Path
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "Material")
pytest.importorskip("PyQt6")
from PyQt6 import QtCore, QtQml, QtQuick, QtTest  # noqa: F401  (QtQuick gives items their type)
from PyQt6.QtWidgets import QApplication

COMMON = Path(__file__).resolve().parents[1] / "demos/common"


class Backend(QtCore.QObject):
    changed = QtCore.pyqtSignal()
    startupErrorChanged = QtCore.pyqtSignal()
    note = QtCore.pyqtProperty(str, lambda self: self._note, notify=changed)
    startupPending = QtCore.pyqtProperty(bool, lambda self: self._pending, notify=changed)
    startupError = QtCore.pyqtProperty(str, lambda self: "", notify=startupErrorChanged)
    calibrationMessage = QtCore.pyqtProperty(str, lambda self: "", notify=changed)
    kioskMode = QtCore.pyqtProperty(bool, lambda self: False, constant=True)
    _note, _pending = "", True

    def update(self, note, pending=False):
        self._note, self._pending = note, pending
        self.changed.emit()

    @QtCore.pyqtSlot()
    def closeNote(self):
        self.update("")


def test_a_note_appears_after_the_start_until_it_is_closed():
    app = QApplication.instance() or QApplication([])
    engine, backend = QtQml.QQmlApplicationEngine(), Backend()
    engine.rootContext().setContextProperty("backend", backend)
    engine.loadData(b'import QtQuick\nimport "."\nESPARGOSApplication { id: window }', QtCore.QUrl.fromLocalFile(str(COMMON / "Note.qml")))
    (window,) = engine.rootObjects()

    def shown(expected):
        popup = window.findChild(QtCore.QObject, "note")
        deadline = time.monotonic() + 5
        while popup.property("opened") != expected:
            assert time.monotonic() < deadline, f"The note is {'not ' * expected}shown"
            app.processEvents()
        return popup

    try:
        long = "The arrays had different settings.\n" + "192.168.0.4:  " + ",  ".join(["Channel: 5 (2.432 GHz) → 11 (2.462 GHz)"] * 12)
        backend.update(long, pending=True)
        shown(False)  # The start has a window of its own in the middle
        backend.update(long)
        popup = shown(True)
        assert popup.property("width") <= window.width() - 40
        assert popup.property("y") + popup.property("height") <= window.height()
        cross = window.findChild(QtCore.QObject, "closeNote")
        QtTest.QTest.mouseClick(window, QtCore.Qt.MouseButton.LeftButton, pos=cross.mapToScene(QtCore.QPointF(cross.width() / 2, cross.height() / 2)).toPoint())
        shown(False)
        assert backend.note == ""
    finally:
        window.close()
        engine.deleteLater()
        app.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)  # otherwise, its timers disturb later tests
