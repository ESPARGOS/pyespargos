"""Exercise the actual host protocol against two controllers with different beam assignments."""

import time
from types import SimpleNamespace
import struct
import zlib

import numpy as np
import pytest

from espargos.hardware.control_api import ControllerResources
from espargos.calibration import Sensor, SensorCorrection, Calibration, CalibrationGroup, CalibrationState, CalibrationError
from espargos.iq.tx.protocol import Command, HEADER, MAGIC, VERSION, Uplink
from espargos.iq.tx.transmitter import IQTransmitter
from espargos.iq.tx.control import _wait
from espargos.steering import Bartlett, Beamspace, Weights
from espargos.iq.tx.sources import Stream
from espargos.iq.tx.signals import TXSignal, TXSignals, _SignalSettings
from espargos.iq.tx.waveforms import CW


class Board:
    def __init__(self, host, epoch):
        self.host = host
        self.state = {
            "sensors": [
                dict(
                    antid=a,
                    enabled=True,
                    applied_mode="iq_tx",
                    applied_sample_rate_hz=80_000_000,
                    frequency_hz=2_440_000_000,
                    sync_seq=8,
                    sample_age_ms=0,
                    sample_position=2**35,
                    epoch=epoch + a,
                    boot_id=99,
                    applied_generation=31,
                    samples=256,
                    origin_ns=100,
                    steer_id=0,
                    steer_cancelled=0,
                    steer_finished=0,
                    steer_program=0,
                    steer_program_error=0,
                    steer_stored_rows=0,
                    steer_last_owner=0,
                    steer_last_ordinal=0,
                    steer_error=0,
                )
                for a in range(8)
            ]
        }
        self.control = SimpleNamespace(fetch=self.control_frame, get_json=lambda _: self.state)
        self.api_version = (6, 2)
        self.api = ControllerResources(self.control, minor=2)
        self.tables = {}
        self.arms = []
        self.points = []
        self.sessions = {}
        self.drop = None
        self.lose_response = False

    def control_frame(self, path, frame):
        assert path == "api/v6/iq/tx/steering"
        command = self.receive(frame)
        assert command in (Command.STEER_UPLOAD, Command.STEER_START, Command.STEER_CANCEL)
        if self.lose_response:
            self.lose_response = False
            raise ConnectionResetError()

    def send_stream_data(self, frame):
        assert self.receive(frame) == Command.STEER_AT

    def receive(self, frame):
        magic, version, cmd, mask, reserved, owner, offset, beams = HEADER.unpack_from(frame)
        assert (magic, version, reserved) == (MAGIC, VERSION, 0)
        data = frame[HEADER.size :]
        cursor = 0
        for a, s in enumerate(self.state["sensors"]):
            if not mask & (1 << a):
                continue
            if cmd == Command.STEER_UPLOAD:
                count, crc, generation = struct.unpack_from("<III", data)
                assert generation == s["applied_generation"]
                if s["steer_program"] != owner:
                    assert offset == 0
                    s.update(steer_program=owner, steer_stored_rows=0)
                    self.tables[a] = bytearray()
                stride = 4 + 4 * beams.bit_count()
                payload = data[12:]
                assert len(data) <= 1024 and len(payload) % stride == 0
                if offset == s["steer_stored_rows"]:
                    self.tables[a].extend(payload)
                    s["steer_stored_rows"] += len(payload) // stride
                else:
                    assert self.tables[a][offset * stride : offset * stride + len(payload)] == payload
                if s["steer_stored_rows"] == count:
                    assert zlib.crc32(self.tables[a]) == crc
            elif cmd in (Command.STEER_START, Command.STEER_AT):
                if not cursor:
                    if cmd == Command.STEER_START:
                        sample, program, passes, seq = struct.unpack_from("<QIII", data)
                        self.arms.append((owner, sample, passes, mask))
                        cursor = 20
                    else:
                        sample, seq = struct.unpack_from("<QI", data)
                        cursor = 12
                epoch, generation, live = struct.unpack_from("<III", data, cursor)
                assert (epoch, generation, live, seq) == (s["epoch"], s["applied_generation"], self.sessions.get(a, 0), s["sync_seq"])
                cursor += 12
                if cmd == Command.STEER_START:
                    assert s["steer_program"] == program
                    s.update(steer_id=owner, steer_finished=owner if passes else 0)
                else:
                    for slot in range(beams.bit_length()):
                        if beams & (1 << slot):
                            real, imag = struct.unpack_from("<hh", data, cursor)
                            cursor += 4
                            if self.drop != (a, offset):
                                self.points.append((a, sample, slot, complex(real, imag) / 32767))
                    if self.drop != (a, offset):
                        s.update(steer_id=owner, steer_last_owner=owner, steer_last_ordinal=offset)
            elif cmd == Command.STEER_CANCEL:
                s["steer_cancelled"] = owner
            else:
                pytest.fail(f"unexpected command {cmd}")
        if cursor:
            assert cursor == len(data)
        return cmd


@pytest.fixture
def scene():
    boards = [Board("left", 11), Board("right", 32)]
    tx = IQTransmitter.__new__(IQTransmitter)
    tx.closed, tx.boards, tx.positions = False, boards, np.zeros((2, 8, 2))
    from clock_group_helpers import connected_pool

    tx.owner = connected_pool(boards)
    tx._stream, tx._steering_uplink, tx._steering_runs = None, None, {}
    tx._parallel = lambda f, boards: [f(i, b) for i, b in enumerate(tx.boards) if b in boards]
    tx.uplink = Uplink(boards)
    tx.capture = SimpleNamespace(wait=lambda board, predicate, timeout, *, sensors: _wait(board, predicate, timeout))
    tx.signals = TXSignals(tx)
    a, b = Sensor("left", 1), Sensor("right", 4)
    beam = TXSignal(tx.signals, _SignalSettings(CW(), 0.2, (a, b)))
    pilot = TXSignal(tx.signals, _SignalSettings(CW(), 0.1, (b,)))
    tx.signals._items.extend([pilot, beam])
    return tx, beam, pilot, a, b


def test_prepared_table_is_resident_sparse_and_reusable(scene):
    tx, beam, pilot, a, b = scene
    left, right = tx.boards
    left.lose_response = True
    rows = [(64, {beam: Weights({a: 1j, b: -1}), pilot: Weights({b: 0})}), (96, {pilot: Weights({b: 1})})]
    p = tx.prepare_steering(rows)
    assert list(struct.iter_unpack("<Ihh", left.tables[a.index])) == [(64, 0, 6553), (96, 0, 6553)]
    assert list(struct.iter_unpack("<I4h", right.tables[b.index])) == [(64, 0, 0, -6553, 0), (96, 3276, 0, -6553, 0)]
    assert not left.arms and not right.arms
    run = p.start(passes=np.uint32(10))
    run.wait()
    assert left.arms[-1] == (run.id, run.start_sample, 10, 1 << a.index)
    assert right.arms[-1] == (run.id, run.start_sample, 10, 1 << b.index)
    repeat = p.start(passes=None)
    repeat.stop()
    assert left.state["sensors"][a.index]["steer_cancelled"] == repeat.id
    assert p.period_samples == 160


def test_check_repeating_sweep_reports_a_single_failed_sensor(scene):
    tx, beam, _, _, b = scene
    run = tx.prepare_steering([(160_000, {beam: Weights({})})]).start(passes=None)
    run.check()
    assert not run.finished
    tx.boards[1].state["sensors"][b.index]["steer_error"] = 0x107
    with pytest.raises(RuntimeError, match="right antenna 4: steering error"):
        run.check()
    tx.boards[1].state["muted"] = True
    with pytest.raises(RuntimeError, match="right: IQ transmission was muted"):
        run.check()
    run.stop()
    with pytest.raises(RuntimeError, match="closed"):
        run.check()


def test_interactive_update_leaves_other_beams_sweeping(scene):
    tx, scanning, tracking, _, _ = scene
    run = tx.prepare_steering([(160_000, {scanning: Weights({})})]).start(passes=None)
    with pytest.raises(ValueError, match="Stop the active sweep"):
        tx.steer({tracking: Weights({}), scanning: Weights({})})
    assert all(not board.points for board in tx.boards)
    tx.steer({tracking: Weights({})}).wait()
    assert run in tx._steering_runs.values()
    run.stop()


def test_unobserved_completed_runs_are_replaced_per_sensor(scene):
    tx, beam, pilot, a, b = scene
    left, right = tx.boards
    scan = tx.prepare_steering([(32, {beam: Weights({})})])
    for _ in range(10):
        previous = scan.start()
    next_run = tx.prepare_steering([(32, {pilot: Weights({})})]).start()
    assert tx._steering_runs == {(left, a.index): previous, (right, b.index): next_run}
    previous.stop()
    assert tx._steering_runs == {(right, b.index): next_run}
    next_run.wait()
    assert not tx._steering_runs


def test_arm_reaches_sensor_after_forwarded_frame_is_lost(scene):
    tx, beam, _, _, _ = scene
    scan = tx.prepare_steering([(800_000, {beam: Weights({})})])
    board = tx.boards[0]
    arms = []

    def forward(path, frame):
        if HEADER.unpack_from(frame)[2] == Command.STEER_START:
            arms.append(frame)
            if len(arms) == 1:
                return
        return board.control_frame(path, frame)

    board.control.fetch = forward
    scan.start().wait()
    assert len(arms) == 2 and arms[0] == arms[1]
    assert len(board.arms) == 1


def test_mixed_api_versions_fail_before_any_table_or_steering_write(scene):
    tx, beam, _, _, _ = scene
    tx.boards[-1].api_version = (6, 1)
    update = {beam: Weights({})}
    with pytest.raises(ValueError, match="API 6.2"):
        tx.prepare_steering([(1000, update)])
    with pytest.raises(ValueError, match="API 6.2"):
        tx.steer(update)
    assert all(not b.tables and not b.points for b in tx.boards)


def test_long_table_and_limits(scene):
    tx, beam, _, a, _ = scene
    w = {beam: Weights({})}
    p = tx.prepare_steering((dwell, w) for dwell in np.arange(1, 8193, dtype=np.uint32))
    assert p.rows == 8192
    assert list(struct.iter_unpack("<Ihh", tx.boards[0].tables[a.index]))[-1] == (8192, 6553, 0)
    with pytest.raises(ValueError, match="16384"):
        tx.prepare_steering((1, w) for _ in range(16385))
    with pytest.raises(ValueError, match="dwell"):
        tx.prepare_steering([(0, w)])
    assert tx.boards[0].state["sensors"][a.index]["steer_program"] == p.id


def test_interactive_subset_loss_and_independent_boards(scene):
    tx, beam, pilot, a, b = scene
    left, right = tx.boards
    right.drop = b.index, 0
    first = tx.steer({beam: Weights({a: 1j, b: -1})})
    with pytest.raises(TimeoutError):
        first.wait(timeout=0)
    right.drop = None
    tx.steer({pilot: Weights({})}).wait()
    tx.steer({beam: Weights({a: -1, b: 1j})}).wait()
    with pytest.raises(RuntimeError, match="later steering update"):
        first.wait(timeout=0)
    assert left.points[0] == pytest.approx((a.index, 2**64 - 1, 0, 0.2j), abs=1 / 32767)
    assert right.points[-1] == pytest.approx((b.index, 2**64 - 1, 1, 0.2j), abs=1 / 32767)


def test_synchronized_start_and_asap_on_independent_grids(scene):
    tx, beam, pilot, a, b = scene
    left, right = tx.boards
    left.state["sensors"][a.index]["sync_seq"] += 1
    p = tx.prepare_steering([(32, {beam: Weights({})})])
    with pytest.raises(ValueError, match="one calibrated sample grid"):
        p.start()
    assert not left.arms and not right.arms
    tx.steer({beam: Weights({})}).wait()
    with pytest.raises(ValueError, match="one calibrated sample grid"):
        tx.steer({beam: Weights({})}, at_sample=2**36)
    left.control.get_json = lambda _: pytest.fail("unrelated board polled")
    tx.prepare_steering([(17, {pilot: Weights({})})]).start().wait()


def test_matching_grid_numbers_on_independent_clocks(scene):
    from espargos import ClockGroup
    from clock_group_helpers import connected_pool

    tx, beam, _, _, _ = scene
    tx.owner = connected_pool(tx.boards, [ClockGroup(board.host) for board in tx.boards])
    update = {beam: Weights({})}
    with pytest.raises(ValueError, match="one clock group"):
        tx.steer(update, at_sample=2**36)
    assert not any(b.arms for b in tx.boards)
    tx.steer(update).wait()


def test_clock_age_and_generation_checked_on_start(scene):
    tx, beam, _, a, _ = scene
    p = tx.prepare_steering([(7, {beam: Weights({})})])
    sensor = tx.boards[0].state["sensors"][a.index]
    sensor["sample_age_ms"] = 370
    r = p.start()
    assert r.start_sample >= 2**35 + 69_600_000
    r.wait()
    sensor["sample_age_ms"] = 2500
    with pytest.raises(RuntimeError, match="clock is stale"):
        p.start()
    sensor["applied_generation"] += 1
    with pytest.raises(RuntimeError, match="scene changed"):
        p.start()


def test_live_grid_and_local_slots(scene):
    tx, beam, _, a, b = scene
    left, right = tx.boards
    live = TXSignal(tx.signals, _SignalSettings(Stream(), 0.1, (a,)))
    tx.signals._stream_beam = live
    changes = {live: Weights({a: 0.4j}), beam: Weights({b: -0.5j})}
    with pytest.raises(ValueError, match="Only cyclic"):
        tx.prepare_steering([(12, changes)])
    with pytest.raises(ValueError, match="Only cyclic"):
        tx.steer(changes)
    changes = {beam: Weights({b: -0.5j})}
    p = tx.prepare_steering([(12, changes)])
    tx._stream = SimpleNamespace(closed=False, started=True, sensors=(a,), session=35, signal=live)
    left.sessions[a.index] = 35
    with pytest.raises(ValueError, match="multiples of 32"):
        p.start()
    with pytest.raises(ValueError, match="32-sample"):
        tx.steer(changes, at_sample=2**36 + 1)
    tx.steer(changes, at_sample=2**36).wait()
    assert left.points == [pytest.approx((a.index, 2**36, 1, 0.2), abs=1 / 32767)]
    assert right.points == [pytest.approx((b.index, 2**36, 1, -0.1j), abs=1 / 32767)]


def test_geometric_steering_requires_one_reference_per_signal(scene):
    tx, combined, right, a, b = scene
    left = TXSignal(tx.signals, _SignalSettings(CW(), 0.1, (a,)))
    tx.signals._items.append(left)
    groups = []
    for board, antenna in zip(tx.boards, (a, b)):
        state = CalibrationState.from_tx_status(board.host, board.state["sensors"][antenna.index])
        groups.append(CalibrationGroup((SensorCorrection(state, 0, 0),)))
    tx.owner._phase_delay_calibration = Calibration(tuple(groups))
    direction = Bartlett(Beamspace.from_angles(azimuth_deg=20))
    with pytest.raises(CalibrationError, match="FT: the transmitting sensors have no common reference"):
        tx.prepare_steering([(32, {combined: direction})])
    tx.prepare_steering([(32, {left: direction, right: direction})]).start().wait()


def test_stream_restart_preserves_other_senders(scene):
    tx, beam, _, a, b = scene
    left, right = tx.boards
    tx._stream = SimpleNamespace(closed=False, started=True, sensors=(a,), session=37, signal=None)
    left.sessions[a.index] = 37
    tx.steer({beam: Weights({})}).wait()
    l = left.state["sensors"][a.index]
    r = right.state["sensors"][b.index]
    old_left, old_right = l["steer_id"], r["steer_id"]
    tx._stream.session = left.sessions[a.index] = 39
    tx.steer({beam: Weights({})}).wait()
    assert l["steer_id"] != old_left and l["steer_last_ordinal"] == 0
    assert r["steer_id"] == old_right and r["steer_last_ordinal"] == 1


def test_scene_is_rebuilt_after_a_calibration_change(scene):
    tx, combined, right, a, b = scene
    left = TXSignal(tx.signals, _SignalSettings(CW(), 0.1, (a,)))
    tx.signals._items.append(left)
    board = tx.boards[0]
    state = CalibrationState.from_tx_status(board.host, board.state["sensors"][a.index])
    tx.owner._phase_delay_calibration = Calibration((CalibrationGroup((SensorCorrection(state, 0, 0),)),))
    direction = Bartlett(Beamspace.from_angles(azimuth_deg=20))
    tx.steer({left: direction}).wait()
    tx.owner._phase_delay_calibration = Calibration()
    with pytest.raises(CalibrationError):
        tx.steer({left: direction})


def test_partly_superseded_run_does_not_block_steering(scene):
    tx, beam, pilot, a, b = scene
    first = tx.prepare_steering([(32, {beam: Weights({})})]).start(passes=1)
    first._ends_at = time.monotonic() - 1
    second = tx.prepare_steering([(32, {pilot: Weights({})})]).start(passes=1)
    second._ends_at = time.monotonic() - 1
    tx.steer({beam: Weights({})})
    tx.steer({beam: Weights({})})
