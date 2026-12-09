"""Pool WiFi calibration preserves CSI correction and timestamp association."""

from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
from espargos.calibration import Sensor, CalibrationState
from espargos.wifi.native.calibration import CSICalibration
from espargos.wifi.native.scoped_calibration import calibrate, states
from espargos.wifi.transceiver import CalibrationError


class WiFiPoolCalibrationTests(unittest.TestCase):
    def setUp(self):
        # The fakes deliver their packets only in the final snapshot.
        waiting = patch("espargos.wifi.native.scoped_calibration.RECEPTION_WAIT_S", 0.05)
        waiting.start()
        self.addCleanup(waiting.stop)
        self.boards = []
        for i in range(2):
            board = Mock(host=f"board{i}", api_version=(4, 4))
            board.revision.sensor_index_to_row_col.side_effect = lambda a: (a // 4, a % 4)
            board.revision.calib_trace_delays = np.arange(8).reshape(2, 4) * 0.1e-9
            board.wifi_rx.get_config.return_value = {"channel-primary": 5, "channel-secondary": 0}
            board.iq.get_config.return_value = {"modes": ["wifi"] * 8}
            self.boards.append(board)
        shape = (2, 2, 4)
        self.model = CSICalibration(self.boards, 5, 0, np.arange(16).reshape(shape) * 1e-8, np.arange(16).reshape(shape) * 0.2, board_cable_lengths=[0, 1.5], board_cable_vfs=[0.76, 0.76])
        self.before = {Sensor(b.host, a): CalibrationState(Sensor(b.host, a), "wifi", 2432e6, 20e6, 10, 1, (("primary", 5), ("secondary", 0), ("gain_phase", True))) for b in self.boards for a in range(8)}
        from clock_group_helpers import connected_pool
        from espargos.wifi.transceiver import WiFiTransceiver

        self.owner = connected_pool(self.boards)
        self.receiver = WiFiTransceiver(self.owner)
        self.receiver._run = Mock()
        self.receiver._wifi_calibration_epochs = {a: state.epoch for a, state in self.before.items()}
        self.cables = dict(cable_lengths=[0, 1.5], cable_velocity_factors=[0.76, 0.76])
        for b in self.boards:
            b.wifi_rx.get_config.return_value["calib-mode"] = 1

    def measure(self):
        self.owner.reference_cables = self.cables
        result = calibrate(self.receiver, sensors=self.before.keys(), duration=0.001, **self.cables)
        self.owner.calibrations.publish(result)  # The pool publishes what a mode measured.
        return result

    def test_one_measurement_preserves_array_model_and_scoped_response(self):
        def offsets(clusters, positions, primary, secondary):
            return ([self.model.timing_offsets[p] for p in positions], [self.model.phase_offsets[p] for p in positions])

        with patch("espargos.wifi.native.scoped_calibration.states", return_value=self.before), patch("espargos.wifi.native.scoped_calibration.estimate", offsets):
            result = self.measure()
        self.assertEqual(len(result.groups), 1)
        self.assertEqual(result.groups[0].clock_group, self.owner.clock_groups[0])
        frequencies = np.array([2425e6, 2432e6, 2439e6])
        expected = self.model.phase_time_correction(frequencies)
        actual = np.stack([result.correction(s).response(frequencies) for s in self.before.values()])
        np.testing.assert_allclose(actual, expected.reshape(16, -1), atol=1e-7)
        np.testing.assert_allclose(self.receiver.calibration.phase_time_correction(frequencies), expected)
        self.assertTrue(self.receiver.timestamp_association_available)

    def test_first_array_position_is_the_time_origin_on_rotated_boards(self):
        for board in self.boards:
            board.revision.sensor_index_to_row_col.side_effect = lambda a: divmod(7 - a, 4)
        with patch("espargos.wifi.native.scoped_calibration.states", return_value=self.before), patch("espargos.wifi.native.scoped_calibration.estimate", return_value=(np.arange(16), np.zeros(16))) as estimate:
            self.measure()
        self.assertEqual(estimate.call_args.args[1][0], (0, 0, 0))
        self.assertEqual(self.receiver.calibration.timing_offsets[0, 0, 0], 0)

    def test_changed_boot_rejects_result(self):
        after = dict(self.before)
        antenna = next(iter(after))
        after[antenna] = replace(after[antenna], boot_id=11)
        with patch("espargos.wifi.native.scoped_calibration.states", side_effect=[self.before, self.before, after]), patch("espargos.wifi.native.scoped_calibration.estimate", return_value=(np.zeros(16), np.zeros(16))):
            with self.assertRaises(CalibrationError):
                self.measure()
        self.assertFalse(self.receiver._measured_times)
        self.assertIsNone(self.receiver.calibration)

    def test_reference_channel_restored_after_measurement_failure(self):
        self.boards[0].wifi_rx.get_config.return_value["channel-primary"] = 11
        with patch("espargos.wifi.native.scoped_calibration.states", return_value=self.before), patch("espargos.wifi.native.scoped_calibration.estimate", side_effect=RuntimeError("capture failed")):
            with self.assertRaisesRegex(RuntimeError, "capture failed"):
                self.measure()
        self.boards[0].wifi_rx.set_reference_config.assert_called_with({"channel-primary": 11, "channel-secondary": 0})

    def test_api3_states_do_not_require_iq_or_channel_override_endpoints(self):
        board = self.boards[0]
        board.api_version = (3, 0)
        receiver = SimpleNamespace(boards=[board], _gain_phase_enabled=True, _wifi_calibration_epochs={Sensor(board.host, a): 1 for a in range(8)})
        current = states(receiver)
        self.assertEqual(len(current), 8)
        self.assertTrue(all(s.boot_id == 0 for s in current.values()))
        board.control.get_json.assert_not_called()
        board.wifi_rx.get_channel_overrides.assert_not_called()
