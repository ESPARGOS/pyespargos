#!/usr/bin/env python

"""Assemble one pool-wide accumulated IQ vector window."""

import time

import numpy as np

from espargos.hardware import gain_phase_calibration
from espargos.delivery.cluster import ClusterCollisionError, SensorCluster

from . import packet as iq_packet
from .packet import IQ_CHUNK_SAMPLE_WORDS

__all__ = ["IQAccumCluster"]


class IQAccumCluster(SensorCluster):
    """All vector sections and sensors for one accumulation window.

    :attr:`iq` has shape ``(boards, rows, columns, vector_chunks * 256)``.
    :attr:`counts` and :attr:`coverage_hashes` retain one value per sensor and
    vector section. A complete cluster is array-coherent only when
    :attr:`coverage_consistent` is true.
    :attr:`config_generation` has shape ``(boards, rows, columns)`` because
    each controller maintains its own configuration counter.
    """

    @property
    def trigger_mode(self) -> str:
        return "batched_accumulate" if self.is_batched else "accumulate"

    def __init__(self, first_packet, board_revisions, gain_phase_compensation=False):
        super().__init__(board_revisions)
        self.is_batched = bool(first_packet.flags & iq_packet.IQ_ACCUM_FLAG_BATCHED)
        self.window_index = int(first_packet.window_index)
        self.source_chunk_start = int(first_packet.source_chunk_start)
        self.source_chunk_end = int(first_packet.source_chunk_end)
        self.vector_chunks = int(first_packet.vector_chunks)
        self.nominal_chunks = int(first_packet.nominal_chunks)
        self.config_generation = np.zeros(self.shape, dtype=np.uint32)
        self.adc_decimation = int(first_packet.adc_decimation)
        self.sample_rate_hz = int(first_packet.sample_rate_hz)
        self.center_freq_hz = int(first_packet.center_freq_hz)
        self._gain_phase_enabled = bool(gain_phase_compensation)
        self.settled = False
        self._host_timestamp = time.time()
        section_shape = self.shape + (self.vector_chunks,)
        self._sections = np.full(section_shape + (IQ_CHUNK_SAMPLE_WORDS,), np.nan, dtype=np.complex64)
        self._adc_peak = np.full(section_shape, np.nan, dtype=np.float32)
        self._counts = np.full(section_shape, -1, dtype=np.int32)
        self._coverage_hashes = np.zeros(section_shape, dtype=np.uint32)
        self._flags = np.zeros(section_shape, dtype=np.uint32)
        self._deadline_aborts = np.zeros(section_shape, dtype=np.uint32)
        self._fire_time_ns = np.zeros(self.shape, dtype=np.uint64)
        self._section_completion = np.zeros(section_shape, dtype=np.bool_)

    _missing_values = {"_counts": -1}

    def add_message(self, board_index, sensor_message) -> bool:
        payload = sensor_message.payload
        if (
            int(payload.window_index) != self.window_index
            or int(payload.source_chunk_start) != self.source_chunk_start
            or int(payload.source_chunk_end) != self.source_chunk_end
            or int(payload.vector_chunks) != self.vector_chunks
            or int(payload.nominal_chunks) != self.nominal_chunks
            or int(payload.adc_decimation) != self.adc_decimation
            or int(payload.sample_rate_hz) != self.sample_rate_hz
            or int(payload.center_freq_hz) != self.center_freq_hz
        ):
            raise ClusterCollisionError("inconsistent IQ accumulation window metadata")
        # Each controller has its own generation counter, so only lanes on the
        # same board must agree. Different boards can share a synchronized window.
        section_present = np.any(self._section_completion[board_index], axis=-1)
        generations = self.config_generation[board_index][section_present]
        if generations.size and int(generations[0]) != int(payload.config_generation):
            # A settings change can split a window across generations. Keep
            # the newer one, including when UDP delivers old packets late.
            delta = (int(payload.config_generation) - int(generations[0])) & 0xFFFFFFFF
            if delta >= 0x80000000:
                return False
            self._completion[board_index] = False
            self._section_completion[board_index] = False
            self._sections[board_index] = np.nan
            self._adc_peak[board_index] = np.nan
            self._counts[board_index] = -1
            self._coverage_hashes[board_index] = 0
            self._flags[board_index] = 0
            self._deadline_aborts[board_index] = 0
            self._fire_time_ns[board_index] = 0
            self.config_generation[board_index] = 0
        lane = int(payload.vector_chunk_index)
        position = self.get_sensor_position(board_index, int(sensor_message.sensor_index))
        slot = position + (lane,)
        iq = payload.decode_iq()
        adc_peak = max(np.max(np.abs(iq.real)), np.max(np.abs(iq.imag)))
        if self._gain_phase_enabled and self.adc_decimation != 0:
            rx_gain = payload.sample_rx_gain()
            # The scalar wire gain is sampled from the live AGC register and
            # can transiently read the DC-offset servo's shadow slot (see
            # iq_packet.RX_GAIN_TABLE_ENTRIES). The forced entry it aliases is
            # not recoverable here, so leave such a window uncorrected rather
            # than failing the whole processing thread.
            if np.all(rx_gain < iq_packet.RX_GAIN_TABLE_ENTRIES):
                iq = gain_phase_calibration.apply(iq, rx_gain)
        if self._section_completion[slot]:
            if (
                np.array_equal(self._sections[slot], iq, equal_nan=True)
                and self._counts[slot] == int(payload.accumulated_chunks)
                and self._coverage_hashes[slot] == int(payload.coverage_hash)
                and self._flags[slot] == int(payload.flags)
                and self._deadline_aborts[slot] == int(payload.deadline_aborts)
            ):
                return False
            raise ClusterCollisionError("different IQ accumulation data for an existing section")
        self._adc_peak[slot] = adc_peak
        self._sections[slot] = iq
        self.config_generation[position] = int(payload.config_generation)
        self._counts[slot] = int(payload.accumulated_chunks)
        self._coverage_hashes[slot] = int(payload.coverage_hash)
        self._flags[slot] = int(payload.flags)
        self._deadline_aborts[slot] = int(payload.deadline_aborts)
        self._fire_time_ns[position] = int(payload.fire_time_ns)
        self._section_completion[slot] = True
        if np.all(self._section_completion[position]):
            self._mark_sensor_position_complete(position)
        return True

    @property
    def iq_sections(self) -> np.ndarray:
        """Normalized IQ with shape ``sensor_shape + (vector_chunks, 256)``."""

        return self._sections

    @property
    def iq(self) -> np.ndarray:
        """Normalized, concatenated accumulation vector for each sensor."""

        return self._sections.reshape(self.shape + (self.vector_chunks * IQ_CHUNK_SAMPLE_WORDS,))

    @property
    def adc_peak(self) -> np.ndarray:
        """Peak I/Q component of each averaged section, before phase correction.

        Use this to estimate ADC headroom. Averaging can hide brief clipping.
        Shape is ``sensor_shape + (vector_chunks,)``.
        """
        return self._adc_peak

    @property
    def counts(self) -> np.ndarray:
        return self._counts

    @property
    def coverage_hashes(self) -> np.ndarray:
        return self._coverage_hashes

    @property
    def flags(self) -> np.ndarray:
        return self._flags

    @property
    def alternating(self) -> np.ndarray:
        """Whether each sensor subtracted every second vector.

        Sensors with older firmware ignore the ``alternate`` trigger setting
        and add all vectors. An alternating signal then cancels.
        """
        return np.all(self._flags & iq_packet.IQ_ACCUM_FLAG_ALTERNATE, axis=-1)

    @property
    def deadline_aborts(self) -> np.ndarray:
        """Cumulative sensor-side source-stage misses at this section."""

        return self._deadline_aborts

    @property
    def fire_time_ns(self) -> np.ndarray:
        return self._fire_time_ns

    @property
    def section_completion(self) -> np.ndarray:
        return self._section_completion

    @property
    def input_coverage(self) -> np.ndarray:
        """Fraction of the source window accumulated per sensor, counting missing sections as zero."""
        window_chunks = (self.source_chunk_end - self.source_chunk_start) & 0xFFFFFFFF
        return np.maximum(self._counts, 0).sum(axis=-1) / window_chunks

    @property
    def coverage_consistent(self) -> bool:
        """Whether all expected sensors averaged the same nonempty set of source chunks per lane."""

        if not self.expected_sensors_present:
            return False
        expected = getattr(self, "expected", self.completion)
        # A late SRAM read can return zeros while still contributing to
        # both the scheduled count and the coverage hash.
        if np.any(self._flags[expected] & iq_packet.IQ_ACCUM_FLAG_DEADLINE_ABORT):
            return False
        flat_counts = self._counts[expected]
        # Empty profiles can arrive from every receiver with matching
        # hashes, but dividing by a zero count leaves the IQ undefined.
        if not (flat_counts > 0).all():
            return False
        flat_hashes = self._coverage_hashes[expected]
        return bool(np.all(flat_counts == flat_counts[0:1]) and np.all(flat_hashes == flat_hashes[0:1]))

    @property
    def host_timestamp(self):
        return self._host_timestamp
