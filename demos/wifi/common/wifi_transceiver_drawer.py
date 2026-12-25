#!/usr/bin/env python

import PyQt6.QtCore

import threading

import espargos.wifi.transceiver
import espargos

from demos.common import shared_settings as shared
from demos.common.config_manager import ConfigManager
from demos.common.first_array import take_over
from demos.common.settings import EXPERT, Choice, Group, Number, Switch

RECEIVER_SETTINGS = Group(
    "Receiver",
    "What the array listens to. It stores most of these settings itself",
    channel=shared.wifi_channel(),
    secondary_channel=shared.secondary_channel(),
    feed=shared.feed(stored=True),
    gain_mode=shared.gain_mode(stored=True),
    rx_gain=shared.rx_gain(stored=True),
    fft_gain=Number(0, "Digital gain", "In steps of 0.25 dB", range=(-128, 127), step=1, when={"receiver.gain_mode": ["manual"]}, stored=True, level=EXPERT),
    mac_filter=shared.mac_filter(stored=True),
    show_reference=Switch(False, "Show reference packets", "Treat packets from the on-board reference channel like packets received over the air", level=EXPERT),
    force_lltf=Switch(False, "Always use the L-LTF", "Measure the legacy training field (20 MHz) of every packet, which gives all packets the same format", stored=True, level=EXPERT),
    lltf_8bit=Switch(False, "8-bit L-LTF", "Every subcarrier with 8 bits, instead of a few subcarriers with 12 bits", stored=True, level=EXPERT),
    compress_csi=Switch(False, "Compress on the sensors", "Send fewer time-domain values instead of all subcarriers. Saves bandwidth, but the channel is no longer the raw estimate", stored=True, level=EXPERT),
    cfo_correction=Choice(
        "auto",
        "Frequency offset",
        "Automatic estimates the carrier frequency offset of every packet. Use 0 Hz for packets with a shared clock, such as the reference or a radar",
        options={"auto": "Automatic", "manual": "Fixed"},
        stored=True,
        level=EXPERT,
    ),
    cfo_hz=Number(0.0, "Fixed offset", range=(-312500, 312500), unit="Hz", when={"receiver.cfo_correction": ["manual"]}, stored=True, level=EXPERT),
    gain_phase_compensation=Switch(True, "Correct gain phase jumps", "Automatic gain changes the phase by known steps, which can be removed", level=EXPERT),
)


class WiFiTransceiverDrawer(PyQt6.QtCore.QObject):
    # Init complete signal
    initComplete = PyQt6.QtCore.pyqtSignal()
    # The settings of the arrays could not be read. Carries the reason.
    initFailed = PyQt6.QtCore.pyqtSignal(str)
    # The other arrays have taken over settings of the first one. Carries a text about them.
    settingsTakenOver = PyQt6.QtCore.pyqtSignal(str)
    calibrationStarted = PyQt6.QtCore.pyqtSignal()
    calibrationFinished = PyQt6.QtCore.pyqtSignal(bool, str)

    def __init__(self, pool: espargos.Pool, cfgman: ConfigManager, chosen: dict, settings: dict, parent=None):
        """
        :param cfgman: Connects the receiver settings with the panel
        :param chosen: Settings that replace what the boards have stored
        :param settings: Descriptions of all receiver settings by name
        """
        # The configuration of the first array is authoritative, except for the chosen settings
        super().__init__(parent=parent)
        self.cfgman = cfgman
        self.pool = pool
        self.receiver = pool.wifi
        self.settings = settings
        self.force_config = dict(chosen)

        # Connect to UI changes
        self.cfgman.updateAppState.connect(self._write_config_to_pool)

        self._taken_over = ""  # text about what the next write makes equal

        # Apply the chosen settings to both UI and Pool. Read all others from the
        # first array, set the UI accordingly and make the other arrays equal to it.
        # Apply later
        def apply_initial_config():
            try:
                current_config, taken, self._taken_over = self._read_config_from_pool(self.force_config)
            except Exception as error:
                self.initFailed.emit(str(error))
                return
            self.cfgman.set(current_config)
            self.force_config = shared.complete_channel(self.force_config, current_config)
            if taken or self.force_config:
                self.cfgman.forceConfigAppApplied.connect(self.initComplete)
                self.cfgman.force({**taken, **self.force_config})
            else:
                self.initComplete.emit()

        PyQt6.QtCore.QTimer.singleShot(0, apply_initial_config)

        # Connect actions
        self.cfgman.action.connect(
            lambda action_name: {
                "reset_config": self._action_reset_config,
                "reload_config": self._action_reload_config,
                "calibrate": self._action_calibrate,
            }.get(action_name, lambda: None)()
        )

        self.calibration_running = False

    def configManager(self):
        return self.cfgman

    @staticmethod
    def _panel_values(row):
        """The settings of one sensor, with the names of the panel."""
        gain, mac_filter, cfo, acquisition = (row[name] for name in ("gain", "mac_filter", "cfo_correction_hz", "csi_acquisition"))
        automatic = {not gain["rx_gain_enable"], not gain["fft_scale_enable"]}
        values = {
            "channel": int(row["channel"]),
            "secondary_channel": int(row["secondary_channel"]),
            "gain_mode": "mixed" if len(automatic) > 1 else "auto" if True in automatic else "manual",
            "cfo_correction": "auto" if cfo == "auto" else "manual",
            # The address of a filter that is switched off has no effect
            "mac_filter": str(mac_filter.get("mac") or "") if mac_filter.get("enable") else "",
        }
        if cfo != "auto":
            values["cfo_hz"] = float(cfo)
        values.update({name: int(gain[key]) for name, key in (("rx_gain", "rx_gain_value"), ("fft_gain", "fft_scale_value")) if key in gain})
        # Older controllers have another name for the last one, or do not have it
        names = {"acquire_csi_force_lltf": "force_lltf", "compress_csi": "compress_csi", "lltf_bit_mode": "lltf_8bit", "lltf_8bit_mode": "lltf_8bit"}
        values.update({name: bool(acquisition[key]) for key, name in names.items() if key in acquisition})
        return values

    def _read_config_from_pool(self, chosen=()):
        """
        Read the settings that the panel shows from the arrays. The first array decides if they differ.

        :param chosen: Settings that are about to replace those of all arrays
        :return: The settings, those of them that the other arrays still have to take over, and a text about these
        """
        rows = self.pool.configuration(per_sensor=True)
        host = next(iter(rows)).host
        gains = [row["gain"] for sensor, row in rows.items() if sensor.host == host]
        if any(gain != gains[0] for gain in gains) or bool(gains[0]["rx_gain_enable"]) != bool(gains[0]["fft_scale_enable"]):
            # The panel can only show one gain, and one mode for both parts of it
            automatic = {"rx_gain_enable": False, "fft_scale_enable": False, "rx_gain_value": 32, "fft_scale_value": 0}
            self.pool.configure(gain=automatic)
            for row in rows.values():
                row["gain"] = automatic
        values = {sensor: self._panel_values(row) for sensor, row in rows.items()}
        taken, text = take_over(values, self.settings, dict(chosen))
        # Sensors may use different inputs
        feeds = {row["feed"] for row in rows.values()}
        config = {
            **next(iter(values.values())),
            "feed": feeds.pop() if len(feeds) == 1 else None,
            "gain_phase_compensation": self.receiver.gain_phase_compensation,
            "show_reference": self.receiver.emit_calibration_csi,
        }
        return config, taken, text

    def _apply(self, delta):
        """Write settings to all arrays, given with the names of the panel. Those that only concern the panel are ignored."""
        # Settings that the pool takes as they are
        direct = {key: delta[key] for key in ("channel", "secondary_channel", "feed") if delta.get(key) is not None}
        if "mac_filter" in delta:
            direct["mac_filter"] = delta["mac_filter"] or False
        if direct:
            self.pool.configure(**direct)

        # Pool-local reference CSI stream option
        if "show_reference" in delta:
            self.receiver.emit_calibration_csi = bool(delta["show_reference"])

        if "cfo_correction" in delta or "cfo_hz" in delta:
            # The fixed value is only stored on the boards while it is in use, so the UI state supplies the other field.
            if delta.get("cfo_correction", self.cfgman.get("cfo_correction")) == "auto":
                self.pool.configure(cfo_correction_hz="auto")
            else:
                self.pool.configure(cfo_correction_hz=float(delta.get("cfo_hz", self.cfgman.get("cfo_hz")) or 0))

        if "gain_phase_compensation" in delta:
            enabled = bool(delta["gain_phase_compensation"])
            self.receiver.gain_phase_compensation = enabled

        # CSI acquire config
        names = {"force_lltf": "acquire_csi_force_lltf", "compress_csi": "compress_csi", "lltf_8bit": "lltf_8bit_mode"}
        acquisition = {names[key]: delta[key] for key in names.keys() & delta.keys()}
        if acquisition:
            self.pool.configure(csi_acquisition=acquisition)

        # The gain mode controls both the analog and the digital gain
        gain = {}
        if "gain_mode" in delta:
            gain["rx_gain_enable"] = gain["fft_scale_enable"] = delta["gain_mode"] == "manual"
        if "rx_gain" in delta:
            gain["rx_gain_value"] = round(delta["rx_gain"])
        if "fft_gain" in delta:
            gain["fft_scale_value"] = round(delta["fft_gain"])
        if gain:
            self.pool.configure(gain=gain)

    def _write_config_to_pool(self, delta: dict):
        """Apply a *delta* config to the Pool (delta contains only keys to change)."""

        def worker():
            try:
                self._apply(delta)
                text, self._taken_over = self._taken_over, ""
                if text:
                    self.settingsTakenOver.emit(text)
            except Exception as e:
                self.cfgman.emitShowError("Failed to apply configuration", e)

            try:
                # Read back device-backed config to sync UI state
                config, taken, text = self._read_config_from_pool()
                self.cfgman.set(config)
                if taken:
                    # An edit can bring settings into effect that still differ
                    self._apply(taken)
                    self.settingsTakenOver.emit(text)
            except Exception as e:
                self.cfgman.emitShowError("Failed to read back configuration", e)

            # Let configmanager know we're done
            self.cfgman.updateAppStateHandled.emit()

        threading.Thread(target=worker, daemon=True).start()

    def _action_reset_config(self):
        self._write_config_to_pool({**{name: setting.default for name, setting in self.settings.items()}, **self.force_config})

    def _action_reload_config(self):
        # Boards that do not answer must not take the application down.
        try:
            config, taken, self._taken_over = self._read_config_from_pool()
            self.cfgman.set(config)
            if taken:
                self._write_config_to_pool(taken)
        except Exception as error:
            self.cfgman.emitShowError("Failed to read configuration", error)

    def _action_calibrate(self):
        if self.calibration_running:
            return  # Avoid multiple concurrent calibrations

        self.calibration_running = True
        self.calibrationStarted.emit()

        def _calibrate_thread():
            success = False
            error_message = ""
            try:
                self.pool.calibrate(espargos.WiFiReference(duration=1.0))
                success = True
            except Exception as e:
                error_message = str(e)
                self.cfgman.emitShowError("Calibration failed", error_message)
            finally:
                self.calibration_running = False
                self.calibrationFinished.emit(success, error_message)

        # Perform calibration in separate thread to avoid blocking UI
        threading.Thread(target=_calibrate_thread, daemon=True).start()
