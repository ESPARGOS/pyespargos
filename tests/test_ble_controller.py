"""The BLE UI controller works without a camera or QML application shell."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import time
import unittest
from unittest.mock import patch
from espargos import Pool, BufferPolicy
from test_ble_api import FakeBoard
from test_configuration import seed

try:
    from PyQt6 import QtWidgets
    from demos.ble.common.controller import BLEController
except ImportError:
    QtWidgets = None


@unittest.skipIf(QtWidgets is None, "Optional Qt dependencies unavailable")
class ControllerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def wait_idle(self, controller):
        deadline = time.monotonic() + 3
        while controller.busy and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.001)
        self.assertFalse(controller.busy)

    def setup_controller(self, *, processing=False):
        board = FakeBoard()
        board.iq.set_config = lambda config: setattr(board, "modes", config["modes"])
        pool = Pool([board])
        pool.ble
        if processing:
            pool.start_processing()
        controller = BLEController(buffering=BufferPolicy(capacity=12))
        self.addCleanup(pool.close)
        self.addCleanup(controller.close)
        return board, pool, controller

    def test_settings_calibration_failure_and_late_actions(self):
        board, pool, controller = self.setup_controller()
        changed = []
        controller.configChanged.connect(changed.append)
        with patch("espargos.configuration._wait"):
            controller.start(lambda: pool, calibrate=False)
            self.wait_idle(controller)
        self.assertTrue(controller.ready)
        self.assertEqual(pool.ble.buffer_policy.capacity, 12)
        seed(pool.ble)
        controller.configureReceiver({"gain_mode": "auto", "polarization": 4})
        self.wait_idle(controller)
        self.assertFalse(controller.needsCalibration)
        self.assertEqual(changed[-1]["polarization"], 4)
        with patch.object(pool.ble, "_calibrate", side_effect=RuntimeError("reference absent")) as calibrate:
            controller.configureReceiver({"channel": 38})
            self.wait_idle(controller)
            self.assertTrue(controller.needsCalibration)
            calibrate.assert_not_called()
            controller.calibrate()
            self.wait_idle(controller)
        self.assertEqual(controller.status, "reference absent")
        self.assertFalse(controller.calibrating)
        controller.close()
        self.assertFalse(pool.processing)
        self.assertEqual(pool.ble.buffer_policy, BufferPolicy())
        writes = len(board.writes)
        controller.configureReceiver({"gain": 55})
        controller.calibrate()
        self.app.processEvents()
        self.assertEqual(len(board.writes), writes)

    def test_aperture_requests_board_calibrations_and_restores_each_board(self):
        master, follower = FakeBoard("master"), FakeBoard("follower")
        master.config["reference_source"] = 1
        follower.config.update(reference_source=2, rx_gain=27)
        for board in (master, follower):
            board.iq.set_config = lambda config, b=board: setattr(b, "modes", config["modes"])
        with Pool([master, follower]) as pool:
            controller = BLEController(board_index=None)
            self.addCleanup(controller.close)
            probes = []

            def probe(sensors, *, reference_address, **options):
                from espargos import Calibration

                self.assertEqual(len({s.host for s in sensors}), 1)
                probes.append((pool.hosts.index(sensors[0].host), reference_address, master.config["rf_switch"]))
                return Calibration()

            with patch("espargos.configuration._wait"), patch.object(pool.ble, "_calibrate", side_effect=probe):
                controller.start(lambda: pool)
                self.wait_idle(controller)
            self.assertEqual(probes, [(0, None, 2), (1, None, 2)])
            controller.configureReceiver({"channel": 38})
            self.wait_idle(controller)
            self.assertEqual([b.config["channel"] for b in (master, follower)], [38, 38])
            controller.close()
            self.assertEqual([b.config["channel"] for b in (master, follower)], [37, 37])
            self.assertEqual(follower.config["rx_gain"], 27)

    def test_attached_controller_preserves_existing_processing(self):
        board, pool, controller = self.setup_controller(processing=True)
        with patch("espargos.configuration._wait"):
            controller.start(lambda: pool, calibrate=False)
            self.wait_idle(controller)
        controller.close()
        self.assertTrue(pool.processing)

    def test_reboot_updates_calibration_state_without_camera(self):
        board, pool, controller = self.setup_controller()
        with patch("espargos.configuration._wait"):
            controller.start(lambda: pool, calibrate=False)
            self.wait_idle(controller)
        seed(pool.ble)
        controller._refresh_calibration()
        notifications = []
        controller.stateChanged.connect(lambda: notifications.append(controller.needsCalibration))
        for antenna in range(8):
            board.emit(antenna, clock_epoch=2, generation=board.config["generation"])
        deadline = time.monotonic() + 1
        while not notifications and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.001)
        self.assertIn(True, notifications)
        controller.close()
        self.assertEqual(len(pool.ble._cluster_callbacks), 0)

    def test_start_failure_still_restores_snapshot(self):
        board, pool, controller = self.setup_controller()
        before = dict(board.config)
        with patch("espargos.configuration._wait"), patch.object(board.ble, "set_config", side_effect=OSError("lost reply")):
            controller.start(lambda: pool, calibrate=False)
            self.wait_idle(controller)
        self.assertEqual(controller.status, "lost reply")
        controller.close()
        self.assertEqual(board.config["gain_mode"], before["gain_mode"])


@unittest.skipIf(QtWidgets is None, "Optional Qt dependencies unavailable")
def test_camera_accepts_one_panel_on_independent_clocks():
    from types import SimpleNamespace
    import numpy as np
    from demos.ble.camera.main import BLECamera
    from demos.iq.camera.main import EspargosIQCamera
    from demos.common.application import ESPARGOSApplication

    layout = SimpleNamespace(apertures={"panel": object()}, indexing_matrix=np.arange(16).reshape(2, 8), occupancy_mask=np.ones((2, 8), bool), sensors=range(16), clock_groups=[object(), object()])
    with patch("demos.common.application.espargos.Pool.from_config", return_value=layout):
        for camera in (BLECamera, EspargosIQCamera):
            app = camera.__new__(camera)
            app.args = SimpleNamespace()
            if camera is BLECamera:
                assert ESPARGOSApplication._make_pool(app, layout={"boards": {}}, hosts=[]) is layout
            else:
                with unittest.TestCase().assertRaisesRegex(ValueError, "shared clock"):
                    ESPARGOSApplication._make_pool(app, layout={"boards": {}}, hosts=[])
