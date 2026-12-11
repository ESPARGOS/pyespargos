#!/usr/bin/env python

import argparse
import pathlib
import sys
import threading

sys.path.append(str(pathlib.Path(__file__).absolute().parents[3]))

from demos.wifi.common.application import ESPARGOSWiFiApplication
from demos.wifi.common.wifi_transceiver_drawer import RF_SWITCH_FEEDS

import espargos
import espargos.constants
import espargos.wifi.processing
import numpy as np
import PyQt6.QtCharts
import PyQt6.QtCore


class EspargosDemoRadarCSI(ESPARGOSWiFiApplication):
    sensorCountChanged = PyQt6.QtCore.pyqtSignal()

    DEFAULT_CONFIG = {
        "period_ms": 16.0,
        "start_ms": 10.0,
        "slot_ms": 10.0,
        "tx_power": 66,
        "tx_phymode": 2,
        "tx_rate": 11,
        "rfswitch_state": 2,
        # Manual adjustment added to the measured TX–RX delay.
        "tx_timestamp_offset_ns": 0,
    }

    def __init__(self, argv):
        parser = argparse.ArgumentParser(
            description="ESPARGOS Demo: Show timestamp-corrected radar CSI between TX/RX sensor pairs",
            add_help=False,
        )
        parser.add_argument("--no-calib", default=False, help="Do not calibrate", action="store_true")
        super().__init__(argv, argparse_parent=parser)

        self.initial_config["pool"]["acquire_lltf_force"] = True
        self.explicit_initial_config.setdefault("pool", {})["acquire_lltf_force"] = True

        self.stable_power_minimum = None
        self.stable_power_maximum = None
        self.sensor_count = len(self.get_initial_config("pool", "hosts", default=[])) * espargos.constants.ANTENNAS_PER_BOARD or espargos.constants.ANTENNAS_PER_BOARD
        self._link_rx_indices = np.asarray([], dtype=np.int32)
        self._link_tx_indices = np.asarray([], dtype=np.int32)
        self._link_index_by_rx_tx = np.full((self.sensor_count, self.sensor_count), -1, dtype=np.int32)
        self._subcarrier_range = espargos.wifi.native.packet.get_csi_format_subcarrier_indices("lltf")
        self._subcarrier_frequency_channel = None
        self._cached_subcarrier_frequencies = None
        self._latest_link_csi = {}
        self._dirty_link_indices = set()
        self._power_plot_points = {}
        self._phase_plot_points = {}
        self._csi_data_lock = threading.Lock()
        self._pending_csi_lock = threading.Lock()
        self._pending_csi_by_tx = {}
        self._radar_enabled = True
        self._update_link_indices()

        self.initComplete.connect(self.applyRadarSchedule)
        self.initComplete.connect(self.onInitComplete)
        self.initialize_pool(
            calibrate=not self.args.no_calib,
        )
        self.initialize_qml(pathlib.Path(__file__).resolve().parent / "Main.qml")

    def _finalize_pool_init(self, backlog_cb_predicate, calibrate):
        super()._finalize_pool_init(backlog_cb_predicate, calibrate)
        self.sensor_count = int(np.prod(self.receiver.shape))
        self._update_link_indices()
        self.sensorCountChanged.emit()
        self.receiver.measurements.subscribe(
            self._queueCSI,
            accept_when=lambda cluster: cluster.is_scheduled_tx and cluster.has_tx_report and np.any(cluster.completion),
        )
        self.pooldrawer.calibrationStarted.connect(self._on_calibration_started)
        self.pooldrawer.calibrationFinished.connect(self._on_calibration_finished)

    def onInitComplete(self):
        self.pool.start_processing()

    @PyQt6.QtCore.pyqtProperty(int, constant=False, notify=sensorCountChanged)
    def sensorCount(self):
        return self.sensor_count

    @PyQt6.QtCore.pyqtProperty(int, constant=False, notify=sensorCountChanged)
    def linkCount(self):
        return self.sensor_count * max(0, self.sensor_count - 1)

    @PyQt6.QtCore.pyqtProperty(int, constant=True)
    def subcarrierCount(self):
        return espargos.wifi.native.packet.get_csi_format_subcarrier_count("lltf")

    @PyQt6.QtCore.pyqtSlot(int, result=str)
    def linkName(self, link_index: int):
        rx_index, tx_index = self._link_indices(link_index)
        return f"TX{tx_index:02d} -> RX{rx_index:02d}"

    def _measure_tx_rx_delay(self):
        """Measure each sensor's TX–RX delay over the reference network, with a typical value as the fallback."""
        offsets = np.full(self.sensor_count, 1080e-9)
        try:
            self.pool.calibrate(espargos.WiFiTxRxLink())
        except Exception as error:
            self.logger.warning(f"TX-RX delay calibration failed, using a typical delay: {error}")
        else:
            shape = self.receiver.shape
            for board_index, board in enumerate(self.pool.boards):
                for sensor_index in range(espargos.constants.ANTENNAS_PER_BOARD):
                    try:
                        # The delay that remains from this sensor's transmitter to the calibrated receivers.
                        delay = self.pool.calibrations.tx_rx_delay(espargos.Sensor(board.host, sensor_index), self.pool)
                    except espargos.CalibrationError:
                        continue
                    position = (board_index, *board.revision.sensor_index_to_row_col(sensor_index))
                    offsets[np.ravel_multi_index(position, shape)] = delay
        self._tx_offsets_s = offsets

    @PyQt6.QtCore.pyqtSlot()
    def _on_calibration_started(self):
        # The sensors receive the reference packets only while they do not transmit themselves.
        if hasattr(self, "pool"):
            self.pool.stop_transmission()

    @PyQt6.QtCore.pyqtSlot(bool, str)
    def _on_calibration_finished(self, _success: bool, _error_message: str):
        if self._radar_enabled:
            self.applyRadarSchedule()

    @PyQt6.QtCore.pyqtSlot()
    def applyRadarSchedule(self):
        self._radar_enabled = True
        if not hasattr(self, "pool") or self.receiver.calibration is None:
            return
        if self.pooldrawer.calibration_running:
            return  # applied once the calibration has finished

        self._measure_tx_rx_delay()
        calibration = self.receiver.calibration
        requested_start_s = self._get_schedule_ms("start") / 1e3
        min_safe_start_s = max(0.0, -float(np.nanmin(calibration.timing_offsets))) + 1e-6
        effective_start_s = max(requested_start_s, min_safe_start_s)
        slot_s = self._get_schedule_ms("slot") / 1e3
        # Every board transmits in the same slots, ordered by sensor position.
        offsets, macs = {}, {}
        for board_index, board in enumerate(self.pool.boards):
            for sensor_index in range(espargos.constants.ANTENNAS_PER_BOARD):
                row, col = board.revision.sensor_index_to_row_col(sensor_index)
                sensor = espargos.Sensor(board.host, sensor_index)
                offsets[sensor] = effective_start_s + (row * espargos.constants.ANTENNAS_PER_ROW + col) * slot_s
                macs[sensor] = f"72:61:64:61:{board_index:02x}:{sensor_index:02x}"

        self.pool.configure(
            tx_schedule={
                "period_s": self._get_schedule_ms("period") / 1e3,
                "offset_s": offsets,
                "mac": macs,
                "power": espargos.wifi.frames.WiFiTxPower(int(self.appconfig.get("tx_power"))),
                "phy": espargos.wifi.frames.WiFiPhyMode(int(self.appconfig.get("tx_phymode"))),
                "rate": espargos.wifi.frames.WiFiPhyRate(int(self.appconfig.get("tx_rate"))),
                "feed": RF_SWITCH_FEEDS[espargos.hardware.sensor.RFSwitchState(int(self.appconfig.get("rfswitch_state")))],
            }
        )
        self.pool.start_transmission()

    @PyQt6.QtCore.pyqtSlot()
    def disableRadarSchedule(self):
        self._radar_enabled = False
        if hasattr(self, "pool"):
            self.pool.stop_transmission()

    def _subcarrier_frequencies(self, channel_primary) -> np.ndarray:
        if channel_primary != self._subcarrier_frequency_channel:
            frequencies = espargos.wifi.processing.get_frequencies_lltf(channel_primary)
            center = espargos.wifi.processing.get_center_frequency(channel_primary)
            self._cached_subcarrier_frequencies = frequencies - center
            self._subcarrier_frequency_channel = channel_primary
        return self._cached_subcarrier_frequencies

    def _link_indices(self, link_index: int) -> tuple[int, int]:
        return int(self._link_rx_indices[link_index]), int(self._link_tx_indices[link_index])

    def _update_link_indices(self):
        rx_indices = []
        tx_indices = []
        for rx_index in range(self.sensor_count):
            for tx_index in range(self.sensor_count):
                if rx_index == tx_index:
                    continue
                rx_indices.append(rx_index)
                tx_indices.append(tx_index)
        self._link_rx_indices = np.asarray(rx_indices, dtype=np.int32)
        self._link_tx_indices = np.asarray(tx_indices, dtype=np.int32)
        self._link_index_by_rx_tx = np.full((self.sensor_count, self.sensor_count), -1, dtype=np.int32)
        for link_index, (rx_index, tx_index) in enumerate(zip(self._link_rx_indices, self._link_tx_indices)):
            self._link_index_by_rx_tx[rx_index, tx_index] = link_index

    def _get_schedule_ms(self, name: str) -> float:
        value_ms = self.appconfig.get(f"{name}_ms")
        if value_ms is not None:
            return float(value_ms)

        legacy_value_us = self.appconfig.get(f"{name}_us")
        if legacy_value_us is not None:
            return float(legacy_value_us) / 1000.0

        return float(self.DEFAULT_CONFIG[f"{name}_ms"])

    def _interpolate_axis_range(self, previous, new):
        if previous is None or not np.isfinite(previous):
            return new
        return previous * 0.92 + new * 0.08

    def _queueCSI(self, clustered_csi: espargos.CSICluster):
        """Keep only the newest pending frame for each transmitting sensor."""

        tx_index = clustered_csi.tx_index
        if tx_index < 0 or tx_index >= self.sensor_count:
            return
        with self._pending_csi_lock:
            self._pending_csi_by_tx[tx_index] = clustered_csi

    def _take_pending_csi(self):
        with self._pending_csi_lock:
            pending_csi = tuple(self._pending_csi_by_tx.values())
            self._pending_csi_by_tx.clear()
        return pending_csi

    def onCSI(self, clustered_csi: espargos.CSICluster):
        tx_index = clustered_csi.tx_index
        offsets = clustered_csi.clock_offsets
        if offsets is None or not clustered_csi.has_lltf or not 0 <= tx_index < self.sensor_count:
            return
        try:
            csi = self.receiver.apply_calibration(clustered_csi)
        except espargos.CalibrationError:
            return

        completion = np.array(clustered_csi.completion.reshape(-1), copy=True)
        if tx_index < completion.size:
            completion[tx_index] = False

        subcarrier_frequencies = self._subcarrier_frequencies(clustered_csi.primary_channel)
        corrected = espargos.wifi.tx.schedule.correct_csi_tx_timestamps(
            csi[np.newaxis, ...],
            np.asarray([clustered_csi.tx_report.get_hardware_tx_timestamp_ns() / 1e9], dtype=np.float64),
            np.asarray([tx_index], dtype=np.int32),
            subcarrier_frequencies,
            offsets,
            tx_timestamp_offset_s=float(self._tx_offsets_s[tx_index]) + float(self.appconfig.get("tx_timestamp_offset_ns")) * 1e-9,
        )[0].reshape(self.sensor_count, -1)

        finite_links = completion & np.all(np.isfinite(corrected), axis=1)
        if not np.any(finite_links):
            return

        power_values = 20.0 * np.log10(np.abs(corrected[finite_links]) + 1e-5)
        finite_power = power_values[np.isfinite(power_values)]
        if finite_power.size == 0:
            return

        with self._csi_data_lock:
            self.stable_power_minimum = self._interpolate_axis_range(self.stable_power_minimum, float(np.min(finite_power) - 3.0))
            self.stable_power_maximum = self._interpolate_axis_range(self.stable_power_maximum, float(np.max(finite_power) + 3.0))
            for rx_index in np.flatnonzero(finite_links):
                link_index = int(self._link_index_by_rx_tx[rx_index, tx_index])
                if link_index < 0:
                    continue

                self._latest_link_csi[link_index] = np.array(corrected[rx_index], copy=True)
                self._dirty_link_indices.add(link_index)

    @PyQt6.QtCore.pyqtSlot(list, list, PyQt6.QtCharts.QValueAxis)
    def updateCSI(self, powerSeries, phaseSeries, axis):
        for clustered_csi in self._take_pending_csi():
            self.onCSI(clustered_csi)
        with self._csi_data_lock:
            stable_power_minimum = self.stable_power_minimum
            stable_power_maximum = self.stable_power_maximum
            dirty_link_csi = [(link_index, self._latest_link_csi.get(link_index)) for link_index in sorted(self._dirty_link_indices)]
            self._dirty_link_indices.clear()

        for link_index, link_csi in dirty_link_csi:
            if link_index >= len(powerSeries) or link_index >= len(phaseSeries):
                continue
            if link_csi is None or not np.all(np.isfinite(link_csi)):
                continue

            link_power = 20.0 * np.log10(np.abs(link_csi) + 1e-5)
            link_phase = np.angle(link_csi)
            power_points = self._power_plot_points.get(link_index)
            phase_points = self._phase_plot_points.get(link_index)
            if power_points is None:
                power_points = [PyQt6.QtCore.QPointF(float(subcarrier), 0.0) for subcarrier in self._subcarrier_range]
                phase_points = [PyQt6.QtCore.QPointF(float(subcarrier), 0.0) for subcarrier in self._subcarrier_range]
                self._power_plot_points[link_index] = power_points
                self._phase_plot_points[link_index] = phase_points

            for point, value in zip(power_points, link_power):
                point.setY(float(value))
            for point, value in zip(phase_points, link_phase):
                point.setY(float(value))

            powerSeries[link_index].replace(power_points)
            phaseSeries[link_index].replace(phase_points)

        if stable_power_minimum is not None and stable_power_maximum is not None:
            axis.setMin(stable_power_minimum)
            axis.setMax(stable_power_maximum)

    def onAboutToQuit(self):
        try:
            self.disableRadarSchedule()
        except Exception:
            pass
        self.pool.stop_processing()
        super().onAboutToQuit()


if __name__ == "__main__":
    app = EspargosDemoRadarCSI(sys.argv)
    sys.exit(app.exec())
