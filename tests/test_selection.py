"""Selecting sensors of a pool."""

from types import SimpleNamespace

import numpy as np
import pytest

from espargos import Sensor
from espargos.pool import SensorSelection

HOSTS = ("10.0.0.1", "10.0.0.2")


def _pool(names=("ba1", "ba2")):
    sensors = tuple(Sensor(host, a) for host in HOSTS for a in range(8))
    owner = SimpleNamespace(names=names, hosts=HOSTS, sensors=sensors)
    return SensorSelection(owner, sensors)


def _ids(selection):
    return [(HOSTS.index(a.host), a.index) for a in selection.sensors]


def test_indices_apply_to_every_selected_board():
    pool = _pool()
    assert _ids(pool.select(sensors=[0, 5])) == [(0, 0), (0, 5), (1, 0), (1, 5)]
    assert _ids(pool.select(boards="ba2", sensors=[np.int64(3)])) == [(1, 3)]
    assert len(pool.select(boards=["ba1", "10.0.0.2"]).sensors) == 16


def test_mapping_selects_different_sensors_per_board():
    pool = _pool()
    assert _ids(pool.select(sensors={"ba1": [0], "ba2": [5, 6]})) == [(0, 0), (1, 5), (1, 6)]
    assert _ids(pool.select(sensors={"10.0.0.1": 7})) == [(0, 7)]
    with pytest.raises(ValueError, match="Unknown board"):
        pool.select(sensors={"ba3": [0]})
    with pytest.raises(ValueError, match="0–7"):
        pool.select(sensors={"ba1": [8]})
    with pytest.raises(ValueError, match="boards"):
        pool.select(boards="ba1", sensors={"ba1": [0]})
    with pytest.raises(ValueError, match="outside"):
        pool.select(boards="ba1").select(sensors={"ba2": [0]})


def test_sensor_identities_accept_board_names():
    pool = _pool()
    assert _ids(pool.select(sensors=[Sensor("ba1", 0), Sensor("10.0.0.2", 5)])) == [(0, 0), (1, 5)]


def test_union_keeps_pool_order():
    pool = _pool()
    union = pool.select(boards="ba2", sensors=[5]) | pool.select(boards="ba1", sensors=[0])
    assert _ids(union) == [(0, 0), (1, 5)]
    with pytest.raises(ValueError, match="different pools"):
        pool.select(sensors=[0]) | _pool().select(sensors=[1])


def test_empty_selection_is_rejected():
    with pytest.raises(ValueError):
        _pool().select(sensors=[])
