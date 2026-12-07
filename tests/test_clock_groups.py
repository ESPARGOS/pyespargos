"""Clock topology, cross-clock WiFi association, and group-local IQ grids."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import pytest

from espargos import ClockGroup, Pool
from espargos.calibration import Antenna, AntennaCorrection, Calibration, CalibrationGroup, CalibrationState
from espargos.csi_association import FrameIdentity, FrameSignature
from espargos.iq_packet import IQ_SYNC_INFO_GRID_SYNCED
from espargos.iq_receiver import IQReceiver
from espargos.wifi import WiFiFrameKey
from espargos.wifi_transceiver import WiFiTransceiver
from clock_group_helpers import connected_pool


@pytest.mark.parametrize(
    "sources,expected,master",
    [
        ({"a": 0}, "a", None),
        ({"a": 1}, "a", "a"),
        ({"a": 2, "b": 1}, "b", None),
        ({"a": 2, "b": 2, "external": 1}, "external", "external"),
        ({"a": 2}, None, None),
        ({"a": None}, None, None),
        ({"a": 1, "b": 1}, None, None),
        ({"a": 0, "b": 2}, None, None),
        ({"a": 1, "b": 0}, None, None),
        ({"a": 2, "b": 1}, None, "a"),
    ],
)
def test_clock_source(sources, expected, master):
    group = ClockGroup([h for h in sources if h != "external"], master=master)
    if expected is None:
        with pytest.raises(ValueError, match="exactly one clock source"):
            group._resolve_master(sources)
    else:
        assert group._resolve_master(sources) == expected


def test_invalid_declarations_fail_offline():
    with pytest.raises(ValueError):
        ClockGroup([])
    with pytest.raises(ValueError):
        ClockGroup(["a", "a"])
    with pytest.raises(ValueError):
        Pool(["a"], clock_groups=[ClockGroup("a")])
    for groups in ([ClockGroup("a"), ClockGroup("a")], [ClockGroup("a", master="b"), ClockGroup("b")], [ClockGroup("a", master="ref"), ClockGroup("b", master="ref")]):
        with pytest.raises(ValueError):
            Pool(clock_groups=groups)


def test_layout_order_is_independent_of_clock_group_order():
    layout = {
        "boards": {"first": {"host": "a"}, "second": {"host": "b"}, "third": {"host": "c"}},
        "array": [[f"{name}.{row}.{col}" for name in ("third", "second", "first") for col in range(4)] for row in range(2)],
        "clock_groups": [{"boards": ["third", "first"], "master": "third"}, {"boards": ["second"]}],
    }
    pool = Pool.from_config(layout, hosts=["x", "y", "z"])
    assert pool.hosts == ["x", "y", "z"]
    assert pool.clock_groups == (ClockGroup(["z", "x"], master="z"), ClockGroup("y"))
    np.testing.assert_array_equal(pool.indexing_matrix[0], [16, 17, 18, 19, 8, 9, 10, 11, 0, 1, 2, 3])
    layout["clock_groups"].pop()
    with pytest.raises(ValueError, match="cover every measurement board"):
        Pool.from_config(layout)


def boards_for(*hosts):
    boards = [Mock(host=h) for h in hosts]
    for b in boards:
        b.revision.antenna_id_to_row_col.side_effect = lambda a: divmod(a, 4)
    return boards


def test_clock_change_invalidates_only_affected_measurements(caplog):
    pair, lone = ClockGroup(["a", "b"]), ClockGroup("c")
    boards = boards_for("a", "b", "c")
    for board, source in zip(boards, [1, 2, 0]):
        board.wifi_rx.get_config.return_value = {"calib-source": source}
    pool = connected_pool(boards, [pair, lone])

    def result(group):
        return CalibrationGroup(tuple(AntennaCorrection(CalibrationState(Antenna(h, 0), "rx", 2.4e9, 20e6, 1, 1), 0, 0) for h in group.hosts), clock_group=group)

    pool.calibrations = Calibration((result(pair), result(lone)))
    pool._read_clocks()
    boards[1].wifi_rx.get_config.return_value["calib-source"] = 1
    pool._read_clocks()
    assert [g.clock_group for g in pool.calibrations.groups] == [lone]
    assert pool.master_for(lone) is boards[2]
    with pytest.raises(ValueError, match="a=Master, b=Master"):
        pool.master_for(pair)
    assert "a=Master, b=Master" in caplog.text
    with patch.object(pool, "_refresh_receivers") as acquire, pytest.raises(ValueError, match="exactly one clock source"):
        pool.calibrate()
    acquire.assert_not_called()


def test_equal_iq_sample_indices_respect_clock_and_sensor_domains():
    pair, lone = ClockGroup(["a", "b"]), ClockGroup("c")
    pool = connected_pool(boards_for("a", "b", "c"), [pair, lone])
    with patch("espargos.iq_receiver._BoardSignalTransport.start_watchdog"):
        rx = IQReceiver(pool)

    def key(board, aid, sync):
        p = SimpleNamespace(is_signal_capture=False, sync_info=sync, source_chunk_index=40, sample_rate_hz=80000000, fire_time_ns=11, config_generation=5)
        msg = SimpleNamespace(antenna_id=aid, payload=p)
        return rx._resolve_cluster_key("chunks", rx._get_cluster_key(board, msg), {}, board, msg)

    sync = IQ_SYNC_INFO_GRID_SYNCED | 7
    assert key(0, 0, sync) == key(1, 1, sync)
    assert key(1, 1, sync) != key(2, 1, sync)
    assert key(0, 0, 0) != key(0, 1, 0)
    pool._clock_errors[pair] = "two masters"
    assert key(0, 0, sync) != key(1, 1, sync)
    rx._close()


@pytest.mark.parametrize("control", [False, True])
def test_csi_matches_time_only_within_the_measured_reference(control):
    pair, lone = ClockGroup(["a", "b"]), ClockGroup("c")
    rx = WiFiTransceiver(connected_pool(boards_for("a", "b", "c"), [pair, lone]))
    frame = WiFiFrameKey(b"source", b"destination", 14, 0)
    sig = FrameSignature(frame, 4 if control else 8, 10, 0, 0, 0, 6, 53, False, False)
    msg = SimpleNamespace(antenna_id=0, payload=SimpleNamespace(frame_ctrl=SimpleNamespace(type=1 if control else 2)))

    def obs(serial, time, reference):
        return FrameIdentity(serial, sig, time, reference)

    first = obs(1, 8000, "kit")
    cluster = rx._create_cluster("ota", first, 0, msg)
    cache = {first: cluster}
    rx._on_cluster_cached("ota", first, cluster)

    def match(candidate, board):
        return rx._resolve_cluster_key("ota", candidate, cache, board, msg)

    assert match(obs(2, 8200, "kit"), 1) == first
    distant = obs(3, 180000, "kit")
    assert match(distant, 1) == distant
    other = obs(4, 120000000, "standalone")
    assert match(other, 2) == (other if control else first)
    late = obs(5, 130000000, "standalone")
    assert match(late, 2) == late
    if not control:
        # Without a common clock, metadata fitting two transmissions is ambiguous.
        second = rx._create_cluster("ota", distant, 1, msg)
        cache[distant] = second
        rx._on_cluster_cached("ota", distant, second)
        assert match(FrameIdentity(6, sig), 2) is None


def test_independent_monitors_use_their_own_controller():
    groups = [ClockGroup("a"), ClockGroup("b")]
    boards = boards_for("a", "b")
    pool = connected_pool(boards, groups)
    with patch("espargos.pool._rpc"), patch("espargos.reference_monitor.ReferenceMonitor", side_effect=lambda board: Mock(board=board)):
        monitors = [pool.configure_monitor({}, clock_group=g) for g in groups]
        assert [m.board for m in monitors] == boards
        pool.configure_monitor({"enabled": False}, clock_group=groups[0])
        monitors[0].close.assert_called_once()
        monitors[1].close.assert_not_called()
        pool.close()
        monitors[1].close.assert_called_once()
