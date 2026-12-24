#!/usr/bin/env python

import pathlib
import sys

sys.path.append(str(pathlib.Path(__file__).absolute().parents[3]))

from demos.wifi.common.application import ESPARGOSWiFiApplication, CSIBacklogMixin, MinAntennasMixin, SingleCSIFormatMixin
from demos.common.settings import Choice, Group, Number, Switch
from demos.common.shared_settings import time_span

import numpy as np
import espargos
import argparse
import time

import PyQt6.QtCore


class EspargosDemoPhasesOverTime(MinAntennasMixin, CSIBacklogMixin, SingleCSIFormatMixin, ESPARGOSWiFiApplication):
    updatePhases = PyQt6.QtCore.pyqtSignal(float, list)
    maxAgeChanged = PyQt6.QtCore.pyqtSignal()
    shiftPeakChanged = PyQt6.QtCore.pyqtSignal()
    referenceChanged = PyQt6.QtCore.pyqtSignal()
    colorModeChanged = PyQt6.QtCore.pyqtSignal()

    SETTINGS = {
        "display": Group(
            "Display",
            time_span=time_span(),
            reference=Number(0, "Reference antenna", "Show the phases relative to this antenna", range=(0, 63), step=1),
            shift_peak=Switch(False, "Align the first path", "Remove the delay of the first arrival before averaging over the subcarriers"),
            color_mode=Choice("antenna", "Line colors", options={"antenna": "By antenna", "board": "By board"}),
        ),
    }

    def __init__(self, argv):
        # Parse command line arguments
        parser = argparse.ArgumentParser(
            description="ESPARGOS Demo: Show phases over time (single board)",
            add_help=False,
        )
        parser.add_argument("--no-calib", default=False, help="Do not calibrate", action="store_true")
        super().__init__(
            argv,
            argparse_parent=parser,
        )

        # Set up ESPARGOS pool and backlog
        self.initialize_pool(calibrate=not self.args.no_calib, backlog_cb_predicate=self._received_by_enough)

        self.startTimestamp = time.time()

        self.initialize_qml(
            pathlib.Path(__file__).resolve().parent / "Main.qml",
        )

        self.change_setting("display.reference", range=(0, self.sensorCount - 1))

    def _on_update_app_state(self, newcfg):
        signals = {
            "time_span": self.maxAgeChanged,
            "shift_peak": self.shiftPeakChanged,
            "reference": self.referenceChanged,
            "color_mode": self.colorModeChanged,
        }
        for name in signals.keys() & newcfg.get("display", {}).keys():
            signals[name].emit()
        super()._on_update_app_state(newcfg)

    @PyQt6.QtCore.pyqtProperty(float, constant=False, notify=maxAgeChanged)
    def maxCSIAge(self):
        return self.appconfig.get("display", "time_span")

    @PyQt6.QtCore.pyqtProperty(bool, constant=False, notify=shiftPeakChanged)
    def shiftPeak(self):
        return self.appconfig.get("display", "shift_peak")

    @PyQt6.QtCore.pyqtProperty(int, constant=False, notify=referenceChanged)
    def reference(self):
        return self.appconfig.get("display", "reference")

    @PyQt6.QtCore.pyqtProperty(int, constant=True)
    def sensorCountPerBoard(self):
        return int(np.prod(self.receiver.shape[1:]))

    @PyQt6.QtCore.pyqtProperty(str, constant=False, notify=colorModeChanged)
    def colorMode(self):
        return str(self.appconfig.get("display", "color_mode"))

    @PyQt6.QtCore.pyqtSlot()
    def update(self):
        allow_partial = self.minAntennas < int(self.sensorCount)
        result = self.get_backlog_csi("host_timestamp", allow_incomplete=allow_partial)
        if result is None:
            return

        csi_backlog, timestamp_backlog = result
        timestamp = timestamp_backlog[-1] - self.startTimestamp
        valid_antennas = np.any(np.isfinite(csi_backlog), axis=(0, -1)).reshape(-1)
        if not np.any(valid_antennas):
            return

        csi_for_average = np.nan_to_num(csi_backlog, nan=0.0)
        csi_shifted = espargos.wifi.processing.shift_to_firstpeak_sync(csi_for_average) if self.appconfig.get("display", "shift_peak") else csi_for_average
        csi_interp = espargos.wifi.processing.coherent_average_csi(csi_shifted)
        csi_flat = np.reshape(csi_interp, (-1, csi_interp.shape[-1]))

        # TODO: Deal with non-synchronized multi-board setup
        csi_by_antenna = espargos.wifi.processing.coherent_average_csi(np.transpose(csi_flat))
        reference_idx = self.appconfig.get("display", "reference")
        reference_idx = min(reference_idx, len(csi_by_antenna) - 1)  # Clamp to valid range
        if not valid_antennas[reference_idx]:
            reference_idx = int(np.flatnonzero(valid_antennas)[0])
        offsets_current_angles = np.full(len(csi_by_antenna), np.nan, dtype=np.float32)
        offsets_current_angles[valid_antennas] = np.angle(csi_by_antenna[valid_antennas] * np.exp(-1.0j * np.angle(csi_by_antenna[reference_idx])))

        self.updatePhases.emit(timestamp, offsets_current_angles.tolist())


if __name__ == "__main__":
    app = EspargosDemoPhasesOverTime(sys.argv)
    sys.exit(app.exec())
