import concurrent.futures
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import espargos.iq.mode as iq_mode
import espargos.iq.tx.transmitter as transmitter


class Board:
    api_version = (6, 2)

    def __init__(self, host):
        self.host = host


def make_transmitter(boards, authorization):
    tx = transmitter.IQTransmitter.__new__(transmitter.IQTransmitter)
    tx.closed, tx.boards, tx._stream, tx._steering_runs, tx.capture = False, boards, None, {}, None
    tx.workers = concurrent.futures.ThreadPoolExecutor(1)
    tx.authorization = list(authorization)
    tx.read = lambda: None
    tx.signals = SimpleNamespace(_check_beam_calibration=lambda *a: None)
    tx.owner = SimpleNamespace(_lock=threading.RLock(), boards=boards)
    return tx


def test_mute_reaches_a_board_that_was_authorized_after_connecting():
    board, posts, authorized = Board("a"), [], [True]

    def rpc(b, path, payload=None):
        if path == "config/transmit-authorization":
            return {"authorized": authorized[0]}
        if payload is not None:
            posts.append(payload)
        return {"muted": True, "sensors": []}

    tx = make_transmitter([board], [False])
    with patch.object(transmitter, "_rpc", rpc):
        tx.mute(True)
        assert posts == [{"muted": True}]
        authorized[0], tx.authorization = False, [False]
        tx.mute(True)
        assert len(posts) == 1
        with pytest.raises(PermissionError):
            tx.mute(False)


def test_closing_the_mode_mutes_the_boards_after_one_that_fails():
    boards, muted = [Board("a"), Board("b")], []

    def rpc(board, path, payload=None):
        if board.host == "a":
            raise ConnectionError("unreachable")
        muted.append(board.host)

    mode = iq_mode.IQTxMode()
    pool = SimpleNamespace(open_endpoint=lambda name: None, mode_state=lambda m: {"transmitting": boards})
    with patch.object(iq_mode, "_rpc", rpc), pytest.raises(ConnectionError):
        mode.close(pool)
    assert muted == ["b"]
