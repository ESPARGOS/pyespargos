import numpy as np
import pytest

from espargos.delivery.backlog import BacklogField, SensorBacklog


def test_incremental_reads_follow_insertions_across_wrap_resize_and_clear():
    backlog = SensorBacklog((1, 2, 4), {"time": BacklogField((), np.int64, False, 0)}, size=3)
    backlog.append_datapoint({"time": 10})
    cursor = backlog.total_appended
    for stamp in (9, 12):
        backlog.append_datapoint({"time": stamp})
    cursor, (rows,) = backlog.get_since(["time"], cursor)
    assert rows.tolist() == [9, 12]
    rows[:] = 0
    assert backlog.get("time").tolist() == [10, 9, 12]

    for stamp in (12, 11, 14, 13):
        backlog.append_datapoint({"time": stamp})
    backlog.size = 2
    cursor, (rows,) = backlog.get_since(["time"], cursor)
    assert rows.tolist() == [14, 13]
    assert not backlog.get_since(["time"], cursor)[1][0].size
    backlog.clear()
    backlog.append_datapoint({"time": 8})
    assert backlog.get_since(["time"], cursor)[1][0].tolist() == [8]
    with pytest.raises(ValueError, match="cursor"):
        backlog.get_since(["time"], cursor + 2)


def test_failed_resize_preserves_current_snapshot_and_cursor(monkeypatch):
    backlog = SensorBacklog((1, 2, 4), {"x": BacklogField((), np.int64, False, 0)}, size=2)
    backlog.append_datapoint({"x": 7})

    def out_of_memory(size, spec):
        raise MemoryError

    monkeypatch.setattr(backlog, "_allocate_field", out_of_memory)
    with pytest.raises(MemoryError):
        backlog.size = 10
    assert backlog.size == 2
    assert backlog.total_appended == 1
    assert backlog.get("x").tolist() == [7]


@pytest.mark.parametrize("size", [1, 3])
def test_failed_append_preserves_retained_measurements(size):
    fields = {"seq": BacklogField((), np.int64, False, -1), "iq": BacklogField((2,), np.complex64, False, np.nan)}
    backlog = SensorBacklog((1, 2, 4), fields, size=size)
    for seq in range(2 * size):
        backlog.append_datapoint({"seq": seq, "iq": [seq, -seq]})

    cursor = backlog.total_appended
    previous = backlog.get_multiple(fields)
    notifications = []
    backlog.add_update_callback(lambda: notifications.append(backlog.total_appended))
    with pytest.raises(ValueError):
        backlog.append_datapoint({"seq": cursor, "iq": [1, 2, 3]})

    for actual, expected in zip(backlog.get_multiple(fields), previous):
        np.testing.assert_array_equal(actual, expected)
    assert backlog.total_appended == cursor
    assert not notifications

    backlog.append_datapoint({"seq": cursor})
    assert notifications == [cursor + 1]
    assert backlog.get("seq").tolist() == list(range(cursor - size + 1, cursor + 1))
    assert np.isnan(backlog.get_latest("iq")).all()


def test_clear_releases_objects_and_preserves_storage_for_reuse():
    import weakref

    backlog = SensorBacklog((1, 2, 4), {"capture": BacklogField((), object, False, None)}, size=2)
    refs = []
    for _ in range(3):
        data = np.ones(512, np.complex64)
        refs.append(weakref.ref(data))
        backlog.append_datapoint({"capture": data})
    del data
    backlog.clear()
    assert all(ref() is None for ref in refs)
    backlog.append_datapoint({})
    assert backlog.get("capture").tolist() == [None]


def test_standalone_backlog_can_be_closed_repeatedly():
    with SensorBacklog((1, 2, 4), {"time": BacklogField((), np.int64, False, 0)}) as backlog:
        backlog.append_datapoint({"time": 1})
    backlog.close()


def test_failing_update_callback_does_not_skip_other_listeners():
    backlog = SensorBacklog((1, 2, 4), {"time": BacklogField((), np.int64, False, 0)})
    calls = []

    def fail():
        raise ValueError("update failed")

    backlog.add_update_callback(fail)
    backlog.add_update_callback(lambda: calls.append(backlog.total_appended))
    with pytest.raises(ValueError, match="update failed"):
        backlog.append_datapoint({"time": 1})
    assert calls == [1]
