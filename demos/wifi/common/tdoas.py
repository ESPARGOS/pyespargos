"""Time differences of arrival from WiFi CSI or hardware RX timestamps."""

from demos.wifi.common.application import CSIApplication, CSIBacklogMixin, SingleCSIFormatMixin
from demos.wifi.common.delays import DelayEstimators, baseband_frequencies

import numpy as np
import espargos
import argparse
import time

import PyQt6.QtCore

_DELAY_ESTIMATORS = DelayEstimators()


class TDOAsOverTime(CSIBacklogMixin, SingleCSIFormatMixin, CSIApplication):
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

        self._last_point = None
        self.initialize_qml(self.qml_file)

    def _extend_default_config(self, config):
        super()._extend_default_config(config)
        config["backlog"]["fields"]["calibrated_timestamp"] = True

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
        do_average = self.appconfig.get("average")
        if not hasattr(self, "backlog") or not self.backlog.has_data:
            return

        if algorithm == "sensor_timestamp":
            # A modem verdict can arrive without usable CSI, or vice versa.
            # Keep the reference antenna fixed even on partial packets.
            times, host = self.backlog.get_multiple(["calibrated_timestamp", "host_timestamp"])
            valid = np.isfinite(times)
            indices = np.flatnonzero(valid[:, 0, 0, 0] & (valid.sum(axis=(1, 2, 3)) >= 2))
            if not len(indices):
                return
            i = indices[-1]
            tdoas_ns = (times[i] - times[i, 0, 0, 0]) * 1e9
            if do_average:
                count = valid[i].sum(axis=(1, 2))
                tdoas_ns = np.nansum(tdoas_ns, axis=(1, 2)) / np.where(count, count, np.nan)
            timestamp = host[i]
            key = (timestamp, algorithm, do_average, valid[i].tobytes())
            if key == self._last_point:
                return
            self._last_point = key
        else:
            result = self.get_backlog_csi("host_timestamp", return_format=True)
            if result is None:
                return
            csi_format, csi_backlog, host = result
            timestamp = host[-1]
            if self._last_point == (timestamp, algorithm, do_average, csi_format):
                return
            self._last_point = (timestamp, algorithm, do_average, csi_format)
            tdoas_ns = self._channel_delays(algorithm, csi_format, csi_backlog, do_average)

        self.updateTDOAs.emit(timestamp - self.startTimestamp, tdoas_ns.astype(float).flatten().tolist())

    def _channel_delays(self, algorithm, csi_format, csi_backlog, do_average):
        if algorithm == "music":
            return self._rootmusic_delays(csi_format, csi_backlog, do_average) * 1e9

        frequencies = baseband_frequencies(csi_format, csi_backlog.shape[-1])
        spacing = np.mean(np.diff(frequencies))
        # Align the packets before averaging the channel of a moving source.
        csi = espargos.wifi.processing.csi_interp_iterative_by_array(csi_backlog, iterations=5)
        if algorithm == "unwrap":
            phases = np.unwrap(np.angle(csi), axis=-1)
            slope = (phases[..., -1] - phases[..., 0]) / (phases.shape[-1] - 1)
            if do_average:
                slope = np.mean(slope, axis=(1, 2))
        else:
            axes = (1, 2, 3) if do_average else -1
            slope = np.angle(np.sum(csi[..., 1:] * np.conj(csi[..., :-1]), axis=axes))
        return slope * 1e9 / (2 * np.pi * spacing)
