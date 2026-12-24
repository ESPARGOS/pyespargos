"""GUI reference operations must not overlap queued manual tone writes."""

import importlib.util
import threading
import time
from types import SimpleNamespace
import unittest

from test_camera_controls import iq_calibration, iq_pool


@unittest.skipUnless(importlib.util.find_spec("PyQt6"), "requires optional demo dependencies")
class ReferenceControllerTests(unittest.TestCase):
    def test_sync_waits_for_tone_and_discards_queued_edits(self):
        from PyQt6 import QtCore
        from demos.iq.common.application import IQController

        app = QtCore.QCoreApplication.instance() or QtCore.QCoreApplication([])
        entered, release, synced = (threading.Event() for _ in range(3))
        calls = []

        def tone(*args, **kwargs):
            calls.append("tone-start")
            entered.set()
            release.wait(3)
            calls.append("tone-end")

        def sync(**kwargs):
            calls.append("sync")
            synced.set()

        reference = SimpleNamespace(configure=tone, configuration=lambda: {})
        controller = IQController(iq_pool(reference=reference, configuration=lambda per_sensor: {}, calibrate=sync))
        try:
            controller.reference_apply("tone", 2437, 7.5)
            self.assertTrue(entered.wait(2))
            controller.reference_apply("tone", 2440, 7.5)
            controller.sync_async()
            controller.sync_async()
            self.assertTrue(controller.referenceBusy)
            self.assertFalse(synced.wait(0.1))
            release.set()
            self.assertTrue(synced.wait(2))
            deadline = time.monotonic() + 2
            while (controller.referenceBusy or controller._tone_busy) and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.01)
            self.assertEqual(calls, ["tone-start", "tone-end", "sync"])
            self.assertFalse(controller.referenceBusy)
            self.assertFalse(controller._tone_busy)
        finally:
            release.set()

    def test_sync_state_tracks_configuration_epochs_and_failure(self):
        from demos.iq.common.application import IQController

        callbacks = []
        receiver = SimpleNamespace(measurements=SimpleNamespace(subscribe=callbacks.append), reference_id=lambda capture: "reference" if capture == "valid" else None)
        controller = IQController(iq_pool(receiver, iq_calibration(frequency_hz=2437e6), configure=lambda **kwargs: None))
        self.assertTrue(controller.syncNeeded)
        controller._begin_reference()
        controller._end_reference(True)
        self.assertFalse(controller.syncNeeded)
        controller._apply_config({"rx_gain": 40})
        self.assertFalse(controller.syncNeeded)
        controller._apply_config({"sample_rate_hz": 20000000})
        self.assertTrue(controller.syncNeeded)
        controller._end_reference(True)
        controller._apply_config({"frequency_hz": 2438000000})
        self.assertTrue(controller.syncNeeded)
        controller.set_apply_calibration(True)
        self.assertTrue(controller.apply_calibration)
        for callback in callbacks:
            controller._end_reference(True)
            callback("valid")
            self.assertFalse(controller.syncNeeded)
            callback("new epoch")
            self.assertTrue(controller.syncNeeded)
        controller._begin_reference()
        controller._end_reference(False)
        self.assertTrue(controller.syncNeeded)
        self.assertFalse(controller.referenceBusy)

    def test_iq_demo_selects_roles_before_creating_receiver(self):
        from demos.iq.common.application import IQCaptureApplication

        calls = []

        class Owner:
            boards = [SimpleNamespace(api_version=(4, 0), host="array")]

            def configure(self, **config):
                calls.append(config)

            @property
            def iq_rx(self):
                self_test.assertEqual(calls, [{"mode": "iq_rx"}])
                return receiver

        self_test = self
        receiver = object()
        demo = SimpleNamespace(request_mode=IQCaptureApplication.request_mode, _apply_receiver_settings=lambda owner: self.assertEqual(calls, [{"mode": "iq_rx"}]))
        self.assertIs(IQCaptureApplication._create_receiver(demo, Owner()), receiver)

    def test_manual_noise_uses_canonical_reference_api(self):
        from demos.iq.common.application import IQController

        calls = []
        reference = SimpleNamespace(configure=lambda signal, **settings: calls.append((signal, settings)), configuration=lambda: {"approximate": False, "frequency_hz": 2600e6})
        controller = IQController(iq_pool(reference=reference))
        controller._apply_tone_request("noise", 2437, 7.5)
        self.assertEqual(calls[-1], ("noise", {"frequency_hz": 2437000000, "backoff_db": 7.5}))
        controller._apply_tone_request("noise", 2640, 7.5)
        self.assertEqual(calls[-1], ("noise", {"frequency_hz": 2640000000, "backoff_db": 7.5}))
        with self.assertRaises(ValueError):
            controller._apply_tone_request("noise", 2641, 7.5)
        controller._apply_tone_request("tone", 2600, 25)
        self.assertEqual(calls[-1], ("tone", {"frequency_hz": 2600000000, "backoff_db": 20.0}))
        controller._apply_tone_request("off", 2437, 7.5)
        self.assertEqual(calls[-1], ("off", {}))
