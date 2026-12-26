#!/usr/bin/env python

import argparse
import pathlib
import sys
import time

import numpy as np
import PyQt6.QtCore

sys.path.append(str(pathlib.Path(__file__).absolute().parents[3]))

import espargos
import espargos.wifi.native.packet
from demos.wifi.common.application import CSIBacklogMixin, ESPARGOSWiFiApplication, MinAntennasMixin, SingleCSIFormatMixin
from demos.common.application import CombinedArrayMixin
from demos.common.settings import ESSENTIAL, Choice, Group, Number
from demos.common.shared_settings import time_span


class EspargosDemoPowerOverTime(MinAntennasMixin, CSIBacklogMixin, CombinedArrayMixin, SingleCSIFormatMixin, ESPARGOSWiFiApplication):
    REQUIRES_LAYOUT = False
    REQUIRES_SHARED_CLOCK = False
    updatePowers = PyQt6.QtCore.pyqtSignal(float, list, float, float)
    maxAgeChanged = PyQt6.QtCore.pyqtSignal()
    modeChanged = PyQt6.QtCore.pyqtSignal()
    sensorModeChanged = PyQt6.QtCore.pyqtSignal()
    selectedSensorChanged = PyQt6.QtCore.pyqtSignal()
    subcarrierChanged = PyQt6.QtCore.pyqtSignal()
    scaleChanged = PyQt6.QtCore.pyqtSignal()
    preambleFormatChanged = PyQt6.QtCore.pyqtSignal()

    additional_backlog_fields = ("rx_gain", "fft_gain")

    SETTINGS = {
        "display": Group(
            "Display",
            mode=Choice("sum", "Power of", options={"sum": "All subcarriers", "subcarrier": "One subcarrier"}, level=ESSENTIAL),
            subcarrier=Number(0, "Subcarrier", range=(-128, 128), step=1, when={"display.mode": ["subcarrier"]}, level=ESSENTIAL),
            sensor_mode=Choice("all", "Antennas", options={"all": "Every antenna", "single": "One antenna", "sum": "Sum of all antennas"}),
            selected_sensor=Number(0, "Antenna", range=(0, 63), step=1, when={"display.sensor_mode": ["single"]}),
            scale=Choice("log", "Scale", options={"log": "Logarithmic (dB)", "linear": "Linear"}),
            time_span=time_span(),
        ),
    }
    _Y_AXIS_RESET_KEYS = {"mode", "sensor_mode", "selected_sensor", "subcarrier", "scale"}
    _APP_STATE_SIGNALS = {
        "time_span": "maxAgeChanged",
        "mode": "modeChanged",
        "sensor_mode": "sensorModeChanged",
        "selected_sensor": "selectedSensorChanged",
        "subcarrier": "subcarrierChanged",
        "scale": "scaleChanged",
    }

    def __init__(self, argv):
        parser = argparse.ArgumentParser(
            description="ESPARGOS Demo: Show received power over time",
            add_help=False,
        )
        parser.add_argument("--no-calib", default=False, help="Do not calibrate", action="store_true")
        super().__init__(argv, argparse_parent=parser)

        self.initialize_pool(calibrate=not self.args.no_calib, backlog_cb_predicate=self._received_by_enough)
        self.startTimestamp = time.time()
        self._stable_y_min = None
        self._stable_y_max = None
        self.last_preamble_format = self._configured_preamble_format()
        self.preambleFormatChanged.connect(self._clamp_subcarrier_to_range)
        self._clamp_subcarrier_to_range()

        self.initialize_qml(pathlib.Path(__file__).resolve().parent / "Main.qml")

    def _process_args(self):
        super()._process_args()
        self._use_combined_array = bool(self.args.single_array) or bool(self.get_initial_config("boards"))

    def _prepare_pool_init(self, additional_calibrate_args):
        if self._use_combined_array:
            return super()._prepare_pool_init(additional_calibrate_args)
        return ESPARGOSWiFiApplication._prepare_pool_init(self, additional_calibrate_args)

    def _on_update_app_state(self, newcfg):
        changed_keys = set(newcfg.get("display", {}))
        if self._Y_AXIS_RESET_KEYS & changed_keys:
            self._stable_y_min = None
            self._stable_y_max = None

        for key in changed_keys:
            signal_name = self._APP_STATE_SIGNALS.get(key)
            if signal_name is not None:
                getattr(self, signal_name).emit()

        super()._on_update_app_state(newcfg)

    @PyQt6.QtCore.pyqtProperty(float, constant=False, notify=maxAgeChanged)
    def maxCSIAge(self):
        return self.appconfig.get("display", "time_span")

    @PyQt6.QtCore.pyqtProperty(str, constant=False, notify=modeChanged)
    def mode(self):
        return self.appconfig.get("display", "mode")

    @PyQt6.QtCore.pyqtProperty(str, constant=False, notify=sensorModeChanged)
    def sensorMode(self):
        return self.appconfig.get("display", "sensor_mode")

    @PyQt6.QtCore.pyqtProperty(str, constant=False, notify=scaleChanged)
    def scale(self):
        return self.appconfig.get("display", "scale")

    @PyQt6.QtCore.pyqtProperty(int, constant=True)
    def sensorCount(self):
        if getattr(self, "_use_combined_array", False):
            return int(self.pool.geometry.occupancy_mask.sum())
        return int(np.prod(self.receiver.shape))

    @PyQt6.QtCore.pyqtProperty(int, constant=False, notify=selectedSensorChanged)
    def selectedSensor(self):
        return int(self.appconfig.get("display", "selected_sensor"))

    @PyQt6.QtCore.pyqtProperty(int, constant=False, notify=subcarrierChanged)
    def subcarrier(self):
        return int(self.appconfig.get("display", "subcarrier"))

    @PyQt6.QtCore.pyqtProperty(int, constant=False, notify=preambleFormatChanged)
    def minSubcarrierIndex(self):
        return self._subcarrier_bounds[0]

    @PyQt6.QtCore.pyqtProperty(int, constant=False, notify=preambleFormatChanged)
    def maxSubcarrierIndex(self):
        return self._subcarrier_bounds[1]

    @property
    def _subcarrier_bounds(self):
        return self._subcarrier_bounds_for_format(self._configured_preamble_format(default=self.last_preamble_format))

    @staticmethod
    def _subcarrier_bounds_for_format(preamble_format):
        subcarrier_indices = espargos.wifi.native.packet.get_csi_format_subcarrier_indices(preamble_format)
        return int(subcarrier_indices[0]), int(subcarrier_indices[-1])

    @staticmethod
    def _interpolate_axis_max(previous, new):
        if previous is None or new >= previous:
            return new
        return previous * 0.97 + new * 0.03

    @staticmethod
    def _interpolate_axis_min(previous, new):
        if previous is None or new <= previous:
            return new
        return previous * 0.97 + new * 0.03

    def _clamp_subcarrier_to_range(self):
        clamped = int(np.clip(self.subcarrier, *self._subcarrier_bounds))
        if clamped != self.subcarrier:
            self.appconfig.set({"display": {"subcarrier": clamped}})

    @PyQt6.QtCore.pyqtSlot()
    def clampSubcarrierToRange(self):
        self._clamp_subcarrier_to_range()

    def _subcarrier_array_index(self, preamble_format):
        selected = int(np.clip(self.subcarrier, *self._subcarrier_bounds_for_format(preamble_format)))
        subcarrier_indices = espargos.wifi.native.packet.get_csi_format_subcarrier_indices(preamble_format)
        return int(np.argmin(np.abs(subcarrier_indices - selected)))

    def _compute_power_datapoints(self, preamble_format, csi_backlog, rx_gain_backlog, fft_gain_backlog):
        csi = np.array(csi_backlog, copy=True)
        csi = espargos.wifi.processing.scale_csi_by_reported_gain(csi, rx_gain_backlog, fft_gain_backlog)

        if getattr(self, "_use_combined_array", False):
            csi = self.pool.geometry.in_grid_order(csi)

        if self.mode == "subcarrier":
            power = np.abs(csi[..., self._subcarrier_array_index(preamble_format)]) ** 2
        else:
            power_by_subcarrier = np.abs(csi) ** 2
            valid_subcarriers = np.isfinite(power_by_subcarrier)
            safe_power = np.where(valid_subcarriers, power_by_subcarrier, 0.0)
            power = np.sum(safe_power, axis=-1) / np.maximum(np.sum(valid_subcarriers, axis=-1), 1)
            power = np.where(np.any(valid_subcarriers, axis=-1), power, np.nan)

        return power.reshape(power.shape[0], -1)

    @staticmethod
    def _average_valid_power(power_by_datapoint):
        valid_mask = np.isfinite(power_by_datapoint)
        valid_counts = np.sum(valid_mask, axis=0)
        safe_power = np.where(valid_mask, power_by_datapoint, 0.0)
        averaged_power = np.sum(safe_power, axis=0) / np.maximum(valid_counts, 1)
        return averaged_power, valid_counts > 0

    def _select_curves(self, power_values):
        if self.sensorMode == "sum":
            curves = np.zeros(self.sensorCount, dtype=np.float64)
            curves[0] = float(np.sum(power_values))
            visible_mask = np.zeros(self.sensorCount, dtype=bool)
            visible_mask[0] = True
            return curves, visible_mask

        visible_mask = np.ones(self.sensorCount, dtype=bool)
        curves = np.asarray(power_values, dtype=np.float64)
        if self.sensorMode == "single":
            visible_mask[:] = False
            visible_mask[int(np.clip(self.selectedSensor, 0, self.sensorCount - 1))] = True
        return curves, visible_mask

    @PyQt6.QtCore.pyqtSlot()
    def update(self):
        pool_sensor_count = int(np.prod(self.receiver.shape))
        allow_partial = self.minAntennas < pool_sensor_count
        result = self.get_backlog_csi("rx_gain", "fft_gain", "host_timestamp", allow_incomplete=allow_partial, return_format=True)
        if result is None:
            return

        csi_key, csi_backlog, rx_gain_backlog, fft_gain_backlog, timestamp_backlog = result
        if csi_key != self.last_preamble_format:
            self.last_preamble_format = csi_key
            self.preambleFormatChanged.emit()
        power_by_datapoint = self._compute_power_datapoints(csi_key, csi_backlog, rx_gain_backlog, fft_gain_backlog)
        averaged_power, valid_sensor_mask = self._average_valid_power(power_by_datapoint)
        averaged_power = np.nan_to_num(averaged_power, nan=0.0, posinf=np.finfo(np.float64).max, neginf=0.0)
        curve_power, visible_mask = self._select_curves(averaged_power)
        visible_mask &= valid_sensor_mask

        if not np.any(visible_mask):
            return

        visible_power = np.nan_to_num(curve_power[visible_mask], nan=0.0, posinf=np.finfo(np.float64).max, neginf=0.0)

        if self.scale == "log":
            display_values = 10 * np.log10(np.maximum(curve_power, 1e-12))
            visible_display = 10 * np.log10(visible_power + 1e-12)
            raw_y_min = float(np.min(visible_display))
            raw_y_max = float(np.max(visible_display))
            raw_span = raw_y_max - raw_y_min
            padding = max(6.0, raw_span * 0.2)
            span = max(raw_span + 2 * padding, 24.0)
            center = (raw_y_min + raw_y_max) / 2.0
            y_min = center - span / 2.0
            y_max = center + span / 2.0
        else:
            display_values = np.nan_to_num(curve_power, nan=0.0, posinf=np.finfo(np.float64).max, neginf=0.0)
            y_min = 0.0
            y_max = float(np.max(visible_power) * 1.1)

        if not np.all(np.isfinite(display_values)):
            return
        if not np.isfinite(y_min) or not np.isfinite(y_max):
            return
        if y_max <= y_min:
            y_max = y_min + 1.0

        self._stable_y_min = self._interpolate_axis_min(self._stable_y_min, y_min)
        self._stable_y_max = self._interpolate_axis_max(self._stable_y_max, y_max)

        timestamp = float(timestamp_backlog[-1] - self.startTimestamp)
        self.updatePowers.emit(timestamp, display_values.astype(float).tolist(), self._stable_y_min, self._stable_y_max)


if __name__ == "__main__":
    app = EspargosDemoPowerOverTime(sys.argv)
    sys.exit(app.exec())
