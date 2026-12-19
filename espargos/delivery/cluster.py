#!/usr/bin/env python

"""Represent measurements that belong together across the sensors of a pool.

Sensors send their measurements independently, even when they measured the
same event. For example, a WiFi packet received by eight sensors produces
eight CSI sensor messages. A :class:`.CSICluster` collects those messages so
applications can work with the packet as one pool-wide measurement. Other
sensor-message formats can define their own cluster subclasses and association
keys without changing the common handling.

All such clusters need to map sensor indices to ``(board, row, column)``
positions, remember which sensors have contributed data, and report their age
so a pool can discard stale incomplete data. :class:`SensorCluster` provides
these common parts. Subclasses decide what a message contains and whether it is
consistent with messages already stored in the cluster.
"""

from abc import ABC, abstractmethod
from collections.abc import Sequence
from copy import copy
import time

import numpy as np

from espargos import constants
from espargos import revisions
from espargos.hardware import sensor

__all__ = ["ClusterCollisionError", "SensorCluster"]


class ClusterCollisionError(RuntimeError):
    """Raised when a cluster already contains different data for a message."""


class ClusterID:
    """Opaque identity shared by snapshots of the same acquisition."""


class SensorCluster(ABC):
    """Related sensor messages assembled into one pool-wide measurement."""

    def __init__(self, board_revisions: Sequence[revisions.BoardRevision]):
        self.id = ClusterID()
        self.revision = 0
        self.board_revisions = tuple(board_revisions)
        self._shape = (
            len(self.board_revisions),
            constants.ROWS_PER_BOARD,
            constants.ANTENNAS_PER_ROW,
        )
        self._completion = np.full(self._shape, False, dtype=np.bool_)
        # Before Python 3.13, monotonic() can tick only every 16 ms on
        # Windows. Multiple reports and subscriptions can arrive in one tick.
        self._created_at = self._last_report_at = time.perf_counter()

    @property
    def shape(self) -> tuple[int, int, int]:
        """Return the logical ``(board, row, column)`` sensor-array shape."""

        return self._shape

    #: The pool's :class:`Calibration <espargos.calibration.Calibration>` when this capture was received.
    calibration = None
    _hosts = ()

    @property
    def sensors(self):
        """The :class:`Sensor <espargos.calibration.Sensor>` identities that reported, in board and sensor-index order.

        :rtype: tuple[espargos.calibration.Sensor, ...]
        """
        from espargos.calibration import Sensor

        result = []
        for b, revision in enumerate(self.board_revisions):
            for a in range(constants.ANTENNAS_PER_BOARD):
                if self._completion[(b, *revision.sensor_index_to_row_col(a))]:
                    result.append(Sensor(self._hosts[b], a))
        return tuple(result)

    @property
    def states(self) -> dict:
        """Calibration state of each reporting sensor, ``{Sensor: CalibrationState}``.

        Pass it to :meth:`Calibration.resolve <espargos.calibration.Calibration.resolve>`
        to find the corrections for this capture, live or from a saved calibration.
        """
        return {}

    _missing_values = {}
    _snapshot_shared = ()
    _offered_at = None

    def snapshot(self, mask, expected) -> "SensorCluster":
        """Detach mutable array storage while sharing decoded sensor packets."""
        view = copy(self)
        excluded = None if mask is None else ~mask
        for name, value in vars(self).items():
            if name == "expected" or name in self._snapshot_shared:
                continue
            if isinstance(value, np.ndarray):
                data = value.copy()
                if excluded is not None and data.shape[:3] == self.shape:
                    if data.dtype.kind in "fc":
                        data[excluded] = np.nan
                    elif data.dtype.kind == "O":
                        data[excluded] = None
                    else:
                        data[excluded] = self._missing_values.get(name, 0)
                setattr(view, name, data)
            elif isinstance(value, dict):
                setattr(view, name, value.copy())
        view.expected = expected.copy() if mask is None else expected & mask
        return view

    @property
    def expected_sensors_present(self) -> bool:
        """Whether every expected sensor in this snapshot has contributed."""
        if not hasattr(self, "expected"):
            return self.complete
        return bool(self.expected.any() and self.completion[self.expected].all())

    def get_sensor_position(self, board_index: int, sensor_index: int) -> tuple[int, int, int]:
        """Map a board index and sensor index to ``(board, row, column)``."""

        row, column = self.board_revisions[board_index].sensor_index_to_row_col(sensor_index)
        return board_index, row, column

    @property
    def completion(self) -> np.ndarray:
        """Return which ``(board, row, column)`` positions supplied data."""

        return self._completion

    @property
    def complete(self) -> bool:
        """Return whether every sensor supplied its part of the measurement."""

        return bool(np.all(self._completion))

    @property
    def age(self) -> float:
        """Return the approximate cluster age in seconds."""

        return time.perf_counter() - self._created_at

    def _restart_age(self) -> None:
        """Start a fresh bounded retention interval for this cluster.

        Pools use this only when an expiry hook deliberately keeps a cluster
        addressable for one more timeout interval (for example, while a
        transport replay fills missing sensor positions).
        """

        self._created_at = time.perf_counter()

    def _mark_sensor_position_complete(
        self,
        sensor_position: tuple[int, int, int],
    ) -> None:
        """Mark an already resolved logical sensor position as complete."""

        self._completion[sensor_position] = True

    @abstractmethod
    def add_message(self, board_index: int, sensor_message: sensor.SensorMessage) -> bool:
        """Add one sensor message.

        Return ``True`` if the cluster changed, ``False`` for an exact
        duplicate, and raise :class:`ClusterCollisionError` when the incoming
        message conflicts with data already stored under the same cluster key.
        A collision must leave the existing cluster unchanged.
        """
