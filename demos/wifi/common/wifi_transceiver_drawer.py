#!/usr/bin/env python

import PyQt6.QtCore

import threading
import copy
import re

import espargos.wifi.transceiver
import espargos
from espargos.configuration import setting_differences

from demos.common.config_manager import ConfigManager

# The pool's feed names, indexed by the RF switch values of the demo controls.
RF_SWITCH_FEEDS = ("isolated", "reference", "antenna_r", "antenna_l", "random")


class WiFiTransceiverDrawer(PyQt6.QtCore.QObject):
    DEFAULT_CONFIG = {
        "channel": 13,
        "secondary_channel": 2,
        "calibration": {"duration": 1.0},
        "show_reference": False,
        "rf_switch": 2,
        "acquire_lltf_force": False,
        "lltf_8bit_mode": False,
        "compress_csi": False,
        "cfo_compensation": True,
        "cfo_value_hz": 0.0,
        "gain_phase_compensation": True,
        "gain": {
            "automatic": True,
            "rx_gain_value": 32,
            "fft_gain_value": 0,
        },
        "mac_filter": {
            "enable": False,
            "mac_address": "ff:ff:ff:ff:ff:ff",
        },
    }

    # Init complete signal
    initComplete = PyQt6.QtCore.pyqtSignal()
    # The boards could not be read into one configuration. Carries the reason.
    initFailed = PyQt6.QtCore.pyqtSignal(str)
    calibrationStarted = PyQt6.QtCore.pyqtSignal()
    calibrationFinished = PyQt6.QtCore.pyqtSignal(bool, str)

    def __init__(self, pool: espargos.Pool, force_config=None, parent=None):
        # Note that the current pool config is authoritative, the default config is just for UI initialization
        # However, if force_config is given, it takes precedence
        super().__init__(parent=parent)
        self.cfgman = ConfigManager(self.DEFAULT_CONFIG, parent=self)
        self.pool = pool
        self.receiver = pool.wifi

        # Remember force_config for potential resets
        self.force_config = force_config

        # Connect to UI changes
        self.cfgman.updateAppState.connect(self._write_config_to_pool)

        # Two initialization options:
        # * If force_config is given, apply those explicit settings to both UI and Pool.
        #   They replace whatever the boards had, so the boards may disagree on them beforehand.
        # * Otherwise, read current Pool config from devices and set UI accordingly (devices are authoritative).
        # Apply later
        def apply_initial_config():
            try:
                current_config = self._read_config_from_pool(overridden=force_config)
            except Exception as error:
                # Boards that disagree raise ValueError. An unreachable board raises a connection error.
                self.initFailed.emit(str(error))
                return
            self.cfgman.set(current_config)
            if force_config:
                self.cfgman.forceConfigAppApplied.connect(self.initComplete)
                self.cfgman.force(copy.deepcopy(force_config))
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
        "cfo_correction_hz": ("cfo_compensation", "cfo_value_hz"),
        "csi_acquisition": ("acquire_lltf_force", "lltf_8bit_mode", "compress_csi"),
        "gain": ("gain",),
        "mac_filter": ("mac_filter",),
        "channel": ("channel",),
        "secondary_channel": ("secondary_channel",),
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

        def common(key, what, report=True, unused=()):
            """The value all sensors share, or None when they disagree. Entries in ``unused`` may differ."""
            differences = {name: where for name, where in setting_differences(rows, [key]).items() if name not in unused}
            if not differences:
                return first[key]
            if report and not any(field in (overridden or {}) for field in self._CONTROLS[key]):
                controls.extend(self._CONTROLS[key])
                for name, where in differences.items():
                    # Entries of a nested setting are named "setting.entry".
                    entry = name[len(key) + 1 :]
                    conflicts.append(f"{what} ({entry}): {where}" if entry else f"{what}: {where}")
            return None

        # The pool reports either automatic correction or the fixed value in use.
        cfo = common("cfo_correction_hz", "CFO correction")
        if cfo is not None:
            cfg_out["cfo_compensation"] = cfo == "auto"
            if cfo != "auto":
                cfg_out["cfo_value_hz"] = float(cfo)

        # CSI acquire config -> UI fields
        csi_cfg = common("csi_acquisition", "CSI acquisition")
        if isinstance(csi_cfg, dict) and "acquire_csi_force_lltf" in csi_cfg:
            cfg_out["acquire_lltf_force"] = bool(csi_cfg["acquire_csi_force_lltf"])
        if isinstance(csi_cfg, dict) and "compress_csi" in csi_cfg:
            cfg_out["compress_csi"] = bool(csi_cfg["compress_csi"])
        if isinstance(csi_cfg, dict):
            lltf_8bit_mode = csi_cfg.get("lltf_8bit_mode", csi_cfg.get("lltf_bit_mode"))
            if lltf_8bit_mode is not None:
                cfg_out["lltf_8bit_mode"] = bool(lltf_8bit_mode)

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
            gain_cfg = {"automatic": rx_auto}
            if "rx_gain_value" in gain:
                gain_cfg["rx_gain_value"] = int(gain["rx_gain_value"])
            if "fft_scale_value" in gain:
                gain_cfg["fft_gain_value"] = int(gain["fft_scale_value"])
            cfg_out["gain"] = gain_cfg

        # RF switch config -> UI fields. Sensors may use different inputs.
        feeds = {row["feed"] for row in rows.values()}
        cfg_out["rf_switch"] = RF_SWITCH_FEEDS.index(feeds.pop()) if len(feeds) == 1 else -1

        # Pool-local reference CSI stream option -> UI fields
        cfg_out["show_reference"] = self.receiver.emit_calibration_csi

        # MAC filter -> UI fields
        # The address of a filter that is switched off everywhere has no effect.
        filter_off = not any(row["mac_filter"].get("enable") for row in rows.values())
        mf = common("mac_filter", "MAC filter", unused=("mac_filter.mac",) if filter_off else ())
        if isinstance(mf, dict):
            cfg_out["mac_filter"] = {
                "enable": bool(mf.get("enable", False)),
                "mac_address": str(mf.get("mac", "") or ""),
            }

        # Channel fields. The drawer counts a secondary channel below the primary as 2.
        channel = common("channel", "WiFi channel")
        if channel is not None:
            cfg_out["channel"] = int(channel)
        secondary = common("secondary_channel", "WiFi secondary channel")
        if secondary is not None:
            cfg_out["secondary_channel"] = 2 if int(secondary) == -1 else int(secondary)

        if conflicts:
            options = ", ".join(f"pool.{field}" for field in controls)
            raise ValueError(f"The boards are configured differently. {'; '.join(conflicts)}. To make them equal, start the demo with -o <option>=<value> for: {options}")

        return cfg_out

    def _write_config_to_pool(self, delta: dict):
        def worker(delta: dict):
            """
            Apply a *delta* config to the Pool (delta contains only keys to change).
            UI-only keys are ignored.
            """
            try:
                # Validate mac_address format if present
                mac_filter_delta = delta.get("mac_filter") if isinstance(delta.get("mac_filter"), dict) else {}
                if mac_filter_delta.get("mac_address"):
                    if not re.fullmatch(
                        r"(?i)([0-9a-f]{2}:){5}[0-9a-f]{2}",
                        str(mac_filter_delta["mac_address"]),
                    ):
                        raise ValueError("mac_address must be in format 00:11:22:33:44:55")

                # WiFi channels
                if "channel" in delta or "secondary_channel" in delta:
                    channel = {}
                    if "channel" in delta:
                        channel["channel"] = int(delta["channel"])
                    if "secondary_channel" in delta:
                        secondary = int(delta["secondary_channel"])
                        channel["secondary_channel"] = -1 if secondary == 2 else secondary
                    self.pool.configure(**channel)

                # RF switch
                if "rf_switch" in delta:
                    rf_switch = int(delta["rf_switch"])
                    if not 0 <= rf_switch < len(RF_SWITCH_FEEDS):
                        raise ValueError(f"{rf_switch} is not a valid RF switch state")
                    self.pool.configure(feed=RF_SWITCH_FEEDS[rf_switch])

                # Pool-local reference CSI stream option
                if "show_reference" in delta:
                    self.receiver.emit_calibration_csi = bool(delta["show_reference"])

                if "cfo_compensation" in delta or "cfo_value_hz" in delta:
                    # The fixed value is only stored on the boards while it is in use, so the UI state supplies the other field.
                    if bool(delta.get("cfo_compensation", self.cfgman.get("cfo_compensation"))):
                        self.pool.configure(cfo_correction_hz="auto")
                    else:
                        self.pool.configure(cfo_correction_hz=float(delta.get("cfo_value_hz", self.cfgman.get("cfo_value_hz"))))

                if "gain_phase_compensation" in delta:
                    enabled = bool(delta["gain_phase_compensation"])
                    self.receiver.gain_phase_compensation = enabled

                # CSI acquire config
                if "acquire_lltf_force" in delta or "compress_csi" in delta or "lltf_8bit_mode" in delta:
                    cfg = dict()
                    if "acquire_lltf_force" in delta:
                        cfg["acquire_csi_force_lltf"] = bool(int(delta["acquire_lltf_force"]))
                    if "compress_csi" in delta:
                        cfg["compress_csi"] = bool(int(delta["compress_csi"]))
                    if "lltf_8bit_mode" in delta:
                        cfg["lltf_8bit_mode"] = bool(int(delta["lltf_8bit_mode"]))
                    self.pool.configure(csi_acquisition=cfg)

                # Gains (unified: "automatic" controls both rx_gain and fft_scale)
                if "gain" in delta:
                    gain_delta = delta["gain"]
                    gain_settings = dict()

                    if "automatic" in gain_delta:
                        manual = not bool(gain_delta["automatic"])
                        gain_settings["rx_gain_enable"] = manual
                        gain_settings["fft_scale_enable"] = manual
                    if "rx_gain_value" in gain_delta:
                        gain_settings["rx_gain_value"] = int(gain_delta["rx_gain_value"])
                    if "fft_gain_value" in gain_delta:
                        gain_settings["fft_scale_value"] = int(gain_delta["fft_gain_value"])

                    self.pool.configure(gain=gain_settings)

                # MAC filter
                if "mac_filter" in delta:
                    mac_filter = dict()

                    mf_delta = delta["mac_filter"]
                    if "enable" in mf_delta:
                        mac_filter["enable"] = bool(mf_delta["enable"])
                    if "mac_address" in mf_delta:
                        mac_filter["mac"] = str(mf_delta["mac_address"])

                    self.pool.configure(mac_filter=mac_filter)
            except Exception as e:
                err_str = str(e)
                self.cfgman.emitShowError("Failed to apply configuration", err_str)

            try:
                # Read back device-backed config to sync UI state
                self.cfgman.set(self._read_config_from_pool())
            except Exception as e:
                err_str = str(e)
                self.cfgman.emitShowError("Failed to read back configuration", err_str)

            # Let configmanager know we're done
            self.cfgman.updateAppStateHandled.emit()

        threading.Thread(target=worker, args=(delta,), daemon=True).start()

    def _action_reset_config(self):
        reset_cfg = copy.deepcopy(self.DEFAULT_CONFIG)
        if self.force_config:
            reset_cfg.update(self.force_config)
        self._write_config_to_pool(reset_cfg)

    def _action_reload_config(self):
        # Boards that disagree or do not answer must not take the application down.
        try:
            self.cfgman.set(self._read_config_from_pool())
        except Exception as error:
            self.cfgman.emitShowError("Failed to read configuration", str(error))

    def _action_calibrate(self):
        if self.calibration_running:
            return  # Avoid multiple concurrent calibrations

        self.calibration_running = True
        duration = self.cfgman.get("calibration", "duration")
        self.calibrationStarted.emit()

        def _calibrate_thread():
            success = False
            error_message = ""
            try:
                self.pool.calibrate(espargos.WiFiReference(duration=duration))
                success = True
            except Exception as e:
                error_message = str(e)
                self.cfgman.emitShowError("Calibration failed", error_message)
            finally:
                self.calibration_running = False
                self.calibrationFinished.emit(success, error_message)

        # Perform calibration in separate thread to avoid blocking UI
        threading.Thread(target=_calibrate_thread, daemon=True).start()
