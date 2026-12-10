import logging
import threading
import time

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
