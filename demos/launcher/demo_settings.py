"""Settings for the next starts of a demo, as the settings dialog edits them."""

import json

from PyQt6 import QtCore

from demos.common.settings import flatten, nested


class DemoSettings(QtCore.QObject):
    """The launcher does not load the demos. It asks each one to describe its settings.

    :param options: Settings from the launcher file by full name. A reset leads back to them
    """

    changed = QtCore.pyqtSignal()
    updateUIState = QtCore.pyqtSignal(str)  # for ConfigManager.qml

    def __init__(self, demo, options, parent=None):
        super().__init__(parent)
        self.demo = demo
        self._given = {**demo.options, **options}
        self._chosen = {}
        self._groups = []
        self._error = ""
        self._process = None

    @property
    def options(self):
        """What to start the demo with. Without an option, the demo or the array decides."""
        return {**self._given, **self._chosen}

    @property
    def chosen(self):
        return dict(self._chosen)

    @QtCore.pyqtProperty(list, notify=changed)
    def groups(self):
        return self._groups

    @QtCore.pyqtProperty(str, notify=changed)
    def error(self):
        return self._error

    @QtCore.pyqtProperty(int, notify=changed)
    def changes(self):
        return len(self._chosen)

    def load(self):
        if self._groups or self._process is not None:
            return
        self._error = ""
        self._process = process = QtCore.QProcess(self)
        process.finished.connect(self._on_described)
        process.errorOccurred.connect(lambda error: self._on_described() if error == QtCore.QProcess.ProcessError.FailedToStart else None)
        process.start(*self.demo.describe_command())

    def _on_described(self, *_):
        process, self._process = self._process, None
        try:
            self._groups = json.loads(bytes(process.readAllStandardOutput()))
        except ValueError:
            errors = bytes(process.readAllStandardError()).decode("utf-8", "replace").strip()
            self._error = errors.splitlines()[-1] if errors else process.errorString()
        process.deleteLater()
        self.changed.emit()
        self.updateUIState.emit(self.getConfigFromUI())

    def close(self):
        if self._process is not None:
            self._process.finished.disconnect()
            self._process.kill()
            self._process.waitForFinished(1000)

    def _start_values(self):
        """Every setting without a choice of the user. No value means that the array decides."""
        values = {setting["key"]: None if setting["stored"] else setting["default"] for group in self._groups for setting in group["settings"]}
        return {**values, **{name: value for name, value in self._given.items() if name in values}}

    # The interface that ConfigManager.qml expects

    @QtCore.pyqtSlot(result=str)
    def getConfigFromUI(self):
        return json.dumps(nested({**self._start_values(), **self._chosen}))

    @QtCore.pyqtSlot(str)
    def setConfigFromUI(self, changes):
        start = self._start_values()
        for name, value in flatten(json.loads(changes)).items():
            if value == start.get(name) and isinstance(value, bool) == isinstance(start.get(name), bool):
                self._chosen.pop(name, None)
            else:
                self._chosen[name] = value
        self.changed.emit()

    @QtCore.pyqtSlot()
    def reset(self):
        self._chosen.clear()
        self.changed.emit()
        self.updateUIState.emit(self.getConfigFromUI())
