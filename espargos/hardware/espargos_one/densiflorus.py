"""Sensor wiring and calibration traces on the Densiflorus PCB."""

import numpy as np

from ..revision import BoardRevision


class BoardRevisionDensiflorus(BoardRevision):
    @property
    def identification(self) -> tuple:
        return ("espargos", "densiflorus")

    def esp_num_to_row_col(self, esp_num: int) -> tuple:
        row = 1 - esp_num // 4
        col = 3 - esp_num % 4
        return (row, col)

    @property
    def _antenna_id_to_esp_num(self) -> dict:
        return {0: 3, 1: 2, 2: 1, 3: 0, 4: 7, 5: 6, 6: 5, 7: 4}

    # Private, (potentially) revision-specific properties
    @property
    def _calib_trace_dielectric_constant(self) -> float:
        return 4.3

    @property
    def _calib_trace_lengths(self) -> list:
        return np.asarray(
            [
                [0.0604561, 0.0373554, 0.1070395, 0.1770280],
                [0.1076842, 0.0554654, 0.0806678, 0.1462569],
            ]
        )

    @property
    def _calib_trace_width(self) -> float:
        return 0.2

    @property
    def _calib_trace_height(self) -> float:
        return 0.119
