"""Prepared and interactive steering of configured IQ TX beams on the DAC clock."""

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from itertools import chain
from numbers import Integral
import math

import numpy as np
import secrets
import struct
import time
import zlib

from espargos.calibration import Sensor, CalibrationState
from espargos.board import EspargosHTTPStatusError
from .protocol import Command, HEADER, MAGIC, VERSION
from .control import _rpc, _wait, estimated_playback_sample
from espargos.steering import Beamformer, check_steering, sensor_weights
from .sources import Stream

_ASAP = 2**64 - 1
_MAX_SAMPLE = 2**53
_MAX_ROWS = 16384
_UPLOAD = struct.Struct("<III")
_START = struct.Struct("<QIII")
_TARGET = struct.Struct("<III")
_PAIR = struct.Struct("<hh")
_FRAME_BYTES = 1024


def _id():
    return secrets.randbelow(0xFFFFFFFF) + 1


def _integer(value, name):
    if isinstance(value, bool) or not isinstance(value, Integral):
        raise ValueError(f"{name} must be an integer")
    return int(value)


def _control(board, command, mask, session, offset=0, units=0, payload=b""):
    frame = HEADER.pack(MAGIC, VERSION, command, mask, 0, session, offset, units)
    # A repeated chunk, arm or cancellation has the same identity and contents.
    frame += payload
    for attempt in range(2):
        try:
            return board.api.steering(frame)
        except (ConnectionError, TimeoutError, EspargosHTTPStatusError) as exc:
            if attempt or isinstance(exc, EspargosHTTPStatusError) and exc.status != 503:
                raise


def _mask(ids):
    return sum(1 << a for a in ids)


@dataclass(frozen=True)
class _Beam:
    signal: object
    slot: int
    frequency: int


class _Scene:
    """Resolve beam slots per sensor, including boards with different antenna assignments."""

    def __init__(self, tx, signals, cached_states=None):
        if tx.closed or tx.signals._editing:
            raise RuntimeError("Rapid steering requires a prepared transmitter")
        if not isinstance(signals, Mapping) or not signals:
            raise ValueError("Select at least one configured TX signal")
        if any(signal is tx.stream for signal in signals):
            raise ValueError("Only cyclic beams support rapid steering commands. Use write(..., steering=...) for raw I/Q.")
        if any(signal not in tx.signals for signal in signals):
            raise ValueError("Select a configured cyclic beam")
        hosts = {a.host for signal in signals for a in signal.sensors}
        self.tx = tx
        self.calibration = tx.owner.calibrations.version
        self.beams = {}
        self.states = {}
        self.generations = {}
        self.signal_states = defaultdict(list)
        self.calibrated = set()
        boards = [b for b in tx.boards if b.host in hosts]
        for board in boards:
            if board.api_version < (6, 2):
                raise ValueError(f"{board.host}: rapid steering requires controller API 6.2 or newer")
        cache = {} if cached_states is None else cached_states
        missing = [b for b in boards if b not in cache]
        cache.update(zip(missing, tx._parallel(lambda _, b: _rpc(b, "iq/tx"), boards=missing)))
        for board in boards:
            self.states[board] = state = cache[board]
            by_sensor = defaultdict(list)
            for signal in signals:
                for antenna in signal.sensors:
                    if antenna.host != board.host:
                        continue
                    a = antenna.index
                    sensor = state["sensors"][a]
                    if not sensor.get("enabled") or not sensor.get("applied_generation"):
                        raise ValueError(f"{antenna}: prepare a waveform in IQ TX mode first")
                    slot = tx.signals._assigned_to(antenna).index(signal)
                    member = _Beam(signal, slot, sensor["frequency_hz"])
                    by_sensor[a].append(member)
                    self.signal_states[signal].append((board, antenna, sensor, member))
                    self.generations[board, a] = sensor["boot_id"], sensor["applied_generation"]
            self.beams[board] = {a: sorted(members, key=lambda b: b.slot) for a, members in sorted(by_sensor.items())}

    def validate(self, changes):
        for signal, value in changes.items():
            if signal not in self.signal_states:
                raise ValueError("Map configured beams to a beamformer or Weights")
            check_steering(value, optional=False)
            if isinstance(value, Beamformer) and signal not in self.calibrated:
                states = [CalibrationState.from_tx_status(b.host, s) for b, _, s, _ in self.signal_states[signal]]
                self.tx.owner.calibrations.require(states, "FT")
                self.calibrated.add(signal)
        if not changes:
            raise ValueError("Select at least one steering change")

    def weights(self, signal, steering, changes):
        """Weights of all sensors of one signal for a new steering, ``{Sensor: complex}``."""
        members = self.signal_states[signal]
        # A beamformer's per-sensor inputs, such as a covariance, are in the order of the signal's sensors.
        frequency = {antenna: m.frequency for _, antenna, _, m in members}
        sensors = [a for a in signal.sensors if a in frequency]
        if not isinstance(steering, Beamformer):
            return sensor_weights(steering, sensors, None, None)
        frequencies = np.array([frequency[a] for a in sensors], dtype=float)
        return sensor_weights(steering, sensors, self.tx.signals._array(sensors), frequencies, self.tx.signals._other_targets(signal, sensors, changes))

    @staticmethod
    def pack_weight(member, antenna, weight):
        weight = member.signal.amplitude * weight
        if not math.isfinite(abs(weight)) or abs(weight) > 1.000001:
            raise ValueError(f"{antenna}: steering exceeds the complex weight range")
        return _PAIR.pack(int(weight.real * 32767), int(weight.imag * 32767))

    def targets(self, states, *, synchronized=True):
        live = self.tx._stream
        live_antennas = set(live.sensors) if live and not live.closed else set()
        targets = {}
        grids = {}
        for signal, sensor_states in self.signal_states.items():
            for board, antenna, prepared, _ in sensor_states:
                a = antenna.index
                sensor = states[board]["sensors"][a]
                if (sensor.get("boot_id"), sensor.get("applied_generation")) != self.generations[board, a] or sensor["frequency_hz"] != prepared["frequency_hz"]:
                    raise RuntimeError(f"{antenna}: waveform scene changed")
                session = live.session if antenna in live_antennas else 0
                if session and not live.started:
                    raise RuntimeError("Live stream has not started playback")
                if not sensor["enabled"] or not sensor["sync_seq"]:
                    raise RuntimeError(f"{antenna}: playback clock is unavailable")
                targets[board, a] = (sensor["epoch"], sensor["applied_generation"], session)
                grids[board, a] = sensor["sync_seq"], sensor["applied_sample_rate_hz"]
        if synchronized and len(self.beams) > 1:
            sensors = [antenna for sensor_states in self.signal_states.values() for _, antenna, _, _ in sensor_states]
            self.tx.owner.master_for(self.tx.owner._selected_clock(sensors))
        if synchronized and len(set(grids.values())) != 1:
            raise ValueError("Steering participants require one calibrated sample grid")
        return targets, grids


class SteeringProgram:
    """A sensor-resident table. Rows give a positive DAC dwell and a mapping of beams to directions."""

    def __init__(self, tx, steps):
        rows = iter(steps)
        try:
            dwell, first = next(rows)
        except StopIteration:
            raise ValueError("A steering table needs at least one row") from None
        self._scene = scene = _Scene(tx, first)
        self.id = _id()
        self.rows = 0
        self.period_samples = 0
        self._dwell_bits = 0
        tables = {(b, a): bytearray() for b in scene.beams for a in scene.beams[b]}
        # Compile each changed beam just once per participating antenna. Carry forward
        # omitted values so every row, including row zero on a wrap, is self-contained.
        packed = {key: {} for key in tables}
        current = {}
        for dwell, changes in chain(((dwell, first),), rows):
            dwell = _integer(dwell, "dwell_samples")
            if self.rows >= _MAX_ROWS or not 1 <= dwell < 2**32:
                raise ValueError(f"Use at most {_MAX_ROWS} rows and positive 32-bit dwell times")
            if not isinstance(changes, Mapping):
                raise TypeError("Steering changes must map signals to directions")
            if changes:
                scene.validate(changes)
            self._dwell_bits |= dwell
            self.period_samples += dwell
            self.rows += 1
            prefix = struct.pack("<I", dwell)
            current.update(changes)
            for signal, direction in changes.items():
                weights = scene.weights(signal, direction, current)
                for board, antenna, _, member in scene.signal_states[signal]:
                    a = antenna.index
                    packed[board, a][member.slot] = scene.pack_weight(member, antenna, weights[antenna])
            for (board, a), data in tables.items():
                data.extend(prefix)
                for member in scene.beams[board][a]:
                    data.extend(packed[board, a][member.slot])

        def upload(_, board):
            groups = defaultdict(list)
            for a, beams in scene.beams[board].items():
                data = bytes(tables[board, a])
                groups[scene.generations[board, a][1], _mask(m.slot for m in beams), data].append(a)
            for (generation, mask, data), sensors in groups.items():
                self._upload_table(board, sensors, generation, mask, data)

        tx._parallel(upload, boards=scene.beams)

    def _upload_table(self, board, sensors, generation, mask, data):
        stride = len(data) // self.rows
        chunk_rows = (_FRAME_BYTES - _UPLOAD.size) // stride
        header = _UPLOAD.pack(self.rows, zlib.crc32(data), generation)
        targets = _mask(sensors)

        def progress(state):
            return [state["sensors"][a] for a in sensors]

        def ready(state):
            return all(s["steer_program"] == self.id and s["steer_stored_rows"] == self.rows and not s["steer_program_error"] for s in progress(state))

        first = 0
        for attempt in range(2):
            for row in range(first, self.rows, chunk_rows):
                payload = header + data[row * stride : (row + chunk_rows) * stride]
                _control(board, Command.STEER_UPLOAD, targets, self.id, row, mask, payload)
            try:
                _wait(board, ready, 3 if attempt else 1)
                return
            except TimeoutError:
                sensor_states = progress(_rpc(board, "iq/tx"))
                if attempt:
                    details = ", ".join(f"{a}: {s['steer_stored_rows']}/{self.rows}, error {s['steer_program_error']:#x}" for a, s in zip(sensors, sensor_states))
                    raise TimeoutError(f"{board.host}: steering table was not acknowledged ({details})") from None
                # A controller write acknowledges forwarding. If a sensor missed a
                # UART chunk, resume at its cursor using the original chunk boundaries.
                first = min(s["steer_stored_rows"] if s["steer_program"] == self.id else 0 for s in sensor_states)
                first = min(first // chunk_rows, (self.rows - 1) // chunk_rows) * chunk_rows

    def start(self, *, at_sample=None, passes=1) -> "SteeringRun":
        """Start on a shared DAC sample. passes=None repeats until stop()."""
        with self._scene.tx.owner._lock:
            return SteeringRun(self, at_sample, passes)


class SteeringRun:
    def __init__(self, program, sample, passes):
        self.program = program
        scene = program._scene
        tx = scene.tx
        if tx.closed or tx.signals._editing:
            raise RuntimeError("Transmitter is unavailable")
        if passes is not None:
            passes = _integer(passes, "passes")
            if not 1 <= passes < 2**32:
                raise ValueError("passes must be positive or None for continuous playback")
        self.passes = passes
        began = time.monotonic()
        states = dict(zip(scene.beams, tx._parallel(lambda _, b: _rpc(b, "iq/tx"), boards=scene.beams)))
        targets, grids = scene.targets(states)
        for signal in scene.calibrated:
            scene.tx.owner.calibrations.require([CalibrationState.from_tx_status(b.host, states[b]["sensors"][a.index]) for b, a, _, _ in scene.signal_states[signal]], "FT")
        self._targets = targets
        sync, rate = next(iter(grids.values()))
        live = any(session for _, _, session in targets.values())
        now = max(estimated_playback_sample(states[b]["sensors"][a]) for b, a in targets)
        if sample is None:
            lead = math.ceil(rate * (0.5 + time.monotonic() - began))
            sample = (now + lead + 31) & ~31
        else:
            sample = _integer(sample, "at_sample")
        if not now < sample < _MAX_SAMPLE or (passes and sample + program.period_samples * passes >= _MAX_SAMPLE):
            raise ValueError("Choose a future DAC sample within the playback clock range")
        if live and (sample | program._dwell_bits) & 31:
            raise ValueError("Live start and dwell times must be multiples of 32 DAC samples")
        self.id = _id()
        start_time = time.monotonic() + (sample - now) / rate
        self._ends_at = start_time + program.period_samples * passes / rate if passes else None
        self.start_sample = sample
        self.closed = False
        self.finished = False
        self._armed = False

        def arm(_, board):
            sensors = scene.beams[board]
            data = _START.pack(sample, program.id, passes or 0, sync)
            data += b"".join(_TARGET.pack(*targets[board, a]) for a in sensors)
            for attempt in range(2):
                # A controller can acknowledge forwarding even if a sensor
                # missed the frame. Repeat the same arm only before its start.
                if not attempt or time.monotonic() < start_time:
                    _control(board, Command.STEER_START, _mask(sensors), self.id, payload=data)
                try:
                    _wait(board, lambda state: self._check(board, state, False), 3 if attempt else 0.15)
                    return
                except TimeoutError:
                    if attempt:
                        raise

        # Some sensors can retire their old sender even if another board
        # rejects this arm. Allocate fresh interactive owners on either outcome.
        if tx._steering_uplink is not None:
            tx._steering_uplink.release(targets)
        try:
            tx._parallel(arm, boards=scene.beams)
        except BaseException as exc:
            try:
                self.stop()
            except Exception as cleanup:
                exc.add_note(f"Could not confirm cancellation: {cleanup}")
            raise
        self._armed = True
        # Each sensor can own only one run. Starting a new pass must also
        # release the old Python handle when the caller never waited on it.
        tx._steering_runs.update(dict.fromkeys(targets, self))

    def _forget(self):
        tx = self.program._scene.tx
        with tx.owner._lock:
            for key in self._targets:
                if tx._steering_runs.get(key) is self:
                    del tx._steering_runs[key]

    def _check(self, board, state, finished, owned_only=False):
        scene = self.program._scene
        complete = True
        for a in scene.beams[board]:
            s = state["sensors"][a]
            epoch, generation, _ = self._targets[board, a]
            if (s.get("boot_id"), s.get("applied_generation"), s.get("epoch")) != (scene.generations[board, a][0], generation, epoch):
                raise RuntimeError(f"{board.host} antenna {a}: steering scene changed")
            if s["steer_finished"] == self.id:
                continue
            if s.get("steer_rejected_owner") == self.id:
                raise RuntimeError(f"{board.host} antenna {a}: steering request rejected ({s['steer_rejected_error']:#x})")
            if s.get("steer_cancelled") == self.id:
                raise RuntimeError(f"{board.host} antenna {a}: steering run cancelled")
            if s["steer_id"] == self.id and s["steer_error"]:
                if state.get("muted"):
                    raise RuntimeError(f"{board.host}: IQ transmission was muted and steering stopped.")
                raise RuntimeError(f"{board.host} antenna {a}: steering error {s['steer_error']:#x}")
            if self._armed and s["steer_id"] != self.id:
                if owned_only and scene.tx._steering_runs.get((board, a)) is not self:
                    continue  # a newer run took this sensor over and answers for it
                raise RuntimeError(f"{board.host} antenna {a}: steering run superseded")
            complete &= s["steer_id"] == self.id and not finished
        return complete

    def check(self) -> None:
        """Check each sensor once for playback errors without waiting for completion."""
        if self.closed:
            raise RuntimeError("Steering run is closed")
        if not self.finished:
            scene = self.program._scene
            scene.tx._parallel(lambda _, b: self._check(b, _rpc(b, "iq/tx"), False), boards=scene.beams)

    def require_finished(self) -> None:
        if self.passes is None or time.monotonic() < self._ends_at:
            raise ValueError("Stop the active sweep before changing its beams")
        self.wait(_owned_only=True)

    def wait(self, timeout=None, *, _owned_only=False) -> None:
        """Wait through the final dwell. A finite table supplies its own default timeout."""
        if timeout is None:
            if self._ends_at is None:
                raise ValueError("Use stop() or supply a timeout for continuous playback")
            timeout = max(0, self._ends_at - time.monotonic()) + 3
        if not math.isfinite(timeout) or timeout < 0:
            raise ValueError("timeout must be finite and nonnegative")
        if self.closed:
            raise RuntimeError("Steering run is closed")
        if self.finished:
            return
        scene = self.program._scene
        # Long autonomous scans need occasional health reads. Short runs and
        # explicit short timeouts still receive a prompt completion receipt.
        remaining = timeout if self._ends_at is None else min(timeout, self._ends_at - time.monotonic())
        interval = max(0.03, min(1.0, remaining / 20))
        scene.tx._parallel(lambda _, b: _wait(b, lambda s: self._check(b, s, True, _owned_only), timeout, poll_interval=interval), boards=scene.beams)
        self.finished = True
        self._forget()

    def stop(self) -> None:
        """Hold the last applied state and retain the table for reuse."""
        if self.closed or self.finished:
            return
        scene = self.program._scene

        def cancel(_, board):
            sensors = scene.beams[board]
            _control(board, Command.STEER_CANCEL, _mask(sensors), self.id)
            _wait(board, lambda s: all(s["sensors"][a]["steer_cancelled"] == self.id or s["sensors"][a]["boot_id"] != scene.generations[board, a][0] for a in sensors), 3)

        scene.tx._parallel(cancel, boards=scene.beams)
        self._forget()
        self.closed = True

    close = stop


class SteeringUpdate:
    """Receipt for one streamed update. Waiting is optional and never delays sending."""

    def __init__(self, scene, receipts):
        self._scene = scene
        self._receipts = receipts

    def wait(self, timeout=3) -> None:
        if not math.isfinite(timeout) or timeout < 0:
            raise ValueError("timeout must be finite and nonnegative")
        scene = self._scene

        def wait(_, board):
            def applied(state):
                complete = True
                for a in scene.beams[board]:
                    s = state["sensors"][a]
                    if s["boot_id"] != scene.generations[board, a][0]:
                        raise RuntimeError(f"{board.host} antenna {a} restarted")
                    owner, expected = self._receipts[board, a]
                    if s.get("steer_rejected_owner") == owner and s["steer_rejected_ordinal"] == expected:
                        raise RuntimeError(f"{board.host} antenna {a}: steering update rejected ({s['steer_rejected_error']:#x})")
                    if s["steer_id"] == owner and s["steer_error"]:
                        raise RuntimeError(f"{board.host} antenna {a}: steering error {s['steer_error']:#x}")
                    if s["steer_last_owner"] != owner:
                        complete = False
                        continue
                    if s["steer_last_ordinal"] > expected:
                        raise RuntimeError(f"{board.host} antenna {a}: a later steering update has already applied")
                    complete &= s["steer_last_ordinal"] == expected
                return complete

            scene.tx.capture.wait(board, applied, timeout, sensors=tuple(scene.beams[board]))

        scene.tx._parallel(wait, boards=scene.beams)


class SteeringUplink:
    """Cache the scene lookup between interactive updates. Send one frame per common beam mask."""

    def __init__(self):
        self.owner = _id()
        self.receipts = {}
        self.identities = {}
        self.scene = None
        self.states = {}

    def refresh(self, boards, states):
        self.states = dict(zip(boards, states))
        self.scene = None

    def release(self, targets):
        # Only participating sensors retired their previous interactive owner.
        self.owner = _id()
        for key in targets:
            self.receipts.pop(key, None)

    def send(self, tx, changes, sample):
        if sample is not None:
            sample = _integer(sample, "at_sample")
            if not 0 <= sample < _MAX_SAMPLE:
                raise ValueError("at_sample must be a nonnegative DAC sample")
        if not isinstance(changes, Mapping) or not changes:
            raise ValueError("Map one or more configured signals to directions")
        if self.scene is not None and self.scene.calibration != tx.owner.calibrations.version:
            self.states.clear()
            self.scene = None
        if self.scene is None or self.scene.signal_states.keys() != changes.keys():
            self.scene = _Scene(tx, changes, self.states)
        scene = self.scene
        scene.validate(changes)
        # Reject the entire command before addressing any of its boards.
        for run in set(tx._steering_runs.values()):
            if scene.signal_states.keys() & run.program._scene.signal_states.keys():
                run.require_finished()
        targets, grids = scene.targets(scene.states, synchronized=sample is not None)
        if sample is not None and sample % 32 and any(t[2] for t in targets.values()):
            raise ValueError("Live steering must use the 32-sample DAC grid")
        # Closing or recovering a live stream retires the owning sender on
        # its sensors. Other boards can keep pending timed updates.
        identities = {key: (scene.generations[key][0], *target) for key, target in targets.items()}
        changed = [key for key, identity in identities.items() if key in self.identities and self.identities[key] != identity]
        if changed:
            self.release(changed)
        self.identities.update(identities)
        receipts = {}
        packets = {}
        weights = {signal: scene.weights(signal, value, changes) for signal, value in changes.items()}
        for board, sensors in scene.beams.items():
            groups = defaultdict(dict)
            for a, members in sensors.items():
                antenna = Sensor(board.host, a)
                owner, ordinal = self.receipts.get((board, a), (self.owner, 0))
                data = bytearray(_TARGET.pack(*targets[board, a]))
                for m in members:
                    data.extend(scene.pack_weight(m, antenna, weights[m.signal][antenna]))
                groups[grids[board, a][0], owner, ordinal, _mask(m.slot for m in members)][a] = data
                receipts[board, a] = owner, ordinal
            packets[board] = groups
        # Consume ordinals even on an uncertain send. A delayed UDP frame must
        # never alias the next user update.
        for key, (owner, ordinal) in receipts.items():
            self.receipts[key] = owner, ordinal + 1

        def send_board(_, board):
            for (sync, owner, ordinal, beams), records in packets[board].items():
                payload = struct.pack("<QI", _ASAP if sample is None else sample, sync) + b"".join(records.values())
                tx.uplink.send(board, Command.STEER_AT, _mask(records), owner, ordinal, beams, payload)

        tx._parallel(send_board, boards=scene.beams)
        return SteeringUpdate(scene, receipts)
