#!/usr/bin/env python

"""Shared Qt controls for IQ demos.

IQController runs Pool configuration and calibration calls without blocking
QML. Capture settings use ``pool.configure(...)`` names and reference tones use
``pool.reference``. ESPARGOSIQApplication connects these controls to the common shell.
"""

import json
import logging
import threading
import time

import PyQt6.QtCore

from demos.common.application import ESPARGOSApplication
from demos.common.config_manager import reason
from demos.common.first_array import take_over
from demos.common.settings import flatten, nested
from demos.iq.common.settings import comparable, from_pool, to_pool

from espargos import Pool
from espargos.iq.rx.stream import IQ_RX_STREAM_RATES
from espargos.iq.rx.receiver import IQReceiver

__all__ = ["ESPARGOSIQApplication", "IQCaptureApplication", "IQController", "configure_capture"]


def configure_capture(selection, **settings):
    """Apply a complete set of IQ receive settings, whatever the receivers used before.

    A sample rate or filter can select the trigger itself, for example when
    the receivers leave digital downsampling. The requested trigger therefore
    follows in a second call.
    """
    trigger = settings.pop("trigger", None)
    selection.configure(**settings)
    if trigger is not None:
        selection.configure(trigger=trigger)


def read_capture(pool):
    """The settings of the IQ receivers, see :meth:`IQController.capture_settings`."""
    rows = [row for row in pool.configuration(per_sensor=True).values() if row["mode"] == "iq_rx"]
    if not rows:
        raise RuntimeError("No sensor is in IQ receive mode")
    config = dict(rows[0])
    if any(row["feed"] != config["feed"] for row in rows):
        config["feed"] = None
    return config


class IQController(PyQt6.QtCore.QObject):
    """Qt/QML controls for a :class:`.Pool` and its IQ receiver.

    Exposes the pool's control surface as non-blocking QML slots for the
    shared drawer (``IQRxDrawer.qml``): blocking pool calls run on worker
    threads, rapid edits coalesce, and out-of-band state changes surface as
    Qt signals.
    """

    # Tone state changed OUTSIDE the GUI tone controls (sync/calibration
    # disable the tone); GUI reloads its switch/fields from the controller.
    configChanged = PyQt6.QtCore.pyqtSignal(object)
    configApplied = PyQt6.QtCore.pyqtSignal(dict)
    configFailed = PyQt6.QtCore.pyqtSignal(str)
    toneChanged = PyQt6.QtCore.pyqtSignal()
    calibrationChanged = PyQt6.QtCore.pyqtSignal()
    referenceBusyChanged = PyQt6.QtCore.pyqtSignal()
    syncNeededChanged = PyQt6.QtCore.pyqtSignal()

    def __init__(
        self,
        pool: Pool,
        logger=None,
        parent=None,
        *,
        capture_config=None,
        config=None,
        settings=None,
    ):
        """
        :param capture_config: Receiver settings as ``pool.configure()`` takes them, to restore after a restart of the array
        :param config: ConfigManager that connects the receiver settings with their panel
        :param settings: Descriptions of the receiver settings by name
        """
        super().__init__(parent)
        self.config = config
        self.settings = settings
        if config is not None:
            config.updateAppState.connect(self._on_panel_edit)
            config.action.connect(lambda name: {"calibrate": self.sync_async, "reload_config": self.request_config}[name]())
            self.configChanged.connect(self._update_panel)
            self.configFailed.connect(lambda message: config.emitShowError("The receiver did not accept the settings", message))
        self.pool = pool
        self.receiver = pool.iq_rx
        self._desired_capture = None if capture_config is None else dict(capture_config)
        self.logger = logger if logger is not None else logging.getLogger("pyespargos.iq_application")
        # GUI toggle: apply the fine calibration to displayed data
        self.apply_calibration = False
        # reference-tone control: coalescing worker so the controller RPC never
        # blocks the GUI thread and rapid slider/field edits collapse to the last
        self._tone_state_lock = threading.Lock()
        self._reference_io_lock = threading.Lock()
        self._tone_pending = None
        self._tone_busy = False
        self._reference_busy = False
        self._calibrated_at = 0.0
        self._sync_needed = True
        self._calibration_error = ""
        self._config_state_lock = threading.Lock()
        self._config_pending = None
        self._config_worker = None
        self._reading_config = False
        self._trigger_mode = None  # last reported by the array or chosen in the panel
        self._io_workers = []
        self._closing = False
        self.receiver.measurements.subscribe(self._observe_capture)

    @PyQt6.QtCore.pyqtProperty(int, constant=True)
    def boardCount(self):
        return len(self.pool.boards)

    @PyQt6.QtCore.pyqtProperty(bool, notify=referenceBusyChanged)
    def referenceBusy(self):
        return self._reference_busy

    @PyQt6.QtCore.pyqtProperty(str, notify=calibrationChanged)
    def calibrationError(self):
        return self._calibration_error

    @PyQt6.QtCore.pyqtProperty(bool, notify=syncNeededChanged)
    def syncNeeded(self):
        return self._sync_needed

    def _set_sync_needed(self, needed):
        if self._sync_needed != needed:
            self._sync_needed = needed
            self.syncNeededChanged.emit()

    def _observe_capture(self, capture):
        # An incomplete capture is delivered when its wait for the missing
        # sensors ends, long after it began. One that began before the current
        # calibration existed says nothing about that calibration.
        if self._reference_busy or time.perf_counter() - getattr(capture, "age", 0.0) <= self._calibrated_at:
            return
        if self.receiver.reference_id(capture) is None:
            self._set_sync_needed(True)

    def _check_calibration_config(self, config):
        """Require a new sync when a sensor has no stored correction for these settings."""
        states = {c.state.sensor: c.state for group in self.pool.calibrations.select(mode="iq_rx").groups for c in group.corrections}
        stale = any(sensor not in states for sensor in self.pool.sensors)
        for key in ("frequency_hz", "sample_rate_hz"):
            if key in config:
                stale = stale or any(getattr(state, key) != config[key] for state in states.values())
        if stale:
            self._set_sync_needed(True)

    def _begin_reference(self):
        if self._reference_busy or self._closing:
            return False
        self._reference_busy = True
        self._set_sync_needed(True)
        with self._tone_state_lock:
            self._tone_pending = None
        self.referenceBusyChanged.emit()
        return True

    def _end_reference(self, succeeded):
        if succeeded:
            self._calibration_error = ""
        self._calibrated_at = time.perf_counter()
        self._set_sync_needed(not succeeded)
        self._reference_busy = False
        self.calibrationChanged.emit()
        self.toneChanged.emit()
        self.referenceBusyChanged.emit()
        if self.config is not None:
            self.request_config()

    # ---- capture configuration ----

    @PyQt6.QtCore.pyqtSlot(dict)
    def _on_panel_edit(self, changes):
        changes = flatten(changes)
        if changes.get("gain_phase_compensation") is not None:
            self.receiver.gain_phase_compensation = changes["gain_phase_compensation"]
        if changes.get("gain_mode") == "manual":
            # Now the gain that the panel shows applies, and an array can have another one
            changes.setdefault("rx_gain", self.config.get("rx_gain"))
        # The configuration already contains the changes
        config = to_pool(changes, {**flatten(self.config.get()), "trigger.mode": self._trigger_mode}, self.settings)
        self._trigger_mode = changes.get("trigger.mode", self._trigger_mode)
        if config:
            self.queue_config(config)
        self.config.updateAppStateHandled.emit()

    def _update_panel(self, config):
        shown = from_pool(config, self.settings)
        self._trigger_mode = shown.get("trigger.mode", self._trigger_mode)
        self.config.set(nested(shown))

    def queue_config(self, config):
        """Coalesce interactive receiver edits without blocking video or QML."""
        with self._config_state_lock:
            if self._closing or self._reference_busy:
                return
            # Top-level patches merge, while a trigger replaces the whole
            # trigger object so fields from an old mode cannot leak through.
            self._config_pending = {**(self._config_pending or {}), **config}
            if self._config_worker is None:
                self._config_worker = threading.Thread(target=self._drain_config, daemon=True)
                self._config_worker.start()

    def _drain_config(self):
        while True:
            with self._config_state_lock:
                config = self._config_pending
                self._config_pending = None
                if self._closing or config is None:
                    self._config_worker = None
                    return
            self._apply_config(config)

    def close(self):
        """Finish owned I/O workers before the application closes the pool."""
        with self._config_state_lock:
            self._closing = True
            self._config_pending = None
            worker = self._config_worker
            io_workers = tuple(self._io_workers)
        with self._tone_state_lock:
            self._tone_pending = None
        if worker is not None:
            worker.join()
        for worker in io_workers:
            worker.join()

    def _start_io_worker(self, target):
        with self._config_state_lock:
            if self._closing:
                return
            self._io_workers = [worker for worker in self._io_workers if worker.is_alive()]
            worker = threading.Thread(target=target, daemon=True)
            self._io_workers.append(worker)
            worker.start()

    def _apply_config(self, config):
        try:
            # One configure() call takes tuning, gain, path and trigger.
            # Apply coupled changes together so the sensors never briefly run
            # a new trigger on the previous path or sample rate.
            with self._reference_io_lock:
                if self._closing:
                    return
                self.apply_capture_patch(config)
            self._check_calibration_config(config)
            self.configApplied.emit(config)
            self.configChanged.emit(config)
            if self.config is not None:
                self.request_config()  # The array can have rounded a value
        except Exception as e:
            self.logger.error(f"Receiver configuration failed: {e}")
            self.configFailed.emit(reason(e))
            self.request_config()

    @PyQt6.QtCore.pyqtSlot()
    def request_config(self):
        """Refresh the RX drawer without blocking Qt on a board request."""
        with self._config_state_lock:
            if self._closing or self._reading_config:
                return
            self._reading_config = True

        def read():
            try:
                with self._reference_io_lock:
                    if self._closing or self._reference_busy:
                        return
                    config = self.capture_settings()
                self._check_calibration_config(config)
                self.configChanged.emit(config)
            except Exception as error:
                self.logger.warning("Could not read receiver settings: %s", error)
                self.configFailed.emit(reason(error))
            finally:
                with self._config_state_lock:
                    self._reading_config = False

        self._start_io_worker(read)

    # ---- combined synchronization and calibration ----

    def capture_settings(self):
        """Read the IQ receive settings shared by the pool, as ``pool.configure()`` accepts them.

        ``feed`` is None when the receivers use different RF paths.
        """
        return read_capture(self.pool)

    def apply_capture_patch(self, config):
        """Apply and remember a receiver edit while the caller holds the I/O lock."""
        self.pool.configure(**config)
        desired = self._desired_capture
        if desired is not None:
            streamed = desired.get("sample_rate_hz") in IQ_RX_STREAM_RATES
            desired.update(config)
            if streamed and "sample_rate_hz" not in config and desired.get("trigger", {}).get("mode") != "downsample":
                # Leaving digital downsampling keeps the Bluetooth path at its input rate.
                desired["sample_rate_hz"] = 1600000

    def ensure_capture_mode(self):
        """Called under the reference I/O lock before calibration or after reconnect."""
        if all(row["mode"] == "iq_rx" for row in self.pool.configuration(per_sensor=True).values()):
            return
        if self._desired_capture is None:
            raise RuntimeError("Receiver left IQ mode. Restart the IQ demo to restore its capture settings.")
        configure_capture(self.pool, mode="iq_rx", **self._desired_capture)
        self._set_sync_needed(True)

    @PyQt6.QtCore.pyqtSlot()
    def sync_async(self):
        if not self._begin_reference():
            return

        # Finish edits accepted before the button press. Waiting on the GUI
        # thread would freeze video during a slow receiver write.
        with self._config_state_lock:
            pending_edits = self._config_worker

        def run():
            succeeded = False
            try:
                if pending_edits is not None:
                    pending_edits.join()
                with self._reference_io_lock:
                    if not self._closing:
                        self.ensure_capture_mode()
                        self.pool.calibrate()
                        succeeded = True
            except Exception as e:
                self._calibration_error = str(e)
                self.logger.error(f"sync/calibration failed: {e}")
            finally:
                self._end_reference(succeeded)

        self._start_io_worker(run)

    @PyQt6.QtCore.pyqtSlot(bool)
    def set_apply_calibration(self, enable):
        """Apply the capture's reference to displayed phase measurements."""
        self.apply_calibration = bool(enable)

    # ---- reference tone ----

    @PyQt6.QtCore.pyqtSlot(str, float, float)
    def reference_apply(self, signal, freq_mhz, atten_db):
        """Queue the latest off/tone/noise request without blocking the GUI."""
        if signal not in ("off", "tone", "noise"):
            raise ValueError("Unknown reference signal")
        if self._reference_busy or self._closing:
            return
        with self._tone_state_lock:
            self._tone_pending = (signal, float(freq_mhz), float(atten_db))
            if self._tone_busy:
                return  # in-flight worker will pick up the latest
            self._tone_busy = True
        self._start_io_worker(self._tone_drain)

    def _tone_drain(self):
        while True:
            with self._tone_state_lock:
                request = self._tone_pending
                self._tone_pending = None
                if request is None:
                    self._tone_busy = False
                    return
            try:
                # Finish an in-flight tone write before reference acquisition;
                # discard queued edits once Sync or Calibrate has been clicked.
                with self._reference_io_lock:
                    if not self._reference_busy and not self._closing:
                        self._apply_tone_request(*request)
            except Exception as e:
                self.logger.error(f"reference control failed: {e}")
            finally:
                self.toneChanged.emit()

    def _references(self):
        """The reference radio of every clock group. The controls drive them together."""
        groups = self.pool.clock_groups
        if len(groups) == 1:
            return [self.pool.reference]
        return [self.pool.select(boards=list(group.hosts)).reference for group in groups]

    def _apply_tone_request(self, signal, freq_mhz, atten_db):
        for reference in self._references():
            self._apply_tone(reference, signal, freq_mhz, atten_db)

    def _apply_tone(self, reference, signal, freq_mhz, atten_db):
        if signal == "off":
            reference.configure("off")
            return
        backoff_db = round(max(0.0, min(atten_db, 20.0)) * 4) / 4
        freq_hz = freq_mhz * 1e6
        if signal == "noise" and not 2310e6 <= freq_hz <= 2640e6:
            raise ValueError("Reference noise requires 2310–2640 MHz")
        reference.configure(signal, frequency_hz=freq_hz, backoff_db=backoff_db)
        if signal == "tone":
            state = reference.configuration()
            if "approximate" in state:
                # The controller's high-band oscillator range only approximates the requested frequency.
                wandering = " (wandering band, drifts ±10+ MHz, read exact frequency off the waterfall)" if state["approximate"] else ""
                self.logger.info(f"high-band tone at ~{state['frequency_hz'] / 1e6:.0f} MHz (target {freq_mhz:.0f}){wandering}")

    @PyQt6.QtCore.pyqtSlot(result=str)
    def tone_get_json(self):
        """The reference state under the names ``pool.reference.configure()`` accepts."""
        try:
            return json.dumps(self._references()[0].configuration())
        except Exception as e:
            self.logger.error(f"Could not read the reference: {e}")
            return "{}"


class ESPARGOSIQApplication(ESPARGOSApplication):
    """Shared controller profile for IQ capture, transmission and mixed-role demos."""

    CONTROLLER_MODE = "iq"
    SENSOR_MODE = None


class IQCaptureApplication(ESPARGOSIQApplication):
    """
    ESPARGOS application whose sensing modality is raw synchronized IQ sampling.

    Provides board lifecycle and the IQ data path through :class:`.IQReceiver`
    (chunk clustering with completion callbacks, configuration fan-out,
    array-wide anchored time sync, reference tone, fine calibration). The
    pool's processing worker is started automatically, so cluster callbacks
    and any :class:`.IQBacklog` are live once the pool is up. Demos typically
    create an :class:`IQController` (once the pool exists, e.g. on
    ``initComplete``) and expose it to QML for the shared IQ drawer.
    """

    SENSOR_MODE = "iq_rx"

    def _create_receiver(self, owner) -> IQReceiver:
        self.request_mode(owner)
        self._apply_receiver_settings(owner)
        return owner.iq_rx

    def _apply_receiver_settings(self, pool, **changes):
        """
        Write the chosen receiver settings to the array, which keeps all others.

        :param changes: Values that replace the chosen ones, by name
        :return: What was written, as ``pool.configure()`` takes it
        """
        settings = self.schema.receiver_settings
        chosen = {name: value for name, value in {**flatten(self.initial_config["receiver"]), **changes}.items() if value is not None}
        current, taken, text = {}, {}, ""
        if any(setting.stored and name not in chosen for name, setting in settings.items()):
            # A part of a trigger or signal path needs the rest of it from the array. The first array decides if they differ
            rows = {sensor: row for sensor, row in pool.configuration(per_sensor=True).items() if row["mode"] == "iq_rx"}
            current = from_pool(next(iter(rows.values())), settings)
            taken, text = take_over(comparable(rows, settings), settings, chosen)
        capture = to_pool({**taken, **chosen}, current, settings)
        if capture:
            configure_capture(pool, **capture)
        if text:
            self.show_note(text)
        return capture

    def _calibrate_pool(self, calibrate: bool, additional_calibrate_args: dict) -> bool:
        # The Sync controller calibrates the pool after processing starts.
        self.pool.start_processing()
        return True

    @staticmethod
    def restore_wifi(pool):
        from demos.wifi.common.application import ESPARGOSWiFiApplication

        ESPARGOSWiFiApplication.request_mode(pool)

    def _calibration_message(self):
        if any(c.referenceBusy for c in getattr(self, "_iq_controllers", ())):
            return "Synchronizing receivers and measuring the reference…"
        return ""

    def create_iq_controller(self, *, capture_config=None) -> IQController:
        """Create the QML adapter for this application's pool."""
        controller = IQController(self.pool, logger=self.logger, parent=self, capture_config=capture_config, config=self.receiverconfig, settings=self.schema.receiver_settings)
        self.receiver.gain_phase_compensation = self.receiverconfig.get("gain_phase_compensation")
        if not hasattr(self, "_iq_controllers"):
            self._iq_controllers = []
        controller.referenceBusyChanged.connect(self.progressChanged)
        self._iq_controllers.append(controller)
        return controller

    def onAboutToQuit(self):
        for controller in getattr(self, "_iq_controllers", []):
            controller.close()
        if getattr(self, "receiver", None) is not None:
            # No callback may outlive the Qt objects it updates. The common
            # application teardown stops the transport, but IQ applications
            # also own a separate cluster-processing worker.
            self.pool.stop_processing()
        super().onAboutToQuit()
