import struct
import zlib
from types import SimpleNamespace

import pytest

from espargos.board import Board
from espargos.hardware.sensor_status import decode
from espargos.trigger import trigger_setup


class Controller:
    api_version = (6, 6)

    def __init__(self, participants=16):
        self.api = self
        self.config = {"boot_sync": True}
        self.state = {"source": "legacy", "network": {"id": "ffddee9988776655", "participants": participants}}
        self.modes = ("wifi",) * 8
        self.writes = []

    def trigger_config(self):
        return dict(self.state)

    def set_trigger_source(self, source):
        self.state["source"] = source

    def sensor_modes(self):
        return self.modes

    def set_sensor_modes(self, values):
        self.modes = tuple(values.values())

    def read_radio(self, key):
        assert key == "wifi_iq/rx"
        return dict(self.config)

    def write_radio(self, key, values):
        self.writes.append(values)
        self.config.update(values)
        return self.read_radio(key)


def plans(boards):
    update = SimpleNamespace(trigger_endpoint="wifi_iq", rearm=None)
    return [(i, b, tuple(range(8)), b.modes, ("wifi_iq",) * 8, [update]) for i, b in enumerate(boards)]


@pytest.mark.parametrize("reason", ["split", "extra", "missing", "old_protocol"])
def test_auto_fallback_and_forced_failure(reason):
    a, b = boards = [Controller(), Controller()]
    if reason == "split":
        b.state["network"]["id"] = "1111222233334444"
    if reason == "extra":
        for board in boards:
            board.state["network"]["participants"] = 24
    if reason == "missing":
        b.state.pop("network")
    if reason == "old_protocol":
        b.api_version = (6, 5)
    with pytest.raises(ValueError), trigger_setup(None, plans(boards), "network"):
        pytest.fail()
    with trigger_setup(None, plans(boards), "auto"):
        assert all(b.state["source"] == "legacy" for b in boards)


def test_partial_entry_returns_to_wifi():
    boards = [Controller(), Controller()]
    endpoint = SimpleNamespace(_trigger_transition=set())
    with pytest.raises(RuntimeError), trigger_setup(SimpleNamespace(open_endpoint=lambda _: endpoint), plans(boards), None):
        assert endpoint._trigger_transition == {0, 1}
        boards[0].modes = ("wifi_iq",) * 8
        raise RuntimeError()
    assert not endpoint._trigger_transition
    assert all(b.state["source"] == "legacy" and b.modes == ("wifi",) * 8 for b in boards)


def test_board_reports_and_binary_status():
    network = {"id": "fedcba9812345678", "participants": 32}
    api = SimpleNamespace(read=lambda path: {"sensors": [{"antid": 3, "trigger_network": network}, {"antid": 2}]})
    assert Board.trigger_networks(SimpleNamespace(api_version=(6, 6), api=api)) == (None,) * 3 + (network,) + (None,) * 4
    assert Board.trigger_networks(SimpleNamespace(api_version=(5, 0))) == (None,) * 8
    raw = struct.pack("<4IHHQI", 0x32535453, 3, 10, 4, 62, 12, int(network["id"], 16), 32)
    assert decode(SimpleNamespace(sensor_index=3, payload=raw + struct.pack("<I", zlib.crc32(raw)))).trigger_network == network


def test_board_source_response():
    import json

    def post(path, body):
        assert path == "trigger" and body == {"source": "network"}
        return json.dumps({**body, "active": "off"})

    board = SimpleNamespace(api_version=(6, 6), api=SimpleNamespace(post=post))
    assert Board.set_trigger_source(board, "network") == {"source": "network", "active": "off"}
    with pytest.raises(ValueError):
        Board.set_trigger_source(board, "auto")


def test_wifi_trigger_public_names():
    from espargos.wifi.iq.control import get_config, set_config

    board = Controller(8)
    config = set_config(board, {"shared_trigger": False, "trigger_mask": 17})
    assert board.writes == [{"boot_sync": False, "boot_trigger_mask": 17}]
    assert config == get_config(board)
    assert not config["shared_trigger"] and config["trigger_mask"] == 17
    assert "boot_sync" not in config and "boot_trigger_mask" not in config


@pytest.mark.parametrize("role", ["wifi_iq", "iq_rx"])
def test_mode_plans_switch_once_with_resolved_source(role):
    from espargos.configuration import ConfigurationContext
    from espargos.iq.mode import IQRxMode
    from espargos.iq.rx.packet import DECIM_TO_FS
    from espargos.wifi.iq.mode import WiFiIQMode

    events = []

    class Array(Controller):
        def read_radio(self, key):
            if key == "iq/rx":
                return {"trigger": {"mode": "interval"}, "adc_decimation": next(iter(DECIM_TO_FS)), "capture_path": "wifi", "receivers": [{"rf_freq_hz": 2437000000}] * 8}
            return super().read_radio(key)

        def write_radio(self, key, values):
            events.append((self, key, values))

    mode = WiFiIQMode() if role == "wifi_iq" else IQRxMode()
    opts = {"channel": 6} if role == "wifi_iq" else {"trigger": {"mode": "signal"}}
    pool = SimpleNamespace(boards=[Array(), Array()], open_endpoint=lambda _: None)
    group = []
    for i, b in enumerate(pool.boards):
        ids = tuple(range(8))
        ctx = ConfigurationContext(pool, b, i, ids, b.modes, (role,) * 8, {})
        group.append((i, b, ids, b.modes, ctx.modes, [mode.plan(ctx, opts.copy())]))
    with trigger_setup(pool, group, None):
        assert all(b.state["source"] == "network" for b in pool.boards)
        assert not events
        for _, b, _, _, after, updates in group:
            updates[0].before_modes()
            b.modes = after
            events.append((b, "modes", role))
    assert [event[1] for event in events[:4]] == [("wifi_iq/rx" if role == "wifi_iq" else "iq/rx"), "modes"] * 2
    for _, _, settings in events[:4:2]:
        if role == "wifi_iq":
            assert settings == {"channel": 6}
        else:
            assert settings == {"trigger": {"mode": "signal"}}
    assert [event[2] for event in events[4:]] == ([{"rearm_signal": True}] * 2 if role == "iq_rx" else [])
