import copy
import socket
import unittest
from unittest.mock import Mock, patch, call

from espargos.board import EspargosAPIVersionError
from espargos.hardware.control_legacy import LegacyControllerResources
import espargos
from espargos import ClockGroup, Mode, Pool, Sensor
import espargos.pool as api
from conftest import make_mode


class FakeIQ:
    def __init__(self):
        self.config = {"modes": ["wifi"] * 8, "receivers": [{"antid": a, "rf_freq_hz": 2437000000} for a in range(8)], "adc_decimation": 1}
        self.writes = []

    def get_config(self):
        return copy.deepcopy(self.config)

    def set_config(self, payload):
        self.writes.append(copy.deepcopy(payload))
        for key, value in payload.items():
            if key == "receivers":
                for entry in value:
                    self.config[key][entry["antid"]].update(entry)
            else:
                self.config[key] = copy.deepcopy(value)


class FakeBoard(api.board_module.Board):
    def __init__(self, host):
        self.host = host
        self.api_version = (5, 0)
        self.iq = FakeIQ()
        self.control = Mock()
        self.api = LegacyControllerResources(self.control)

        def get_json(path):
            if path == "get_iq_tx":
                return {"sensors": [{"applied_mode": mode, "boot_id": a + 1} for a, mode in enumerate(self.iq.config["modes"])]}
            if path == "get_wifi_channel_overrides":
                return {"override_active": False}
            if path == "get_wifi_runtime":
                return {"channel-primary": 6, "channel-secondary": 0}
            return {"mode": "wifi"}

        self.control.get_json.side_effect = get_json
        self.revision = Mock()
        self.revision.sensor_index_to_row_col.side_effect = lambda a: divmod(a, 4)
        self.start = Mock()
        self.close = Mock()
        self.wifi_rx = Mock()
        self.wifi_tx = Mock()
        self.iq.set_reference = Mock()
        self.wifi_rx.get_channel_overrides.return_value = {"override_active": False}
        self.wifi_rx.get_config.return_value = {"channel-primary": 6, "channel-secondary": 0, "calib-source": 2 if host == "b" else 1}


def _fake_sensor_modes(self):
    return tuple(self.iq.config["modes"])


def _fake_set_sensor_modes(self, modes):
    if isinstance(modes, str):
        modes = dict.fromkeys(range(8), modes)
    self.mode_writes.append(dict(modes))
    for a, mode in modes.items():
        self.iq.config["modes"][a] = mode


def _fake_transmit_authorized(self):
    return self.authorized() if callable(self.authorized) else self.authorized


FakeBoard.authorized = True
FakeBoard.transmit_authorized = property(_fake_transmit_authorized)
FakeBoard.subscribe = lambda self, packet_type, callback: object()
FakeBoard.unsubscribe = lambda self, subscription: True
FakeBoard.sensor_modes = _fake_sensor_modes
FakeBoard.set_sensor_modes = _fake_set_sensor_modes
FakeBoard.mode_writes = property(lambda self: self.__dict__.setdefault("_mode_writes", []))


def iq_tx_pool(hosts):
    pool = Pool(hosts).open()
    for board in pool.boards:
        board.iq.config["modes"] = ["iq_tx"] * 8
    return pool


class PoolTests(unittest.TestCase):
    def setUp(self):
        self.boards = patch.object(api, "Board", side_effect=FakeBoard).start()
        self.rpc = patch("espargos.iq.mode._rpc", return_value={"sensors": [{"frequency_hz": 2437000000}] * 8}).start()
        patch("espargos.iq.calibration.orchestration._rpc", self.rpc).start()
        self.wait = patch("espargos.iq.mode._wait").start()
        self.addCleanup(patch.stopall)

    def calibrate_without_schedules(self, selection):
        """Default calibration of sensors that have no transmit schedule, so no TX–RX link is measured."""
        with patch("espargos.wifi.mode.wifi_tx_control.get_config", return_value={"period_by_antid": [0] * 8}):
            return selection.calibrate()

    def test_rx_sample_rate_selects_capture_path(self):
        with Pool("a") as pool:
            pool.configure(mode="iq_rx", sample_rate_hz=16000)
            iq = pool.boards[0].iq
            self.assertEqual(iq.config["trigger"], {"mode": "downsample", "sample_rate_hz": 16000})
            pool.configure(sample_rate_hz=32e3)
            self.assertEqual(iq.config["trigger"]["sample_rate_hz"], 32000)
            pool.configure(sample_rate_hz=20e6)
            self.assertEqual(iq.config["trigger"], {"mode": "interval"})
            self.assertEqual(iq.config["adc_decimation"], 4)
            iq.set_config({"trigger": {"mode": "signal", "threshold": 80}})
            pool.configure(sample_rate_hz=40e6)
            self.assertEqual(iq.config["trigger"], {"mode": "signal", "threshold": 80})

    def test_api4_iq_configuration(self):
        with Pool(["new", "stable"]) as pool:
            stable = pool.boards[1]
            stable.api_version = (4, 4)
            stable.api = LegacyControllerResources(stable.control, api_major=4)
            for options in ({"mode": "iq_rx", "capture_path": "bluetooth"}, {"mode": "iq_rx", "sample_rate_hz": 16000}, {"mode": "iq_tx", "sample_rate_hz": 40e6}):
                with self.subTest(options=options), self.assertRaises(EspargosAPIVersionError):
                    pool.configure(**options)
            self.assertTrue(all(not b.iq.writes for b in pool.boards))
            self.assertTrue(all(len(c.args) == 2 for c in self.rpc.call_args_list))
            pool.select(boards=stable).configure(mode="iq_tx", sample_rate_hz=80e6, feed="reference")
            payload = next(c.args[2] for c in self.rpc.call_args_list if len(c.args) == 3)
            self.assertNotIn("sample_rate_hz", payload)
            self.assertEqual([row["output"] for row in payload["transmitters"]], ["reference"] * 8)

    def test_selections_are_lazy_and_non_owning(self):
        a = Pool(["a", "b"])
        view = a.select(boards="a", sensors=[1, 5])
        self.assertEqual(view.sensors, (Sensor("a", 1), Sensor("a", 5)))
        self.boards.assert_not_called()
        view.configure(mode="iq_rx", frequency_hz=2380000000)
        a.open()
        self.assertEqual(self.boards.call_count, 2)
        self.assertEqual(a.boards[0].iq.config["modes"], ["wifi", "iq_rx", "wifi", "wifi", "wifi", "iq_rx", "wifi", "wifi"])
        self.assertEqual(a.boards[1].iq.writes, [])
        self.assertEqual(a.boards[0].iq.config["receivers"][0]["rf_freq_hz"], 2437000000)
        a.close()
        a.close()
        for b in a.boards:
            b.close.assert_called_once()
        with self.assertRaisesRegex(RuntimeError, "closed"):
            view.configure(mode="wifi")

    def test_existing_boards_are_reused_and_owned_by_pool(self):
        first, second = FakeBoard("a"), FakeBoard("b")
        with Pool([first, second]) as pool:
            pool.open()
            self.assertEqual(pool.boards, [first, second])
            self.assertEqual(pool.select(boards=second).sensors[0], Sensor("b", 0))
            self.boards.assert_not_called()
            first.start.assert_called_once()
        first.close.assert_called_once()
        second.close.assert_called_once()

    def test_one_board_and_address_can_be_mixed_without_geometry(self):
        first = FakeBoard("a")
        with Pool([first, "b"]) as pool:
            self.assertIs(pool.boards[0], first)
            self.assertEqual(pool.hosts, ["a", "b"])
            self.assertIsNone(pool.indexing_matrix)
            self.boards.assert_called_once_with("b")
        with self.assertRaises(ValueError):
            Pool([first, "a"])

    def test_nested_selection_cannot_expand(self):
        a = Pool(["a", "b"])
        view = a.select(boards="a", sensors=[1, 3])
        for kwargs in [dict(boards=["missing"]), dict(sensors=[8]), dict(sensors=[Sensor("b", 1)]), dict(boards=["b"])]:
            with self.assertRaises(ValueError):
                view.select(**kwargs)
        self.boards.assert_not_called()

    def test_named_config_and_host_override(self):
        config = {"boards": {"front": {"host": "a"}, "rear": {"host": "b"}}, "apertures": {"panel": {"boards": {name: {"top_left": [0, 4 * i]} for i, name in enumerate(("front", "rear"))}}}}
        a = Pool.from_config(config, hosts=["x", "y"])
        self.assertEqual(a.names, ["front", "rear"])
        self.assertEqual(a.select(boards="rear").sensors[0], Sensor("y", 0))
        self.assertEqual(a.indexing_matrix.shape, (2, 8))
        self.boards.assert_not_called()

    def test_failed_lookup_names_the_board_and_closes_previous_connections(self):
        config = {"boards": {"front": {"host": "a"}, "rear": {"host": "b"}}, "apertures": {"panel": {"boards": {name: {"top_left": [0, 4 * i]} for i, name in enumerate(("front", "rear"))}}}}
        pool = Pool.from_config(config, hosts=["first.local", "second.local"])
        first = FakeBoard("first.local")
        failure = socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        self.boards.side_effect = [first, failure]
        with self.assertRaisesRegex(ConnectionError, r"rear \(second\.local\).*hostname lookup failed.*Name or service not known") as caught:
            pool.open()
        self.assertIs(caught.exception.__cause__, failure)
        first.close.assert_called_once()

    def test_reference_timeout_identifies_the_reference_controller(self):
        self.boards.side_effect = [FakeBoard("a"), TimeoutError("timed out")]
        with self.assertRaisesRegex(TimeoutError, "ref.local.*timed out"):
            Pool(clock_groups=[ClockGroup(["a", "ref.local"], master="ref.local")]).open()

    def test_mixed_board_can_set_the_rate_of_its_only_iq_receiver(self):
        with Pool("a") as pool:
            board = pool.boards[0]
            board.iq.config["modes"][0] = "iq_tx"
            pool.select(sensors=[1]).configure(mode="iq_rx", sample_rate_hz=16000)
            self.assertEqual(board.iq.config["modes"], ["iq_tx", "iq_rx"] + ["wifi"] * 6)
            self.assertEqual(board.iq.config["trigger"], {"mode": "downsample", "sample_rate_hz": 16000})

    def test_ble_channel_change_includes_every_ble_receiver(self):
        with Pool("a") as pool:
            board = pool.boards[0]
            board.ble = Mock()
            pair = pool.select(sensors=[0, 3])
            pair.configure(mode="ble", channel=37)
            board.ble.set_config.assert_called_once_with({"channel": 37})
            with self.assertRaisesRegex(ValueError, "every ble sensor"):
                pool.select(sensors=[3]).configure(channel=38)
            board.ble.set_config.assert_called_once()

    def test_boardwide_request_is_rejected_before_any_write(self):
        a = Pool(["a", "b"])
        a.open()
        for b in a.boards:
            b.iq.config["modes"] = ["iq_rx"] * 8
        selection = a.select(sensors=[Sensor("a", i) for i in range(8)] + [Sensor("b", 1)])
        with self.assertRaisesRegex(ValueError, "board-wide"):
            selection.configure(sample_rate_hz=40000000)
        self.assertFalse(any(b.iq.writes for b in a.boards))
        self.rpc.assert_not_called()

    def test_wifi_channels_only_change_selected_antennas(self):
        a = Pool("a")
        a.select(sensors=[2, 5]).configure(frequency_hz=2412000000)
        args = a.boards[0].control.command.call_args.args[1]
        self.assertEqual(args["channel-primary"], [6, 6, 1, 6, 6, 1, 6, 6])
        self.assertTrue(args["override_active"])

    def test_secondary_below_uses_firmware_channel_encoding(self):
        a = Pool("a")
        a.select(sensors=[2]).configure(channel=6, secondary_channel=-1)
        sent = a.boards[0].control.command.call_args.args[1]
        self.assertEqual(sent["channel-secondary"], [0, 0, 2, 0, 0, 0, 0, 0])

    def test_entering_tx_does_not_start_previous_waveform(self):
        a = Pool("a")
        a.select(sensors=[2]).configure(mode="iq_tx", frequency_hz=2380000000)
        payload = self.rpc.call_args.args[2]
        self.assertEqual(payload, {"transmitters": [{"antid": 2, "frequency_hz": 2380000000, "amplitude": 0}]})
        self.assertEqual(a.boards[0].iq.config["modes"][2], "iq_tx")

    def test_receive_pools_share_connections_and_are_closed(self):
        iq, csi = Mock(), Mock()
        with patch.dict("espargos.modes._MODES", iq_rx=make_mode("iq_rx", open=iq), wifi=make_mode("wifi", open=csi)):
            with Pool("a") as a:
                self.assertIs(a.iq_rx, a.iq_rx)
                self.assertIs(a.wifi, a.wifi)
                iq.assert_called_once_with(a)
                csi.assert_called_once_with(a)
                self.assertEqual(self.boards.call_count, 1)
            iq.return_value._close.assert_called_once()
            csi.return_value._close.assert_called_once()

    def test_reference_scope_is_explicit_not_inferred_from_geometry(self):
        from espargos import Calibration

        config = {"boards": {"one": {"host": "a"}, "two": {"host": "b"}}, "apertures": {"panel": {"boards": {name: {"top_left": [0, 4 * i]} for i, name in enumerate(("one", "two"))}}}}
        with patch("espargos.wifi.native.scoped_calibration.calibrate", return_value=Calibration()) as calibrate:
            with Pool.from_config(config) as owner:
                PoolTests.calibrate_without_schedules(self, owner)
                self.assertEqual(set(calibrate.call_args.kwargs["sensors"]), set(owner.sensors))
                self.assertEqual(owner.master_for(owner.clock_groups[0]).host, "a")

    def test_reconnect_preserves_selected_transport(self):
        with Pool("a") as owner:
            owner._transports = ["websocket"]
            owner.boards[0].stop = Mock()
            owner.boards[0].start.reset_mock()
            owner.reconnect()
            owner.boards[0].stop.assert_called_once()
            owner.boards[0].start.assert_called_once_with(transports=["websocket"])

    def test_closed_tx_controls_do_not_interfere_with_configuration_or_shutdown(self):
        owner = Pool("a").open()
        tx = owner._endpoints["iq_tx"] = Mock(closed=True)
        owner.configure(mode="iq_rx")
        tx.read.assert_not_called()
        self.rpc.reset_mock()
        owner.close()
        self.rpc.assert_not_called()
        tx._close.assert_called_once()  # Closing a closed transmitter does nothing.

    def test_receive_only_shutdown_does_not_touch_transmitters_or_reference(self):
        owner = Pool(["a", "b"]).open()
        self.rpc.reset_mock()
        owner.close()
        self.rpc.assert_not_called()
        for board in owner.boards:
            board.wifi_tx.set_config.assert_not_called()
            board.iq.set_reference.assert_not_called()
            board.close.assert_called_once()

    def test_shutdown_mutes_only_boards_started_by_selection(self):
        state = {"muted": True, "sensors": [{"applied_mode": "iq_tx", "samples": 1024} for _ in range(8)]}
        self.rpc.side_effect = lambda b, command, *args: state
        owner = iq_tx_pool(["a", "b"])
        owner.select(boards="b").start_transmission()
        self.rpc.reset_mock()
        owner.close()
        self.rpc.assert_called_once_with(owner.boards[1], "iq/tx", {"muted": True})

    def test_shutdown_closes_owned_iq_transmitter(self):
        owner = Pool("a").open()
        tx = owner._endpoints["iq_tx"] = Mock(closed=False)
        owner.close()
        tx._close.assert_called_once()

    def test_shutdown_stops_only_explicitly_started_reference(self):
        owner = Pool(["a", "b"]).open()
        owner._read_clocks()
        master = owner.reference.board
        other = next(b for b in owner.boards if b is not master)
        owner.reference.configure("tone", frequency_hz=2437000000)
        master.iq.set_reference.assert_called_once_with("cw", 2437000000, 30)
        master.iq.set_reference.reset_mock()
        owner.close()
        other.iq.set_reference.assert_not_called()
        master.iq.set_reference.assert_called_once_with()

    def test_shutdown_stops_configured_wifi_transmitters(self):
        owner = Pool(["a", "b"]).open()
        for board in owner.boards:
            board.wifi_tx.get_config.return_value = {"active_by_antid": [False] * 8, "period_by_antid": [80000] * 8}
        owner.select(boards="b", sensors=[2, 3]).start_transmission()
        owner.boards[0].wifi_tx.set_config.assert_not_called()
        owner.boards[1].wifi_tx.set_config.assert_called_once_with({"active_by_antid": [a in (2, 3) for a in range(8)]})
        owner.boards[1].wifi_tx.get_config.return_value["active_by_antid"] = [a in (2, 3) for a in range(8)]
        owner.select(boards="b", sensors=[2]).stop_transmission()
        self.assertEqual(owner.boards[1].wifi_tx.set_config.call_args.args[0], {"active_by_antid": [a == 3 for a in range(8)]})
        for board in owner.boards:
            board.wifi_tx.set_config.reset_mock()
        owner.close()
        owner.boards[0].wifi_tx.set_config.assert_not_called()
        owner.boards[1].wifi_tx.set_config.assert_called_once_with({"active_by_antid": [False] * 8})

    def test_wifi_start_needs_a_schedule_and_other_modes_do_not_transmit(self):
        owner = Pool("a").open()
        owner.boards[0].wifi_tx.get_config.return_value = {"active_by_antid": [False] * 8, "period_by_antid": [0] * 8}
        with self.assertRaisesRegex(ValueError, "schedule"):
            owner.start_transmission()
        owner.boards[0].iq.config["modes"] = ["ble"] * 8
        with self.assertRaisesRegex(ValueError, "does not transmit"):
            owner.start_transmission()
        owner.boards[0].wifi_tx.set_config.assert_not_called()

    def test_wifi_schedule_setting_is_named_tx_schedule(self):
        owner = Pool("a").open()
        owner.boards[0].wifi_tx.get_config.return_value = {"active_by_antid": [False] * 8, "period_by_antid": [0] * 8, "start_by_antid": [0] * 8}
        with self.assertRaisesRegex(ValueError, "tx_schedule= instead of schedule="):
            owner.configure(schedule={"period_s": 0.1})
        owner.boards[0].wifi_tx.set_config.assert_not_called()
        owner.configure(tx_schedule={"period_s": 0.1})
        self.assertEqual(owner.boards[0].wifi_tx.set_config.call_args.args[0]["period_by_antid"], [100000] * 8)
        owner.boards[0].iq.config["modes"] = ["iq_rx"] * 8
        with self.assertRaisesRegex(ValueError, "Unsupported iq_rx settings: tx_schedule"):
            owner.configure(tx_schedule={"period_s": 0.1})

    def test_failed_shutdown_still_closes_every_connection(self):
        a = Pool(["a", "b"])
        a.open()
        a.boards[0].close.side_effect = RuntimeError("broken")
        with self.assertRaises(ExceptionGroup):
            a.close()
        a.boards[1].close.assert_called_once()

    def test_iq_frequency_mismatch_fails_before_calibration(self):
        a = Pool(["a", "b"])
        a.open()
        for b in a.boards:
            b.iq.config["modes"] = ["iq_rx"] * 8
        a.boards[1].iq.config["receivers"][2]["rf_freq_hz"] = 2412000000
        with self.assertRaisesRegex(ValueError, "one frequency"):
            a.calibrate()
        self.assertNotIn("iq", a._endpoints)
        self.assertFalse(any(b.iq.writes for b in a.boards))

    def test_calibration_preserves_active_tx_playback(self):
        pool = Pool("a")
        pool.open()
        board = pool.boards[0]
        board.iq.config["modes"] = ["iq_tx"] * 8
        for key in ("stream_session", "steer_active_beams"):
            with self.subTest(key=key):
                self.rpc.return_value = {"sensors": [{key: 1}] * 8}
                self.rpc.side_effect = None
                with self.assertRaisesRegex(RuntimeError, "before calibrating"):
                    pool.calibrate(espargos.IQMonitor())
                self.assertFalse(board.iq.writes)
                self.assertFalse(any(len(c.args) > 2 for c in self.rpc.call_args_list))

    def test_subset_start_keeps_other_transmitters_silent(self):
        state = {"muted": True, "sensors": [{"applied_mode": "iq_tx", "samples": 1024} for _ in range(8)]}
        self.rpc.side_effect = lambda b, command, *args: state
        a = iq_tx_pool("a")
        a.select(sensors=[1, 5]).start_transmission(amplitude=0.2)
        writes = [c.args[2] for c in self.rpc.call_args_list if c.args[1] == "iq/tx" and len(c.args) > 2]
        self.assertEqual(writes, [{"muted": False, "transmitters": [{"antid": i, "amplitude": 0.2 if i in (1, 5) else 0} for i in range(8)]}])

    def test_start_preflights_all_boards_before_unmuting(self):
        self.rpc.side_effect = lambda board, command, *args: {"muted": True, "sensors": [{"applied_mode": "iq_tx", "samples": 1024} for _ in range(8)]}
        with patch.object(FakeBoard, "authorized", lambda board: board.host == "a"), self.assertRaises(PermissionError):
            iq_tx_pool(["a", "b"]).start_transmission()
        self.assertFalse(any(c.args[1] == "iq/tx" and len(c.args) > 2 for c in self.rpc.call_args_list))

    def test_subset_stop_does_not_mute_other_antennas(self):
        iq_tx_pool("a").select(sensors=[3]).stop_transmission()
        self.assertEqual(self.rpc.call_args.args[2], {"transmitters": [{"antid": 3, "amplitude": 0}]})


if __name__ == "__main__":
    unittest.main()


class OwnershipTests(unittest.TestCase):
    def test_receivers_borrow_owner_and_have_no_lifecycle(self):
        from espargos import IQReceiver, WiFiTransceiver, Calibration

        owner = Mock(boards=[], clock_groups=(), calibrations=Calibration())
        iq, csi = IQReceiver(owner), WiFiTransceiver(owner)
        try:
            for receiver in (iq, csi):
                self.assertIs(receiver._owner, owner)
                for name in ("calibrations", "start_processing", "stop_processing", "run", "close"):
                    self.assertFalse(hasattr(receiver, name), name)
        finally:
            iq._close()
            csi._close()


class ProcessingTests(unittest.TestCase):
    setUp = PoolTests.setUp

    def test_invalid_calibration_duration_has_no_hardware_side_effects(self):
        owner = Pool("a")
        for duration in (0, -1, float("nan")):
            with self.assertRaisesRegex(ValueError, "duration"):
                owner.calibrate(espargos.WiFiReference(duration=duration))
        self.boards.assert_not_called()

    def test_one_worker_processes_receivers_created_later(self):
        import threading

        csi_seen, iq_seen = threading.Event(), threading.Event()
        iq, csi = Mock(), Mock()
        with patch.dict("espargos.modes._MODES", iq_rx=make_mode("iq_rx", open=iq), wifi=make_mode("wifi", open=csi)):
            csi.return_value._run.side_effect = lambda **k: (csi_seen.set(), 0)[1]
            iq.return_value._run.side_effect = lambda **k: (iq_seen.set(), 0)[1]
            with Pool("a") as owner:
                owner.wifi
                owner.start_processing()
                worker = owner._processing_thread
                self.assertTrue(csi_seen.wait(1))
                owner.iq_rx
                owner.start_processing()
                self.assertIs(owner._processing_thread, worker)
                self.assertTrue(iq_seen.wait(1))
                with self.assertRaisesRegex(RuntimeError, "background"):
                    owner.run()
                owner.stop_processing()
                self.assertFalse(worker.is_alive())
                self.assertFalse(owner.processing)
                self.assertEqual(owner.run(timeout=0), 0)

    def test_callback_can_stop_its_own_worker(self):
        import threading

        stopped = threading.Event()
        with Pool("a") as owner:
            receiver = owner._endpoints["wifi"] = Mock()

            def callback(**kwargs):
                owner.stop_processing()
                stopped.set()
                return 0

            receiver._run.side_effect = callback
            owner.start_processing()
            self.assertTrue(stopped.wait(1))
            owner.stop_processing()
            self.assertFalse(owner._processing_thread.is_alive())

    def test_selections_do_not_reserve_roles_and_masks_follow_changes(self):
        import numpy as np

        with Pool("a") as owner:
            from types import MethodType
            from espargos import ClusterAssembler

            for name in ("wifi", "iq_rx"):
                endpoint = owner._endpoints[name] = Mock(boards=owner.boards)
                endpoint._sensor_modes_read = MethodType(ClusterAssembler._sensor_modes_read, endpoint)
            a, b = owner.select(sensors=[0, 1]), owner.select(sensors=[1, 2])
            a.configure(mode="wifi")
            b.configure(mode="iq_tx")
            self.assertEqual(owner.boards[0].iq.config["modes"][:3], ["wifi", "iq_tx", "iq_tx"])
            self.assertEqual(owner._endpoints["wifi"]._expected.reshape(-1).tolist(), [True, False, False, True, True, True, True, True])
            self.assertFalse(np.any(owner._endpoints["iq_rx"]._expected))

    def test_mixed_roles_dispatch_wifi_and_tx_calibration(self):
        from espargos import Calibration

        with Pool(["a", "b"]) as owner:
            owner.boards[1].iq.config["modes"][1] = "iq_tx"
            owner._endpoints["iq_rx"] = Mock(boards=owner.boards)
            with patch("espargos.iq.calibration.orchestration.calibrate", return_value=Calibration()) as iq, patch("espargos.wifi.native.scoped_calibration.calibrate", return_value=Calibration()) as wifi:
                owner.select(sensors=[Sensor("a", 0), Sensor("b", 1)]).calibrate(espargos.IQMonitor(), espargos.WiFiReference())
                self.assertEqual(iq.call_args.kwargs["scope"].sensors, {Sensor("b", 1)})
                self.assertEqual(wifi.call_args.kwargs["sensors"], {Sensor("a", 0)})

    def test_mixed_roles_on_same_board_can_calibrate(self):
        from espargos import Calibration

        with Pool("a") as owner:
            owner.boards[0].iq.config["modes"][0] = "iq_rx"
            iq = owner._endpoints["iq_rx"] = Mock(boards=owner.boards)
            with patch("espargos.wifi.native.scoped_calibration.calibrate", return_value=Calibration()) as wifi, patch("espargos.iq.calibration.orchestration.snapshot", return_value=Calibration()):
                PoolTests.calibrate_without_schedules(self, owner)
            self.assertEqual(iq._sync.call_args.kwargs["scope"].sensors, {Sensor("a", 0)})
            self.assertEqual(wifi.call_args.kwargs["sensors"], {Sensor("a", a) for a in range(1, 8)})

    def test_mixed_rx_calibration_finishes_iq_before_wifi(self):
        from espargos import Calibration

        with Pool(["a", "b"]) as owner:
            owner.boards[1].iq.config["modes"] = ["iq_rx"] * 8
            iq = owner._endpoints["iq_rx"] = Mock(boards=owner.boards)

            def wifi(receiver, **kwargs):
                self.assertEqual(iq._sync.call_args.kwargs["scope"].active, [1])
                self.assertEqual(kwargs["sensors"], {Sensor("a", a) for a in range(8)})
                return Calibration()

            with patch("espargos.wifi.native.scoped_calibration.calibrate", side_effect=wifi) as measure, patch("espargos.iq.calibration.orchestration.snapshot", return_value=Calibration()):
                PoolTests.calibrate_without_schedules(self, owner)
            measure.assert_called_once()

    def test_default_callbacks_only_wait_for_their_roles(self):
        import numpy as np
        from types import SimpleNamespace
        from espargos import IQReceiver, WiFiTransceiver

        for cls in (IQReceiver, WiFiTransceiver):
            from clock_group_helpers import iq_receiver

            receiver = iq_receiver() if cls is IQReceiver else cls(SimpleNamespace(boards=[]))
            receiver._expected = np.array([[[True, False, True, False], [False] * 4]])
            cluster = SimpleNamespace(completion=receiver._expected.copy(), clock_group=receiver._board_clocks[0] if cls is IQReceiver else None)
            self.assertTrue(receiver._complete(cluster))
            cluster.completion[0, 0, 2] = False
            self.assertFalse(receiver._complete(cluster))
            receiver._expected[:] = False
            self.assertFalse(receiver._complete(cluster))
            receiver._close()


class ModeWriteTest(unittest.TestCase):
    def test_modes_are_written_to_the_board_and_not_with_the_iq_settings(self):
        with patch("espargos.pool.Board", FakeBoard), Pool(["a"]) as pool:
            board = pool.boards[0]
            pool.select(sensors=[1, 5]).configure(mode="iq_rx", frequency_hz=2.44e9)
            self.assertEqual(board.mode_writes, [{1: "iq_rx", 5: "iq_rx"}])
            for write in board.iq.writes:
                self.assertNotIn("modes", write)
                self.assertFalse(any("mode" in row for row in write.get("receivers", ())))
            # The receivers are tuned before their sensors enter the mode.
            self.assertEqual([row["antid"] for row in board.iq.writes[0]["receivers"]], [1, 5])
