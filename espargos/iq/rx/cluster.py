#!/usr/bin/env python

"""Assemble IQ chunks with the same synchronized index into one pool-wide snapshot.

After ``pool.calibrate()`` has synchronized the sample grids, ordinary
raw-IQ chunks use their common ``source_chunk_index`` as the association key.
Signal chunks use ``(config_generation, capture_id, capture_chunk_offset)``
because that tuple identifies an event within one board. Boards trigger
independently, so these event IDs cannot be used to match captures across
boards. An :class:`IQCluster` collects one such association key across the
configured sensors.
"""

from copy import copy
import threading
import time

import numpy as np

from espargos.hardware import gain_phase_calibration
from espargos.hardware import sensor
from espargos.delivery.cluster import ClusterCollisionError, SensorCluster

from .packet import (
    IQ_CHUNK_SAMPLE_WORDS as CHUNK_SAMPLES,
    RX_GAIN_TABLE_ENTRIES,
)

__all__ = ["CHUNK_SAMPLES", "IQCluster"]

_GAIN_PHASOR = gain_phase_calibration._CORRECTION


class IQCluster(SensorCluster):
    """The IQ chunks of one synchronized chunk index, across all boards.

    Sample data is stored at the sensors' logical ``(board, row, column)``
    positions. Positions whose chunk did not arrive (SPI uplink drops) stay
    NaN. :attr:`completion` reports which positions supplied data.
    """

    _references = ()

    @property
    def states(self) -> dict:
        """States of the reporting sensors, taken from the stored reference these samples match (empty without one)."""
        reported = set(self.sensors)
        for reference in self._references:
            if reference.matches(self, slice(None)):
                return {c.state.sensor: c.state for c in reference.group.corrections if c.state.sensor in reported}
        return {}

    def __init__(
        self,
        chunk_index: int,
        board_revisions,
        gain_phase_compensation: bool = False,
    ):
        super().__init__(board_revisions)
        self.chunk_index = int(chunk_index)
        self._board_generations = {}
        self.signal_board_index: int | None = None
        self._gain_phase_enabled = bool(gain_phase_compensation)
        #: Set by the pool once the cluster's settle window has elapsed: no
        #: more chunks are expected (missing positions are genuine uplink
        #: drops). Callback predicates use this to accept partial snapshots.
        self.settled = False
        self._host_timestamp = time.time()
        # Reports are stored as received and decoded together on first use.
        # One pass over a whole set costs far less than one pass per sensor.
        self._words = np.zeros(self.shape + (CHUNK_SAMPLES,), dtype=np.uint32)
        self._undecoded = []
        self._decode_lock = threading.Lock()
        self._iq = np.full(self.shape + (CHUNK_SAMPLES,), np.nan, dtype=np.complex64)
        self._adc_peak = np.full(self.shape, np.nan, dtype=np.float32)
        self._sample_rx_gain = np.full(self.shape + (CHUNK_SAMPLES,), 0xFF, dtype=np.uint8)
        self._flags = np.zeros(self.shape, dtype=np.uint32)
        self._sample_rate_hz = np.zeros(self.shape, dtype=np.uint32)
        self._center_freq_hz = np.zeros(self.shape, dtype=np.uint32)
        self._config_generation = np.zeros(self.shape, dtype=np.uint32)
        self._sync_info = np.zeros(self.shape, dtype=np.uint32)
        self._fire_time_ns = np.zeros(self.shape, dtype=np.uint64)
        self._dropped_chunks = np.zeros(self.shape, dtype=np.uint32)
        self._source_chunk_index = np.zeros(self.shape, dtype=np.uint32)
        self._chunk_counter = np.zeros(self.shape, dtype=np.uint32)
        self._capture_id = np.full(self.shape, 0xFFFFFFFF, dtype=np.uint32)
        self._capture_chunk_offset = np.full(self.shape, 0xFFFFFFFF, dtype=np.uint32)
        self._capture_chunk_count = np.zeros(self.shape, dtype=np.uint32)

    _snapshot_shared = ("_words",)
    _missing_values = {"_sample_rx_gain": 255, "_capture_id": 0xFFFFFFFF, "_capture_chunk_offset": 0xFFFFFFFF}

    @property
    def trigger_mode(self) -> str:
        return "signal" if self.signal_board_index is not None else "interval"

    def _signal_board_view(self):
        """Expose only the triggering board to its eight-sensor event assembler."""
        if len(self.board_revisions) == 1:
            return self
        board = self.signal_board_index
        self._decode_pending()
        view = copy(self)
        view._undecoded = []
        view.board_revisions = self.board_revisions[board : board + 1]
        view._shape = (1, *self.shape[1:])
        # Every ndarray on an IQCluster is indexed by (board, row, column).
        for name, value in vars(self).items():
            if isinstance(value, np.ndarray):
                setattr(view, name, value[board : board + 1])
        return view

    def add_message(self, board_index: int, sensor_message: sensor.SensorMessage) -> bool:
        position = self.get_sensor_position(board_index, int(sensor_message.sensor_index))
        payload = sensor_message.payload
        generation = int(getattr(payload, "config_generation", 0))
        # Boards have independent counters. If a local edit splits this
        # sample index, publish only a partial snapshot for this board.
        if self._board_generations.setdefault(board_index, generation) != generation:
            return False
        correct_phase = self._gain_phase_enabled and getattr(payload, "capture_path", "wifi") == "wifi"
        words = getattr(payload, "samples", None)
        if words is None or self._completion[position]:
            # A repeated report is compared with the stored one. Payloads
            # without dump words supply decoded samples themselves.
            self._decode_pending()
            if words is None:
                iq = payload.decode_iq()
                adc_peak = max(np.abs(iq.real).max(), np.abs(iq.imag).max())
                rx_gain = payload.sample_rx_gain()
                if correct_phase and rx_gain.max(initial=0) < RX_GAIN_TABLE_ENTRIES:
                    iq = gain_phase_calibration.apply(iq, rx_gain)
            else:
                decoded = self._decode(np.asarray(words, np.uint32).reshape(1, CHUNK_SAMPLES), np.array([correct_phase]))
                iq, adc_peak, rx_gain = decoded[0][0], decoded[1][0], decoded[2][0]
            if self._completion[position]:
                if np.array_equal(self._iq[position], iq):
                    return False
                raise ClusterCollisionError(
                    f"different IQ data for chunk {self.chunk_index} at {position}, " f"configuration {self._config_generation[position]} / {payload.config_generation}, " f"capture origin {self._fire_time_ns[position]} / {payload.fire_time_ns} ns"
                )
            self._iq[position] = iq
            self._adc_peak[position] = adc_peak
            self._sample_rx_gain[position] = rx_gain
        else:
            with self._decode_lock:
                self._words[position] = words
                self._undecoded.append((position, correct_phase))
        self._flags[position] = int(getattr(payload, "flags", 0))
        self._sample_rate_hz[position] = int(getattr(payload, "sample_rate_hz", 0))
        self._center_freq_hz[position] = int(getattr(payload, "center_freq_hz", 0))
        self._config_generation[position] = generation
        self._sync_info[position] = int(getattr(payload, "sync_info", 0))
        self._fire_time_ns[position] = int(getattr(payload, "fire_time_ns", 0))
        self._dropped_chunks[position] = int(getattr(payload, "dropped_chunks", 0))
        self._source_chunk_index[position] = int(getattr(payload, "source_chunk_index", 0))
        self._chunk_counter[position] = int(payload.chunk_counter)
        self._capture_id[position] = int(getattr(payload, "capture_id", 0xFFFFFFFF))
        self._capture_chunk_offset[position] = int(getattr(payload, "capture_chunk_offset", 0xFFFFFFFF))
        self._capture_chunk_count[position] = int(getattr(payload, "capture_chunk_count", 0))
        self._mark_sensor_position_complete(position)
        return True

    @staticmethod
    def _decode(words, correct_phase):
        """Samples, raw peaks and gain indices of ``(reports, samples)`` dump words."""
        words = words.view(np.int32)
        # I occupies bits 0-9 and Q bits 10-19, both signed. Shifting the sign
        # bit to bit 31 and back extends it.
        components = np.empty((2,) + words.shape, np.int32)
        np.left_shift(words, 22, out=components[0])
        np.left_shift(words, 12, out=components[1])
        np.right_shift(components, 22, out=components)
        adc_peak = np.abs(components).max(axis=(0, 2))
        iq = np.empty(words.shape, np.complex64)
        parts = iq.view(np.float32).reshape(words.shape + (2,))
        parts[..., 0] = components[0]
        # Negate Q to match CSI's baseband orientation.
        np.negative(components[1], out=parts[..., 1], casting="unsafe")
        gains = ((words >> 20) & 0x7F).astype(np.uint8)
        highest = gains.max(axis=1)
        # Samples stamped with the DC-offset servo's shadow slot carry the
        # chunk's prevailing valid index, as in IQChunkPacket.sample_rx_gain.
        for row in np.flatnonzero(highest >= RX_GAIN_TABLE_ENTRIES):
            invalid = gains[row] >= RX_GAIN_TABLE_ENTRIES
            valid = gains[row][~invalid]
            if valid.size:
                gains[row][invalid] = np.bincount(valid).argmax()
                highest[row] = gains[row].max()
        # A chunk whose gain stays outside the phase table is delivered uncorrected.
        correct = correct_phase & (highest < RX_GAIN_TABLE_ENTRIES)
        if correct.all():
            # Chunks usually share one gain, which needs one phasor.
            iq *= _GAIN_PHASOR[highest[0]] if gains.min() == highest.max() else _GAIN_PHASOR[gains]
        elif correct.any():
            iq[correct] *= _GAIN_PHASOR[gains[correct]]
        return iq, adc_peak, gains

    def _decode_pending(self):
        if not self._undecoded:
            return
        # A reader in another thread must not meet a half-written report.
        with self._decode_lock:
            pending, self._undecoded = self._undecoded, []
            if not pending:
                return
            where = tuple(np.array(axis) for axis in zip(*(position for position, _ in pending)))
            iq, adc_peak, gains = self._decode(self._words[where], np.array([correct for _, correct in pending]))
            self._iq[where] = iq
            self._adc_peak[where] = adc_peak
            self._sample_rx_gain[where] = gains

    def snapshot(self, mask, expected) -> "IQCluster":
        self._decode_pending()
        view = super().snapshot(mask, expected)
        view._undecoded = []
        return view

    @property
    def iq(self) -> np.ndarray:
        """Return the ``(board, row, column, sample)`` snapshot (NaN where missing)."""

        self._decode_pending()
        return self._iq

    @property
    def adc_peak(self) -> np.ndarray:
        """Largest absolute raw I/Q component per sensor, before phase correction."""

        self._decode_pending()
        return self._adc_peak

    @property
    def grid_origin_ns(self) -> np.ndarray:
        """Local CPU time of grid sample zero, including measured fire latency.

        The 24-bit grid index is unambiguous within one wrap of a new sync.
        This permits comparing capture starts at different sample rates.
        """
        base = (self._source_chunk_index.astype(np.int64) - self._chunk_counter) & 0xFFFFFF
        offset_ns = np.divide(base * 256e9, self._sample_rate_hz, out=np.zeros(self.shape), where=self._sample_rate_hz != 0)
        return self._fire_time_ns.astype(np.int64) - np.rint(offset_ns).astype(np.int64)

    @property
    def host_timestamp(self) -> float:
        """Return the host wall-clock time the first chunk arrived at."""

        return self._host_timestamp

    @property
    def sample_rx_gain(self) -> np.ndarray:
        """Live gain-table index for every IQ sample."""

        self._decode_pending()
        return self._sample_rx_gain

    @property
    def flags(self) -> np.ndarray:
        """Per-sensor firmware flags for this chunk."""

        return self._flags

    @property
    def sample_rate_hz(self) -> np.ndarray:
        return self._sample_rate_hz

    @property
    def center_freq_hz(self) -> np.ndarray:
        return self._center_freq_hz

    @property
    def config_generation(self) -> np.ndarray:
        return self._config_generation

    @property
    def sync_info(self) -> np.ndarray:
        return self._sync_info

    @property
    def fire_time_ns(self) -> np.ndarray:
        return self._fire_time_ns

    @property
    def dropped_chunks(self) -> np.ndarray:
        """Sensor-side cumulative raw-IQ chunk loss counter."""

        return self._dropped_chunks

    @property
    def source_chunk_index(self) -> np.ndarray:
        """Per-sensor raw grid index (Signal timing/continuity diagnostics)."""

        return self._source_chunk_index

    @property
    def capture_id(self) -> np.ndarray:
        return self._capture_id

    @property
    def capture_chunk_offset(self) -> np.ndarray:
        return self._capture_chunk_offset

    @property
    def capture_chunk_count(self) -> np.ndarray:
        """Total chunks in the Signal event, repeated in every chunk."""

        return self._capture_chunk_count
