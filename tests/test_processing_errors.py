import logging
import threading
from unittest.mock import patch

import numpy as np
import pytest

from espargos.pool import Pool


def test_a_raising_callback_does_not_end_background_processing(caplog):
    pool = Pool.__new__(Pool)
    pool._processing_stop = threading.Event()
    calls = []

    def process():
        calls.append(None)
        if len(calls) == 1:
            raise IndexError("callback error")
        if len(calls) >= 4:
            pool._processing_stop.set()
        return 0

    pool._process = process
    with caplog.at_level(logging.ERROR, logger="pyespargos.pool"):
        pool._processing_loop()
    assert len(calls) == 4
    assert "A measurement callback raised" in caplog.text


def test_select_accepts_numpy_sensor_ids():
    pool = Pool(["a"])
    assert [a.index for a in pool.select(sensors=np.arange(2, 4)).sensors] == [2, 3]
    with pytest.raises(ValueError):
        pool.select(sensors=[True])


def test_bad_subscriber_does_not_block_other_events_or_receivers():
    from test_ble_api import FakeBoard

    board = FakeBoard()
    events = []

    def fail(packet):
        raise ValueError("subscriber failed")

    with Pool([board]) as pool:
        source = pool.ble.measurements
        source.subscribe(on_first=fail, on_update=events.append, on_final=events.append)
        source.subscribe(events.append, accept_when=fail)
        source.subscribe(events.append)
        for antenna in range(8):
            board.emit(antenna)

        with patch.object(pool.iq_rx, "_run", return_value=0) as run:
            with pytest.raises(ValueError, match="subscriber failed"):
                pool.run(0)
            run.assert_called_once()
        assert len(events) == 3
        assert all(event is events[0] for event in events)
        assert pool.run(0) == 0


def test_rejected_expiry_cannot_block_later_packets_or_cache_cleanup():
    from test_ble_api import FakeBoard

    board = FakeBoard()
    events = []

    def fail(packet):
        raise ValueError("predicate failed")

    with Pool([board]) as pool:
        rx = pool.ble
        rx.measurements.subscribe(events.append, accept_when=fail)
        rx.measurements.subscribe(events.append)
        for i in range(2):
            board.emit(sequence=i + 1, time_us=100_000 * (i + 1))
        pool.run(0)
        rx.settle_timeout = 0
        with pytest.raises(ValueError, match="predicate failed"):
            pool.run(0)
        assert len(events) == 2
        assert pool.run(0) == 0
