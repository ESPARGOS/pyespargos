#!/usr/bin/env python

import pathlib
import sys

sys.path.append(str(pathlib.Path(__file__).absolute().parents[3]))

from demos.wifi.common.application import ESPARGOSWiFiApplication, CSIBacklogMixin, SingleCSIFormatMixin
from demos.wifi.common.delays import DelayEstimators

import numpy as np
import espargos
import espargos.constants
import argparse
import time

import PyQt6.QtCore

_DELAY_ESTIMATORS = DelayEstimators()


class EspargosDemoTDOAOverTime(CSIBacklogMixin, SingleCSIFormatMixin, ESPARGOSWiFiApplication):
    updateTDOAs = PyQt6.QtCore.pyqtSignal(float, list)
    maxAgeChanged = PyQt6.QtCore.pyqtSignal()
    averageChanged = PyQt6.QtCore.pyqtSignal()

    DEFAULT_CONFIG = {
        "max_age": 10.0,
        "algorithm": "phase_slope",  # "phase_slope", "music", "unwrap", "sensor_timestamp"
        "average": False,
    }

    def __init__(self, argv):
        # Parse command line arguments
        parser = argparse.ArgumentParser(
            description="ESPARGOS Demo: Show time difference of arrival over time (single board)",
            add_help=False,
        )
        parser.add_argument("--no-calib", default=False, help="Do not calibrate", action="store_true")
        super().__init__(
            argv,
            argparse_parent=parser,
        )

        # Set up ESPARGOS pool and backlog
        self.initialize_pool(calibrate=not self.args.no_calib)

        self.startTimestamp = time.time()

        self.initialize_qml(
            pathlib.Path(__file__).resolve().parent / "Main.qml",
        )

    def _on_update_app_state(self, newcfg):
        if "max_age" in newcfg:
            self.maxAgeChanged.emit()

        if "average" in newcfg:
            self.averageChanged.emit()

        super()._on_update_app_state(newcfg)

    @PyQt6.QtCore.pyqtProperty(float, constant=False, notify=maxAgeChanged)
    def maxCSIAge(self):
        return self.appconfig.get("max_age")

    @PyQt6.QtCore.pyqtProperty(float, constant=False, notify=averageChanged)
    def sensorCount(self):
        return np.prod(self.receiver.shape) if not self.appconfig.get("average") else self.receiver.shape[0]

    def _rootmusic_delays(self, csi_format, csi_backlog, per_board):
        """Delay of the first arrival per antenna, or per board with all its antennas as looks."""
        estimator = _DELAY_ESTIMATORS.get(csi_format, csi_backlog.shape[-1], method="Root-MUSIC")
        # Packets are aligned in time, so every packet (and antenna) is a look at the same paths.
        looks = np.moveaxis(csi_backlog, 0, -2)
        if per_board:
            looks = looks.reshape(looks.shape[0], -1, looks.shape[-1])[:, None, None]
        delays = np.zeros(looks.shape[:3])
        for index in np.ndindex(delays.shape):
            # The direct path is the earlier of the two strongest arrivals.
            found = estimator.estimate(looks[index]).delays[:2]
            delays[index] = found.min() if len(found) else 0
        return delays[:, 0, 0] if per_board else delays

    @PyQt6.QtCore.pyqtSlot()
    def update(self):
        algorithm = self.appconfig.get("algorithm")
        additional_keys = ("timestamp", "host_timestamp") if algorithm == "sensor_timestamp" else ("host_timestamp",)
        if (result := self.get_backlog_csi(*additional_keys, return_format=True)) is None:
            return
        csi_format, *result = result

        do_average = self.appconfig.get("average")
        mean_rx_timestamp = result[-1][-1] - self.startTimestamp

        if algorithm == "sensor_timestamp":
            _, sensor_timestamp_backlog, _ = result
            latest_sensor_timestamps = sensor_timestamp_backlog[-1]
            calibration = self.receiver.calibration
            if calibration is None:
                return
            corrected_sensor_timestamps = latest_sensor_timestamps - calibration.timing_offsets
            reference_timestamp = corrected_sensor_timestamps[0, 0, 0]
            tdoas_ns = (corrected_sensor_timestamps - reference_timestamp) * 1e9
            if do_average:
                tdoas_ns = np.mean(tdoas_ns, axis=(1, 2))
        else:
            csi_backlog, _ = result

            # Do interpolation "by_array" due to Doppler (destroys TDoA for moving targets otherwise)
            csi_interp = espargos.wifi.processing.csi_interp_iterative_by_array(csi_backlog, iterations=5)

            if algorithm == "music":
                tdoas_ns = self._rootmusic_delays(csi_format, csi_backlog, do_average) * 1e9
            elif algorithm == "unwrap":
                phases = np.unwrap(np.angle(csi_interp), axis=-1)
                tdoas_ns = (phases[..., -1] - phases[..., 0]) / (2 * np.pi * phases.shape[-1]) / espargos.constants.WIFI_SUBCARRIER_SPACING * 1e9
                if do_average:
                    tdoas_ns = np.mean(tdoas_ns, axis=(1, 2))
            else:
                sum_axis = -1 if not do_average else (1, 2, 3)
                tdoas_ns = (
                    np.angle(
                        np.sum(
                            csi_interp[..., 1:] * np.conj(csi_interp[..., :-1]),
                            axis=sum_axis,
                        )
                    )
                    / (2 * np.pi)
                    / espargos.constants.WIFI_SUBCARRIER_SPACING
                    * 1e9
                )

        self.updateTDOAs.emit(mean_rx_timestamp, tdoas_ns.astype(float).flatten().tolist())


if __name__ == "__main__":
    app = EspargosDemoTDOAOverTime(sys.argv)
    sys.exit(app.exec())
