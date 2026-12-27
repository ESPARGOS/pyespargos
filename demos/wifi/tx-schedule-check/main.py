#!/usr/bin/env python

import argparse
import pathlib
import sys

import numpy as np
import PyQt6.QtCore

sys.path.append(str(pathlib.Path(__file__).absolute().parents[3]))

import espargos
import espargos.constants
from espargos.wifi.frames import WiFiPhyMode, WiFiPhyRate
from demos.wifi.common.application import ESPARGOSWiFiApplication
from demos.common.settings import EXPERT, Choice, Group, Number
from demos.wifi.common.transmit_schedule import TransmitScheduleMixin


class EspargosDemoRadarScheduleCheck(TransmitScheduleMixin, ESPARGOSWiFiApplication):
    radarResidualsChanged = PyQt6.QtCore.pyqtSignal()
    latestSourceChanged = PyQt6.QtCore.pyqtSignal()
    packetCountChanged = PyQt6.QtCore.pyqtSignal()
    statusTextChanged = PyQt6.QtCore.pyqtSignal()
    sensorCountChanged = PyQt6.QtCore.pyqtSignal()
    scheduleOffsetChanged = PyQt6.QtCore.pyqtSignal()
    txRxTimestampTableChanged = PyQt6.QtCore.pyqtSignal()

    SETTINGS = {
        "transmitter": Group(
            phy_mode=Choice(2, "Packet format", options={mode.value: mode.name.removeprefix("WIFI_PHY_MODE_") for mode in WiFiPhyMode}, level=EXPERT),
            rate=Choice(11, "Data rate", options={rate.value: rate.name.removeprefix("WIFI_PHY_RATE_") for rate in WiFiPhyRate}, level=EXPERT),
        ),
        "display": Group(
            "Statistics",
            history_packets=Number(100, "Packets to average", "Of every sensor", range=(5, 1000), step=5),
        ),
    }
    DEFAULTS = {"transmitter": {"power_dbm": 8.5}}

    def __init__(self, argv):
        parser = argparse.ArgumentParser(
            description="ESPARGOS Demo: Verify radar TX schedule timing using received CSI timestamps",
            add_help=False,
        )
        super().__init__(argv, argparse_parent=parser)

        self._residuals_us = np.full(self.get_initial_config("pool", "hosts", default=[]).__len__() * 8 or 8, np.nan, dtype=np.float64)
        self._residual_std_us = np.full_like(self._residuals_us, np.nan, dtype=np.float64)
        self._latest_source = "No radar packet received yet"
        self._packet_count = 0
        self._status_text = "Waiting for initialization"
        self._radar_schedule_by_source_mac = {}
        self._packet_schedule_offsets_us = []
        self._schedule_offset_us = np.nan
        self._residual_history_us = [[] for _ in range(len(self._residuals_us))]
        self._tx_rx_latest_delta_ns = np.full((len(self._residuals_us), len(self._residuals_us)), np.nan, dtype=np.float64)
        self._tx_rx_timestamp_table_text = "No TX/RX timestamp pairs yet"

        self.initialize_pool(calibrate=False)
        self.initComplete.connect(self.applyRadarSchedule)
        self.initialize_qml(pathlib.Path(__file__).resolve().parent / "Main.qml")

    def _finalize_pool_init(self, backlog_cb_predicate, calibrate):
        super()._finalize_pool_init(backlog_cb_predicate, calibrate)
        self.pool.stop_transmission()
        self._measure_reference(duration=2)
        self._residuals_us = np.full(np.prod(self.receiver.shape), np.nan, dtype=np.float64)
        self._residual_std_us = np.full_like(self._residuals_us, np.nan, dtype=np.float64)
        self._reset_tx_rx_timestamp_table()
        self.sensorCountChanged.emit()
        self.txRxTimestampTableChanged.emit()
        self.receiver.measurements.subscribe(
            self._on_csi_cluster,
            accept_when=lambda cluster: cluster.has_tx_report and np.sum(cluster.completion) >= np.prod(cluster.completion.shape) - 1,
        )
        self.pooldrawer.calibrationStarted.connect(self._on_calibration_started)
        self.pooldrawer.calibrationFinished.connect(self._on_calibration_finished)
        self.pool.start_processing()

    def _reset_packet_state(self):
        self._residuals_us[:] = np.nan
        self._residual_std_us[:] = np.nan
        self._residual_history_us = [[] for _ in range(len(self._residuals_us))]
        self._latest_source = "No radar packet received yet"
        self._packet_count = 0
        self._packet_schedule_offsets_us.clear()
        self._schedule_offset_us = np.nan
        self._reset_tx_rx_timestamp_table()
        self.radarResidualsChanged.emit()
        self.latestSourceChanged.emit()
        self.packetCountChanged.emit()
        self.scheduleOffsetChanged.emit()
        self.txRxTimestampTableChanged.emit()

    def _reset_tx_rx_timestamp_table(self):
        sensor_count = len(self._residuals_us)
        self._tx_rx_latest_delta_ns = np.full((sensor_count, sensor_count), np.nan, dtype=np.float64)
        self._tx_rx_timestamp_table_text = "No TX/RX timestamp pairs yet"

    @PyQt6.QtCore.pyqtSlot()
    def _on_calibration_started(self):
        self.disableRadarSchedule(update_status=False)
        self._reset_packet_state()
        self._status_text = "Calibration running"
        self.statusTextChanged.emit()

    @PyQt6.QtCore.pyqtSlot(bool, str)
    def _on_calibration_finished(self, success: bool, error_message: str):
        if not success:
            self._status_text = f"Calibration failed: {error_message}" if error_message else "Calibration failed"
            self.statusTextChanged.emit()
            return

        self._status_text = "Calibration finished, re-applying radar schedule"
        self.statusTextChanged.emit()
        self.applyRadarSchedule()

    @staticmethod
    def _normalize_mac(mac: str) -> str:
        return str(mac).replace(":", "").lower()

    def _build_schedule_lookup(self, offsets: dict, macs: dict, period_s: float):
        schedule_by_source_mac = {}
        calibration = self.receiver.calibration
        time_scale = espargos.wifi.tx.schedule.WIFI_TX_TIME_SCALE
        for board_index, board_obj in enumerate(self.receiver.boards):
            for antid in range(espargos.constants.ANTENNAS_PER_BOARD):
                sensor = espargos.Sensor(board_obj.host, antid)
                row, col = board_obj.revision.sensor_index_to_row_col(antid)
                # The controller starts each transmission at a whole time step of the sensor's own clock.
                timing_offset = calibration.timing_offsets[board_index, row, col]
                reference_start_s = round((offsets[sensor] + timing_offset) * time_scale) / time_scale - timing_offset
                schedule_by_source_mac[self._normalize_mac(macs[sensor])] = {
                    "board_index": board_index,
                    "antid": antid,
                    "reference_start_s": reference_start_s,
                    "period_s": round(period_s * time_scale) / time_scale,
                }
        self._radar_schedule_by_source_mac = schedule_by_source_mac

    @PyQt6.QtCore.pyqtProperty(int, constant=False, notify=sensorCountChanged)
    def sensorCount(self):
        return int(np.prod(self.receiver.shape)) if hasattr(self, "pool") else 8

    @PyQt6.QtCore.pyqtProperty(list, constant=False, notify=radarResidualsChanged)
    def radarResidualTexts(self):
        texts = []
        for mean_value, std_value in zip(self._residuals_us, self._residual_std_us):
            if not np.isfinite(mean_value):
                texts.append("mu      n/a us\nsd      n/a us")
            else:
                texts.append(f"mu {mean_value:+10.4f} us\nsd {std_value:10.4f} us")
        return texts

    @PyQt6.QtCore.pyqtProperty(str, constant=False, notify=latestSourceChanged)
    def latestSource(self):
        return self._latest_source

    @PyQt6.QtCore.pyqtProperty(int, constant=False, notify=packetCountChanged)
    def packetCount(self):
        return self._packet_count

    @PyQt6.QtCore.pyqtProperty(str, constant=False, notify=statusTextChanged)
    def statusText(self):
        return self._status_text

    @PyQt6.QtCore.pyqtProperty(float, constant=False, notify=scheduleOffsetChanged)
    def scheduleOffsetUs(self):
        return float(self._schedule_offset_us) if np.isfinite(self._schedule_offset_us) else 0.0

    @PyQt6.QtCore.pyqtProperty(str, constant=False, notify=txRxTimestampTableChanged)
    def txRxTimestampTableText(self):
        return self._tx_rx_timestamp_table_text

    @PyQt6.QtCore.pyqtSlot()
    def applyRadarSchedule(self):
        self.pool.start_processing()
        if len(self.receiver.boards) != 1:
            self._status_text = "Radar schedule check demo currently supports exactly one ESPARGOS board"
            self.statusTextChanged.emit()
            return

        calibration = self.receiver.calibration
        if calibration is None:
            self._status_text = "Calibration required before radar schedule can be applied"
            self.statusTextChanged.emit()
            return

        try:
            offsets, macs, period_s = self._transmit_in_turns()
        except Exception as exc:
            self._status_text = f"Failed to apply radar schedule: {exc}"
            self.statusTextChanged.emit()
            return

        self._build_schedule_lookup(offsets, macs, period_s)
        self._reset_packet_state()
        self._status_text = "Applied radar schedule for all 8 transmitters"
        self.statusTextChanged.emit()

    @PyQt6.QtCore.pyqtSlot()
    def disableRadarSchedule(self, update_status: bool = True):
        self.pool.stop_transmission()
        self._radar_schedule_by_source_mac = {}
        if update_status:
            self._status_text = "Disabled radar schedule"
            self.statusTextChanged.emit()

    def _on_csi_cluster(self, csi_cluster: espargos.CSICluster):
        if not csi_cluster.is_scheduled_tx:
            return
        if not csi_cluster.has_tx_report:
            return

        schedule = self._radar_schedule_by_source_mac.get(self._normalize_mac(csi_cluster.source_mac))
        if schedule is None:
            return

        offsets = csi_cluster.clock_offsets
        if offsets is None:
            return
        timestamps = csi_cluster.sensor_timestamps
        self._update_tx_rx_timestamp_table(schedule, csi_cluster.tx_report, timestamps)
        reference_timestamps = timestamps - offsets

        expected_reference_time = np.full_like(reference_timestamps, schedule["reference_start_s"], dtype=np.float64)
        if schedule["period_s"] > 0:
            cycle_indices = np.rint((reference_timestamps - schedule["reference_start_s"]) / schedule["period_s"])
            cycle_index = int(np.rint(np.nanmedian(cycle_indices)))
            expected_reference_time = np.full_like(
                reference_timestamps,
                schedule["reference_start_s"] + cycle_index * schedule["period_s"],
                dtype=np.float64,
            )

        raw_residuals_us = (reference_timestamps - expected_reference_time) * 1e6
        raw_residuals_us[~np.isfinite(reference_timestamps)] = np.nan

        packet_offset_us = float(np.nanmedian(raw_residuals_us))
        if np.isfinite(packet_offset_us):
            self._packet_schedule_offsets_us.append(packet_offset_us)
            self._packet_schedule_offsets_us = self._packet_schedule_offsets_us[-128:]
            self._schedule_offset_us = float(np.nanmedian(np.asarray(self._packet_schedule_offsets_us, dtype=np.float64)))

        residuals_us = raw_residuals_us - self._schedule_offset_us if np.isfinite(self._schedule_offset_us) else raw_residuals_us
        residuals_flat_us = residuals_us.reshape(-1)
        history_length = self.appconfig.get("display", "history_packets")
        for sensor_index, value in enumerate(residuals_flat_us):
            if not np.isfinite(value):
                continue
            self._residual_history_us[sensor_index].append(float(value))
            if len(self._residual_history_us[sensor_index]) > history_length:
                self._residual_history_us[sensor_index] = self._residual_history_us[sensor_index][-history_length:]

        for sensor_index, history in enumerate(self._residual_history_us):
            if len(history) == 0:
                self._residuals_us[sensor_index] = np.nan
                self._residual_std_us[sensor_index] = np.nan
                continue

            history_array = np.asarray(history, dtype=np.float64)
            self._residuals_us[sensor_index] = float(np.mean(history_array))
            self._residual_std_us[sensor_index] = float(np.std(history_array))

        self._latest_source = f"Latest radar packet: board {schedule['board_index']}, sensor {schedule['antid']}"
        self._packet_count += 1
        if np.isfinite(self._schedule_offset_us):
            self._status_text = f"Radar schedule active (common offset {self._schedule_offset_us:+.1f} us, stats over last {history_length} packets)"
        else:
            self._status_text = f"Radar schedule active (stats over last {history_length} packets)"

        self.radarResidualsChanged.emit()
        self.latestSourceChanged.emit()
        self.packetCountChanged.emit()
        self.scheduleOffsetChanged.emit()
        self.statusTextChanged.emit()
        self.txRxTimestampTableChanged.emit()

    def _sensor_flat_index(self, board_index: int, row: int, col: int) -> int:
        return board_index * espargos.constants.ANTENNAS_PER_BOARD + row * espargos.constants.ANTENNAS_PER_ROW + col

    def _tx_flat_index_from_schedule(self, schedule: dict) -> int:
        row, col = self.receiver.boards[schedule["board_index"]].revision.sensor_index_to_row_col(schedule["antid"])
        return self._sensor_flat_index(schedule["board_index"], row, col)

    def _update_tx_rx_timestamp_table(self, schedule: dict, tx_report, rx_timestamps_s: np.ndarray):
        tx_timestamp_ns = tx_report.get_hardware_tx_timestamp_ns()
        if not np.isfinite(tx_timestamp_ns):
            return

        tx_index = self._tx_flat_index_from_schedule(schedule)
        self.logger.info(
            f"radar tx timestamp raw: tx_sensor={tx_index} "
            f"source_mac={self._normalize_mac(bytes(tx_report.source_mac).hex())} "
            f"seq={tx_report.sequence_control.seg} "
            f"slot={tx_report.descriptor_slot} "
            f"reg0=0x{tx_report.timestamp_reg0:08x} "
            f"reg1=0x{tx_report.timestamp_reg1:08x} "
            f"reg2=0x{tx_report.timestamp_reg2:08x} "
            f"phase_raw={tx_report.get_hardware_tx_phase_raw()}"
        )

        for (board_index, row, col), rx_timestamp_s in np.ndenumerate(rx_timestamps_s):
            if not np.isfinite(rx_timestamp_s):
                continue
            rx_index = self._sensor_flat_index(board_index, row, col)
            self._tx_rx_latest_delta_ns[rx_index, tx_index] = float(rx_timestamp_s * 1e9 - tx_timestamp_ns)

        self._tx_rx_timestamp_table_text = self._format_tx_rx_timestamp_table()

    def _format_tx_rx_timestamp_table(self) -> str:
        sensor_count = len(self._residuals_us)
        cell_width = 24
        lines = [
            "latest rx - tx timestamp difference [ns]",
            " " * 7 + "".join(f"TX{i:02d}".rjust(cell_width) for i in range(sensor_count)),
        ]

        for rx_index in range(sensor_count):
            cells = []
            for tx_index in range(sensor_count):
                value = self._tx_rx_latest_delta_ns[rx_index, tx_index]
                if not np.isfinite(value):
                    cells.append(".".rjust(cell_width))
                    continue

                cells.append(f"{value:+.1f}".rjust(cell_width))

            lines.append(f"RX{rx_index:02d}  " + "".join(cells))

        return "\n".join(lines)

    def onAboutToQuit(self):
        self.pool.stop_processing()
        super().onAboutToQuit()


if __name__ == "__main__":
    app = EspargosDemoRadarScheduleCheck(sys.argv)
    sys.exit(app.exec())
