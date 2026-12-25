#!/usr/bin/env python

import PyQt6.QtCore

import threading

import espargos.wifi.transceiver
import espargos
from espargos.configuration import setting_differences

from demos.common import shared_settings as shared
from demos.common.config_manager import ConfigManager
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
    # The boards could not be read into one configuration. Carries the reason.
    initFailed = PyQt6.QtCore.pyqtSignal(str)
    calibrationStarted = PyQt6.QtCore.pyqtSignal()
    calibrationFinished = PyQt6.QtCore.pyqtSignal(bool, str)

    def __init__(self, pool: espargos.Pool, cfgman: ConfigManager, chosen: dict, settings: dict, parent=None):
        """
        :param cfgman: Connects the receiver settings with the panel
        :param chosen: Settings that replace what the boards have stored
        :param settings: Descriptions of all receiver settings by name
        """
        # The configuration of the boards is authoritative, except for the chosen settings
        super().__init__(parent=parent)
        self.cfgman = cfgman
        self.pool = pool
        self.receiver = pool.wifi
        self.settings = settings
        self.force_config = dict(chosen)

        # Connect to UI changes
        self.cfgman.updateAppState.connect(self._write_config_to_pool)

        # Two initialization options:
        # * Apply chosen settings to both UI and Pool.
        #   They replace whatever the boards had, so the boards may disagree on them beforehand.
        # * Read all others from the devices and set UI accordingly.
        # Apply later
        def apply_initial_config():
            try:
                current_config = self._read_config_from_pool(overridden=self.force_config)
            except Exception as error:
                # Boards that disagree raise ValueError. An unreachable board raises a connection error.
                self.initFailed.emit(str(error))
                return
            self.cfgman.set(current_config)
            self.force_config = shared.complete_channel(self.force_config, current_config)
            if self.force_config:
                self.cfgman.forceConfigAppApplied.connect(self.initComplete)
                self.cfgman.force(dict(self.force_config))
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

    # The UI fields that set each board setting. A setting the caller is about
    # to override with one of them may differ between the boards.
    _CONTROLS = {
        "cfo_correction_hz": ("cfo_correction", "cfo_hz"),
        "csi_acquisition": ("force_lltf", "lltf_8bit", "compress_csi"),
        "gain": ("gain_mode", "rx_gain", "fft_gain"),
        "mac_filter": ("mac_filter",),
        "channel": ("channel",),
        "secondary_channel": ("secondary_channel",),
    }
    # Entries of a setting that have a field of their own
    _ENTRY_CONTROLS = {
        "csi_acquisition.acquire_csi_force_lltf": ("force_lltf",),
        "csi_acquisition.lltf_8bit_mode": ("lltf_8bit",),
        "csi_acquisition.lltf_bit_mode": ("lltf_8bit",),
        "csi_acquisition.compress_csi": ("compress_csi",),
    }

    def _read_config_from_pool(self, overridden=None) -> dict:
        """
        Read device-backed configuration from Pool and map to UI fields.
        Returns a partial config dict (does not include purely-UI fields).

        Sensors must agree on a setting for it to have one UI value. Settings
        that disagree are named in the raised error with their values, except
        those that ``overridden`` (UI fields about to be applied) replaces.
        """
        cfg_out: dict = {}
        cfg_out["gain_phase_compensation"] = self.receiver.gain_phase_compensation
        rows = self.pool.configuration(per_sensor=True)
        first = next(iter(rows.values()))
        conflicts, controls = [], []

        def common(key, what, report=True, unused=(), partial=False):
            """The value all sensors share, or None when they disagree. Entries in ``unused`` may differ. ``partial`` returns the entries they agree on."""
            differences = {name: where for name, where in setting_differences(rows, [key]).items() if name not in unused}
            if not differences:
                return first[key]
            for name, where in differences.items() if report else ():
                fields = self._ENTRY_CONTROLS.get(name, self._CONTROLS[key])
                if any(field in (overridden or {}) for field in fields):
                    continue
                controls.extend(field for field in fields if field not in controls)
                # Entries of a nested setting are named "setting.entry".
                entry = name[len(key) + 1 :]
                conflicts.append(f"{what} ({entry}): {where}" if entry else f"{what}: {where}")
            return {entry: value for entry, value in first[key].items() if f"{key}.{entry}" not in differences} if partial else None

        # The pool reports either automatic correction or the fixed value in use.
        cfo = common("cfo_correction_hz", "CFO correction")
        if cfo is not None:
            cfg_out["cfo_correction"] = "auto" if cfo == "auto" else "manual"
            if cfo != "auto":
                cfg_out["cfo_hz"] = float(cfo)

        # CSI acquire config -> UI fields
        csi_cfg = common("csi_acquisition", "CSI acquisition", partial=True)
        if isinstance(csi_cfg, dict) and "acquire_csi_force_lltf" in csi_cfg:
            cfg_out["force_lltf"] = bool(csi_cfg["acquire_csi_force_lltf"])
        if isinstance(csi_cfg, dict) and "compress_csi" in csi_cfg:
            cfg_out["compress_csi"] = bool(csi_cfg["compress_csi"])
        if isinstance(csi_cfg, dict):
            lltf_8bit_mode = csi_cfg.get("lltf_8bit_mode", csi_cfg.get("lltf_bit_mode"))
            if lltf_8bit_mode is not None:
                cfg_out["lltf_8bit"] = bool(lltf_8bit_mode)

        # Gain settings -> UI fields. A board may itself contain inconsistent
        # RX/FFT enable flags even after cross-board reconciliation. Reset that
        # state to uniform AGC rather than failing drawer initialization.
        gain = common("gain", "Gain", report=False)
        if gain is not None:
            rx_auto = not bool(gain["rx_gain_enable"])
            fft_auto = not bool(gain["fft_scale_enable"])
        if gain is None or rx_auto != fft_auto:
            self.pool.configure(
                gain={
                    "rx_gain_enable": False,
                    "fft_scale_enable": False,
                    "rx_gain_value": 32,
                    "fft_scale_value": 0,
                }
            )
            gain = None
        if isinstance(gain, dict):
            cfg_out["gain_mode"] = "auto" if rx_auto else "manual"
            if "rx_gain_value" in gain:
                cfg_out["rx_gain"] = int(gain["rx_gain_value"])
            if "fft_scale_value" in gain:
                cfg_out["fft_gain"] = int(gain["fft_scale_value"])

        # Sensors may use different inputs.
        feeds = {row["feed"] for row in rows.values()}
        cfg_out["feed"] = feeds.pop() if len(feeds) == 1 else None

        # Pool-local reference CSI stream option -> UI fields
        cfg_out["show_reference"] = self.receiver.emit_calibration_csi

        # MAC filter -> UI fields
        # The address of a filter that is switched off everywhere has no effect.
        filter_off = not any(row["mac_filter"].get("enable") for row in rows.values())
        mf = common("mac_filter", "MAC filter", unused=("mac_filter.mac",) if filter_off else ())
        if isinstance(mf, dict):
            cfg_out["mac_filter"] = str(mf.get("mac") or "") if mf.get("enable") else ""

        channel = common("channel", "WiFi channel")
        if channel is not None:
            cfg_out["channel"] = int(channel)
        secondary = common("secondary_channel", "WiFi secondary channel")
        if secondary is not None:
            cfg_out["secondary_channel"] = int(secondary)

        if conflicts:
            names = ", ".join(f'"{RECEIVER_SETTINGS.members[field].label}" (receiver.{field})' for field in controls)
            raise ValueError(f"The boards are configured differently. {'; '.join(conflicts)}. Choose a value for all boards before the start, in the settings of the launcher or with -o <option>=<value>: {names}")

        return cfg_out

    def _write_config_to_pool(self, delta: dict):
        def worker(delta: dict):
            """
            Apply a *delta* config to the Pool (delta contains only keys to change).
            UI-only keys are ignored.
            """
            try:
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
            except Exception as e:
                self.cfgman.emitShowError("Failed to apply configuration", e)

            try:
                # Read back device-backed config to sync UI state
                self.cfgman.set(self._read_config_from_pool())
            except Exception as e:
                self.cfgman.emitShowError("Failed to read back configuration", e)

            # Let configmanager know we're done
            self.cfgman.updateAppStateHandled.emit()

        threading.Thread(target=worker, args=(delta,), daemon=True).start()

    def _action_reset_config(self):
        self._write_config_to_pool({**{name: setting.default for name, setting in self.settings.items()}, **self.force_config})

    def _action_reload_config(self):
        # Boards that disagree or do not answer must not take the application down.
        try:
            self.cfgman.set(self._read_config_from_pool())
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
