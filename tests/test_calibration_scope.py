import unittest
from dataclasses import replace
import numpy as np
from espargos.calibration import *


class ScopeTests(unittest.TestCase):
    def setUp(self):
        self.state = CalibrationState(Antenna("a", 0), "tx", 2380e6, 80e6, 123, 456)
        self.c = AntennaCorrection(self.state, 0.3, 1e-9)
        self.result = Calibration((CalibrationGroup((self.c,)),))

    def test_stale_config_is_rejected(self):
        self.assertTrue(self.result.covers([self.state]))
        for change in [dict(direction="rx"), dict(frequency_hz=2437e6), dict(sample_rate_hz=40e6), dict(boot_id=124), dict(epoch=457), dict(settings=(("filter", 1),))]:
            state = replace(self.state, **change)
            self.assertFalse(self.result.covers([state]))
            with self.assertRaises(KeyError):
                self.result.correction(state)

    def test_independent_groups_and_subsets(self):
        other = replace(self.c, state=replace(self.state, antenna=Antenna("b", 3), frequency_hz=2437e6))
        rx = replace(self.c, state=replace(self.state, direction="rx"))
        combined = self.result.merge(Calibration((CalibrationGroup((other,)), CalibrationGroup((rx,)))))
        self.assertEqual(len(combined.groups), 3)
        selected = combined.select([Antenna("b", 3)], "tx", 2437e6)
        self.assertEqual(selected.groups[0].corrections, (other,))
        self.assertEqual(selected.groups[0].reference_id, combined.groups[1].reference_id)
        fresh = replace(self.c, state=replace(self.state, epoch=999))
        updated = combined.merge(Calibration((CalibrationGroup((fresh,)),)))
        self.assertFalse(updated.covers([self.state]))
        self.assertTrue(updated.covers([fresh.state, other.state, rx.state]))

    def test_duplicate_and_nonfinite_rejected(self):
        with self.assertRaises(ValueError):
            Calibration((self.result.groups[0],) * 2)
        with self.assertRaises(ValueError):
            replace(self.c, delay_s=float("nan"))

    def test_rx_model_matches_existing_correction(self):
        from espargos.sensor_calibration import SensorCalibration

        m = SensorCalibration((1, 2, 4), np.ones((1, 2, 4)) * 2e-9, np.ones((1, 2, 4)) * 0.3, 2380e6, reference_path_delays=np.ones((1, 2, 4)) * 1e-9)
        c = AntennaCorrection(replace(self.state, direction="rx"), -0.3 - 2 * np.pi * 2380e6 * 1e-9, -1e-9)
        f = np.array([2360e6, 2380e6, 2400e6])
        np.testing.assert_allclose(c.response(f), m.phase_time_correction(f)[0, 0, 0], atol=1e-7)


if __name__ == "__main__":
    unittest.main()


def test_reference_alignment_preserves_group_responses_and_can_be_chained():
    from espargos import ClockGroup

    clock = ClockGroup("board")
    states = [CalibrationState(Antenna("board", i), "rx", 2432e6, 20e6, 1, 3) for i in range(6)]
    offsets = [(0.8, 9e-9), (-1.1, -3e-9), (0.25, 2e-9)]

    def measure(indices, offset):
        corrections = tuple(AntennaCorrection(states[i], 0.3 * i + offset[0], i * 1e-9 + offset[1]) for i in indices)
        return Calibration((CalibrationGroup(corrections, clock_group=clock),))

    left, right, third = (measure([i * 2, i * 2 + 1], offset) for i, offset in enumerate(offsets))
    reference = measure([1, 2], (0, 0))
    combined = left.align(right, using=reference)
    grid = np.linspace(2422e6, 2442e6, 31)
    expected = measure(range(6), (0, 0))
    np.testing.assert_allclose(combined.response(states[:4], grid), expected.response(states[:4], grid))
    larger = combined.align(third, using=measure([3, 5], (0, 0)))
    np.testing.assert_allclose(larger.response(states, grid), expected.response(states, grid))
    assert combined.groups[0].reference_id == reference.groups[0].reference_id
    assert left.correction(states[0]).delay_s == offsets[0][1]
    assert larger.diagnostics["sources"][0] is combined

    import pytest

    for bad_state in (replace(states[1], epoch=4), replace(states[1], boot_id=2), replace(states[1], sample_origin_ns=14)):
        bad = replace(reference.groups[0].corrections[0], state=bad_state)
        stale = Calibration((replace(reference.groups[0], corrections=(bad, reference.groups[0].corrections[1])),))
        with pytest.raises(ValueError, match="anchor state"):
            left.align(right, using=stale)
    for wrong in (left, measure([0, 1, 2], (0, 0)), measure([0], (0, 0))):
        with pytest.raises(ValueError, match="anchor"):
            left.align(right, using=wrong)
    with pytest.raises(ValueError, match="disjoint"):
        left.align(left, using=reference)
    with pytest.raises(ValueError, match="clock group"):
        left.align(Calibration((replace(right.groups[0], clock_group=None),)), using=reference)
