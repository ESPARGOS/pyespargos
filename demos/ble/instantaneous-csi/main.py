#!/usr/bin/env python
"""Relative BLE channel amplitude and phase across its bandwidth."""

from pathlib import Path
import sys
import numpy as np
from PyQt6 import QtCore, QtCharts

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from demos.ble.common.application import ESPARGOSBluetoothApplication
from demos.common.settings import EXPERT, Choice, Group, Switch
from espargos.layout import Layout


class BLEChannelApplication(ESPARGOSBluetoothApplication):
    SETTINGS = {
        "display": Group(
            "Display",
            correct_timing=Switch(True, "Align the packets in time", "Remove the phase slope that the unknown start of each recording causes"),
            nfft=Choice(128, "Frequency points", "More points have a finer grid, but average over fewer parts of the packet", options=[64, 128, 256], level=EXPERT),
        ),
    }
    QML_FILE = Path(__file__).with_name("Main.qml")

    def _process_args(self):
        super()._process_args()
        hosts = self.get_initial_config("pool", "hosts")
        if not hosts and self.get_initial_config("boards"):
            # Each board has its own curves, so only the addresses of a layout matter
            hosts = self.initial_config["pool"]["hosts"] = list(Layout(self.initial_config).hosts)
        if not hosts or any(host.lower().endswith((".yaml", ".yml")) and not host.startswith("uart:") for host in hosts):
            raise SystemExit("BLE instantaneous CSI needs a comma-separated list of board hosts (or pool.hosts in a settings file).")
        self._plot_references = {}

    @QtCore.pyqtProperty(int, constant=True)
    def boardCount(self):
        return len(self.get_initial_config("pool", "hosts"))

    def process_cluster(self, cluster, board):
        response = self.packet_iq(cluster).channel_response(correct_timing=self.appconfig.get("display", "correct_timing"), nfft=self.appconfig.get("display", "nfft"))

        valid = self._valid_bins(response)[board].reshape(8, -1)
        if np.count_nonzero(valid.sum(axis=1) >= 2) < self.appconfig.get("packets", "min_antennas"):
            return None
        channels = np.where(valid, response.response[board].reshape(valid.shape), np.nan)
        return board, cluster.rf_switch_state[board].ravel(), response.offsets_hz, channels

    def _display_anchor(self, board, valid, received):
        previous, last_seen = self._plot_references.get(board, (None, -np.inf))
        if last_seen < self._after:
            previous = None
        candidates = np.flatnonzero(valid.sum(axis=1) >= 2)
        if previous is not None:
            candidates = [previous, *(i for i in candidates if i != previous)]
        for index in candidates:
            if np.count_nonzero((valid & valid[index]).sum(axis=1) >= 2) >= self.appconfig.get("packets", "min_antennas"):
                self._plot_references[board] = index, received
                return index
            if index == previous and received - last_seen < 0.25:
                break
        return None

    @staticmethod
    def _valid_bins(response):
        return np.isfinite(response.response) & (response.coherence >= 0.8) & (abs(response.response) > 0)

    @QtCore.pyqtSlot(list, list, QtCharts.QValueAxis)
    def updateCurves(self, amplitude, phase, power_axis):
        self._trim_history()
        key = tuple(stamp for stamp, _ in self._history)
        if key == getattr(self, "_drawn", None):
            return
        first_frame = not getattr(self, "_drawn", None)
        self._drawn = key
        if not key:
            for series in amplitude + phase:
                series.clear()
            return
        frequencies = self._history[-1][1][2]
        shape = (8 * self.boardCount, len(frequencies))
        power_sum = np.zeros(shape)
        phase_sum = np.zeros(shape, complex)
        count = np.zeros(shape, int)
        references = {}
        for received, (board, routes, offsets, h) in reversed(self._history):
            if not np.array_equal(offsets, frequencies):
                continue
            valid_bins = np.isfinite(h)
            if board not in references:
                anchor = self._display_anchor(board, valid_bins, received)
                if anchor is None:
                    continue
                references[board] = anchor, routes.copy()
            anchor, feeds = references[board]
            if routes[anchor] != feeds[anchor]:
                continue
            ratios = np.full_like(h, np.nan)
            np.divide(h, h[anchor], out=ratios, where=valid_bins & valid_bins[anchor])
            missing = feeds == 255
            feeds[missing] = routes[missing]
            valid = np.isfinite(ratios) & (routes == feeds)[:, None]
            magnitudes = np.abs(ratios)
            rows = slice(8 * board, 8 * (board + 1))
            power_sum[rows] += np.where(valid, magnitudes**2, 0)
            phase_sum[rows] += np.divide(ratios, magnitudes, out=np.zeros_like(ratios), where=valid)
            count[rows] += valid
        values = (10 * np.log10(np.maximum(power_sum / np.maximum(count, 1), 1e-30)), np.angle(phase_sum))
        valid = count > 0
        power = values[0][valid]
        if power.size:
            minimum, maximum = power.min(), power.max()
            lower, upper = power_axis.min(), power_axis.max()
            # Leave one tick of headroom on expansion. Shrink only after
            # three ticks are empty so noise near a tick cannot resize the plot.
            if first_frame or minimum < lower or minimum - lower >= 15:
                lower = 5 * np.floor(minimum / 5) - 5
            if first_frame or maximum > upper or upper - maximum >= 15:
                upper = 5 * np.ceil(maximum / 5) + 5
            if (lower, upper) != (power_axis.min(), power_axis.max()):
                power_axis.setRange(float(lower), float(upper))
        for series_set, curves in zip((amplitude, phase), values):
            for index, series in enumerate(series_set):
                mask = valid[index] & np.isfinite(curves[index])
                series.replace([QtCore.QPointF(float(f / 1e6), float(y)) for f, y in zip(frequencies[mask], curves[index, mask])])


if __name__ == "__main__":
    sys.exit(BLEChannelApplication(sys.argv).exec())
