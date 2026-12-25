"""Shared Qt Quick application setup for single and combined-array TX demos."""

from PyQt6.QtCore import QTimer, pyqtSlot
from PyQt6.QtQml import qmlRegisterType
from demos.common.application import CombinedArrayMixin
from demos.iq.common.application import ESPARGOSIQApplication
from demos.common.settings import flatten, nested
from beam_settings import SETTINGS, control_data, from_control, to_control
from controller import IQTxController
from plot import IQTxPlot


class ESPARGOSTxApplication(CombinedArrayMixin, ESPARGOSIQApplication):
    def _add_config_arguments(self, parser):
        def single_host(value):
            if not value.strip() or "," in value:
                from argparse import ArgumentTypeError

                raise ArgumentTypeError("Use one host with -s, or a combined-array YAML file with -c")
            return value.strip()

        source = parser.add_mutually_exclusive_group(required=True)
        source.add_argument("-s", "--single-array", type=single_host, metavar="HOST", help="Single ESPARGOS array")
        source.add_argument("-c", "--config", metavar="FILE", help="Combined-array YAML configuration")

    SETTINGS = SETTINGS

    def _add_argparse_arguments(self, parser):
        pass  # The array comes from -s or -c

    def __init__(self, argv):
        super().__init__(argv)
        hosts = self.get_initial_config("pool", "hosts") or None
        config = self.initial_config if self.get_initial_config("boards") else None
        self.pool = self._make_pool(layout=config, hosts=hosts)
        chosen = control_data(self.appconfig.get())
        if chosen["calibration_method"] == "auto":
            chosen["calibration_method"] = self._default_tx_calibration(self.pool)
        self.change_setting("calibration.method", options={name: text for name, text in self.schema.settings["calibration.method"].options.items() if name != "auto"})
        self.txcontrol = IQTxController(self.pool, self, all_tx=True, chosen=chosen)
        self.appConfigChanged.connect(self._on_panel_edit)
        self.txcontrol.changed.connect(self._update_panel)
        self.txcontrol.settingsTakenOver.connect(self.show_note)
        # The editor of the beams has its own controls
        self.appconfig.chosen.update(name for name in self.schema.settings if name.startswith("beams."))
        self.txcontrol.closed.connect(self.quit)
        self.txcontrol.changed.connect(self._ready)
        qmlRegisterType(IQTxPlot, "ESPARGOS.Tx", 1, 0, "IQTxPlot")
        self.setQuitOnLastWindowClosed(False)

    def _on_panel_edit(self, changes):
        for name, value in flatten(changes).items():
            index, key, value = to_control(name, value)
            if index is None:
                self.txcontrol.setSetting(key, value)
            else:
                self.txcontrol.setBeam(index, key, value)
        self._update_panel()  # The controller can have refused a value

    def _update_panel(self):
        if not self.txcontrol.data["connected"]:
            return
        shown = flatten(self.appconfig.get())
        changes = {name: value for name, value in from_control(self.txcontrol.data).items() if shown[name] != value}
        if changes:
            self.appconfig.set(nested(changes))

    @pyqtSlot(str, "QVariant")
    def chooseSetting(self, name, value):
        """Change a setting with a control outside of its panel."""
        self.appconfig.choose(nested({name: self.schema.settings[name].check(value)}))

    def _ready(self):
        # Show connection errors even when initialization fails.
        ready = not self.txcontrol.data["busy"] or self.txcontrol.data["connected"]
        if ready != self.ready:
            self.ready = ready
            self.initComplete.emit()

    def initialize_qml(self, qml_file, context_props=None):
        super().initialize_qml(qml_file, {"txcontrol": self.txcontrol, **(context_props or {})})
        self._qml_ok = bool(self.engine.rootObjects())
        if self._qml_ok:
            QTimer.singleShot(0, self.txcontrol.connectPool)
        else:
            self.txcontrol.executor.shutdown(wait=False)

    def onAboutToQuit(self):
        # Normal window close waits asynchronously for mute acknowledgements.
        # Also protect Qt.quit()/kiosk/application shutdown paths.
        if hasattr(self, "txcontrol") and not self.txcontrol.shutdown_started:
            control = self.txcontrol
            control.executor.shutdown(wait=True)
            if control.session:
                try:
                    self.pool.close()
                except Exception:
                    self.logger.exception("Could not confirm TX shutdown")
        super().onAboutToQuit()
