"""WiFi IQ controls for a camera or other calibrated CSI display. The settings apply to every board of the pool."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import logging
import re

from PyQt6 import QtCore
from espargos import source_mac_matches
from demos.common import shared_settings as shared
from demos.common.first_array import take_over
from demos.common.settings import EXPERT, Choice, Group, Number, Sensors, Switch

RECEIVER_SETTINGS = Group(
    "Receiver",
    "What the array listens to. It stores most of these settings itself",
    channel=shared.wifi_channel(14),
    secondary_channel=shared.secondary_channel(14),
    feed=shared.feed(stored=True),
    gain_mode=shared.gain_mode(stored=True),
    rx_gain=shared.rx_gain(stored=True),
    mac_filter=shared.mac_filter(),
    estimator=Choice(
        "headers",
        "Waveform fields",
        "Parts of the packet to estimate the channel from. More fields reduce noise, but take more computing power",
        options={"training": "Training only", "headers": "Training + header", "payload": "Training + header + payload"},
    ),
    filter_bw_mhz=Choice(0, "Analog filter", options={0: "Native", 255: "Open", **{mhz: f"{mhz} MHz" for mhz in range(13, 41)}}, stored=True, level=EXPERT),
    boot_sync=Switch(False, "Shared trigger", "A packet that one sensor detects is recorded by all of them", stored=True, level=EXPERT),
    trigger_sensors=Sensors(list(range(8)), "Trigger sensors", "Sensors whose detections start a recording", when={"receiver.boot_sync": [True]}, stored=True, level=EXPERT),
    capture_words=Choice(
        2048,
        "Capture window",
        "Samples to record of each packet. 40 MHz packets need at least 3072, or 4096 with the shared trigger",
        options={words: f"{words} samples ({words / 20:g} µs at 20 MHz)" for words in (1024, 1536, 2048, 3072, 4096)},
        stored=True,
        level=EXPERT,
    ),
    max_pps=Number(100, "Packets per second", "Limit for each sensor", range=(1, 500), step=1, stored=True, level=EXPERT),
)

# The arrays have a capture window for each kind of packet
CAPTURE_WINDOWS = {"ofdm_words": RECEIVER_SETTINGS.members["capture_words"], "dsss_words": replace(RECEIVER_SETTINGS.members["capture_words"], label="Capture window for 802.11b")}


class WiFiIQControls(QtCore.QObject):
    changed = QtCore.pyqtSignal()
    settingsChanged = QtCore.pyqtSignal()
    estimatorChanged = QtCore.pyqtSignal()
    filterChanged = QtCore.pyqtSignal()
    acquisitionChanged = QtCore.pyqtSignal()
    settingsTakenOver = QtCore.pyqtSignal(str)  # The other arrays now have settings of the first one
    _finished = QtCore.pyqtSignal(object, str)

    def __init__(self, pool, config=None, parent=None):
        """
        :param config: ConfigManager that connects the receiver settings with their panel
        """
        super().__init__(parent)
        self.pool = pool
        self.config = config
        if config is not None:
            config.updateAppState.connect(self._on_panel_edit)
            config.action.connect(lambda name: self.calibrate() if name == "calibrate" else None)
        self._settings = {}
        self._backlog = None
        self._filter = None
        self._mac = ""
        self._busy = False
        self._status = ""
        self._pending = {}
        self._calibrated = False
        self._closed = False
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wifi-iq-control")
        self._finished.connect(self._complete)
        self._calibration_timer = QtCore.QTimer(self, interval=250)
        self._calibration_timer.timeout.connect(self._refresh_calibration)
        self._calibration_timer.start()

    @QtCore.pyqtProperty(bool, notify=changed)
    def busy(self):
        return self._busy

    @QtCore.pyqtProperty(str, notify=changed)
    def status(self):
        return self._status

    @QtCore.pyqtProperty("QVariantMap", notify=settingsChanged)
    def settings(self):
        return self._settings

    @QtCore.pyqtProperty(bool, notify=changed)
    def calibrated(self):
        return self._calibrated

    @QtCore.pyqtProperty(str, notify=estimatorChanged)
    def estimator(self):
        return self.pool.wifi_iq.estimator

    @QtCore.pyqtSlot(str)
    def setEstimator(self, mode):
        self.pool.wifi_iq.estimator = mode
        self.acquisitionChanged.emit()
        self.estimatorChanged.emit()

    def _submit(self, settings, calibrate=False):
        self._busy = True
        self._status = "Measuring the phase reference…" if calibrate else ""
        self.changed.emit()
        return self._executor.submit(self._configure, settings, calibrate)

    def _read_settings(self):
        """Settings of the receiving sensors. A setting that differs between sensors is a list."""
        sensors = list(self.pool.configuration(per_sensor=True).values())
        return {key: value if all(s.get(key) == value for s in sensors) else [s.get(key) for s in sensors] for key, value in sensors[0].items()}

    @staticmethod
    def _stored_values(settings):
        """What the arrays store and the user can choose, except for the RF input, which may differ."""
        names = {name for name, setting in RECEIVER_SETTINGS.members.items() if setting.stored and name != "feed"} | CAPTURE_WINDOWS.keys()
        values = {name: value for name, value in settings.items() if name in names}
        if settings.get("boot_trigger_mask") is not None:
            values["trigger_sensors"] = [sensor for sensor in range(8) if settings["boot_trigger_mask"] & 1 << sensor]
        return values

    def _configure(self, settings, calibrate):
        actual, error = None, ""
        try:
            rows = self.pool.configuration(per_sensor=True)
            settings = shared.complete_channel(settings, next(iter(rows.values())))
            taken, text = take_over({sensor: self._stored_values(row) for sensor, row in rows.items()}, {**RECEIVER_SETTINGS.members, **CAPTURE_WINDOWS}, self._stored_values(settings))
            settings = {**self._pool_settings(taken), **settings}
            if settings:
                # Sliders report floating-point values.
                settings = {key: round(value) if key in ("rx_gain", "filter_bw_mhz") and isinstance(value, float) else value for key, value in settings.items()}
                self.pool.configure(**settings)
            if text:
                self.settingsTakenOver.emit(text)
            if calibrate:
                self.pool.calibrate()
        except Exception as exc:
            error = str(exc)
            logging.getLogger(__name__).exception("WiFi IQ configuration or calibration failed")
        finally:
            try:
                actual = self._read_settings()
            except Exception as exc:
                error = error or str(exc)
            self._finished.emit(actual, error or ("Calibrated" if calibrate else "Configured"))

    @QtCore.pyqtSlot(object, str)
    def _complete(self, config, status):
        if self._closed:
            return
        self._busy = False
        self._status = status
        if config is not None:
            self._settings = config
        self._calibrated = self.pool.calibrations.covers(self.pool)
        self._update_panel()
        if self._pending:
            pending, self._pending = self._pending, {}
            self._submit(pending)
            return
        self.settingsChanged.emit()
        self.acquisitionChanged.emit()
        self.changed.emit()

    def _refresh_calibration(self):
        if self._busy:
            return
        calibrated = self.pool.calibrations.covers(self.pool)
        if self._calibrated != calibrated:
            self._calibrated = calibrated
            self.changed.emit()

    def start(self, settings, *, calibrate=True):
        """Apply receiver settings, given with the names of RECEIVER_SETTINGS. The array keeps all others."""
        settings = dict(settings)
        settings.pop("mac_filter", None)  # applied to the backlog
        self.setEstimator(settings.pop("estimator", "headers"))
        return self._submit(self._pool_settings(settings), calibrate)

    @staticmethod
    def _pool_settings(settings):
        """Receiver settings with the names of ``pool.configure()``."""
        settings = dict(settings)
        if "capture_words" in settings:
            settings["ofdm_words"] = settings["dsss_words"] = settings.pop("capture_words")
        if "trigger_sensors" in settings:
            settings["boot_trigger_mask"] = sum(1 << sensor for sensor in settings.pop("trigger_sensors"))
        return settings

    def _on_panel_edit(self, changes):
        changes = dict(changes)
        if "estimator" in changes:
            self.setEstimator(changes.pop("estimator"))
        if "mac_filter" in changes:
            self.setMacFilter(changes.pop("mac_filter"))
        if changes.keys() & {"channel", "secondary_channel"}:
            self._tune(changes)
        if changes:
            self.apply(self._pool_settings(changes))
        self.config.updateAppStateHandled.emit()

    def _tune(self, changes):
        """Keep channel, secondary channel and capture window consistent."""
        channel, secondary = (changes.get(key, self.config.get(key)) for key in ("channel", "secondary_channel"))
        secondary = secondary or 0
        if channel and secondary not in shared.SECONDARY_CHANNELS[channel]:
            secondary = 0
        changes["secondary_channel"] = secondary
        if bool(secondary) != bool(self._settings.get("secondary_channel")):
            # The window stays equally long, up to the size of the buffer
            changes["capture_words"] = 4096 if secondary else max(1024, -(-(self.config.get("capture_words") or 2048) // 16) * 8)

    def _update_panel(self):
        if self.config is None or not self._settings:
            return
        values = {key: None if isinstance(value, list) else value for key, value in self._settings.items()}
        shown = {key: values[key] for key in RECEIVER_SETTINGS.members if key in values}
        if values.get("boot_trigger_mask"):
            shown["trigger_sensors"] = [sensor for sensor in range(8) if values["boot_trigger_mask"] & 1 << sensor]
        words = [values.get(key) for key in ("ofdm_words", "dsss_words")]
        if None not in words:
            minimum = 1024 if not values.get("secondary_channel") else 4096 if values.get("boot_sync") else 3072
            shown["capture_words"] = min(4096, max(*words, minimum))
        self.config.set({**shown, "estimator": self.estimator, "mac_filter": self._mac})

    @QtCore.pyqtSlot("QVariantMap")
    def apply(self, settings):
        if self._closed:
            return
        if self._busy:
            self._pending.update(settings)
        else:
            self._submit(settings)

    @QtCore.pyqtSlot()
    def calibrate(self):
        if self._busy or self._closed:
            return
        if self._backlog is not None:
            self._backlog.apply_calibration = True
        self._submit({}, True)

    def attach_backlog(self, backlog):
        self._backlog = backlog
        self.acquisitionChanged.connect(backlog.clear)

    @QtCore.pyqtProperty(str, notify=filterChanged)
    def macFilter(self):
        return self._mac

    @QtCore.pyqtSlot(str)
    def setMacFilter(self, mac):
        address = (mac or "").replace(":", "").strip().lower()
        if self._backlog is None or (address and not re.fullmatch("[0-9a-f]{12}", address)):
            return
        if self._filter is not None:
            self._backlog.remove_filter(self._filter)
        self._mac = bytes.fromhex(address).hex(":")
        self._filter = source_mac_matches(address + "$") if address else None
        if self._filter is not None:
            self._backlog.add_filter(self._filter)
        self.acquisitionChanged.emit()
        self.filterChanged.emit()
        self._update_panel()

    def close(self):
        self._closed = True
        self._calibration_timer.stop()
        self._executor.shutdown(wait=True)
