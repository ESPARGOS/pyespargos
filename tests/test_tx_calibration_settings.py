from unittest.mock import Mock, call

from espargos.hardware.control_legacy import LegacyControllerResources
from espargos.iq.calibration.tx_settings import prepare_board


def test_prepare_rx_only_board_without_transmitter_list():
    board = Mock()
    board.api = LegacyControllerResources(board.control)
    board.control.post_json.return_value = "ok"
    board.sensor_modes.return_value = ("iq_tx",) + ("iq_rx",) * 7
    modes = ["iq_rx"] * 8

    prepare_board(board, modes, [], {"sensors": []}, bandwidth_mhz=60)

    # The board is muted before its sensors change their role, and only the sensor that differs is asked to.
    assert board.control.post_json.call_args_list == [
        call("set_iq_monitor", {"enabled": False}),
        call("set_iq_tx", {"muted": True}),
    ]
    board.set_sensor_modes.assert_called_once_with({0: "iq_rx"}, timeout=None)


def test_prepare_only_adjusts_selected_pilots_and_silences_other_transmitters():
    board = Mock()
    board.api = LegacyControllerResources(board.control)
    board.control.post_json.return_value = "ok"
    modes = ["iq_rx"] * 7 + ["iq_tx"]
    board.sensor_modes.return_value = tuple(modes)

    prepare_board(board, modes, [2], {"sensors": [{}, {}, {"blanking": {"blank_ns": 400, "active_ns": 6000}}]}, bandwidth_mhz=40, silence=[7])

    settings = board.control.post_json.call_args.args[1]
    assert settings["transmitters"] == [
        {"antid": 2, "rf_gain": {"a": 0, "b": 0}, "bandwidth_mhz": 40, "blanking": None},
        {"antid": 7, "amplitude": 0},
    ]
