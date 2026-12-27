import unittest
from unittest.mock import Mock

from espargos.hardware.control_api import ControllerResources
from espargos.hardware.control_legacy import LegacyControllerResources
from espargos.hardware.sensor import RFSwitchState


class ControlResourcesTest(unittest.TestCase):
    def setUp(self):
        self.control = Mock()
        self.control.post_json.return_value = "ok"
        self.api = ControllerResources(self.control)

    def test_scoped_iq_settings_use_one_request(self):
        self.api.write_radio(
            "iq/rx",
            {
                "rf_switch": {2: 1, 6: 3},
                "receivers": [{"antid": 2, "rx_gain": 30}, {"antid": 4, "rx_gain": 20}],
            },
        )
        self.control.post_json.assert_called_once_with(
            "api/v6/iq/rx",
            {
                "sensors": [
                    {"antid": 2, "input": "reference", "rx_gain": 30},
                    {"antid": 4, "rx_gain": 20},
                    {"antid": 6, "input": "left"},
                ]
            },
        )

    def test_checksum_setting_is_left_out_for_older_controllers(self):
        from espargos.board import EspargosHTTPStatusError
        from espargos.iq.mode import _set_iq_config

        trigger = {"mode": "batched_accumulate", "profile_period_chunks": 256}
        refusal = EspargosHTTPStatusError(400, "api/v6/iq/rx", "unknown field for trigger mode")
        board = Mock()
        board.iq.set_config.side_effect = [refusal, None]
        _set_iq_config(board, {"adc_decimation": 1, "trigger": trigger | {"checksum": False}})
        board.iq.set_config.assert_called_with({"adc_decimation": 1, "trigger": trigger})
        # Every other refusal is passed on
        for answers, settings in (([refusal] * 2, {"checksum": False, "alternate": True}), ([refusal], {"checksum": True}), ([EspargosHTTPStatusError(400, "", "invalid value")], {"checksum": False})):
            board.iq.set_config.side_effect = answers
            with self.subTest(settings=settings), self.assertRaises(EspargosHTTPStatusError):
                _set_iq_config(board, {"trigger": trigger | settings})

    def test_wifi_gain_columns_round_trip_with_unordered_sensor_rows(self):
        values = [21, 30, 42, 13, 14, 25, 26, 27]
        self.control.get_json.return_value = {"sensors": [{"antid": i, "gain": {"rx_gain_value": values[i], "rx_gain_enable": True}} for i in reversed(range(8))]}
        self.assertEqual(self.api.wifi_field("gain"), {"rx_gain_enable": [True] * 8, "rx_gain_value": values})
        self.api.set_wifi_field("gain", {"rx_gain_value": values, "rx_gain_enable": True})
        self.control.command.assert_called_once_with("api/v6/wifi/rx", {"gain": {"rx_gain_enable": True}, "sensors": [{"antid": i, "gain": {"rx_gain_value": v}} for i, v in enumerate(values)]})

    def test_wifi_iq_mixed_gain_round_trip(self):
        self.control.get_json.return_value = {"input": "right", "sensors": [{"antid": a, "gain": {"mode": "manual", "index": 20 + a, "expert_words": [0] * 3}} for a in reversed(range(8))]}
        settings = self.api.read_radio("wifi_iq/rx")
        self.assertEqual(settings["rx_gain"], list(range(20, 28)))
        self.assertEqual(settings["rf_switch"], 2)
        self.api.write_radio("wifi_iq/rx", {"rx_gain": {3: 25}, "rf_switch": {3: 1}, "gain_mode": "manual"})
        self.control.post_json.assert_called_once_with("api/v6/wifi_iq/rx", {"gain": {"mode": "manual"}, "sensors": [{"antid": 3, "input": "reference", "gain": {"index": 25}}]})

    def test_legacy_cannot_broadcast_a_sparse_write(self):
        legacy = LegacyControllerResources(self.control, api_major=5)
        with self.assertRaises(NotImplementedError):
            legacy.set_wifi_inputs({3: RFSwitchState(2)})
        self.assertEqual(self.control.mock_calls, [])

    def test_api4_rejects_bluetooth_iq_settings(self):
        from espargos.board import EspargosAPIVersionError

        legacy = LegacyControllerResources(self.control, api_major=4)
        for settings in ({"capture_path": "bluetooth"}, {"bluetooth_filter_khz": 1200}, {"bluetooth_sample_rate_hz": 1600000}, {"trigger": {"mode": "downsample"}}):
            with self.subTest(settings=settings), self.assertRaises(EspargosAPIVersionError):
                legacy.write_radio("iq/rx", settings)
        self.control.post_json.assert_not_called()
        legacy.write_radio("iq/rx", {"adc_decimation": 2})
        self.control.post_json.assert_called_once_with("set_iq_control", {"adc_decimation": 2})


class SensorModeTableTest(unittest.TestCase):
    """The sensor modes have their own controller resource and do not travel with the IQ settings."""

    def test_current_controllers_use_the_roles_resource(self):
        control = Mock()
        control.get_json.return_value = {"modes": ["wifi"] * 7 + ["iq_rx"], "sensors": []}
        control.post_json.return_value = "ok"
        api = ControllerResources(control)
        self.assertEqual(api.sensor_modes(), ("wifi",) * 7 + ("iq_rx",))
        control.get_json.assert_called_once_with("api/v6/roles/sensors")
        api.set_sensor_modes({5: "ble", 1: "iq_tx"})
        control.post_json.assert_called_once_with("api/v6/roles/sensors", {"sensors": [{"antid": 1, "mode": "iq_tx"}, {"antid": 5, "mode": "ble"}]})

    def test_radio_settings_neither_carry_nor_return_sensor_modes(self):
        control = Mock()
        api = ControllerResources(control)
        for resource, settings in [
            ("iq/rx", {"modes": ["iq_rx"] * 8}),
            ("iq/rx", {"mode": "iq_rx"}),
            ("iq/rx", {"receivers": [{"antid": 4, "mode": "iq_rx"}]}),
        ]:
            with self.subTest(settings=settings), self.assertRaisesRegex(ValueError, "set_sensor_modes"):
                api.write_radio(resource, settings)
        with self.assertRaisesRegex(ValueError, "set_sensor_modes"):
            api.post("iq/tx", {"muted": True, "modes": ["iq_tx"] * 8})
        control.post_json.assert_not_called()
        for resource in ("iq/rx", "wifi_iq/rx", "ble/rx"):
            control.get_json.return_value = {"mode": "iq", "modes": ["iq_rx"] * 8, "channel": 37}
            self.assertNotIn("modes", api.read_radio(resource))
        control.get_json.return_value = {"modes": ["iq_tx"] * 8, "muted": True}
        self.assertEqual(api.read("iq/tx"), {"muted": True, "output": None})

    def test_older_controllers_keep_the_table_in_their_iq_state(self):
        control = Mock()
        control.get_json.return_value = {"modes": ["wifi"] * 8}
        api = LegacyControllerResources(control)
        api.set_sensor_modes({3: "iq_rx"})
        control.post_json.assert_called_once_with("set_iq_control", {"modes": ["wifi"] * 3 + ["iq_rx"] + ["wifi"] * 4})

    def test_board_accepts_one_mode_for_all_sensors_and_guards_old_firmware(self):
        from espargos.board import Board, EspargosAPIVersionError

        board = Board.__new__(Board)
        board.api_version = (6, 0)
        board.api = Mock()
        board.set_sensor_modes("ble", timeout=None)
        board.api.set_sensor_modes.assert_called_once_with(dict.fromkeys(range(8), "ble"))
        with self.assertRaises(ValueError):
            board.set_sensor_modes({8: "wifi"})
        board.api_version = (3, 0)
        self.assertEqual(board.sensor_modes(), ("wifi",) * 8)
        with self.assertRaises(EspargosAPIVersionError):
            board.set_sensor_modes({0: "iq_rx"})
