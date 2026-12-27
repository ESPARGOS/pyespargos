"""Time differences of arrival from WiFi CSI or hardware RX timestamps."""

from demos.common.settings import ESSENTIAL, Choice, Group, Switch
from demos.common.shared_settings import time_span
from demos.wifi.common.application import CSIApplication, CSIBacklogMixin, SingleCSIFormatMixin
from demos.wifi.common.delays import DelayEstimators, baseband_frequencies

import numpy as np
import espargos
import argparse
import time

import PyQt6.QtCore

_DELAY_ESTIMATORS = DelayEstimators()


def _rootmusic_delays(csi_format, csi_backlog, per_board):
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
        delays[index] = found.min() if len(found) else np.nan
    return delays[:, 0, 0] if per_board else delays


def channel_delays_ns(algorithm, csi_format, csi_backlog, do_average):
    if algorithm == "music":
        return _rootmusic_delays(csi_format, csi_backlog, do_average) * 1e9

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
    # A delay t contributes exp(-2πjft) to the channel response.
    return -slope * 1e9 / (2 * np.pi * spacing)


class TDOAsOverTime(CSIBacklogMixin, SingleCSIFormatMixin, CSIApplication):
    updateTDOAs = PyQt6.QtCore.pyqtSignal(float, list)
    maxAgeChanged = PyQt6.QtCore.pyqtSignal()
    resetPlot = PyQt6.QtCore.pyqtSignal()

    SETTINGS = {
        "display": Group(
            "Time differences",
            algorithm=Choice(
                "phase_slope",
                "Method",
                "Measured on the channel, or directly by the clocks of the sensors",
                options={"phase_slope": "Phase slope", "music": "Root-MUSIC (first path)", "unwrap": "Unwrapped phase", "sensor_timestamp": "Sensor timestamps"},
                level=ESSENTIAL,
            ),
            average=Switch(False, "One line per board", "Average over the antennas of a board"),
            time_span=time_span(),
        ),
    }

    additional_backlog_fields = ("calibrated_timestamp",)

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

    def _on_update_app_state(self, newcfg):
        display = newcfg.get("display", {})
        if "time_span" in display:
            self.maxAgeChanged.emit()

        if "average" in display or "algorithm" in display:
            self._last_point = None
            self.resetPlot.emit()

        super()._on_update_app_state(newcfg)

    @PyQt6.QtCore.pyqtProperty(float, constant=False, notify=maxAgeChanged)
    def maxCSIAge(self):
        return self.appconfig.get("display", "time_span")

    @PyQt6.QtCore.pyqtSlot()
    def update(self):
        algorithm = self.appconfig.get("display", "algorithm")
        do_average = self.appconfig.get("display", "average")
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
            tdoas_ns = channel_delays_ns(algorithm, csi_format, csi_backlog, do_average)

        self.updateTDOAs.emit(timestamp - self.startTimestamp, tdoas_ns.astype(float).flatten().tolist())
