"""Races between automatic capture management and interactive settings."""

import threading
from types import SimpleNamespace
from unittest.mock import Mock
import pytest

pytest.importorskip("PyQt6")
from demos.iq.camera.main import EspargosIQCamera
from demos.common.settings import Schema
from demo_settings import config_manager, settings


def capture_reader(trigger):
    """The camera's view of the first board: every sensor receives IQ with trigger()."""
    return dict(_read_capture=lambda: [{"mode": "iq_rx", "trigger": trigger()}] * 8, _capture_settings=EspargosIQCamera._capture_settings)


def test_threshold_update_cannot_restore_a_stale_trigger_mode():
    applied = []
    old = {"mode": "signal", "threshold": 64}
    current = {"mode": "interval", "interval_chunks": 1024, "burst_chunks": 1}
    app = SimpleNamespace(
        autoThreshold=True,
        receiverconfig=Mock(),
        _noise_power=None,
        _capture_time=0,
        iqcontrol=SimpleNamespace(referenceBusy=False, _reference_io_lock=threading.Lock(), apply_capture_patch=applied.append),
        **capture_reader(lambda: current),
    )
    EspargosIQCamera._adjust_trigger_threshold(app, {"trigger": old})
    assert applied == []
    current = old.copy()
    EspargosIQCamera._adjust_trigger_threshold(app, {"trigger": old})
    assert applied == [{"trigger": {"mode": "signal", "threshold": 32}}]
    assert old["threshold"] == 64


def test_threshold_update_preserves_a_new_manual_threshold():
    applied = []
    app = SimpleNamespace(
        autoThreshold=True,
        receiverconfig=Mock(),
        _noise_power=None,
        _capture_time=0,
        iqcontrol=SimpleNamespace(referenceBusy=False, _reference_io_lock=threading.Lock(), apply_capture_patch=applied.append),
        **capture_reader(lambda: {"mode": "signal", "threshold": 128}),
    )
    EspargosIQCamera._adjust_trigger_threshold(app, {"trigger": {"mode": "signal", "threshold": 64}})
    assert applied == []


def test_late_repaired_capture_cannot_rewind_live_camera():
    import queue
    import numpy as np
    from espargos import IQSignalCluster

    app = SimpleNamespace(
        _stop=threading.Event(),
        receiver=SimpleNamespace(calibrating=False, reference_id=lambda _: "reference"),
        _latest_signal_position=None,
        dropped_captures=0,
        queue_dropped_captures=0,
        late_captures=0,
        _pending=queue.Queue(),
        _wake=threading.Event(),
    )

    def capture(generation, identity):
        data = np.zeros((1, 2, 4))
        return IQSignalCluster(identity, 80000000, 2472000000, np.full((1, 2, 4), generation), data, 0, data, data, data, data)

    for generation, identity in [(0xFFFFFFFE, 10), (0xFFFFFFFE, 9), (0xFFFFFFFE, 10), (1, 1), (0xFFFFFFFE, 11), (2, 0xFFFFFFFE), (2, 0)]:
        EspargosIQCamera._on_capture(app, capture(generation, identity))
    queued = []
    while not app._pending.empty():
        queued.append(app._pending.get()[1].capture_id)
    assert queued == [10, 1, 0xFFFFFFFE, 0]
    assert app.dropped_captures == 3


def starting_camera(mode="auto"):
    """The parts of the camera that configure the receivers at the start."""
    camera = SimpleNamespace(
        schema=Schema.of(EspargosIQCamera),
        initial_config=settings(EspargosIQCamera, receiver={"trigger": {"mode": mode}}),
        receiverconfig=Mock(),
        change_setting=Mock(),
        request_mode=EspargosIQCamera.request_mode,
        restore_wifi=EspargosIQCamera.restore_wifi,
    )
    for name in ("_create_receiver", "_apply_receiver_settings"):
        setattr(camera, name, getattr(EspargosIQCamera, name).__get__(camera))
    return camera


@pytest.mark.parametrize("boards, mode, expected", [(1, "auto", "signal"), (4, "auto", "interval"), (1, "interval", "interval"), (4, "accumulate", "accumulate")])
def test_camera_chooses_supported_trigger_and_sends_only_its_fields(boards, mode, expected):
    camera = starting_camera(mode)
    owner = Mock(boards=[Mock(api_version=(5, 0))] * boards)
    assert camera._create_receiver(owner) is owner.iq_rx
    patches = [entry.kwargs for entry in owner.configure.call_args_list]
    assert patches[0] == {"mode": "iq_rx"}
    assert patches[1]["frequency_hz"] == 2472000000 and patches[1]["feed"] == "antenna_r" and "trigger" not in patches[1]
    assert list(patches[2]) == ["trigger"]
    trigger = patches[2]["trigger"]
    assert trigger["mode"] == expected
    assert ("capture_chunks" in trigger) == (expected == "signal")
    assert ("interval_chunks" in trigger) == (expected != "signal")
    if expected == "interval":
        assert trigger["interval_chunks"] == 4096
    # The panel shows the trigger in use and offers signals only where they work
    camera.receiverconfig.set.assert_called_once_with({"trigger": {"mode": expected}})
    assert ("signal" in camera.change_setting.call_args.kwargs["options"]) == (boards == 1)


def test_a_combined_array_cannot_wait_for_signals():
    owner = Mock(boards=[Mock(api_version=(5, 0))] * 2)
    with pytest.raises(ValueError, match="receiver.trigger.mode=interval"):
        starting_camera("signal")._create_receiver(owner)
    owner.configure.assert_not_called()


@pytest.mark.parametrize("power,age,quiet,expected", [(1.0, 0, 0, 511), (None, 5, 60, 61)])
def test_auto_threshold_respects_firmware_limits(power, age, quiet, expected):
    import time
    import numpy as np

    trigger = {"mode": "signal", "threshold": 120, "quiet_threshold": quiet}
    updates = []
    app = SimpleNamespace(
        autoThreshold=True,
        receiverconfig=Mock(),
        _noise_power=np.array([power]) if power is not None else None,
        _capture_time=time.monotonic() - age,
        iqcontrol=SimpleNamespace(referenceBusy=False, _reference_io_lock=threading.Lock(), apply_capture_patch=updates.append),
        **capture_reader(lambda: trigger),
    )
    EspargosIQCamera._adjust_trigger_threshold(app, {"trigger": trigger})
    assert updates == [{"trigger": {**trigger, "threshold": expected}}]


@pytest.mark.parametrize("reboot", [False, True])
def test_reconnect_restores_requested_settings_only_after_role_loss(reboot):
    from unittest.mock import call

    camera = EspargosIQCamera.__new__(EspargosIQCamera)
    camera.pool = Mock()
    modes = ["iq_rx"] * 8 + ["wifi" if reboot else "iq_rx"] * 8
    camera.pool.configuration.return_value = {sensor: {"mode": mode} for sensor, mode in enumerate(modes)}
    camera.receiver = Mock()
    from demos.iq.common.application import IQController

    camera.pool.iq_rx = camera.receiver
    camera.iqcontrol = IQController(camera.pool, capture_config={"frequency_hz": 2457000000, "trigger": {"mode": "interval"}})
    camera.iqcontrol._check_calibration_config = Mock()
    camera.iqcontrol._apply_config({"rx_gain": 28})
    camera.pool.configure.assert_called_once_with(rx_gain=28)
    camera.pool.configure.reset_mock()
    camera.iqcontrol._set_sync_needed(False)
    camera._latest_signal_position = (3, 45, 56)
    camera._reconnect_capture()
    camera.pool.reconnect.assert_called_once()
    camera.receiver.clear_chunks.assert_called_once()
    assert camera._latest_signal_position is None
    if reboot:
        assert camera.pool.configure.call_args_list == [call(mode="iq_rx", frequency_hz=2457000000, rx_gain=28), call(trigger={"mode": "interval"})]
        assert camera.iqcontrol.syncNeeded
    else:
        camera.pool.configure.assert_not_called()
        assert not camera.iqcontrol.syncNeeded


def test_feed_change_discards_old_image_and_gain_edit_preserves_it():

    camera = SimpleNamespace(_display_feed="antenna_r", clearImage=Mock(), iqcontrol=SimpleNamespace(syncNeeded=False))
    for patch in ({"rx_gain": 31}, {"feed": "antenna_r"}, {"feed": "antenna_l"}):
        EspargosIQCamera._capture_config_applied(camera, patch)
    camera.clearImage.assert_called_once()
    assert camera._display_feed == "antenna_l"


def test_rejected_startup_settings_release_hardware_before_pool_closes():
    from unittest.mock import call

    owner = Mock(boards=[Mock(host="a", api_version=(5, 0))])
    owner.configure.side_effect = [None, ValueError("holdoff outside range"), None]
    with pytest.raises(ValueError, match="holdoff"):
        starting_camera()._create_receiver(owner)
    assert len(owner.configure.call_args_list) == 3 and owner.configure.call_args_list[2] == call(mode="wifi")


def test_partial_array_role_change_is_unwound_before_pool_closes():
    from unittest.mock import call

    pool = Mock(boards=[Mock(host=h, api_version=(5, 0)) for h in ("a", "b")])
    pool.configure.side_effect = [OSError("second board timed out"), None]
    with pytest.raises(OSError, match="second board"):
        starting_camera()._create_receiver(pool)
    assert pool.configure.call_args_list == [call(mode="iq_rx"), call(mode="wifi")]
    for board in pool.boards:
        assert board.set_controller_mode.call_args_list == [call(m) for m in ("iq", "wifi")]


def test_queued_initialization_after_shutdown_cannot_reopen_the_pool():
    stopped = threading.Event()
    stopped.set()
    EspargosIQCamera._start_iq_camera(SimpleNamespace(_stop=stopped))


def test_signal_previews_use_one_grid_and_never_rewind_a_complete_capture():
    import queue
    from espargos import IQSignalCluster
    from test_iq_signal_capture import _cluster

    camera = EspargosIQCamera.__new__(EspargosIQCamera)
    camera.appconfig = config_manager(EspargosIQCamera)
    camera._stop = threading.Event()
    camera._pending = queue.Queue(maxsize=1)
    camera._wake = threading.Event()
    camera._latest_signal_position = None
    camera.dropped_captures = camera.queue_dropped_captures = camera.late_captures = 0
    camera.receiver = SimpleNamespace(calibrating=False, reference_id=lambda _: "reference")

    def part(event, offset):
        cluster = _cluster(event, offset, chunk_count=56)
        cluster.signal_board_index = 0
        return cluster

    camera._on_signal_preview(part(10, 0))  # Between preview offsets.
    mismatched = part(10, 4)
    mismatched._source_chunk_index.flat[0] += 1
    camera._on_signal_preview(mismatched)
    assert camera._pending.empty()
    unsynchronized = part(10, 4)
    unsynchronized._sync_info[:] = 0
    camera._on_signal_preview(unsynchronized)
    assert camera._pending.empty()

    first = part(10, 4)
    camera._on_signal_preview(first)
    camera._on_signal_preview(part(10, 12))
    assert camera._pending.get_nowait()[1] is first
    complete = IQSignalCluster(10, 80_000_000, 2457000000, first.config_generation, first.fire_time_ns, 0, first.source_chunk_index, first.source_chunk_index + 55, first.iq.repeat(56, axis=-1), first.sample_rx_gain.repeat(56, axis=-1))
    camera._on_capture(complete)
    camera._on_signal_preview(part(11, 4))
    assert camera._pending.get_nowait()[1] is complete
    camera._on_signal_preview(part(10, 20))
    assert camera._pending.empty()
    newer = part(11, 12)
    camera._on_signal_preview(newer)
    assert camera._pending.get_nowait()[1] is newer
    camera._on_capture(complete)
    assert camera._pending.empty()


@pytest.mark.parametrize(
    "mode,period,role,expect_status",
    [
        ("signal", 4096, "iq_rx", False),
        ("interval", 3000000, "iq_rx", False),
        ("interval", 4096, "iq_rx", True),
        ("interval", 4096, "wifi", True),
    ],
)
def test_silent_scheduled_capture_and_role_loss(mode, period, role, expect_status):
    import time

    rows = [{"mode": "iq_rx", "trigger": {"mode": mode, "interval_chunks": period}, "sample_rate_hz": 80e6}] * 8
    pool = Mock(hosts=["first", "second"])
    pool.select.return_value.configuration.return_value = {sensor: {"mode": role} for sensor in range(8)}
    state = SimpleNamespace(pool=pool, _capture_time=time.monotonic() - 10, iqcontrol=Mock(syncNeeded=False), _capture_settings=EspargosIQCamera._capture_settings)
    status = EspargosIQCamera._receiver_status(state, rows)
    if expect_status:
        assert status
        pool.select.assert_called_once_with(boards=["second"])
    else:
        assert status is None
        pool.select.assert_not_called()
    if role != "iq_rx":
        state.iqcontrol._set_sync_needed.assert_called_once_with(True)
    else:
        state.iqcontrol._set_sync_needed.assert_not_called()


def test_interval_captures_wait_in_order_and_only_the_newest_is_rendered():
    import queue
    from collections import deque
    from espargos import IQCluster
    from test_iq_adc_peak import Revision

    prepared, applied = [], []
    camera = SimpleNamespace(
        _stop=threading.Event(),
        receiver=SimpleNamespace(calibrating=False, reference_id=lambda _: "reference"),
        _pending=queue.Queue(maxsize=1),
        _interval_pending=deque(),
        _wake=threading.Event(),
        _cleared_at=0.0,
        dropped_captures=0,
        queue_dropped_captures=0,
        processed_captures=0,
        logger=None,
    )

    def prepare(source, received_at, render):
        prepared.append((source.chunk_index, render))
        return (source.chunk_index,), (received_at, render)

    def apply(result, context):
        applied.append(result)
        camera._stop.set()
        return True

    camera._prepare_capture = prepare
    camera._apply_result = apply
    camera._dsp_executor = SimpleNamespace(submit=lambda _fn, batch: SimpleNamespace(result=lambda: [args[0] for args in batch]))
    camera._locate_batch = lambda captures: EspargosIQCamera._locate_batch(camera, captures)
    for index in range(3):
        EspargosIQCamera._on_capture(camera, IQCluster(index, [Revision()]))
    assert camera._pending.empty() and camera.dropped_captures == 0
    EspargosIQCamera._process_pending(camera)
    assert prepared == [(0, False), (1, False), (2, True)]
    assert applied == [0, 1, 2] and camera.processed_captures == 3
