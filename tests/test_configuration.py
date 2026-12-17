"""Configuration entry points share validity policy and validate before writes."""

import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace
from espargos import Sensor, Pool, ConfigurationUpdate
from test_ble_api import FakeBoard, seed, calibrated, stored_settings
from conftest import make_mode


def generation(receiver, board_index=0):
    return stored_settings(receiver, board_index)["generation"]


def planned_iq(board, update):
    """The IQ settings that a planned update writes to the board."""
    written = []
    board.iq.set_config = written.append
    if update.before_modes:
        update.before_modes()
    return written[0] if written else {}


class ConfigurationTests(unittest.TestCase):
    def test_pool_gain_and_feed_preserve_receiver_calibration(self):
        board = FakeBoard()
        with Pool([board]) as pool:
            receiver = pool.ble
            seed(receiver)
            for settings in ({"rx_gain": 25}, {"gain_mode": "auto"}, {"feed": "antenna_l"}, {"feed": "random"}):
                pool.configure(**settings)
                self.assertTrue(calibrated(receiver), settings)
                self.assertEqual(generation(receiver), board.config["generation"])
            pool.configure(channel=38)
            self.assertFalse(calibrated(receiver))

    def test_isolated_feed_in_every_mode(self):
        for spelling in ("isolated",):
            board = FakeBoard()
            with Pool([board]) as pool:
                pool.configure(feed=spelling)
                self.assertEqual(board.config["rf_switch"], 0)
                board.modes = ["iq_rx"] * 8
                board.iq.get_config = lambda: {"modes": board.modes, "receivers": [{"rf_freq_hz": 2440e6}] * 8}
                board.iq.set_config = Mock()
                pool.configure(feed=spelling)
                self.assertEqual(board.iq.set_config.call_args.args[0]["rf_switch"], 0)
                board.modes = ["iq_tx"] * 8
                pool.configure(feed=spelling)
                path, payload = board.writes[-1]
                self.assertEqual(path, "set_iq_tx")
                self.assertEqual(payload["transmitters"], [dict(antid=a, output="isolated") for a in range(8)])

    def test_iq_gain_and_analog_bandwidth_preserve_calibration(self):
        from espargos.configuration import ConfigurationContext
        from espargos import get_mode

        _iq_rx = get_mode("iq_rx").plan

        board = FakeBoard()
        modes = ("iq_rx",) * 8
        snapshot = dict(
            receivers=[{"rf_freq_hz": 2440e6}] * 8,
            modes=modes,
            capture_path="bluetooth",
            bluetooth_sample_rate_hz=1600000,
            bluetooth_filter_khz=1200,
            bluetooth_filter_steps_khz=[1200, 1220, 1250],
            trigger={"mode": "downsample", "sample_rate_hz": 16000},
        )
        ctx = ConfigurationContext(None, board, 0, tuple(range(8)), modes, modes, {"iq": snapshot})
        for options in ({"rx_gain": 46}, {"capture_path": "bluetooth"}, {"bandwidth_hz": 1.2e6}, {"sample_rate_hz": 16000}):
            update = _iq_rx(ctx, options)
            self.assertFalse(update.invalidated)
            self.assertNotEqual(planned_iq(board, update).get("trigger", {}).get("mode"), "interval")
        self.assertTrue(_iq_rx(ctx, {"bandwidth_hz": 2.1e6}).invalidated)  # Leaves digital downsampling.
        snapshot["trigger"] = {"mode": "interval"}
        self.assertFalse(_iq_rx(ctx, {"bandwidth_hz": 1.209e6}).invalidated)
        self.assertFalse(_iq_rx(ctx, {"bandwidth_hz": 2.1e6}).invalidated)
        snapshot["capture_path"] = "wifi"
        self.assertFalse(_iq_rx(ctx, {"bandwidth_hz": 40e6}).invalidated)

    def test_sampling_change_and_trigger_in_one_call(self):
        from espargos.configuration import ConfigurationContext
        from espargos import get_mode

        _iq_rx = get_mode("iq_rx").plan

        board = FakeBoard()
        modes = ("iq_rx",) * 8
        snapshot = dict(receivers=[{"rf_freq_hz": 2440e6}] * 8, modes=modes, capture_path="bluetooth", bluetooth_sample_rate_hz=1600000, bluetooth_filter_khz=1200, adc_decimation=1, trigger={"mode": "downsample", "sample_rate_hz": 16000})
        ctx = ConfigurationContext(None, board, 0, tuple(range(8)), modes, modes, {"iq": snapshot})
        # Leaving continuous downsampling with an explicit trigger uses that trigger.
        trigger = {"mode": "interval", "burst_chunks": 2}
        self.assertEqual(planned_iq(board, _iq_rx(ctx, {"capture_path": "wifi", "sample_rate_hz": 80e6, "trigger": trigger}))["trigger"], trigger)
        with self.assertRaisesRegex(ValueError, "requires a continuous downsampling sample rate"):
            _iq_rx(ctx, {"capture_path": "wifi", "sample_rate_hz": 80e6, "trigger": {"mode": "downsample", "sample_rate_hz": 16000}})
        # Entering it accepts only its own trigger.
        snapshot.update(capture_path="wifi", trigger={"mode": "interval"})
        self.assertEqual(planned_iq(board, _iq_rx(ctx, {"sample_rate_hz": 16000, "trigger": {"mode": "downsample", "sample_rate_hz": 16000}}))["trigger"]["mode"], "downsample")
        with self.assertRaisesRegex(ValueError, "downsample trigger"):
            _iq_rx(ctx, {"sample_rate_hz": 16000, "trigger": {"mode": "interval"}})

    def test_schedule_offsets_wrap_into_the_period_and_read_back(self):
        from types import SimpleNamespace
        from espargos.configuration import ConfigurationContext
        from espargos.wifi.mode import _wifi_schedule

        board = FakeBoard()
        state = {"period_by_antid": [40000] * 8, "start_by_antid": [0] * 8, "mac_by_antid": ["00:00:00:00:00:00"] * 8, "rfswitch_state": 2}
        board.wifi_tx = SimpleNamespace(get_config=lambda: state)
        alignment = {Sensor(board.host, a): SimpleNamespace(delay=-0.404772 + 0.1 * a) for a in range(8)}
        pool = SimpleNamespace(wifi=SimpleNamespace(_alignment=lambda: alignment))
        modes = ("wifi",) * 8
        ctx = ConfigurationContext(pool, board, 0, tuple(range(8)), modes, modes, {})
        config = _wifi_schedule(ctx, {"offset_s": {Sensor(board.host, a): 0.005 * a for a in range(8)}, "feed": "random"})
        self.assertTrue(all(0 <= start < 40000 for start in config["start_by_antid"]))
        self.assertEqual(config["rfswitch_state"], 4)
        for a, start in enumerate(config["start_by_antid"]):
            self.assertEqual((start - round(alignment[Sensor(board.host, a)].delay * 1e6)) % 40000, 5000 * a)

    def test_validate_every_board_before_writing(self):
        a, b = FakeBoard("a"), FakeBoard("b")
        b.modes[7] = "wifi"
        with Pool([a, b]) as pool:
            with self.assertRaises(ValueError):
                pool.configure(rx_gain=30)
            self.assertFalse(a.writes)
            self.assertFalse(b.writes)

    def test_failed_ble_write_discards_calibration(self):
        board = FakeBoard()
        with Pool([board]) as pool:
            receiver = pool.ble
            seed(receiver)
            with patch.object(board.ble, "set_config", side_effect=OSError("disconnected")):
                with self.assertRaises(OSError):
                    pool.configure(rx_gain=30)
            self.assertFalse(calibrated(receiver))

    def test_extension_plans_and_applies_without_pool_mode_branches(self):
        seen = []

        def plan(ctx, options):
            if set(options) != {"frequency_hz"}:
                raise ValueError("frequency required")
            seen.append(("plan", ctx.board.host))
            return ConfigurationUpdate(after_modes=lambda: seen.append(("apply", ctx.board.host, options["frequency_hz"])))

        from espargos import Mode, register_mode

        register_mode(make_mode("test_preamble_iq", plan=plan))
        boards = [FakeBoard("a"), FakeBoard("b")]
        for board in boards:
            board.iq.set_config = lambda cfg, board=board: setattr(board, "modes", cfg["modes"])
        with Pool(boards) as pool:
            rx = pool.ble
            seed(rx, 0)
            pool.configure(mode="test_preamble_iq", frequency_hz=2412e6)
            self.assertFalse(calibrated(rx))
            self.assertEqual(seen, [("plan", "a"), ("plan", "b"), ("apply", "a", 2412e6), ("apply", "b", 2412e6)])
            self.assertFalse(rx._expected.any())

    def test_iq_blanking_only_updates_selected_sensors_and_can_be_cleared(self):
        board = FakeBoard()
        board.api_version = (6, 5)
        board.modes = ["iq_rx"] * 8
        board.iq.get_config = lambda: {"modes": board.modes, "receivers": [{"rf_freq_hz": 2440e6}] * 8}
        board.iq.set_config = Mock()
        with Pool([board]) as pool:
            rx = pool.select(sensors=[pool.sensors[2]])
            with self.assertRaises(ValueError):
                rx.configure(blanking=dict(blank_ns=400, active_ns=6000, offset_ns=6400))
            board.iq.set_config.assert_not_called()
            rx.configure(blanking=dict(blank_ns=400, active_ns=6000))
            board.iq.set_config.assert_called_with({"receivers": [dict(antid=2, blanking=dict(blank_ns=400, active_ns=6000, offset_ns=0))]})
            rx.configure(blanking=None)
            board.iq.set_config.assert_called_with({"receivers": [dict(antid=2, blanking=None)]})

    def test_batch_blanking_validates_all_schedules_before_applying_by_role(self):
        board = FakeBoard()
        board.api_version = (6, 5)
        board.modes = ["iq_rx"] * 4 + ["iq_tx"] * 4
        board.iq.get_config = lambda: {"modes": board.modes, "receivers": [{"rf_freq_hz": 2440e6}] * 8}
        board.iq.set_config = Mock()
        with Pool([board]) as pool:
            schedules = {s: dict(blank_ns=400, active_ns=6000, offset_ns=25 * s.index) for s in pool.sensors}
            last = pool.sensors[-1]
            del schedules[last]
            with self.assertRaises(ValueError):
                pool.configure(blanking=schedules)
            schedules[last] = dict(blank_ns=401, active_ns=6000)
            with self.assertRaises(ValueError):
                pool.configure(blanking=schedules)
            board.iq.set_config.assert_not_called()
            self.assertFalse(board.writes)
            schedules[last] = None
            pool.configure(blanking=schedules)
            rows = [dict(antid=s.index, blanking=schedules[s]) for s in pool.sensors]
            board.iq.set_config.assert_called_once_with({"receivers": rows[:4]})
            self.assertEqual(board.writes, [("set_iq_tx", {"transmitters": rows[4:]})])

    def test_iq_mode_switch_carries_frequency_and_disables_tx(self):
        board = FakeBoard()
        board.modes = ["iq_rx"] * 8
        board.iq.get_config = lambda: {"modes": board.modes, "receivers": [{"rf_freq_hz": 2440e6}] * 8, "adc_decimation": 4}
        board.iq.set_config = Mock(side_effect=lambda cfg: setattr(board, "modes", cfg.get("modes", board.modes)))
        with Pool([board]) as pool:
            pool.configure(mode="iq_tx")
            tx = next(value["transmitters"] for path, value in board.writes if path == "set_iq_tx" and "transmitters" in value)
            self.assertTrue(all(x["amplitude"] == 0 and x["frequency_hz"] == 2440e6 for x in tx))
            original = board.control.get_json
            board.control.get_json = lambda path: {"sensors": [{"frequency_hz": 2450e6}] * 8} if path == "get_iq_tx" else original(path)
            pool.configure(mode="iq_rx")
            updates = board.iq.set_config.call_args.args[0]["receivers"]
            self.assertTrue(all(x["rf_freq_hz"] == 2450e6 for x in updates))

    def test_wifi_channel_plan_preserves_unselected_antennas(self):
        board = FakeBoard()
        board.modes = ["wifi"] * 8
        board.control.get_json = lambda path: {"override_active": True, "channel-primary": [1] * 8, "channel-secondary": [0] * 8}
        board.control.command = Mock()
        with Pool([board]) as pool:
            pool.select(sensors=[2, 5]).configure(channel=6, secondary_channel=-1)
            path, actual = board.control.command.call_args.args
            self.assertEqual(path, "set_wifi_channel_overrides")
            self.assertEqual(actual["channel-primary"], [1, 1, 6, 1, 1, 6, 1, 1])
            self.assertEqual(actual["channel-secondary"], [0, 0, 2, 0, 0, 2, 0, 0])

    def test_board_wide_wifi_settings_written_together_keep_their_own_values(self):
        board = FakeBoard()
        board.modes = ["wifi"] * 8
        rx = board.wifi_rx
        for name in ("set_mac_filter", "set_csi_acquisition_config", "set_cfo_correction", "set_gain_settings"):
            setattr(rx, name, Mock())
        with Pool([board]) as pool:
            pool.configure(mac_filter="02:00:00:00:00:01", csi_acquisition={"enable": True}, cfo_correction_hz="auto", gain={"automatic": True})
        rx.set_mac_filter.assert_called_once_with({"enable": True, "mac": "02:00:00:00:00:01"})
        rx.set_cfo_correction.assert_called_once_with(True, 0)
        rx.set_csi_acquisition_config.assert_called_once_with({"enable": True})
        rx.set_gain_settings.assert_called_once_with({"automatic": True})

    def test_failed_wifi_channel_write_invalidates_selected_sensors(self):
        board = FakeBoard()
        board.modes = ["wifi"] * 8
        board.control.get_json = lambda path: {"override_active": True, "channel-primary": [1] * 8, "channel-secondary": [0] * 8}
        board.control.command = Mock(side_effect=OSError("lost reply"))
        with Pool([board]) as pool:
            receiver = Mock()
            pool._endpoints["wifi"] = receiver
            try:
                with self.assertRaises(OSError):
                    pool.select(sensors=[2, 5]).configure(channel=6)
                invalidated = receiver.invalidate_calibration.call_args.kwargs["sensors"]
                self.assertEqual(sorted(a.index for a in invalidated), [2, 5])
            finally:
                pool._endpoints.pop("wifi")

    def test_unknown_setting_names_the_mode_and_writes_nothing(self):
        board = FakeBoard()
        with Pool([board]) as pool:
            with self.assertRaisesRegex(ValueError, "ble settings: trigger"):
                pool.configure(trigger={"mode": "interval"})
            with self.assertRaisesRegex(ValueError, "feed="):
                pool.configure(output="antenna_r")
            self.assertFalse(board.writes)
