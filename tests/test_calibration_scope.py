import pytest
import unittest
from dataclasses import replace
import numpy as np
from espargos.calibration import *


class ScopeTests(unittest.TestCase):
    def setUp(self):
        self.state = CalibrationState(Sensor("a", 0), "iq_tx", 2380e6, 80e6, 123, 456)
        self.c = SensorCorrection(self.state, 0.3, 1e-9)
        self.result = Calibration((CalibrationGroup((self.c,)),))

    def test_stale_config_is_rejected(self):
        self.assertTrue(self.result.covers([self.state]))
        for change in [dict(mode="iq_rx"), dict(frequency_hz=2437e6), dict(sample_rate_hz=40e6), dict(boot_id=124), dict(epoch=457), dict(settings=(("filter", 1),))]:
            state = replace(self.state, **change)
            self.assertFalse(self.result.covers([state]))
            with self.assertRaises(KeyError):
                self.result.correction(state)

    def test_independent_groups_and_subsets(self):
        other = replace(self.c, state=replace(self.state, sensor=Sensor("b", 3), frequency_hz=2437e6))
        rx = replace(self.c, state=replace(self.state, mode="iq_rx"))
        combined = self.result.merge(Calibration((CalibrationGroup((other,)), CalibrationGroup((rx,)))))
        self.assertEqual(len(combined.groups), 3)
        selected = combined.select([Sensor("b", 3)], "tx", 2437e6)
        self.assertEqual(selected.groups[0].corrections, (other,))
        self.assertEqual(selected.groups[0].reference_id, combined.groups[1].reference_id)
        fresh = replace(self.c, state=replace(self.state, epoch=999))
        updated = combined.merge(Calibration((CalibrationGroup((fresh,)),)))
        self.assertFalse(updated.covers([self.state]))
        self.assertTrue(updated.covers([fresh.state, other.state, rx.state]))

    def test_duplicate_and_nonfinite_rejected(self):
        with self.assertRaises(ValueError):
            replace(self.c, delay_s=float("nan"))

    def test_rx_model_matches_existing_correction(self):
        from espargos.sensor_calibration import SensorCalibration

        m = SensorCalibration((1, 2, 4), np.ones((1, 2, 4)) * 2e-9, np.ones((1, 2, 4)) * 0.3, 2380e6, reference_path_delays=np.ones((1, 2, 4)) * 1e-9)
        c = SensorCorrection(replace(self.state, mode="iq_rx"), -0.3 - 2 * np.pi * 2380e6 * 1e-9, -1e-9)
        f = np.array([2360e6, 2380e6, 2400e6])
        np.testing.assert_allclose(c.response(f), m.phase_time_correction(f)[0, 0, 0], atol=1e-7)


if __name__ == "__main__":
    unittest.main()


def _measurements():
    from espargos import ClockGroup

    clock = ClockGroup("board")
    states = [CalibrationState(Sensor("board", i), "wifi", 2432e6, 20e6, 1, 3) for i in range(6)]

    def measure(indices, offset=(0, 0)):
        corrections = tuple(SensorCorrection(states[i], 0.3 * i + offset[0], i * 1e-9 + offset[1]) for i in indices)
        return Calibration((CalibrationGroup(corrections, clock_group=clock),))

    return states, measure


def _relative(response):
    return response / response[:1]


def test_groups_sharing_a_sensor_resolve_as_one_reference_and_chain():
    states, measure = _measurements()
    grid = np.linspace(2422e6, 2442e6, 31)
    left, right, third = measure([0, 1], (0.8, 9e-9)), measure([2, 3], (-1.1, -3e-9)), measure([4, 5], (0.25, 2e-9))
    separate = left.merge(right)
    with pytest.raises(ValueError):
        separate.resolve(states[:4])
    assert len(separate.partition(states[:4])) == 2

    joined = separate.merge(measure([1, 2], (0.4, 1e-9)))
    group = joined.resolve(states[:4])
    # The oldest group is the frame: its corrections are kept exactly and its reference names the result.
    assert group.reference_id == left.groups[0].reference_id
    # Every measurement that connects the sensors is a source, including the one that bridges the two groups.
    assert group.method == "joined" and group.sources == tuple(g.reference_id for g in joined.groups)
    np.testing.assert_allclose(joined.response(states[:2], grid), left.response(states[:2], grid))
    expected = measure(range(6))
    np.testing.assert_allclose(_relative(joined.response(states[:4], grid)), _relative(expected.response(states[:4], grid)), atol=1e-9)
    assert group.residual["phase_rad"] < 1e-9 and group.residual["delay_s"] < 1e-15

    larger = joined.merge(third).merge(measure([3, 5], (2.0, -4e-9)))
    np.testing.assert_allclose(_relative(larger.response(states, grid)), _relative(expected.response(states, grid)), atol=1e-9)
    assert larger.resolve(states).reference_id == left.groups[0].reference_id
    assert larger.covers(states)


def test_joining_reports_disagreement_and_needs_the_same_state():
    states, measure = _measurements()
    left = measure([0, 1, 2])
    skewed = Calibration((CalibrationGroup(tuple(SensorCorrection(states[i], 0.3 * i + (0.02 if i == 2 else 0), i * 1e-9) for i in (1, 2, 3)), clock_group=left.groups[0].clock_group),))
    group = left.merge(skewed).resolve(states[:4])
    # The two measurements of sensor 2 against sensor 1 differ by 0.02 rad. Least squares spreads that over the four corrections.
    assert group.residual["phase_rad"] == pytest.approx(0.005)

    relocked = replace(states[2], epoch=4)
    other = Calibration((CalibrationGroup((SensorCorrection(relocked, 0, 0), SensorCorrection(states[3], 0, 0)), clock_group=left.groups[0].clock_group),))
    merged = measure([0, 1, 2]).merge(other)
    # Sensor 2 was re-locked, so its old correction is gone and nothing links the two measurements.
    assert not merged.covers([states[2]])
    with pytest.raises((KeyError, ValueError)):
        merged.resolve([states[0], states[3]])


def test_save_and_load_round_trip(tmp_path):
    states, measure = _measurements()
    saved = measure([0, 1], (0.8, 9e-9)).merge(measure([1, 2]))
    path = tmp_path / "calibration.json"
    saved.save(path)
    loaded = Calibration.load(path)
    grid = np.linspace(2422e6, 2442e6, 5)
    assert loaded.covers(states[:3])
    np.testing.assert_allclose(loaded.response(states[:3], grid), saved.response(states[:3], grid))
    assert [g.reference_id for g in loaded.groups] == [g.reference_id for g in saved.groups]
    assert loaded.resolve(states[:3]).reference_id == saved.resolve(states[:3]).reference_id


def test_store_versions_notifies_and_reports_coverage():
    from types import SimpleNamespace
    from espargos.calibration import CalibrationStore

    states, measure = _measurements()
    tracked = {s.sensor: s for s in states[:2]}
    pool = SimpleNamespace(_tracked_states=lambda: tracked, _refer_to_antennas=lambda measured: measured)
    store = CalibrationStore(pool)
    seen = []
    handle = store.on_change(lambda changed: seen.append(changed.version))
    assert not store.covers(states[:2])
    store.publish(measure([0, 1]))
    assert store.covers(states[:2]) and store.covers(SimpleNamespace(sensors=[s.sensor for s in states[:2]]))
    assert not store.covers(SimpleNamespace(sensors=[s.sensor for s in states[:3]]))
    version = store.version
    store.forget([states[0].sensor])
    assert store.version > version and not store.covers(states[:1]) and store.covers(states[1:2])
    assert seen == sorted(seen) and len(seen) == 2
    handle.close()
    store.forget()
    assert len(seen) == 2 and not store.groups
