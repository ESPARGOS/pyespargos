#!/usr/bin/env python

import argparse
import math
import pathlib
import sys

sys.path.append(str(pathlib.Path(__file__).absolute().parents[3]))

import numpy as np
import yaml
import espargos
from espargos.calibration import fit_phase_delay

import PyQt6.QtCharts
import PyQt6.QtCore

from demos.wifi.common.application import ESPARGOSWiFiApplication, SingleCSIFormatMixin
from demos.common.application import CombinedArrayMixin
from demos.common.settings import ESSENTIAL, Group, Number, Switch


def installation_residual(csi, frequency_hz, subcarriers, names, hosts, revisions, previous=None):
    """Per-sensor phase and delay that make the averaged over-the-air response flat.

    ``csi`` is the calibrated response of a far source in front of the array,
    shaped (boards, rows, columns, subcarriers). The result has the layout
    file's ``installation_residual`` form. It is relative: the mean delay is
    zero and the first sensor's phase is unchanged. ``previous`` is the
    residual that was already applied while measuring (``pool.installation_residual``).
    """
    offsets = np.asarray(subcarriers) * 312.5e3
    fits = np.asarray([[[fit_phase_delay(sensor, offsets) for sensor in row] for row in board] for board in csi])
    phases, delays = fits[..., 0] - fits[0, 0, 0, 0], fits[..., 1] - np.mean(fits[..., 1])
    result = {}
    for b, (name, host, revision) in enumerate(zip(names, hosts, revisions)):
        old_frequency, old_phases, old_delays = (previous or {}).get(host, (frequency_hz, (0.0,) * 8, (0.0,) * 8))
        entry = {"frequency_hz": float(frequency_hz), "phase_rad": [], "delay_s": []}
        for index in range(8):
            row, column = revision.sensor_index_to_row_col(index)
            # The correction removes what was observed. An earlier residual is referred to this frequency and kept.
            phase = old_phases[index] - 2 * math.pi * (frequency_hz - old_frequency) * old_delays[index] - phases[b, row, column]
            entry["phase_rad"].append(round(float(np.angle(np.exp(1j * phase))), 5))
            entry["delay_s"].append(float(f"{old_delays[index] - delays[b, row, column]:.4e}"))
        result[name] = entry
    return result


class EspargosDemoCombinedArrayCalibration(CombinedArrayMixin, SingleCSIFormatMixin, ESPARGOSWiFiApplication):
    SETTINGS = {
        "calibration": Group(
            "Calibration",
            "Phases of the antennas for a transmitter in front of the array",
            update_rate=Number(0.01, "Weight of a new packet", "Smaller values average over more packets", range=(0.001, 0.1), step=0.001, level=ESSENTIAL),
            boardwise=Switch(False, "One line per board", "Combine the antennas of a board"),
            color_by_sensor_index=Switch(False, "Color by sensor", "The same color for the same sensor of all boards, instead of one color per board"),
        ),
    }

    sensorCountChanged = PyQt6.QtCore.pyqtSignal()
    subcarrierRangeChanged = PyQt6.QtCore.pyqtSignal()
    colorBySensorIndexChanged = PyQt6.QtCore.pyqtSignal()

    def __init__(self, argv):
        parser = argparse.ArgumentParser(description="Combined Array Calibration Tool", add_help=False)
        parser.add_argument(
            "-f",
            "--outfile",
            type=str,
            default="",
            help="Write the installation residual (per-sensor phase and delay) to this YAML file upon exit. Copy it into the array layout file.",
        )

        super().__init__(
            argv,
            argparse_parent=parser,
        )

        # Calibration setup
        self.calibration_values = None
        self._frequency_hz = None
        self._subcarrier_range = [
            -32,
            32,
        ]  # Placeholder, will be updated on init complete
        self._sensor_count = 0
        self._sensor_count_per_board = 0

        # Initialize pool with combined array support
        self.initialize_pool(calibrate=True)
        self.initComplete.connect(self.onInitComplete)

        self.preambleFormatChanged.connect(self._reset_format)

        # Initialize QML UI
        qml_file = pathlib.Path(__file__).resolve().parent / "Main.qml"
        self.initialize_qml(qml_file)

    def onInitComplete(self):
        # Set up CSI callback
        self.receiver.measurements.subscribe(self.onCSI)

        # Set up poll timer
        self.poll_timer = PyQt6.QtCore.QTimer(self)
        self.poll_timer.timeout.connect(self.poll_csi)
        self.poll_timer.start(10)

        self._reset_format()

        # Calculate sensor counts
        boardwise = self.appconfig.get("calibration", "boardwise")
        self._sensor_count = self.receiver.shape[0] if boardwise else int(np.prod(self.receiver.shape))
        self._sensor_count_per_board = 1 if boardwise else int(np.prod(self.receiver.shape[1:]))
        self.sensorCountChanged.emit()

    def exec(self):
        return super().exec()

    def _on_update_app_state(self, newcfg):
        newcfg, changes = newcfg.get("calibration", {}), newcfg
        if "boardwise" in newcfg:
            # Recalculate sensor counts
            self._sensor_count = self.receiver.shape[0] if newcfg["boardwise"] else int(np.prod(self.receiver.shape))
            self._sensor_count_per_board = 1 if newcfg["boardwise"] else int(np.prod(self.receiver.shape[1:]))
            self.sensorCountChanged.emit()

        if "color_by_sensor_index" in newcfg:
            self.colorBySensorIndexChanged.emit()

        super()._on_update_app_state(changes)

    def _reset_format(self):
        """Start again with the selected training field."""
        self.calibration_values = None

        # Calculate subcarrier range based on preamble format
        preamble_format = self._configured_preamble_format()
        self._subcarrier_range = [int(i) for i in espargos.wifi.native.packet.get_csi_format_subcarrier_indices(preamble_format)]
        self.subcarrierRangeChanged.emit()

    def poll_csi(self):
        if not self.pool.processing:
            self.pool.run(timeout=0)

    def onCSI(self, clustered_csi):
        preamble_format = self._configured_preamble_format()

        try:
            csi = self.receiver.apply_calibration(clustered_csi, preamble_format)
        except (ValueError, espargos.CalibrationError):
            return
        self._frequency_hz = next(iter(clustered_csi.states.values())).frequency_hz
        espargos.wifi.processing.remove_mean_sto(csi)
        interpolate = {
            "lltf": espargos.wifi.processing.interpolate_lltf_gap,
            "ht20": espargos.wifi.processing.interpolate_ht20ltf_gap,
            "ht40": espargos.wifi.processing.interpolate_ht40ltf_gap,
            "he20": espargos.wifi.processing.interpolate_he20ltf_gaps,
        }
        interpolate[preamble_format](csi)

        # Update calibration values with exponential decay filter
        update_rate = self.appconfig.get("calibration", "update_rate")
        if self.calibration_values is None:
            self.calibration_values = csi
        else:
            if csi.shape != self.calibration_values.shape:
                self.logger.warning("Received CSI shape does not match stored calibration values; possibly reset in progress.")
                return

            csi_to_interpolate = np.asarray([csi, self.calibration_values])
            weights = np.asarray([update_rate, 1.0 - update_rate])
            self.calibration_values = espargos.wifi.processing.coherent_average_csi(csi_to_interpolate, weights)

    @PyQt6.QtCore.pyqtSlot(list)
    def updateCalibrationResult(self, phaseSeries):
        if self.calibration_values is not None:
            csi = self.calibration_values
            boardwise = self.appconfig.get("calibration", "boardwise")
            if boardwise:
                csi = np.sum(csi, axis=(1, 2))
            csi_flat = np.reshape(csi, (-1, csi.shape[-1]))
            csi_phase = np.angle(csi_flat * np.exp(-1.0j * np.angle(csi_flat[0, csi_flat.shape[1] // 2])))

            if len(phaseSeries) != len(csi_phase):
                self.logger.warning("Number of phase series matches number of sensors; possibly UI update in progress.")
                return

            for phase_series, ant_phase in zip(phaseSeries, csi_phase):
                phase_series.replace([PyQt6.QtCore.QPointF(s, p) for s, p in zip(self._subcarrier_range, ant_phase)])

    def onAboutToQuit(self):
        # The timer only exists once initialization has finished.
        if hasattr(self, "poll_timer"):
            self.poll_timer.stop()
        outfile = self.args.outfile
        if len(outfile) > 0 and self.calibration_values is not None:
            residual = installation_residual(self.calibration_values, self._frequency_hz, self._subcarrier_range, self.pool.names, self.pool.hosts, [b.revision for b in self.pool.boards], self.pool.installation_residual)
            pathlib.Path(outfile).write_text("# Copy into the array layout file.\n" + yaml.safe_dump({"installation_residual": residual}, default_flow_style=None, sort_keys=False))
            self.logger.info(f"Wrote the installation residual to {outfile}")
        super().onAboutToQuit()

    @PyQt6.QtCore.pyqtProperty(int, constant=False, notify=sensorCountChanged)
    def sensorCount(self):
        return self._sensor_count

    @PyQt6.QtCore.pyqtProperty(int, constant=False, notify=sensorCountChanged)
    def sensorCountPerBoard(self):
        return self._sensor_count_per_board

    @PyQt6.QtCore.pyqtProperty(list, constant=False, notify=subcarrierRangeChanged)
    def subcarrierRange(self):
        return self._subcarrier_range

    @PyQt6.QtCore.pyqtProperty(bool, constant=False, notify=colorBySensorIndexChanged)
    def colorBySensorIndex(self):
        return self.appconfig.get("calibration", "color_by_sensor_index")


if __name__ == "__main__":
    app = EspargosDemoCombinedArrayCalibration(sys.argv)
    sys.exit(app.exec())
