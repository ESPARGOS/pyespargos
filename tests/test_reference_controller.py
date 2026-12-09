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
        b._resources = LegacyControllerResources(Mock())
        b.revision = Mock()
        b.revision.sensor_index_to_row_col.side_effect = lambda a: divmod(a, 4)
        b.iq, b.ble, b.wifi_iq, b.wifi_rx, b.wifi_tx = (Mock() for _ in range(5))
        b.wifi_rx.get_config.return_value = {"calib-source": 1 if b.host == "master" else 2}
        b.iq.get_config.return_value = {"modes": ["wifi", "wifi_iq", "ble", "iq_rx", "iq_tx", "wifi", "wifi", "wifi"]}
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
        with patch("espargos.configuration._wait"):
            pool.apertures["panel"].configure(mode="ble")
        master.iq.set_config.assert_not_called()
        master.ble.set_config.assert_not_called()
    master.close.assert_called_once()


@pytest.mark.parametrize("mode", ["wifi", "wifi_iq", "ble"])
def test_packet_master_restored_when_acquisition_fails(mode):
    board = Mock(host="master", api_version=(6, 2))
    board._resources = LegacyControllerResources(board.control)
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
            assert state["channel-primary"] == 6 and state["calib-mode"] == 2
        else:
            assert state["channel"] == 6 and state["rf_switch"] == 1
            assert address == original["reference_address"]
        raise TimeoutError
    assert state == original
    board.control.post_json.assert_called_with("set_controller_mode", {"mode": "iq"})
