"""Continuous narrowband IQ from one sensor or a synchronized array."""

import struct
import zlib

import numpy as np

from .packet import DECIM_TO_FS, IQ_SYNC_INFO_GRID_SYNCED, IQ_SYNC_INFO_FIRE_TIME_VALID
from espargos.delivery.cluster import ClusterCollisionError, SensorCluster

IQ_RX_STREAM_RATES = (16000, 32000, 64000, 80000, 100000)
IQ_RX_STREAM_TYPE_HEADER = int.from_bytes(b"IRS1", "little")


def receive_sample_rate(config):
    trigger = config.get("trigger", {})
    if trigger.get("mode") == "downsample":
        return trigger.get("sample_rate_hz", 16000)
    if config.get("capture_path") == "bluetooth":
        return config["bluetooth_sample_rate_hz"]
    return DECIM_TO_FS[config["adc_decimation"]]


class IQStreamPacket:
    """One sensor's consecutive complex samples, indexed on the output grid."""

    TYPE_HEADER = IQ_RX_STREAM_TYPE_HEADER

    _HEADER = struct.Struct("<4I3QI")
    SAMPLE_COUNT = 128

    def __init__(self, data):
        if len(data) != self._HEADER.size + self.SAMPLE_COUNT * 4 + 4:
            raise ValueError("Invalid IQ stream block length")
        magic, self.config_generation, self.sync_info, self.center_freq_hz, self.first_sample, self.fire_time_ns, self.grid_origin_ns, self.sample_rate_hz = self._HEADER.unpack_from(data)
        if magic != IQ_RX_STREAM_TYPE_HEADER or self.sample_rate_hz not in IQ_RX_STREAM_RATES or self.first_sample % self.SAMPLE_COUNT:
            raise ValueError("Invalid IQ stream header")
        if zlib.crc32(memoryview(data)[:-4]) != struct.unpack_from("<I", data, len(data) - 4)[0]:
            raise ValueError("Invalid IQ stream checksum")
        self.samples = np.frombuffer(data, dtype="<i2", offset=self._HEADER.size, count=self.SAMPLE_COUNT * 2).reshape(-1, 2)

    @property
    def synchronized(self) -> bool:
        flags = IQ_SYNC_INFO_GRID_SYNCED | IQ_SYNC_INFO_FIRE_TIME_VALID
        return self.sync_info & flags == flags

    def decode_iq(self) -> np.ndarray:
        """Return complex64 IQ in ADC counts, with the same polarity as raw IQ."""
        return self.samples.astype(np.float32).view(np.complex64).reshape(-1) / 32


class IQStreamCluster(SensorCluster):
    """Time-aligned samples with shape (board, row, column, sample).

    Missing sensors have NaN samples and a false entry in :attr:`completion`.
    A jump in :attr:`first_sample` exposes missing whole blocks.
    """

    trigger_mode = "downsample"

    _references = ()

    @property
    def states(self) -> dict:
        """States of the reporting sensors, taken from the stored reference these samples match (empty without one)."""
        reported = set(self.sensors)
        for reference in self._references:
            if reference.matches(self, slice(None)):
                return {c.state.sensor: c.state for c in reference.group.corrections if c.state.sensor in reported}
        return {}

    def __init__(self, packet, revisions):
        super().__init__(revisions)
        self._board_generations = {}
        self.sync_info = packet.sync_info
        self.first_sample = packet.first_sample
        self.sample_rate_hz = packet.sample_rate_hz
        self.center_freq_hz = packet.center_freq_hz
        self.synchronized = packet.synchronized
        self.settled = False
        self.iq = np.full((*self.shape, packet.SAMPLE_COUNT), np.nan, dtype=np.complex64)
        self.fire_time_ns = np.zeros(self.shape, dtype=np.uint64)
        self.grid_origin_ns = np.zeros(self.shape, dtype=np.uint64)
        self.config_generation = np.zeros(self.shape, dtype=np.uint32)

    def add_message(self, board_index, message) -> bool:
        packet = message.payload
        position = self.get_sensor_position(board_index, message.sensor_index)
        if self._board_generations.setdefault(board_index, packet.config_generation) != packet.config_generation:
            return False
        x = packet.decode_iq()
        if self.completion[position]:
            if np.array_equal(self.iq[position], x):
                return False
            raise ClusterCollisionError(f"Conflicting IQ samples at {self.first_sample} for {position}")
        self.fire_time_ns[position] = packet.fire_time_ns
        self.grid_origin_ns[position] = packet.grid_origin_ns
        self.iq[position] = x
        self.config_generation[position] = packet.config_generation
        self._mark_sensor_position_complete(position)
        return True
