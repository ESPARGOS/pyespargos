import numpy as np
import pytest

from espargos import BLEBacklog, Pool
from test_ble_api import FakeBoard


def test_progressive_delivery_revises_the_original_row():
    board = FakeBoard()
    early, revisions, final, scoped = [], [], [], []
    with Pool([board]) as pool:
        source = pool.ble.packets
        require_four = lambda packet: packet.completion.sum() >= 4
        source.subscribe(early.append, delivery="first", predicate=require_four)
        source.subscribe(revisions.append, delivery="updates", predicate=require_four)
        source.subscribe(final.append)
        source.subscribe(scoped.append, antennas=pool.select(antennas=[0, 1]))
        with BLEBacklog(source, fields=["completion"], predicate=require_four) as log:
            for start in (0, 4):
                for a in range(start, start + 4):
                    board.emit(a)
                pool.run(0)
            assert [r.completion.sum() for r in revisions] == [4, 8]
            assert revisions[0].id is revisions[1].id
            assert revisions[0].revision < revisions[1].revision
            assert len(early) == len(final) == len(scoped) == 1
            assert not scoped[0].complete
            assert scoped[0].expected_sensors_present and scoped[0].completion.sum() == 2
            assert np.all(scoped[0].rf_switch_state[~scoped[0].completion] == 255)
            assert log.total_appended == 1 and log.get("completion").all()


def test_equivalent_antenna_selections_share_a_snapshot():
    board = FakeBoard()
    first, same, other = [], [], []
    with Pool([board]) as pool:
        source = pool.ble.packets
        for antennas, received in (([0, 1], first), ([1, 0], same), ([0], other)):
            source.subscribe(received.append, antennas=pool.select(antennas=antennas), delivery="updates")
        for a in range(2):
            board.emit(a)
        pool.run(0)
        assert first[0] is same[0]
        assert first[0].completion.sum() == 2 and other[0].completion.sum() == 1


@pytest.mark.parametrize("evict", ["overwrite", "clear", "resize"])
def test_late_antenna_cannot_resurrect_evicted_cluster(evict):
    board = FakeBoard()
    with Pool([board]) as pool, BLEBacklog(pool.ble.packets, fields=["completion"], size=2) as log:
        for index in range(3 if evict == "overwrite" else 2):
            board.emit(0, sequence=index + 1, time_us=(index + 1) * 5000)
            pool.run(0)
        if evict == "clear":
            log.clear()
        if evict == "resize":
            log.size = 1
        before = log.get("completion")
        version = log.version
        board.emit(1, sequence=1, time_us=5000)
        pool.run(0)
        np.testing.assert_array_equal(before, log.get("completion"))
        assert log.version == version
