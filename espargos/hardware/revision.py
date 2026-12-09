"""Board revision interface for sensor mapping and calibration."""

from abc import ABC, abstractmethod

import numpy as np

from espargos import constants


class BoardRevision(ABC):
    @property
    @abstractmethod
    def identification(self) -> tuple:
        """Return the controller identification tuple for this revision."""

    @property
    def calib_trace_delays(self) -> list:
        """Calibration trace signal delays on ESPARGOS PCB [in s]"""
        effective_dielectric_constant = (self._calib_trace_dielectric_constant + 1) / 2 + (self._calib_trace_dielectric_constant - 1) / 2 * (1 + 12 * (self._calib_trace_height / self._calib_trace_width)) ** (-1 / 2)
        group_velocity = constants.SPEED_OF_LIGHT / effective_dielectric_constant**0.5
        return self._calib_trace_lengths / group_velocity

    @abstractmethod
    def esp_num_to_row_col(self, esp_num: int) -> tuple:
        """Convert ESP number to (row, column) on the board"""

    def sensor_index_to_row_col(self, sensor_index: int) -> tuple:
        """Convert firmware antenna id to (row, column) on this board revision."""
        return self.esp_num_to_row_col(self._sensor_index_to_esp_num[sensor_index])

    def sensor_values_to_index_list(self, values, name: str = "values") -> list:
        """Convert a board-local (row, column) array to firmware antenna-id order."""
        array = np.asarray(values)
        expected_shape = (constants.ROWS_PER_BOARD, constants.ANTENNAS_PER_ROW)
        if array.shape != expected_shape:
            raise ValueError(f"{name} must use (row, column) shape {expected_shape}, got {array.shape}")

        values_by_sensor_index = []
        for sensor_index in range(constants.ANTENNAS_PER_BOARD):
            row, col = self.sensor_index_to_row_col(sensor_index)
            value = array[row, col]
            values_by_sensor_index.append(value.item() if hasattr(value, "item") else value)
        return values_by_sensor_index

    @property
    @abstractmethod
    def _sensor_index_to_esp_num(self) -> dict:
        """Map firmware antenna IDs to ESP indices."""

    # Private, (potentially) revision-specific properties
    @property
    @abstractmethod
    def _calib_trace_dielectric_constant(self) -> float:
        """Dielectric constant of the PCB material"""

    @property
    @abstractmethod
    def _calib_trace_lengths(self) -> list:
        """Lengths of the calibration traces on the PCB [in m]"""

    @property
    @abstractmethod
    def _calib_trace_width(self) -> float:
        """Width of the calibration trace [in mm]"""

    @property
    def _calib_trace_height(self) -> float:
        """Height of the calibration trace (distance between GND plane and microstrip) [in mm]"""
        return 0.119
