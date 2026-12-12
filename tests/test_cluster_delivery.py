import time

import numpy as np
import pytest

from espargos import BLEBacklog, Pool
from test_ble_api import FakeBoard


def test_progressive_delivery_revises_the_original_row():
    board = FakeBoard()
    early, revisions, final, scoped = [], [], [], []
    with Pool([board]) as pool:
        source = pool.ble.measurements
        require_four = lambda packet: packet.completion.sum() >= 4
        source.subscribe(on_first=early.append, on_update=revisions.append, on_final=final.append, accept_when=require_four)
        source.subscribe(scoped.append, sensors=pool.select(sensors=[0, 1]))
        with BLEBacklog(source, fields=["completion"], accept_when=require_four) as log:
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
        source = pool.ble.measurements
        for antennas, received in (([0, 1], first), ([1, 0], same), ([0], other)):
            source.subscribe(on_update=received.append, sensors=pool.select(sensors=antennas))
        for a in range(2):
            board.emit(a)
        pool.run(0)
        assert first[0] is same[0]
        assert first[0].completion.sum() == 2 and other[0].completion.sum() == 1


@pytest.mark.parametrize("evict", ["overwrite", "clear", "resize"])
def test_late_antenna_cannot_resurrect_evicted_cluster(evict):
    board = FakeBoard()
    with Pool([board]) as pool, BLEBacklog(pool.ble.measurements, fields=["completion"], size=2) as log:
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


def test_timeout_notifies_final_even_after_the_last_revision_was_seen():
    board = FakeBoard()
    events = []
    with Pool([board]) as pool:
        source = pool.ble.measurements
        source.subscribe(on_first=lambda c: events.append(("first", c)), on_update=lambda c: events.append(("update", c)), on_final=lambda c: events.append(("final", c)))
        board.emit(0)
        pool.run(0)
        pool.ble.settle_timeout = 0
        pool.run(0)
        pool.run(0)
    assert [kind for kind, _ in events] == ["first", "update", "final"]
    first, update, final = (cluster for _, cluster in events)
    assert first is update
    assert final.settled and not final.complete
    assert final.id is first.id and final.revision == first.revision


def test_partial_updates_of_one_cluster_are_spaced_but_never_lost():
    board = FakeBoard()
    revisions, final = [], []
    with Pool([board]) as pool:
        pool.ble.measurements.subscribe(on_update=revisions.append, on_final=final.append)
        for antenna in range(3):
            board.emit(antenna)
            pool.run(0)
        # Reports that follow the first within the spacing join one later update.
        assert [r.completion.sum() for r in revisions] == [1]
        time.sleep(0.03)
        pool.run(0)
        assert [r.completion.sum() for r in revisions] == [1, 3]
        # Completion is never held back.
        for antenna in range(3, 8):
            board.emit(antenna)
        pool.run(0)
        assert [r.completion.sum() for r in revisions] == [1, 3, 8]
        assert len(final) == 1 and final[0].complete


@pytest.mark.parametrize("new_report", [False, True])
def test_timeout_only_reaches_subscribers_present_for_a_report(new_report):
    board = FakeBoard()
    early, late = [], []
    with Pool([board]) as pool:
        source = pool.ble.measurements
        source.subscribe(early.append)
        board.emit(0)
        pool.run(0)
        source.subscribe(late.append)
        if new_report:
            board.emit(1)
            pool.run(0)
        pool.ble.settle_timeout = 0
        pool.run(0)
    assert len(early) == 1
    assert len(late) == int(new_report)
