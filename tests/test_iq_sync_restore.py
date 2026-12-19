"""Restore a selected board independently of a controller-only reference master."""

from threading import Lock
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from espargos.hardware.control_legacy import LegacyControllerResources
from espargos.iq.calibration.reference import reference_session
from espargos.iq.calibration.scope import CalibrationScope
from espargos.calibration import Sensor
from espargos.revisions import EspargosOne


@pytest.mark.parametrize("other_role,initially_muted", [("wifi", False), ("iq_tx", False), ("iq_tx", True)])
@pytest.mark.parametrize("fail", [False, True])
def test_scoped_reference_restores_board_and_master(fail, other_role, initially_muted):
    boards = [Mock(host=host, revision=EspargosOne()) for host in ("master", "array")]
    master, array = boards
    array.api = LegacyControllerResources(array.control)
    master.api = LegacyControllerResources(master.control)
    master.control.get_json.return_value = {"mode": "wifi"}
    master.wifi_rx.get_config.return_value = {"calib-source": 1}
    selected = dict(antid=3, rf_freq_hz=2437000000, gain_mode="auto", rx_gain=54, blanking=dict(blank_ns=400, active_ns=600, offset_ns=0))
    modes = ["wifi"] * 8
    modes[0] = other_role
    modes[3] = "iq_rx"
    config = dict(adc_decimation=2, rf_switch=3, trigger={"mode": "signal"}, receivers=[dict(selected, antid=a) for a in range(8)], modes=modes)
    array.iq.get_config.return_value = config
    array.sensor_modes.return_value = tuple(modes)
    tx = {"muted": initially_muted, "sensors": [dict(enabled=mode == "iq_tx", applied_mode=mode, applied_amplitude=0.25 if mode == "iq_tx" and not initially_muted else 0) for mode in modes]}
    array.control.get_json.return_value = tx

    def write(path, settings):
        assert path == "set_iq_tx"
        if other_role != "iq_tx":
            raise PermissionError("TX authorization is disabled")
        tx["muted"] = settings["muted"]
        tx["sensors"][0]["applied_amplitude"] = 0 if tx["muted"] else 0.25
        return "ok"

    array.control.post_json.side_effect = write
    pool = SimpleNamespace(boards=boards, master_board=master, _reference_lock=Lock(), _calibrating=False)
    scope = CalibrationScope(pool, [Sensor("array", 3)])

    def acquire():
        with reference_session(pool, scope=scope) as (center, rate):
            assert (center, rate) == (2437000000, 40e6)
            assert pool._calibrating
            array.iq.set_config.assert_any_call({"receivers": [{"antid": 3, "blanking": None}]})
            assert tx["sensors"][0]["applied_amplitude"] == 0
            if fail:
                raise TimeoutError("reference disconnected")

    if fail:
        with pytest.raises(TimeoutError, match="reference disconnected"):
            acquire()
    else:
        acquire()
    assert not pool._calibrating
    master.iq.set_config.assert_not_called()
    assert master.iq.set_reference.call_count == 2
    assert master.control.post_json.call_args_list == [call("set_controller_mode", {"mode": "iq"}), call("set_controller_mode", {"mode": "wifi"})]
    assert array.iq.set_config.call_args.args[0] == dict(rf_switch=3, trigger=config["trigger"], adc_decimation=2, receivers=[selected])
    expected = [call("set_iq_tx", {"muted": True}), call("set_iq_tx", {"muted": False})] if other_role == "iq_tx" and not initially_muted else []
    assert array.control.post_json.call_args_list == expected
    assert tx["muted"] == initially_muted


@pytest.mark.parametrize(
    "reference",
    [
        {"mode": "cw", "freq_khz": 2440123, "backoff_qdb": 75, "cw_tuning": {"cbw": 3, "cap": 0, "offset": -2}},
        {"mode": "iq", "freq_khz": 2437000, "backoff_qdb": 11, "gate_open": False},
        {"mode": "off"},
    ],
)
def test_existing_reference_or_monitor_resumes_after_failed_acquisition(reference):
    from contextlib import contextmanager
    from unittest.mock import patch

    board = Mock()
    board.api = LegacyControllerResources(board.control)
    monitor_enabled = reference["mode"] == "off"
    board.iq.get_reference.return_value = reference
    board.control.get_json.side_effect = lambda path: ({"mode": "iq"} if path == "get_controller_mode" else {"enabled": monitor_enabled})
    pool = SimpleNamespace(master_board=board, _reference_lock=Lock())

    @contextmanager
    def acquire(*args):
        yield 2440e6, 3.2e6

    with patch("espargos.iq.calibration.reference._reference_session", acquire):
        with pytest.raises(TimeoutError):
            with reference_session(pool):
                raise TimeoutError()
    if monitor_enabled:
        assert board.control.post_json.call_args_list == [call("set_iq_monitor", {"enabled": False}), call("set_iq_monitor", {"enabled": True})]
    else:
        board.control.post_json.assert_called_once_with("set_iq_reference", {k: v for k, v in reference.items() if k != "gate_open"})
    if reference.get("gate_open") is False:
        board.control.command.assert_called_once_with("gate_iq_reference", {"open": False})
    assert not pool._reference_lock.locked()
