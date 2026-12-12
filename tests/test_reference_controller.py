from contextlib import ExitStack
from unittest.mock import Mock, patch

import pytest

from espargos.hardware.control_legacy import LegacyControllerResources
from espargos import Board, Pool
from espargos.hardware.controller_reference import prepare_packet_reference


def test_unplaced_master_can_supply_reference_for_an_aperture():
    config = {
        "boards": {name: {"host": name} for name in ("left", "right", "master")},
        "apertures": {"panel": {"boards": {"left": {"top_left": [0, 0]}, "right": {"top_left": [0, 4]}}}},
        "clock_groups": [{"boards": ["left", "right", "master"], "master": "master"}],
    }
    boards = {name: Mock(spec=Board, host=name) for name in ("left", "right", "master")}
    for b in boards.values():
        b.api_version = (5, 0)
        b.api = LegacyControllerResources(Mock())
        b.revision = Mock()
        b.revision.sensor_index_to_row_col.side_effect = lambda a: divmod(a, 4)
        b.iq, b.ble, b.wifi_iq, b.wifi_rx, b.wifi_tx = (Mock() for _ in range(5))
        b.wifi_rx.get_config.return_value = {"calib-source": 1 if b.host == "master" else 2}
        b.sensor_modes.return_value = ("wifi", "wifi_iq", "ble", "iq_rx", "iq_tx", "wifi", "wifi", "wifi")
    with patch("espargos.pool.Board", side_effect=boards.__getitem__), Pool.from_config(config) as pool:
        master = boards["master"]
        assert pool.master_for(pool.clock_groups[0]) is master
        assert pool.iq_rx.master_board is master
        assert {a.host for a in pool.apertures["panel"].sensors} == {"left", "right"}
        assert pool.indexing_matrix.shape == (2, 8)
        assert pool.reference_cables["cable_lengths"].shape == (3,)
        for receiver, count in [(pool.wifi, 12), (pool.wifi_iq, 3), (pool.ble, 3), (pool.iq_rx, 3)]:
            assert receiver.boards == pool.boards == list(boards.values())
            assert receiver._expected.sum() == count
        pool.apertures["panel"].configure(mode="ble")
        master.iq.set_config.assert_not_called()
        master.ble.set_config.assert_not_called()
    master.close.assert_called_once()


@pytest.mark.parametrize("mode", ["wifi", "wifi_iq", "ble"])
def test_packet_master_restored_when_acquisition_fails(mode):
    board = Mock(host="master", api_version=(6, 2))
    board.api = LegacyControllerResources(board.control)
    board.control.get_json.return_value = {"mode": "iq"}
    radio = board.wifi_rx if mode == "wifi" else getattr(board, mode)
    original = {"calib-mode": 1, "channel-primary": 1, "channel-secondary": 0} if mode == "wifi" else {"channel": 1, "reference_mode": 1, "rf_switch": 2, "reference_address": "02:00:00:00:00:01", "phy": "LE2M"}
    state = original.copy()
    radio.get_config.side_effect = state.copy
    write = radio.set_reference_config if mode == "wifi" else radio.set_config
    write.side_effect = state.update
    with pytest.raises(TimeoutError), ExitStack() as cleanup:
        address = prepare_packet_reference(cleanup, board, mode, 6)
        assert board.control.post_json.call_args.args == ("set_controller_mode", {"mode": mode})
        if mode == "wifi":
            # The generator follows the channel. The configured policy stays.
            assert state["channel-primary"] == 6 and state["calib-mode"] == 1
        else:
            assert state["channel"] == 6 and state["rf_switch"] == 1
            assert address == original["reference_address"]
        raise TimeoutError
    assert state == original
    board.control.post_json.assert_called_with("set_controller_mode", {"mode": "iq"})


@pytest.mark.parametrize("mode", ["wifi", "wifi_iq", "ble"])
def test_manual_policy_switches_the_generator_on_and_puts_it_back(mode):
    from espargos.hardware.control_api import ControllerResources

    board = Mock(host="master", api_version=(6, 3))
    board.api = ControllerResources(board.control, minor=3)
    radio = board.wifi_rx if mode == "wifi" else getattr(board, mode)
    radio.get_config.return_value = {"calib-mode": 3} if mode == "wifi" else {"reference_mode": 3, "reference_address": "02:00:00:00:00:01"}
    found = {"profile": "wifi", "policy": 3, "transmitting": False, "channel": 3, "secondary": 0, "phy_rate": 16, "power_dbm": 8.5, "gain_qdb": 34, "interval_ms": 10}
    board.control.get_json.side_effect = lambda path: found if path.endswith("reference/packets") else {"mode": "wifi"}
    board.control.post_json.return_value = "ok"
    with ExitStack() as cleanup:
        address = prepare_packet_reference(cleanup, board, mode, 6)
        assert address == (None if mode == "wifi" else "02:00:00:00:00:01")
        expected = {"profile": mode, "channel": 6, "transmitting": True}
        if mode != "ble":
            expected.update(secondary=0, phy_rate=16 if mode == "wifi" else 11)
        assert board.control.post_json.call_args.args == ("api/v6/reference/packets", expected)
    posts = [c.args for c in board.control.post_json.call_args_list]
    # The generator goes off, the controller returns to its mode, and the generator gets back the settings it had there.
    assert posts[-1] == ("api/v6/reference/packets", {"profile": "wifi", "channel": 3, "secondary": 0, "phy_rate": 16, "gain_qdb": 34, "interval_ms": 10, "transmitting": False})
    assert ("api/v6/reference/packets", {"profile": mode, "transmitting": False}) in posts
    # The policy is the user's setting. Nothing writes it.
    radio.set_reference_config.assert_not_called()
    assert all("calib-mode" not in c.args[1] and "reference_mode" not in c.args[1] for c in board.control.post_json.call_args_list)


def test_policies_that_keep_the_generator_off_are_explained():
    board = Mock(host="master", api_version=(6, 3))
    board.wifi_rx.get_config.return_value = {"calib-mode": 0, "channel-primary": 1, "channel-secondary": 0}
    with ExitStack() as cleanup, pytest.raises(ValueError, match='"Never" keeps the reference generator off'):
        prepare_packet_reference(cleanup, board, "wifi", 6)
    board.wifi_rx.get_config.return_value = {"calib-mode": 1, "channel-primary": 1, "channel-secondary": 0}
    with ExitStack() as cleanup, pytest.raises(ValueError, match="for its own sensors only"):
        prepare_packet_reference(cleanup, board, "wifi", 6, receives=False)
    board.wifi_rx.set_reference_config.assert_not_called()


def test_older_policies_are_advised_against_once(caplog):
    import logging
    from espargos.hardware import controller_reference

    controller_reference._advised.clear()
    old = Mock(host="old", api_version=(6, 2))
    new = Mock(host="new", api_version=(6, 3))
    for board in (old, new):
        board.wifi_rx.get_config.return_value = {"calib-mode": 2}
    with caplog.at_level(logging.WARNING, logger="pyespargos.reference"):
        for board in (old, new, old, new):
            assert controller_reference.reference_policy(board, "wifi") == 2
    assert len(caplog.records) == 2
    assert "Update the firmware" in caplog.records[0].message and 'Select "Manual"' in caplog.records[1].message


def manual_reference(policy=3, version=(6, 3)):
    from espargos.hardware.control_api import ControllerResources
    from espargos.reference import Reference

    board = Mock(host="master", api_version=version)
    board.api = ControllerResources(board.control, minor=version[1])
    board.wifi_rx.get_config.return_value = {"calib-mode": policy, "channel-primary": 3, "channel-secondary": 0}
    board.iq.get_reference.return_value = {"mode": "off"}
    output = {"profile": "wifi", "policy": policy, "transmitting": False, "channel": 3, "secondary": 0, "phy_rate": 16, "power_dbm": 8.5, "gain_qdb": 34, "interval_ms": 10}
    replies = {"api/v6/reference/packets": output, "api/v6/roles/controller": {"mode": "wifi"}, "api/v6/reference/iq": {"mode": "off"}}
    board.control.get_json.side_effect = lambda path: replies[path]

    def post(path, body):
        if path == "api/v6/reference/packets":
            output.update({key: value for key, value in body.items() if key != "profile"})
        return "ok"

    board.control.post_json.side_effect = post
    pool = Mock(master_for=Mock(return_value=board))
    pool._lock = ExitStack()
    return Reference(pool, None), board, output


def test_reference_object_switches_packets_under_the_manual_policy():
    reference, board, output = manual_reference()
    reference.configure("packets", channel=6, interval_s=0.02)
    assert board.control.post_json.call_args.args == ("api/v6/reference/packets", {"profile": "wifi", "channel": 6, "interval_ms": 20, "transmitting": True})
    state = reference.configuration()
    assert (state["signal"], state["channel"], state["interval_s"], state["power"]) == ("packets", 6, 0.02, 34)
    reference.configure(channel=11)
    assert output["transmitting"] and output["channel"] == 11
    reference.configure("off")
    assert not output["transmitting"] and reference.configuration()["signal"] == "off"
    board.wifi_rx.set_reference_config.assert_not_called()

    # Closing ends packets that this object switched on.
    reference.configure("packets")
    reference._close()
    assert not output["transmitting"]


def test_reference_object_leaves_packets_to_the_controller_under_other_policies():
    for version in ((6, 3), (6, 2)):
        reference, board, output = manual_reference(policy=2, version=version)
        reference.configure("packets", channel=6)
        board.wifi_rx.set_reference_config.assert_called_once_with({"channel-primary": 6})
        assert all("reference/packets" not in call.args[0] for call in board.control.post_json.call_args_list)
        assert reference.configuration()["signal"] == "packets"


def test_manual_wifi_iq_calibration_restores_hidden_packet_settings():
    board = Mock(host="master", api_version=(6, 4))
    board.wifi_iq.get_config.return_value = {"reference_mode": 3, "reference_address": "02:00:00:00:00:01"}
    saved = {"profile": "wifi_iq", "channel": 1, "secondary": 0, "phy_rate": 11, "gain_qdb": -28, "interval_ms": 10, "transmitting": False}
    board.api.read.side_effect = [{"profile": "iq"}, {"mode": "iq"}, saved]
    with ExitStack() as cleanup:
        prepare_packet_reference(cleanup, board, "wifi_iq", 6, secondary=2)
        assert board.api.post.call_args.args == ("reference/packets", {"profile": "wifi_iq", "channel": 6, "secondary": 2, "phy_rate": 16, "transmitting": True})
    assert [c.args for c in board.api.post.call_args_list[-2:]] == [("reference/packets", saved), ("roles/controller", {"mode": "iq"})]
