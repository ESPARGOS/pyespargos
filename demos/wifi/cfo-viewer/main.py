#!/usr/bin/env python

import pathlib
import sys
import time

sys.path.append(str(pathlib.Path(__file__).absolute().parents[3]))

from demos.wifi.common.application import ESPARGOSWiFiApplication, CSIBacklogMixin, MinAntennasMixin
from demos.common.settings import Group
from demos.common.shared_settings import time_span

import argparse
import numpy as np
import PyQt6.QtCore

import espargos.wifi.processing


class EspargosDemoCFOViewer(MinAntennasMixin, CSIBacklogMixin, ESPARGOSWiFiApplication):
    updateCFOs = PyQt6.QtCore.pyqtSignal(float, list, list)
    maxAgeChanged = PyQt6.QtCore.pyqtSignal()
    channelConfigChanged = PyQt6.QtCore.pyqtSignal()

    SETTINGS = {"display": Group("Display", time_span=time_span())}

    def __init__(self, argv):
        parser = argparse.ArgumentParser(
            description="ESPARGOS Demo: Show the latest CFO value for each antenna",
            add_help=False,
        )
        super().__init__(
            argv,
            argparse_parent=parser,
        )

        self.startTimestamp = time.time()

        self.initialize_pool(calibrate=False, backlog_cb_predicate=self._received_by_enough)
        self.initialize_qml(
            pathlib.Path(__file__).resolve().parent / "Main.qml",
        )

        # The channel is read from the array during the start, and can be changed in the panel
        for changed in (self.receiverconfig.updateUIState, self.receiverconfig.updateAppState):
            changed.connect(lambda _: self.channelConfigChanged.emit())

    def _on_update_app_state(self, newcfg):
        if "display" in newcfg:
            self.maxAgeChanged.emit()
        super()._on_update_app_state(newcfg)

    @PyQt6.QtCore.pyqtSlot()
    def update(self):
        if not hasattr(self, "backlog") or not self.backlog.has_data:
            return

        cfo_backlog, timestamp_backlog = self.backlog.get_multiple(("cfo", "host_timestamp"))
        latest_reception = ~np.isnan(cfo_backlog[-1])
        valid = np.sum(~np.isnan(cfo_backlog), axis=0)
        cfo_averaged = np.divide(
            np.nansum(cfo_backlog, axis=0),
            valid,
            out=np.full(cfo_backlog.shape[1:], np.nan, dtype=np.float32),
            where=valid > 0,
        )
        timestamp = timestamp_backlog[-1] - self.startTimestamp

        self.updateCFOs.emit(
            timestamp,
            np.array(cfo_averaged, dtype=np.float32, copy=True).flatten().tolist(),
            np.array(latest_reception, dtype=bool, copy=True).flatten().tolist(),
        )

    @PyQt6.QtCore.pyqtProperty(float, constant=False, notify=maxAgeChanged)
    def maxCSIAge(self):
        return self.appconfig.get("display", "time_span")

    @PyQt6.QtCore.pyqtProperty(float, constant=False, notify=channelConfigChanged)
    def cfoPpmScale(self):
        channel, secondary = self.receiverconfig.get("channel"), self.receiverconfig.get("secondary_channel")
        if channel is None:
            return 0.0
        return 1.0e6 / espargos.wifi.processing.get_center_frequency(channel, channel + 4 * (secondary or 0))


if __name__ == "__main__":
    app = EspargosDemoCFOViewer(sys.argv)
    sys.exit(app.exec())
