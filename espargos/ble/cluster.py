"""BLE packet captures belonging to one over-the-air event."""

import time
import numpy as np

from .association import nearby, receiver_context, same_context
from .packet import BLEPacket
from espargos.delivery.cluster import SensorCluster, ClusterCollisionError

__all__ = ["BLECluster"]


class BLECluster(SensorCluster):
    """Array-shaped raw captures, without calibration or phase estimation.

    A cluster holds the captures of one transmission from every board that
    received it. BLE clock epochs and capture timestamps are board-local, so
    ``time_us`` compares within a board only. Repeated PDU prefixes alone are
    not event identities.

    Packet identity includes its access address, decoded prefix and received CRC.
    ``crc_valid`` reports verification separately. Unknown connection CRC seeds
    cannot be verified. Missing positions remain NaN in numeric metadata.
    """

    def __init__(self, event_key, board_index, first_packet, board_revisions):
        super().__init__(board_revisions)
        if not first_packet.qualified:
            raise ValueError("A BLE cluster needs a qualified packet anchor")
        self.event_key = event_key
        self.packet = first_packet
        # Receiver state of each board that reported, in that board's own terms.
        self._contexts = {board_index: receiver_context(first_packet)}
        # Sorted timestamps let us check the span and find the median without
        # slicing every cached event's NumPy arrays for each incoming report.
        self._board_times = {}
        self._clocked = set()
        self.settled = False
        self._host_timestamp = time.time()
        self._packets = np.full(self.shape, None, dtype=object)
        self._crc_valid = np.zeros(self.shape, bool)
        self._rx_gain = np.full(self.shape, np.nan)
        self._rf_switch_state = np.full(self.shape, 255, dtype=np.uint8)
        self._time_us = np.full(self.shape, np.nan)

    @property
    def host_timestamp(self) -> float:
        return self._host_timestamp

    @property
    def crc_valid(self) -> np.ndarray:
        return self._crc_valid

    @property
    def rx_gain(self) -> np.ndarray:
        """Measured packet gain, or NaN when it was unavailable/unstable."""
        return self._rx_gain

    @property
    def rf_switch_state(self) -> np.ndarray:
        """Effective per-capture input, including independently randomized sensors."""
        return self._rf_switch_state

    @property
    def time_us(self) -> np.ndarray:
        return self._time_us

    @property
    def boards(self) -> tuple[int, ...]:
        """Indices of the boards that reported this event."""
        return tuple(sorted(self._contexts))

    @property
    def is_calibration(self) -> bool:
        return self.packet.rf_switch == 1

    calibration = None
    _hosts = ()

    @property
    def sensors(self):
        """The :class:`Sensor <espargos.calibration.Sensor>` identities that reported, in sensor-index order per board.

        :rtype: tuple[espargos.calibration.Sensor, ...]
        """
        from espargos.calibration import Sensor

        return tuple(Sensor(self._hosts[b], a) for b in range(self.shape[0]) for a in range(8) if self._packets[self.get_sensor_position(b, a)] is not None)

    @property
    def states(self) -> dict:
        """Calibration state of each reporting sensor: ``{Sensor: CalibrationState}``."""
        from .calibration import state_of

        result = {}
        for b in range(self.shape[0]):
            for a in range(8):
                packet = self._packets[self.get_sensor_position(b, a)]
                if packet is not None:
                    state = state_of(self._hosts[b], a, packet)
                    result[state.sensor] = state
        return result

    def get_packet(self, board_index, sensor_index) -> BLEPacket | None:
        """Return one sensor capture, preserving its variable-length native IQ."""
        return self._packets[self.get_sensor_position(board_index, sensor_index)]

    _missing_values = {"_rf_switch_state": 255}

    def snapshot(self, mask, expected) -> "BLECluster":
        view = super().snapshot(mask, expected)
        if mask is not None:
            view.packet = view._packets[view.completion][0]
            view._contexts = {b: context for b, context in view._contexts.items() if view.completion[b].any()}
            view._board_times = {b: tuple(sorted(view.time_us[b][view.completion[b]])) for b in view._contexts}
        return view

    def add_message(self, board_index, sensor_message) -> bool:
        """Add a qualified packet with the same decoded identity and timing."""
        message = sensor_message
        p = message.payload
        if not isinstance(p, BLEPacket):
            raise TypeError("BLECluster requires BLEPacket payloads")
        anchor = self.packet
        if not p.synchronized or not same_context(self, board_index, p):
            raise ClusterCollisionError("BLE capture belongs to a different board or receiver context")
        if p.qualified:
            if p.identity != anchor.identity:
                raise ClusterCollisionError("BLE packet identity differs from the anchor")
        else:
            raise ClusterCollisionError("BLE capture has no qualified packet identity")
        # Timestamps compare within a board. Across boards the receiver has checked the counter offset.
        times = self._board_times.get(board_index, ())
        if times and not nearby(times, p.time_us):
            raise ClusterCollisionError("BLE capture falls outside this event's timing window")
        position = self.get_sensor_position(board_index, message.sensor_index)
        existing = self._packets[position]
        if existing is not None:
            if bytes(existing) == bytes(p):
                return False
            raise ClusterCollisionError("Different BLE captures occupy the same sensor position")
        self._packets[position] = p
        self._crc_valid[position] = p.crc_valid
        self._rx_gain[position] = p.rx_gain if p.rx_gain is not None else np.nan
        self._rf_switch_state[position] = p.rf_switch
        self._time_us[position] = p.time_us
        self._board_times[board_index] = tuple(sorted((*times, p.time_us)))
        self._contexts.setdefault(board_index, receiver_context(p))
        self._mark_sensor_position_complete(position)
        return True
