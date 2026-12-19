"""Buffered, synchronized low-bandwidth sources over the existing TX scene."""

import math
import secrets
import struct
import threading
import time

import numpy as np

from espargos.calibration import Sensor, CalibrationState
from .control import _rpc, estimated_playback_sample
from .protocol import Command
from .sources import Stream
from espargos.steering import Beamformer, Weights, check_steering, sensor_weights

_PAYLOAD_BYTES = 1024
_BEST_EFFORT = 1
_PACKET_HEADER = struct.Struct("<HH")
_OPEN = struct.Struct("<12I")
_ARM = struct.Struct("<QI8II")
_ARM_PREPARE_SECONDS = 0.05  # IQ_TX_STREAM_ARM_LEAD_SAMPLES at 16 MSa/s
_FORMATS = {"cs8": 1, "single_carrier": 2, "gfsk": 3}


class IQTxStream:
    """One streamed source, weighted independently on every selected antenna.

    Open a live beam with ``beam.open_stream()``. CS8 accepts interleaved signed I8/Q8 bytes,
    an (N, 2) int8 array, or normalized complex samples. Single-carrier mode
    accepts one byte per constellation index and packs indices on the wire.
    Pulse shaping runs on the sensors. An input underrun becomes silence. A
    subsequent write prefills a new session and rejoins the shared symbol grid.

    Use write(..., steering=...) to direct raw I/Q blocks. Keep
    waveforms, RF settings and calibration fixed until close(). Streaming
    currently requires synchronized 16 MSa/s replay and a prepared waveform.
    """

    RATE = 16_000_000
    CAPACITY = 65536

    def __init__(
        self,
        transmitter,
        *,
        mode="cs8",
        sample_rate_hz=16000,
        amplitude=0.1,
        sensors=None,
        steering=None,
        modulation=None,
        packet_gap_us=20000,
        scene=None,
    ):
        self.transmitter = transmitter
        self._lock = threading.RLock()
        self._phase_origin = None
        self.resumptions = 0
        self.previous_missing = 0
        Stream(mode, sample_rate_hz, modulation, packet_gap_us)
        self.packet_gap_us = packet_gap_us
        self.modulation = modulation
        if not math.isfinite(amplitude) or not 0 <= amplitude <= 1:
            raise ValueError("amplitude must lie between 0 and 1")
        check_steering(steering)
        self.mode = mode
        self.steering = steering
        self.sample_rate_hz = int(sample_rate_hz) if mode == "cs8" else modulation.symbol_rate_hz
        self.stride = 2 if mode == "cs8" else 1
        self.capacity = self.CAPACITY * {"cs8": 1, "single_carrier": 8, "gfsk": 8}[mode]
        self.bits = max(1, (len(modulation.constellation) - 1).bit_length()) if mode == "single_carrier" else 16
        self.chunk = 8 * _PAYLOAD_BYTES // self.bits
        self._amplitude = amplitude
        self._block_headers = None
        self._scene = dict(scene or {})
        self._open_session(sensors)

    def _open_session(self, sensors):
        """Set up a fresh sensor FIFO without resetting the stream's clock history."""
        self.closed = self.started = self.finished = False
        self.offset = 0
        self._auto_start = False
        self.session = secrets.randbits(32) or 1
        self.targets = []
        self._reports = self.transmitter.capture
        self._final_states = []
        transmitter = self.transmitter
        steering = self.steering
        table = self.modulation.payload if self.modulation else b""

        transmitter.read()
        transmitter.signals._check_beam_calibration()
        self.sensors = transmitter.signals._sensors(sensors)
        if isinstance(steering, Beamformer):
            states = [CalibrationState.from_tx_status(a.host, transmitter.states[bi]["sensors"][a.index]) for bi, b in enumerate(transmitter.boards) for a in self.sensors if a.host == b.host]
            transmitter.owner.calibrations.require(states, "FT")
        try:
            for bi, board in enumerate(transmitter.boards):
                ids = [a.index for a in self.sensors if a.host == board.host]
                if not ids:
                    continue
                state = transmitter.states[bi]
                for a in ids:
                    sensor = state["sensors"][a]
                    label = f"{board.host}/{a}"
                    if sensor["applied_mode"] != "iq_tx":
                        raise ValueError(f"{label}: sensor mode is {sensor['applied_mode']}. Select IQ TX for this sensor before streaming.")
                    if sensor["applied_sample_rate_hz"] != self.RATE:
                        rate = sensor["applied_sample_rate_hz"] / 1e6
                        raise ValueError(f"{label}: replay is at {rate:g} MSa/s. Set Sample rate to 16 MSa/s on IQ Transmission.")
                    samples = sensor["samples"]
                    if not samples:
                        raise ValueError(f"{label}: no replay waveform is prepared. Prepare the live stream beam on IQ Transmission.")
                    if samples > 2048:
                        raise ValueError(f"{label}: replay length is {samples} samples. Set Samples to 2048 or fewer on IQ Transmission.")
                scene_crc = [0] * 8
                for antenna in self.sensors:
                    if antenna.host != board.host:
                        continue
                    sensor = state["sensors"][antenna.index]
                    identity = (sensor["boot_id"], sensor["crc32"])
                    if self._scene.setdefault(antenna, identity) != identity:
                        raise ValueError(f"{antenna}: stream beam changed since preparation")
                    scene_crc[antenna.index] = identity[1]
                target = (board, ids, tuple(state["sensors"][a]["boot_id"] for a in ids))
                self.targets.append(target)
                payload = _OPEN.pack(
                    _FORMATS[self.mode],
                    self.sample_rate_hz if self.mode == "cs8" else 0,
                    _BEST_EFFORT,
                    len(table),
                    *scene_crc,
                )
                self._send(target, Command.TXSTREAM_OPEN, payload=payload)
            self._wait(
                lambda s: s.get("session") == self.session and s["state"] == "buffering",
                5,
                opening=True,
            )
            if self.mode == "cs8" and self._block_headers is None:
                self._block_steering(self.steering if self.steering is not None else Weights({}))
            for offset in range(0, len(table), _PAYLOAD_BYTES):
                chunk = table[offset : offset + _PAYLOAD_BYTES]
                for target in self.targets:
                    self._send(target, Command.TXSTREAM_TABLE, offset, len(chunk), chunk)
                self._wait(lambda s: s["table_received"] >= offset + len(chunk), 5)
        except BaseException as error:
            self._abort(error)
            raise

    def _send(self, target, command, offset=0, units=0, payload=b""):
        board, ids, _ = target
        mask = sum(1 << a for a in ids)
        digital = self.mode != "cs8"
        bit_rate = self.sample_rate_hz * (self.bits if self.mode == "single_carrier" else 1)
        fast = digital and (self.sample_rate_hz > 1_000_000 or bit_rate > 1_600_000)
        spacing = 0.001 if fast else 0.002
        # Uplink accounts for UART bytes, including framing. A fixed delay per
        # data frame starves playback when the producer writes short blocks.
        if command in (Command.TXSTREAM_DATA, Command.TXSTREAM_WEIGHTED_DATA, Command.TXSTREAM_PACKET):
            spacing = 0
            if digital:
                # The sensor also needs time to expand packed symbols or air bits.
                symbols = _PACKET_HEADER.unpack_from(payload)[0] if command == Command.TXSTREAM_PACKET else units
                spacing = symbols / max(1_100_000, self.sample_rate_hz * 1.1)
        self.transmitter.uplink.send(board, command, mask, self.session, offset, units, payload, byte_rate=280_000 if fast else 220_000, min_spacing=spacing)

    def _states(self, *, opening=False):
        result = []
        for board, ids, boots in self.targets:
            with self._reports.changed:
                deadline = time.monotonic() + 3
                while True:
                    now = time.monotonic()
                    feedback = {a: self._reports.streams.get((board, a)) for a in ids}
                    if all(item and (item[1]["state"] == "closed" or now - item[0] < (1.25 if item[1]["state"] in ("drained", "fault", "starved") else 0.5)) for item in feedback.values()):
                        break
                    if now >= deadline:
                        raise TimeoutError("Sensor stream feedback is stale; uploads stopped")
                    self._reports.changed.wait(min(deadline - now, 0.1))
                states = {a: item[1] for a, item in feedback.items()}
            for a, boot in zip(ids, boots):
                state = states[a]
                if not state["available"] or state["boot_id"] != boot:
                    raise RuntimeError(f"{board.host}/{a}: sensor restarted or streaming status disappeared")
                if not opening and state["session"] != self.session:
                    raise RuntimeError(f"{board.host}/{a}: stream session changed")
                if not opening and state["state"] == "closed":
                    raise RuntimeError(f"{board.host}/{a}: stream closed on sensor")
                if state["session"] == self.session and (state["state"] == "fault" or state["error"]):
                    detail = {0x101: "insufficient sensor memory", 0x107: "stream start or refill deadline missed", 0x10C: "input FIFO underrun"}.get(state["error"], "stream configuration/state error")
                    if state["error"] == 0x106:
                        if self.mode == "cs8":
                            detail = f"Sensor rejected raw I/Q streaming at {self.sample_rate_hz / 1000:g} kSa/s with the prepared waveform."
                            if self.sample_rate_hz > 8000:
                                detail += " To play a cyclic waveform alongside the stream, set Sample rate to 8 kSa/s on IQ Transmit Streaming." " To keep this input rate, set Cyclic beams to 0 on IQ Transmission."
                        else:
                            detail = f"Sensor rejected the {self.mode} stream at {self.sample_rate_hz:g} symbols/s with the prepared waveform."
                    raise RuntimeError(f"{board.host}/{a}: {detail} ({state['error']:#x})")
                result.append(dict(state))
        return result

    def _wait(self, predicate, timeout, *, opening=False):
        self._timeout(timeout)
        deadline = time.monotonic() + timeout
        while True:
            states = self._states(opening=opening)
            if all(map(predicate, states)):
                return states
            if time.monotonic() >= deadline:
                sensor_states = (f"{board.host}/{a}" for board, ids, _ in self.targets for a in ids)
                missing = ", ".join(label for label, state in zip(sensor_states, states) if not predicate(state))
                raise TimeoutError(f"Timed out waiting for sensor stream acknowledgement from {missing}")
            time.sleep(0.02)

    def status(self) -> list[dict]:
        """Return sensor counters, or the last received snapshot after close()."""
        with self._lock:
            if self.closed:
                return [dict(state) for state in self._final_states]
            return self._states()

    def _encode(self, samples):
        if isinstance(samples, (bytes, bytearray, memoryview)):
            data = bytes(samples)
        elif self.mode == "single_carrier":
            a = np.asarray(samples)
            if a.ndim != 1 or not np.all(np.isfinite(a)) or np.any(a < 0) or np.any(a >= len(self.modulation.constellation)) or np.any(a != np.floor(a)):
                raise ValueError("Input must contain valid constellation indices")
            data = a.astype(np.uint8).tobytes()
        else:
            a = np.asarray(samples)
            if a.dtype == np.int8 and a.ndim == 2 and a.shape[1] == 2:
                data = a.tobytes()
            elif a.ndim == 1 and np.iscomplexobj(a):
                if not np.all(np.isfinite(a)) or np.any(abs(a.real) > 1) or np.any(abs(a.imag) > 1):
                    raise ValueError("Complex IQ components must be finite and within [-1, 1]")
                data = (np.column_stack((a.real, a.imag)) * 127).round().astype(np.int8).tobytes()
            else:
                raise ValueError("Use complex samples, an (N, 2) int8 array, or interleaved CS8 bytes")
        if len(data) % self.stride:
            raise ValueError(f"Received {len(data)} bytes of raw I/Q. Each sample needs two bytes, one I and one Q.")
        if self.mode == "single_carrier" and data:
            largest = np.frombuffer(data, dtype=np.uint8).max()
            if largest >= len(self.modulation.constellation):
                raise ValueError(f"Symbol index {largest} is outside the configured constellation. Use indices from 0 to {len(self.modulation.constellation) - 1}.")
        return data

    def _block_steering(self, direction):
        if self.mode != "cs8":
            raise ValueError("Block steering needs a raw I/Q stream")
        check_steering(direction, optional=False)
        tx = self.transmitter
        if isinstance(direction, Beamformer):
            states = [CalibrationState.from_tx_status(b.host, tx.states[tx.boards.index(b)]["sensors"][a]) for b, ids, _ in self.targets for a in ids]
            tx.owner.calibrations.require(states, "FT")
        headers = {}
        members = [(board, a) for board, ids, _ in self.targets for a in sorted(ids)]
        signal = getattr(self, "signal", None)
        if signal is not None:
            # A beamformer's per-sensor inputs, such as a covariance, are in the order of the signal's sensors.
            order = {a: i for i, a in enumerate(signal.sensors)}
            members.sort(key=lambda member: order.get(Sensor(member[0].host, member[1]), len(order)))
        sensors = [Sensor(board.host, a) for board, a in members]
        array = frequencies = None
        others = []
        if isinstance(direction, Beamformer):
            array = tx.signals._array(sensors)
            frequencies = np.array([tx.states[tx.boards.index(board)]["sensors"][a]["frequency_hz"] for board, a in members], dtype=float)
            others = tx.signals._other_targets(getattr(self, "signal", None), sensors)
        weights = sensor_weights(direction, sensors, array, frequencies, others)
        for board, ids, _ in self.targets:
            data = bytearray(struct.pack("<I", round(self._amplitude * 32767)))
            for a in sorted(ids):
                weight = weights[Sensor(board.host, a)]
                if not math.isfinite(abs(weight)) or abs(weight) > 1.000000000001:
                    raise ValueError("Block steering coefficients must have magnitude at most one")
                data.extend(struct.pack("<hh", int(weight.real * 32767), int(weight.imag * 32767)))
            headers[board] = bytes(data)
        self.chunk = (_PAYLOAD_BYTES - max(map(len, headers.values()))) // 2
        self._block_headers = headers

    def write(self, samples, *, steering=None, timeout=10) -> int:
        """Send samples/indices subject to the slowest sensor's FIFO credit.

        Each raw I/Q write may select a direction or retain the previous one.
        Return after transport submission, not delivery acknowledgement. UDP
        losses become zero-valued source units without retransmission.
        Before start(), prefill at least 1024 IQ samples or four indices.
        After an underrun, new writes buffer a replacement session. Old packets
        are discarded. Resumption is scheduled on a common symbol boundary.
        """
        if self.mode == "gfsk":
            raise ValueError("Use write_packet() for complete GFSK air packets")
        with self._lock:
            if self.closed or self.finished:
                raise RuntimeError("Stream is closed or already finished")
            data = self._encode(samples)
            count = len(data) // self.stride
            if not count:
                return 0
            self._timeout(timeout)
            if steering is not None:
                self._block_steering(steering)
            if self.started and any(s["state"] == "starved" for s in self._states()):
                self._recover()
            end = self.offset + count
            if end > 0x7FFFFFFF:
                raise ValueError("Stream exceeds the protocol's sample counter range")
            try:
                if not self.started and not self._auto_start and end > min(s["capacity"] for s in self._states()):
                    raise ValueError("Prefill exceeds FIFO capacity; start before writing more")
                self._write_data(data, end, timeout)
                return count
            except BaseException as error:
                self._abort(error)
                raise

    def write_packet(self, packet, *, bit_count=None, gap_us=20000, timeout=10) -> int:
        """Submit one complete packet of LSB-first air bits, followed by silence.

        Preamble, access address, whitening and CRC belong to the caller.
        One datagram carries the complete RF packet. Loss yields silence.
        No retransmission or fragmentation is performed.
        """
        if self.mode != "gfsk":
            raise ValueError("Packet writes require GFSK mode")
        data = bytes(packet)
        bits = len(data) * 8 if bit_count is None else bit_count
        if not isinstance(bits, int) or not 0 <= bits <= 8 * (_PAYLOAD_BYTES - _PACKET_HEADER.size) or len(data) != (bits + 7) // 8:
            raise ValueError("Use at most 8160 complete air bits per packet")
        if not math.isfinite(gap_us) or gap_us < 0:
            raise ValueError("Packet gap must be finite and nonnegative")
        units = bits + round(gap_us * self.sample_rate_hz / 1e6)
        if not units or units > self.CAPACITY:
            raise ValueError("Packet plus gap must fit 65536 symbol ticks")
        self._timeout(timeout)
        with self._lock:
            if self.closed or self.finished:
                raise RuntimeError("Stream is closed or finished")
            try:
                deadline = time.monotonic() + timeout
                while True:
                    states = self._states()
                    if self.started and any(s["state"] == "starved" for s in states):
                        self._recover()
                        continue
                    consumed = min(s["consumed"] for s in states)
                    capacity = min(s["capacity"] for s in states)
                    if self.offset + units - consumed <= capacity:
                        break
                    if not self.started:
                        raise ValueError("Prefill exceeds FIFO capacity; start before writing more")
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Packet write timed out waiting for FIFO credit")
                    time.sleep(0.002)
                if self.offset + units > 0x7FFFFFFF:
                    raise ValueError("Stream exceeds the symbol counter range")
                payload = _PACKET_HEADER.pack(bits, 0) + data
                for target in self.targets:
                    self._send(target, Command.TXSTREAM_PACKET, self.offset, units, payload)
                self.offset += units
                if self._auto_start and self.offset >= self.capacity // 2:
                    self.start()
            except BaseException as error:
                self._abort(error)
                raise
        return bits

    def _write_data(self, data, end, timeout):
        deadline = time.monotonic() + timeout
        begin = sent = self.offset
        while sent < end:
            states = self._states()
            if self.started and any(s["state"] == "starved" for s in states):
                self._recover()
                data = data[(sent - begin) * self.stride :]
                begin = sent = self.offset
                end = begin + len(data) // self.stride
                deadline = max(deadline, time.monotonic() + 0.1)
                continue
            consumed = min(s["consumed"] for s in states)
            capacity = min(s["capacity"] for s in states)
            prefill = min(capacity, max(1024 if self.mode == "cs8" else 4, math.ceil(self.sample_rate_hz * 0.1)))
            limit = min(end, consumed + capacity, sent + 8 * self.chunk)
            if self._auto_start:
                limit = min(limit, prefill)
                if sent >= prefill:
                    self.offset = sent
                    self.start()
                    continue
            # Do not fragment bulk writes whenever a small credit update
            # arrives. Wait for one full payload unless this is the write's
            # final/live fragment or a recovery prefill boundary.
            if limit < end and not self._auto_start:
                limit = sent + (limit - sent) // self.chunk * self.chunk
            if time.monotonic() >= deadline:
                raise TimeoutError("Stream write timed out waiting for FIFO credit")
            if sent < limit:
                self._send_data(data, begin, sent, limit)
                sent = limit
            else:
                time.sleep(0.005)
        self.offset = end
        if self._auto_start and end >= prefill:
            self.start()

    def _send_data(self, data, begin, offset, end):
        while offset < end:
            units = min(self.chunk, end - offset)
            payload = data[(offset - begin) * self.stride : (offset - begin + units) * self.stride]
            if self.mode == "single_carrier":
                indices = np.frombuffer(payload, dtype=np.uint8)
                bits = indices if self.bits == 1 else ((indices[:, None] >> np.arange(self.bits, dtype=np.uint8)) & 1).reshape(-1)
                payload = np.packbits(bits, bitorder="little").tobytes()
            for target in self.targets:
                if self._block_headers is None:
                    self._send(target, Command.TXSTREAM_DATA, offset, units, payload)
                else:
                    self._send(target, Command.TXSTREAM_WEIGHTED_DATA, offset, units, self._block_headers[target[0]] + payload)
            offset += units

    def _recover(self):
        """Discard stale packets and rejoin the original symbol grid together.

        CLOSE keeps cyclic replay running. OPEN resets only the source FIFO.
        ARM is sent after every sensor acknowledges the replacement prefill.
        """
        missing = max((s["missing"] for s in self._states()), default=0)
        self.close()
        self._open_session(self.sensors)
        self.resumptions += 1
        self.previous_missing += missing
        self._auto_start = True

    def start(self, *, lead_time=0.5) -> int:
        """Arm a common future source origin on the calibrated replay grid.

        Unmute the prepared scene first. The reader joins the streaming ring
        without restarting, preserving the stored scene's calibration.
        """
        with self._lock:
            if self.closed or self.started:
                raise RuntimeError("Stream is closed or already started")
            if not math.isfinite(lead_time) or lead_time < 0.1:
                raise ValueError("lead_time must be finite and at least 0.1 seconds")
            if self.offset < (1024 if self.mode == "cs8" else 4) and not (self.finished and self.offset):
                raise ValueError("Prefill at least 1024 IQ samples or four constellation indices")
            # Prepare only after the complete prefill has crossed UART. Table
            # construction can occupy the replay owner long enough to overflow
            # UART RX if it starts while a large prefill is still in flight.
            self._wait(lambda s: s["accepted"] >= self.offset, 3)
            plans, sequences, positions = [], set(), []
            for target in self.targets:
                board, ids, _ = target
                read_started = time.monotonic()
                state = _rpc(board, "iq/tx")
                self.transmitter.states[self.transmitter.boards.index(board)] = state
                if state["muted"]:
                    raise ValueError("Unmute the prepared TX scene before starting its stream")
                sensor_states = state["sensors"]
                for a in ids:
                    if not sensor_states[a]["enabled"]:
                        raise ValueError(f"{board.host}/{a}: TX replay is stopped. Start playback on IQ Transmission and retry.")
                    if not sensor_states[a]["sync_seq"]:
                        raise ValueError(f"{board.host}/{a}: sensor timing is unsynchronized. Run Calibrate array before streaming.")
                    sequences.add(sensor_states[a]["sync_seq"])
                    positions.append((estimated_playback_sample(sensor_states[a]), read_started))
                plans.append((target, [s["epoch"] for s in sensor_states]))
            self.transmitter.signals._check_beam_calibration()
            if isinstance(self.steering, Beamformer):
                states = [CalibrationState.from_tx_status(a.host, self.transmitter.states[bi]["sensors"][a.index]) for bi, b in enumerate(self.transmitter.boards) for a in self.sensors if a.host == b.host]
                self.transmitter.owner.calibrations.require(states, "FT")
            if len(sequences) != 1:
                raise ValueError("Selected sensors do not share a synchronization sequence. Calibrate the selected arrays together and retry.")
            # Each sensor needs 50 ms after ARM arrives to prepare its banks.
            # Leave the requested delivery time in addition to that interval.
            now = time.monotonic()
            self.start_sample = max(position + math.ceil((now - read_started + lead_time + _ARM_PREPARE_SECONDS) * self.RATE) for position, read_started in positions)
            self.start_phase_q8 = 0
            period = round(4096000000 / self.sample_rate_hz)
            if self._phase_origin is not None:
                symbol = max(0, (self.start_sample * 256 - self._phase_origin + period - 1) // period)
                origin = self._phase_origin + symbol * period
                self.start_sample = (origin + 255) // 256
                self.start_phase_q8 = self.start_sample * 256 - origin
            else:
                # Make source sample zero a valid live steering boundary.
                self.start_sample = (self.start_sample + 31) & ~31
                self._phase_origin = self.start_sample * 256
            if self.start_sample >= 2**53:
                raise ValueError("Scheduled start exceeds the sample-clock range")
            try:
                sequence = next(iter(sequences))

                def arm(target, epochs):
                    self._send(target, Command.TXSTREAM_ARM, payload=_ARM.pack(self.start_sample, sequence, *epochs, self.start_phase_q8))

                if len(plans) == 1:
                    arm(*plans[0])
                else:
                    # Independent controllers arm concurrently. Join every
                    # request before aborting, so a late ARM cannot race CLOSE.
                    by_board = {target[0]: (target, epochs) for target, epochs in plans}
                    self.transmitter._parallel(lambda _, board: arm(*by_board[board]) if board in by_board else None)
                self._wait(lambda s: s["state"] in ("running", "drained", "starved"), lead_time + 1)
            except BaseException as error:
                self._abort(error)
                raise
            self.started = True
            self._auto_start = False
            return self.start_sample

    def finish(self) -> None:
        """Mark the exact source end. Subsequent output is silence plus static beams."""
        with self._lock:
            if self.closed:
                raise RuntimeError("Stream is closed")
            try:
                # Queue after the final DATA on the same transport. Waiting for
                # all sensor snapshots can exhaust the FIFO at high rates.
                for target in self.targets:
                    self._send(target, Command.TXSTREAM_FINISH, self.offset)
                self._wait(lambda s: s["end"] == self.offset, 5)
                self.finished = True
                if self._auto_start:
                    self.start()
            except BaseException as error:
                self._abort(error)
                raise

    def play(self) -> list[dict]:
        """Play a buffered finite stream and wait for its final sample on every sensor."""
        with self._lock:
            if not self.offset:
                raise ValueError("Write some samples before play()")
            if not self.finished:
                self.finish()
            if not self.started:
                self.start()
            return self.wait(timeout=self.offset / self.sample_rate_hz + 10)

    def wait(self, *, timeout=10) -> list[dict]:
        """Wait until a finished stream has drained, retaining the static scene."""
        with self._lock:
            if not self.started or not self.finished:
                raise RuntimeError("Start and finish the stream before waiting for its end")
            return self._wait(lambda s: s["state"] == "drained", timeout)

    @staticmethod
    def _timeout(timeout):
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be finite and positive")

    def _abort(self, error):
        try:
            self.close()
        except Exception as shutdown_error:
            error.add_note(f"Stream shutdown also failed: {shutdown_error}")

    def close(self) -> None:
        """Stop the source and restore cyclic replay, waiting for sensor ACKs.

        If acknowledgement fails, mute the board as a fallback and report the
        failure. A partial write can never be reused for different sample data.
        After a replay fault, RF remains stopped until explicitly restarted.
        Recalibrate coherent beams before resuming them.
        """
        with self._lock:
            if self.closed:
                return
            errors = []
            for target in self.targets:
                board, ids, boots = target
                try:
                    reports = self._reports
                    with reports.changed:
                        before = [reports.stream_clock.latest.get((board, a)) for a in ids]
                    self._send(target, Command.TXSTREAM_CLOSE)

                    def stopped():
                        for a, boot, previous in zip(ids, boots, before):
                            current = reports.stream_clock.latest.get((board, a))
                            if current is None or current is previous:
                                return False
                            if current.boot_id == boot and current.stream_session == self.session:
                                return False
                        return True

                    with reports.changed:
                        if not reports.changed.wait_for(stopped, timeout=5):
                            raise TimeoutError("Sensor did not acknowledge stream closure")
                        for a in ids:
                            item = reports.streams.get((board, a))
                            if item is not None and item[1]["state"] == "closed":
                                self._final_states.append(dict(item[1]))
                except Exception as error:
                    errors.append(error)
                    try:
                        _rpc(board, "iq/tx", {"muted": True})
                    except Exception as mute_error:
                        error.add_note(f"Fallback mute also failed: {mute_error}")
            self.closed = True
            if errors:
                raise RuntimeError("Could not confirm every sensor stream stopped; requested fallback mute") from errors[0]

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        try:
            self.close()
        except Exception as error:
            if exc is None:
                raise
            exc.add_note(f"Stream shutdown also failed: {error}")
