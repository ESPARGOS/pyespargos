"""Calibration lookup and selection invariants, without hardware."""

from dataclasses import replace
from types import SimpleNamespace
from clock_group_helpers import connected_pool
import unittest
from unittest.mock import Mock, patch

import numpy as np

from espargos.calibration import Sensor, SensorCorrection, Calibration, CalibrationGroup, CalibrationState, CalibrationError
from espargos.iq.calibration.scope import CalibrationScope


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        self.states = [CalibrationState(Sensor("array", a), "iq_rx", 2.4e9, 80e6, 1, 10) for a in range(2)]
        self.result = Calibration((CalibrationGroup(tuple(SensorCorrection(s, a * np.pi / 2, a * 25e-9) for a, s in enumerate(self.states))),))

    def test_response_orders_rows_and_uses_rf_frequencies(self):
        actual = self.result.response(self.states[::-1], [2.4e9, 2.41e9])
        np.testing.assert_allclose(actual, [[1j, 1], [1, 1]], atol=1e-14)
        self.assertEqual(self.result.response([], [2.4e9]).shape, (0, 1))
        with self.assertRaises(KeyError):
            self.result.response([replace(self.states[0], epoch=11)], [2.4e9])
        with self.assertRaises(ValueError):
            self.result.response(self.states, [[2.4e9]])

    def test_partial_remeasurement_joins_and_iq_preflight_rejects_it(self):
        updated = Calibration((CalibrationGroup((SensorCorrection(self.states[0], 0.2, 1e-9),)),))
        merged = self.result.merge(updated)
        # A measurement of some sensors in unchanged states is kept beside the group it overlaps.
        self.assertEqual(len(merged.groups), 2)
        self.assertEqual(merged.resolve(self.states).reference_id, self.result.groups[0].reference_id)
        # IQ measurements re-lock their sensors, so the pool refuses a partial one up front.
        with self.assertRaisesRegex(ValueError, "array/1"):
            self.result._check_replacement([(self.states[0].sensor, "rx", 2.4e9)])
        self.assertEqual(len(self.result.select(sensors=[self.states[0].sensor]).groups[0].corrections), 1)

    def test_complete_replacement_and_extension(self):
        extra = replace(self.states[0], sensor=Sensor("array", 2))
        updated = Calibration((CalibrationGroup(tuple(SensorCorrection(s, 0, 0) for s in [*self.states, extra])),))
        self.assertEqual(self.result.merge(updated).groups, updated.groups)

    def test_independent_groups_require_separate_processing(self):
        separate = Calibration(tuple(CalibrationGroup((c,)) for c in self.result.groups[0].corrections))
        with self.assertRaisesRegex(ValueError, "independent calibration references"):
            separate.response(self.states, [2.4e9])
        self.assertEqual(separate.response(self.states[:1], [2.4e9]).shape, (1, 1))
        # Measuring the full union replaces both independent groups.
        self.assertEqual(separate.merge(self.result).groups, self.result.groups)

    def test_remeasurement_invalidates_dependent_timing(self):
        tx = replace(self.states[0], mode="iq_tx")
        calibrated = self.result.merge(Calibration((CalibrationGroup((SensorCorrection(tx, 0, 0),)),)))
        calibrated = calibrated.merge(Calibration(relations=calibrated.tx_rx_relations({tx: 1e-9}, self.states)))
        self.assertEqual(len(calibrated.relations), 1)
        # Measuring the receiver of the relation again in a new state ends the relation.
        relocked = [replace(state, epoch=state.epoch + 1) for state in self.states]
        newer = Calibration((CalibrationGroup(tuple(SensorCorrection(state, 0, 0) for state in relocked)),))
        self.assertEqual(calibrated.merge(newer).relations, ())

    def test_pool_rejects_overlap_before_acquisition(self):
        from espargos.pool import SensorSelection

        config = dict(modes=["iq_rx"] * 8, adc_decimation=1, receivers=[dict(rf_freq_hz=2.4e9)] * 8)
        board = SimpleNamespace(host="array", api_version=(4, 4), iq=SimpleNamespace(get_config=lambda: config), sensor_modes=lambda: tuple(config["modes"]))
        owner = connected_pool([board])
        owner._read_clocks = Mock()
        owner._phase_delay_calibration = self.result
        with patch("espargos.iq.calibration.orchestration._rpc", return_value={"sensors": [{}] * 8}) as rpc:
            with self.assertRaisesRegex(ValueError, "complete calibration group"):
                SensorSelection(owner, [self.states[0].sensor]).calibrate()
            self.assertEqual([call.args[1] for call in rpc.call_args_list], ["iq/tx"])
        self.assertIs(owner.calibrations.snapshot, self.result)

    def test_geometric_beam_requires_common_tx_reference(self):
        from espargos.steering import Bartlett, Beamspace
        from espargos.iq.tx.signals import TXSignals, TXSignal, _SignalSettings
        from espargos.iq.tx.waveforms import CW

        sensors = [dict(antid=a, applied_mode="iq_tx", enabled=True, frequency_hz=2.4e9, boot_id=1, origin_ns=10, samples=256) for a in range(8)]
        states = [CalibrationState.from_tx_status("array", s) for s in sensors[:2]]
        separate = Calibration(tuple(CalibrationGroup((SensorCorrection(s, 0, 0),)) for s in states))
        tx = SimpleNamespace(owner=SimpleNamespace(calibrations=separate), boards=[SimpleNamespace(host="array")], states=[dict(sensors=sensors)])
        tx.owner = connected_pool(tx.boards)
        tx.owner._phase_delay_calibration = separate
        signals = TXSignals(tx)
        signals._items = [TXSignal(signals, _SignalSettings(CW(), 0.1, tuple(s.sensor for s in states), Bartlett(Beamspace.from_coordinates(0, 0))))]
        with self.assertRaisesRegex(CalibrationError, "FT: the transmitting sensors have no common reference"):
            signals._check_beam_calibration()
        tx.owner._phase_delay_calibration = Calibration((CalibrationGroup(tuple(g.corrections[0] for g in separate.groups)),))
        signals._check_beam_calibration()
        tx.owner._phase_delay_calibration = Calibration()
        signals._check_beam_calibration(preparing=True)
        with self.assertRaisesRegex(CalibrationError, "no transmit calibration for array/0, array/1"):
            signals._check_beam_calibration()


class ScopeTests(unittest.TestCase):
    def setUp(self):
        self.writes = [[], []]
        self.configs = [dict(coarse_synced=True, adc_decimation=1) for _ in range(2)]
        self.roles = [["iq_rx"] * 8 for _ in range(2)]
        self.mode_requests = [[], []]
        boards = [
            SimpleNamespace(
                host=f"board{i}",
                sensor_modes=lambda i=i: tuple(self.roles[i]),
                set_sensor_modes=lambda modes, timeout=10.0, i=i: self.mode_requests[i].append(modes),
                revision=SimpleNamespace(sensor_index_to_row_col=lambda a: divmod(a, 4)),
                iq=SimpleNamespace(get_config=lambda i=i: self.configs[i], set_config=self.writes[i].append),
            )
            for i in range(2)
        ]
        self.scope = CalibrationScope(SimpleNamespace(boards=boards), [Sensor("board1", a) for a in [2, 5]])

    def test_settings_and_modes_only_target_selected_sensors(self):
        self.roles[1][0] = "iq_tx"
        self.scope.apply_rx(dict(mode="iq", rf_freq_hz=2.4e9, rx_gain=30))
        self.assertEqual(self.writes[0], [])
        payload = self.writes[1][0]
        self.assertEqual([r["antid"] for r in payload["receivers"]], [2, 5])
        # Sensor modes do not travel with the IQ settings, and the other sensors keep theirs.
        self.assertNotIn("modes", payload)
        self.assertEqual(self.mode_requests, [[], [{2: "iq_rx", 5: "iq_rx"}]])
        self.assertEqual(self.scope.mask.sum(), 2)

    def test_subgroup_requires_existing_full_rate_grid(self):
        self.assertTrue(self.scope.check_sync(self.configs, self.roles))
        self.configs[1]["coarse_synced"] = False
        with self.assertRaisesRegex(ValueError, "existing synchronized grid"):
            self.scope.check_sync(self.configs, self.roles)
        self.configs[1]["coarse_synced_mask"] = (1 << 2) | (1 << 5)
        self.assertTrue(self.scope.check_sync(self.configs, self.roles))
        self.configs[1]["coarse_synced_mask"] = 1 << 5
        self.assertFalse(self.scope.has_grid(self.configs))
        self.configs[1].update(coarse_synced=True, adc_decimation=2)
        with self.assertRaisesRegex(ValueError, "80 MSa/s"):
            self.scope.check_sync(self.configs, self.roles)
        self.assertEqual(self.writes, [[], []])


if __name__ == "__main__":
    unittest.main()
