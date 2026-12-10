"""Plan mode-specific settings before applying any writes across a selection.

``selection.configure(mode=None, **settings)`` is the one place hardware
settings are written, and ``selection.configuration()`` reads them back under
the same names. Each mode owns its settings: its planner rejects names it does
not know, its reader returns plain values the planner accepts again.

Settings shared by several modes keep one name: ``frequency_hz``, ``channel``,
``sample_rate_hz``, ``rx_gain``, ``gain_mode``, ``bandwidth_hz`` and ``feed``
(the RF path of a sensor, for receiving and transmitting alike).

Planners may read hardware but must not write it. They return a prepared update.
The common coordinator applies updates and mode changes, handles failure cleanup,
and notifies receivers. Measurement association and calibration validity remain
owned by receivers.
"""

from dataclasses import dataclass, field
from threading import RLock
from collections.abc import Callable
import math

from .calibration import Sensor
from .hardware.control_legacy import check_iq_rx_settings, iq_tx_settings
from .wifi.processing import get_center_frequency
from .iq.rx.packet import DECIM_TO_FS
from .iq.rx.stream import IQ_RX_STREAM_RATES, receive_sample_rate
from .iq.tx.control import _rpc, _wait

__all__ = ["ConfigurationContext", "ConfigurationUpdate", "configure", "configuration", "setting_differences"]

_ROUTES = {"isolated": 0, "reference": 1, "antenna_r": 2, "antenna_l": 3, "random": 4}
_PLANNERS = {}
_READERS = {}
_FEEDS = {v: k for k, v in {"isolated": 0, "reference": 1, "antenna_r": 2, "antenna_l": 3, "random": 4}.items()}
_LOCK = RLock()


@dataclass(frozen=True)
class ConfigurationContext:
    """What a mode's configuration planner or reader works with on one board."""

    pool: object
    board: object
    board_index: int
    sensors: tuple
    before: tuple
    modes: tuple
    snapshot: dict


@dataclass
class ConfigurationUpdate:
    """A validated update. Actions run before/after the board mode write.

    iq_settings merges into the firmware's shared IQ/mode control endpoint.
    Other capabilities use the action hooks. invalidated lists pool calibration
    identities affected by tuning. Receiver-local calibration is owned by the
    action or the receiver's modes_changed hook.
    """

    iq_settings: dict = field(default_factory=dict)
    before_modes: Callable | None = None
    after_modes: Callable | None = None
    invalidated: set = field(default_factory=set)


def register_configuration(mode, planner, reader=None):
    """Register a mode's settings: ``planner(context, settings)`` and ``reader(context)``.

    The reader returns ``{sensor_index: settings}`` for ``context.sensors``.
    """
    if not isinstance(mode, str) or not mode.isidentifier() or mode.startswith("_") or not callable(planner):
        raise ValueError("A public mode name and callable configuration planner are required")
    with _LOCK:
        if mode in _PLANNERS and _PLANNERS[mode] is not planner:
            raise ValueError(f"Configuration planner for {mode!r} already registered")
        _PLANNERS[mode] = planner
        if reader is not None:
            _READERS[mode] = reader


def _validate(options, allowed, mode=None):
    unsupported = options.keys() - set(allowed)
    if unsupported:
        raise ValueError(f"Unsupported {mode or 'sensor mode'} settings: {', '.join(sorted(unsupported))}. Accepted: {', '.join(sorted(allowed))}")


def _feed_of(paths, sensor_index):
    return _FEEDS[int(paths[sensor_index] if isinstance(paths, (list, tuple, dict)) else paths)]


def _identities(ctx):
    return {Sensor(ctx.board.host, a) for a in ctx.sensors}


def _require_all_receivers(ctx, mode):
    if any(role == mode and a not in ctx.sensors for a, role in enumerate(ctx.modes)):
        raise ValueError(f"These receiver settings are board-wide. Select every {mode} sensor on the board")


def _selected_paths(ctx, output):
    path = _ROUTES[output]
    if len(ctx.sensors) == 8:
        return path
    if not ctx.board._resources.per_sensor_paths:
        raise ValueError("This controller requires a board-wide RF path")
    return {a: path for a in ctx.sensors}


_BLE_NATIVE = ("phy", "decimation", "sensor_filter", "expert_gain_words")


def _ble(ctx, options):
    from .ble.packet import channel_frequency

    _validate(options, ("channel", "frequency_hz", "rx_gain", "gain_mode", "feed", *_BLE_NATIVE), "ble")
    settings = {k: v for k, v in options.items() if k in ("channel", "rx_gain", "gain_mode", *_BLE_NATIVE)}
    if "rx_gain" in options:
        settings["gain_mode"] = options.get("gain_mode", "manual")
    if "feed" in options:
        settings["rf_switch"] = _selected_paths(ctx, options["feed"])
    if "frequency_hz" in options:
        channel = next((c for c in range(40) if channel_frequency(c) == options["frequency_hz"]), None)
        if channel is None or "channel" in settings and settings["channel"] != channel:
            raise ValueError("BLE frequency must match a channel center")
        settings["channel"] = channel
    if "channel" in settings and (type(settings["channel"]) is not int or not 0 <= settings["channel"] <= 39):
        raise ValueError("BLE channel must be 0–39")
    if settings.keys() - {"rf_switch"}:
        _require_all_receivers(ctx, "ble")

    def apply():
        receiver = ctx.pool._receivers.get("ble")
        if receiver is not None:
            receiver._apply_settings(settings, [ctx.board_index])
        else:
            ctx.board.ble.set_config(settings)

    return ConfigurationUpdate(before_modes=apply if settings else None)


def _read_ble(ctx):
    from .ble.packet import channel_frequency

    config = ctx.board.ble.get_config()
    common = {k: config[k] for k in ("channel", "rx_gain", "gain_mode", *_BLE_NATIVE) if k in config}
    common["frequency_hz"] = channel_frequency(config["channel"])
    return {a: {**common, "feed": _feed_of(config["rf_switch"], a)} for a in ctx.sensors}


def _wifi_channel(options):
    primary = options.get("channel")
    if "frequency_hz" in options:
        found = next((c for c in range(1, 15) if get_center_frequency(c) == options["frequency_hz"]), None)
        if found is None or primary is not None and primary != found:
            raise ValueError("WiFi frequency must match the primary channel center")
        primary = found
    if primary is not None and (type(primary) is not int or not 1 <= primary <= 14):
        raise ValueError("WiFi channel must be 1–14")
    return primary


_WIFI_IQ_NATIVE = ("deadline_us", "ofdm_words", "dsss_words", "max_pps", "filter_bw_mhz", "boot_trigger_mask", "expert_gain_words")


def _wifi_iq(ctx, options):
    _validate(options, ("channel", "frequency_hz", "sample_rate_hz", "rx_gain", "gain_mode", "feed", "boot_sync", *_WIFI_IQ_NATIVE), "wifi_iq")
    primary = _wifi_channel(options)
    settings = dict(options)
    settings.pop("frequency_hz", None)
    if primary is not None:
        settings["channel"] = primary
    if settings.pop("sample_rate_hz", 20e6) != 20e6:
        raise ValueError("WiFi IQ captures use 20 MSa/s")
    if "rx_gain" in settings:
        if type(settings["rx_gain"]) is not int or not 0 <= settings["rx_gain"] <= 76:
            raise ValueError("WiFi IQ gain must be 0–76")
        settings.setdefault("gain_mode", "manual")
    if "gain_mode" in settings and settings["gain_mode"] not in ("manual", "auto", "expert"):
        raise ValueError("Unknown WiFi IQ gain mode")
    if "boot_sync" in settings and type(settings["boot_sync"]) is not bool:
        raise ValueError("boot_sync must be a boolean")
    if "feed" in settings:
        settings["rf_switch"] = _selected_paths(ctx, settings.pop("feed"))
    subset = any(mode == "wifi_iq" and a not in ctx.sensors for a, mode in enumerate(ctx.modes))
    if subset:
        shared = settings.keys() - {"rf_switch", "gain_mode", "rx_gain"}
        if shared:
            raise ValueError("Select every WiFi IQ sensor on the board to change shared capture settings")
    if len(ctx.sensors) != 8 and (subset or ctx.board._resources.per_sensor_paths):
        for key in ("gain_mode", "rx_gain"):
            if key in settings:
                if not ctx.board._resources.per_sensor_paths:
                    raise ValueError("This controller requires a board-wide WiFi IQ gain")
                settings[key] = {a: settings[key] for a in ctx.sensors}

    def apply():
        receiver = ctx.pool._receivers.get("wifi_iq")
        if receiver is None:
            ctx.board.wifi_iq.set_config(settings)
        else:
            receiver._apply_settings(settings, ctx.board_index)

    return ConfigurationUpdate(before_modes=apply if settings else None)


def _per_sensor(value, sensor_index):
    if isinstance(value, dict):
        return value[sensor_index]
    if isinstance(value, (list, tuple)) and len(value) == 8:
        return value[sensor_index]
    return value


def _read_wifi_iq(ctx):
    config = ctx.board.wifi_iq.get_config()
    common = {k: config[k] for k in ("channel", "boot_sync", *_WIFI_IQ_NATIVE) if k in config and k != "expert_gain_words"}
    common["frequency_hz"] = get_center_frequency(config["channel"])
    common["sample_rate_hz"] = 20e6
    result = {}
    for a in ctx.sensors:
        row = dict(common, feed=_feed_of(config["rf_switch"], a))
        for key in ("gain_mode", "rx_gain"):
            row[key] = _per_sensor(config[key], a)
        if "expert_gain_words" in config:
            words = config["expert_gain_words"]
            row["expert_gain_words"] = list(words[a] if words and isinstance(words[0], (list, tuple)) else words)
        result[a] = row
    return result


_WIFI_SCHEDULE = ("period_s", "offset_s", "mac", "power", "phy", "rate", "feed")
_PER_SENSOR = {"schedule": ("mac", "offset_s")}


def _wifi_schedule(ctx, schedule):
    """Prepare the scheduled WiFi transmissions of the selected sensors. start_transmission() activates them."""
    if not isinstance(schedule, dict):
        raise ValueError("schedule must be a mapping")
    _validate(schedule, _WIFI_SCHEDULE, "wifi schedule")
    current = ctx.board.wifi_tx.get_config()
    config = {}

    def per_sensor(key, default):
        return list(current.get(key) or [default] * 8)

    if "period_s" in schedule:
        period = schedule["period_s"]
        if not math.isfinite(period) or period <= 0:
            raise ValueError("schedule period_s must be positive and finite")
        values = per_sensor("period_by_antid", 0)
        for a in ctx.sensors:
            values[a] = round(period * 1e6)
        config["period_by_antid"] = values
    if "offset_s" in schedule:
        # Offsets are in the calibration's reference time; each sensor's own clock differs from it by its measured delay.
        receiver = ctx.pool.wifi
        alignment = receiver._alignment()
        offsets = schedule["offset_s"]
        values = per_sensor("start_by_antid", 0)
        for i, a in enumerate(ctx.sensors):
            sensor = Sensor(ctx.board.host, a)
            if sensor not in alignment:
                raise ValueError(f"{ctx.board.host} sensor {a}: a schedule offset needs a WiFi calibration. Call calibrate() first")
            offset = offsets[sensor] if isinstance(offsets, dict) else offsets
            if not math.isfinite(offset):
                raise ValueError("schedule offset_s must be finite")
            # The schedule repeats, so the start is the offset in the sensor's own clock, within one period.
            period_us = (config.get("period_by_antid") or per_sensor("period_by_antid", 0))[a]
            if period_us <= 0:
                raise ValueError("schedule offset_s needs a period. Set period_s")
            values[a] = (round(offset * 1e6) + round(alignment[sensor].delay * 1e6)) % period_us
        config["start_by_antid"] = values
    if "mac" in schedule:
        macs = schedule["mac"]
        values = per_sensor("mac_by_antid", "00:00:00:00:00:00")
        for a in ctx.sensors:
            values[a] = str(macs[Sensor(ctx.board.host, a)] if isinstance(macs, dict) else macs)
        config["mac_by_antid"] = values
    for key, wire in (("power", "tx_power"), ("phy", "tx_phymode"), ("rate", "tx_rate")):
        if key in schedule:
            config[wire] = int(schedule[key])
    if "feed" in schedule:
        feed = schedule["feed"]
        if feed not in _ROUTES:
            raise ValueError(f"schedule feed must be one of {', '.join(_ROUTES)}")
        paths = current.get("rfswitch_state", 0)
        paths = list(paths) if isinstance(paths, (list, tuple)) else [paths] * 8
        for a in ctx.sensors:
            paths[a] = _ROUTES[feed]
        config["rfswitch_state"] = paths[0] if len(set(paths)) == 1 else paths
    return config


def _wifi(ctx, options):
    _validate(options, ("frequency_hz", "channel", "secondary_channel", "feed", "mac_filter", "csi_acquisition", "cfo_correction_hz", "gain", "schedule"), "wifi")
    primary = _wifi_channel(options) if "frequency_hz" in options or "channel" in options else None
    secondary = options.get("secondary_channel")
    if secondary not in (None, -1, 0, 1):
        raise ValueError("secondary_channel must be -1, 0 or 1")
    channel = {}
    if primary is not None:
        channel["primary"] = primary
    if secondary is not None:
        channel["secondary"] = 2 if secondary == -1 else secondary
    paths = _selected_paths(ctx, options["feed"]) if "feed" in options else None
    sensors = _identities(ctx) if channel else set()
    board_wide = options.keys() & {"mac_filter", "csi_acquisition", "cfo_correction_hz", "gain"}
    if board_wide:
        _require_all_receivers(ctx, "wifi")
    writes = []
    rx = ctx.board.wifi_rx
    if "mac_filter" in options:
        value = options["mac_filter"]
        if value is False:
            value = {"enable": False}
        elif isinstance(value, str):
            value = {"enable": True, "mac": value}
        elif not isinstance(value, dict):
            raise ValueError("mac_filter must be a MAC address, a filter mapping or False")
        writes.append(lambda value=value: rx.set_mac_filter(value))
    if "csi_acquisition" in options:
        if not isinstance(options["csi_acquisition"], dict):
            raise ValueError("csi_acquisition must be a mapping")
        writes.append(lambda value=dict(options["csi_acquisition"]): rx.set_csi_acquisition_config(value))
    if "cfo_correction_hz" in options:
        from .wifi import cfo

        value = options["cfo_correction_hz"]
        raw = 0 if value == "auto" else cfo.correction_hz_to_raw(value)
        writes.append(lambda auto=value == "auto", raw=raw: rx.set_cfo_correction(auto, raw))
    if "gain" in options:
        if not isinstance(options["gain"], dict):
            raise ValueError("gain must be a mapping")
        writes.append(lambda value=dict(options["gain"]): rx.set_gain_settings(value))
    schedule = _wifi_schedule(ctx, options["schedule"]) if "schedule" in options else None

    def apply():
        try:
            if channel or paths is not None:
                ctx.board._resources.write_wifi_selection(ctx.sensors, channel, paths)
        finally:
            receiver = ctx.pool._receivers.get("wifi")
            if receiver is not None and sensors:
                receiver.invalidate_calibration(sensors=sensors)
        for write in writes:
            write()
        if schedule:
            ctx.board.wifi_tx.set_config(schedule)

    return ConfigurationUpdate(after_modes=apply if channel or paths is not None or writes or schedule else None, invalidated=sensors)


def _read_wifi(ctx):
    from .wifi import cfo

    rx = ctx.board.wifi_rx
    overrides = rx.get_channel_overrides()
    paths = rx.get_rf_switch()
    correction = rx.get_cfo_correction()
    gain = rx.get_gain_settings()
    common = dict(
        mac_filter=rx.get_mac_filter(),
        csi_acquisition=rx.get_csi_acquisition_config(),
        cfo_correction_hz="auto" if correction["auto"] else cfo.correction_raw_to_hz(correction["value"]),
    )
    tx = ctx.board.wifi_tx.get_config()
    # Schedule offsets are in the calibration's reference time, so they are readable only with a WiFi calibration.
    receiver = ctx.pool._receivers.get("wifi")
    alignment = receiver._alignment() if receiver is not None else {}
    result = {}
    for a in ctx.sensors:
        primary, secondary = overrides["channel-primary"][a], overrides["channel-secondary"][a]
        row = dict(common, channel=primary, secondary_channel=-1 if secondary == 2 else secondary, frequency_hz=get_center_frequency(primary), feed=_feed_of(paths, a))
        row["gain"] = {key: _per_sensor(value, a) for key, value in gain.items()}
        row["schedule"] = dict(period_s=tx["period_by_antid"][a] / 1e6, mac=tx["mac_by_antid"][a], power=tx["tx_power"], phy=tx["tx_phymode"], rate=tx["tx_rate"], feed=_feed_of(tx["rfswitch_state"], a))
        sensor = Sensor(ctx.board.host, a)
        if sensor in alignment:
            row["schedule"]["offset_s"] = (tx["start_by_antid"][a] - round(alignment[sensor].delay * 1e6)) % max(tx["period_by_antid"][a], 1) / 1e6
        result[a] = row
    return result


_IQ_RX_SAMPLING = ("adc_source_sel", "bw_mhz", "second_chan", "loopback", "tx_tone_enable", "tx_tone0_step", "loopback_tx_gain", "loopback_rx_gain", "loopback_bb_gain")
_IQ_RX_NATIVE = ("dc_tracking", *_IQ_RX_SAMPLING)


def _iq_rx(ctx, options):
    _validate(options, ("frequency_hz", "sample_rate_hz", "rx_gain", "gain_mode", "feed", "capture_path", "bandwidth_hz", "bluetooth_filter_mode", "trigger", "expert_gain_words", *_IQ_RX_NATIVE), "iq_rx")
    options = dict(options)
    if "bandwidth_hz" in options:
        options["bandwidth_mhz"] = options.pop("bandwidth_hz") / 1e6
    native = {k: options.pop(k) for k in _IQ_RX_NATIVE if k in options}
    trigger = options.pop("trigger", None)
    shared = {"sample_rate_hz", "capture_path", "bandwidth_mhz", "bluetooth_filter_mode"}
    if options.keys() & shared or native or trigger is not None:
        _require_all_receivers(ctx, "iq_rx")
    settings, receivers, invalidated = {}, {}, set()
    receiver = {}
    if "frequency_hz" in options:
        receiver["rf_freq_hz"] = options["frequency_hz"]
    if "rx_gain" in options:
        receiver.update(rx_gain=options["rx_gain"], gain_mode=options.get("gain_mode", "manual"))
    elif "gain_mode" in options:
        receiver["gain_mode"] = options["gain_mode"]
    if "expert_gain_words" in options:
        receiver["expert_gain_words"] = list(options["expert_gain_words"])
    if receiver:
        receivers = {a: dict(antid=a, **receiver) for a in ctx.sensors}
    tx = _rpc(ctx.board, "iq/tx") if any(ctx.before[a] == "iq_tx" for a in ctx.sensors) else None
    for a in ctx.sensors:
        old = tx["sensors"][a]["frequency_hz"] if ctx.before[a] == "iq_tx" else ctx.snapshot["receivers"][a]["rf_freq_hz"]
        if ctx.before[a] == "iq_tx" and "frequency_hz" not in options:
            receivers.setdefault(a, {"antid": a})["rf_freq_hz"] = old
        if "frequency_hz" in options and options["frequency_hz"] != old:
            invalidated.add(Sensor(ctx.board.host, a))
    if receivers:
        settings["receivers"] = list(receivers.values())
    path = options.get("capture_path", ctx.snapshot.get("capture_path", "wifi"))
    bluetooth_rates = (32e6, 16e6, 8e6, 4e6, 3.2e6, 1.6e6)
    rate = options.get("sample_rate_hz")
    if rate in IQ_RX_STREAM_RATES and "capture_path" not in options:
        path = "bluetooth"
    if "capture_path" not in options and rate not in IQ_RX_STREAM_RATES and rate is not None:
        candidates = [p for p, rates in (("wifi", DECIM_TO_FS.values()), ("bluetooth", bluetooth_rates)) if rate in rates]
        if len(candidates) == 1 and path != candidates[0]:
            path = settings["capture_path"] = candidates[0]
            invalidated.update(_identities(ctx))
    if path not in ("wifi", "bluetooth"):
        raise ValueError("capture_path must be wifi or bluetooth")
    if options.keys() & {"capture_path", "bandwidth_mhz"}:
        if options.get("sample_rate_hz") in IQ_RX_STREAM_RATES and (options.get("capture_path", "bluetooth") != "bluetooth" or options.get("bandwidth_mhz", 1.2) != 1.2):
            raise ValueError("Continuous downsampling requires Bluetooth with the 1.2 MHz filter")
        if ctx.snapshot.get("trigger", {}).get("mode") == "downsample" and (path != "bluetooth" or options.get("bandwidth_mhz", 1.2) != 1.2):
            settings["trigger"] = {"mode": "interval"}
            if receive_sample_rate(ctx.snapshot | settings) != receive_sample_rate(ctx.snapshot):
                invalidated.update(_identities(ctx))
    if "capture_path" in options:
        settings["capture_path"] = path
        if path != ctx.snapshot.get("capture_path", "wifi"):
            invalidated.update(_identities(ctx))
    if "bluetooth_filter_mode" in options:
        mode = options["bluetooth_filter_mode"]
        if mode not in ("centered", "low_if"):
            raise ValueError("bluetooth_filter_mode must be centered or low_if")
        settings["bluetooth_filter_mode"] = mode
        if path == "bluetooth" and mode != ctx.snapshot.get("bluetooth_filter_mode", "centered"):
            invalidated.update(_identities(ctx))
    if "bandwidth_mhz" in options:
        bw = options["bandwidth_mhz"]
        if path == "bluetooth":
            if not 1.2 <= bw <= 8.3:
                raise ValueError("Bluetooth filter bandwidth must be 1.2 to 8.3 MHz")
            settings["bluetooth_filter_khz"] = round(bw * 1000)
        else:
            if bw != 0 and (bw != int(bw) or not 13 <= bw <= 54):
                raise ValueError("WiFi filter bandwidth must be 0 or 13 to 54 MHz")
            settings["filter_bw_mhz"] = int(bw)
    if "sample_rate_hz" in options:
        rates = {v: k for k, v in DECIM_TO_FS.items()}
        rate = options["sample_rate_hz"]
        if rate in IQ_RX_STREAM_RATES:
            settings.update(capture_path="bluetooth", bluetooth_sample_rate_hz=1600000, bluetooth_filter_khz=1200)
            settings["trigger"] = {"mode": "downsample", "sample_rate_hz": int(rate)}
        elif path == "bluetooth" and rate in bluetooth_rates:
            settings["bluetooth_sample_rate_hz"] = int(rate)
            if ctx.snapshot.get("trigger", {}).get("mode") == "downsample":
                settings["trigger"] = {"mode": "interval"}
        elif path == "wifi" and rate in rates:
            settings["adc_decimation"] = rates[rate]
            if ctx.snapshot.get("trigger", {}).get("mode") == "downsample":
                settings["trigger"] = {"mode": "interval"}
        else:
            raise ValueError(f"Unsupported {path} IQ receive sample rate {rate}")
        if rate != receive_sample_rate(ctx.snapshot):
            invalidated.update(_identities(ctx))
    if "feed" in options:
        if options["feed"] == "random":
            raise ValueError("Random switching is available for packet receivers")
        settings["rf_switch"] = _selected_paths(ctx, options["feed"])
    if trigger is not None:
        if not isinstance(trigger, dict):
            raise ValueError("trigger must be a mapping")
        # Sampling settings imply a trigger only where they must: continuous downsampling needs its own
        # trigger, and leaving it needs another one. An explicit trigger that agrees with that is used as given.
        implied = settings.get("trigger", {}).get("mode")
        if implied is not None and (implied == "downsample") != (trigger.get("mode") == "downsample"):
            raise ValueError("Continuous downsampling uses the downsample trigger, and other sampling settings cannot use it" if implied == "downsample" else "The downsample trigger requires a continuous downsampling sample rate")
        if implied == "downsample" and trigger != settings["trigger"]:
            raise ValueError("The downsample trigger's sample rate is set by sample_rate_hz")
        settings["trigger"] = dict(trigger)
        if receive_sample_rate(ctx.snapshot | settings) != receive_sample_rate(ctx.snapshot):
            invalidated.update(_identities(ctx))
    # Changing how samples are taken moves the sample epoch. Gain and feed do not.
    if any(ctx.snapshot.get(k) != v for k, v in native.items() if k in _IQ_RX_SAMPLING):
        invalidated.update(_identities(ctx))
    settings.update(native)
    check_iq_rx_settings(ctx.board.api_version[0], settings)
    return ConfigurationUpdate(iq_settings=settings, invalidated=invalidated)


def _read_iq_rx(ctx):
    config = ctx.snapshot
    path = config.get("capture_path", "wifi")
    common = dict(sample_rate_hz=receive_sample_rate(config), capture_path=path)
    if "bluetooth_filter_mode" in config:
        common["bluetooth_filter_mode"] = config["bluetooth_filter_mode"]
    width = config.get("bluetooth_filter_khz", 1200) * 1e3 if path == "bluetooth" else config.get("filter_bw_mhz", 0) * 1e6
    common["bandwidth_hz"] = float(width)
    if "trigger" in config:
        common["trigger"] = dict(config["trigger"])
    common.update({k: config[k] for k in _IQ_RX_NATIVE if k in config})
    result = {}
    for a in ctx.sensors:
        row = next(r for r in config["receivers"] if r["antid"] == a)
        result[a] = dict(common, frequency_hz=row["rf_freq_hz"], rx_gain=row["rx_gain"], gain_mode=row["gain_mode"], feed=_feed_of(config["rf_switch"], a))
        if "expert_gain_words" in row:
            result[a]["expert_gain_words"] = list(row["expert_gain_words"])
    return result


def _iq_tx(ctx, options):
    _validate(options, ("frequency_hz", "sample_rate_hz", "rf_gain", "bandwidth_hz", "feed"), "iq_tx")
    if options.get("feed") == "random":
        raise ValueError("Random RF input is a receiver setting")
    options = dict(options)
    if "bandwidth_hz" in options:
        options["bandwidth_mhz"] = round(options.pop("bandwidth_hz") / 1e6)
    if "feed" in options:
        options["output"] = options.pop("feed")
    transmitters, invalidated = [], set()
    common = {}
    tx = _rpc(ctx.board, "iq/tx") if options.keys() & {"frequency_hz", "sample_rate_hz"} else None
    options = iq_tx_settings(ctx.board.api_version, tx, options)
    if "sample_rate_hz" in options:
        if any(mode == "iq_tx" and a not in ctx.sensors for a, mode in enumerate(ctx.modes)):
            raise ValueError("Transmit sample rate is board-wide; select every IQ TX sensor on the board")
        if options["sample_rate_hz"] not in (80000000, 40000000, 32000000, 16000000):
            raise ValueError("Unsupported transmit sample rate")
        common = {"sample_rate_hz": options["sample_rate_hz"]}
        if options["sample_rate_hz"] != tx.get("sample_rate_hz", 80000000):
            common["muted"] = True
            invalidated.update(_identities(ctx))
    for a in ctx.sensors:
        settings = {k: v for k, v in options.items() if k != "sample_rate_hz"}
        if ctx.before[a] != "iq_tx":
            settings["amplitude"] = 0
            if ctx.before[a] == "iq_rx" and "frequency_hz" not in options:
                settings["frequency_hz"] = ctx.snapshot["receivers"][a]["rf_freq_hz"]
        if "frequency_hz" in options:
            old = tx["sensors"][a]["frequency_hz"] if ctx.before[a] == "iq_tx" else ctx.snapshot["receivers"][a]["rf_freq_hz"]
            if old != options["frequency_hz"]:
                invalidated.add(Sensor(ctx.board.host, a))
        if settings:
            transmitters.append(dict(antid=a, **settings))
    payload = {**common, **({"transmitters": transmitters} if transmitters else {})}
    return ConfigurationUpdate(
        before_modes=(lambda: _rpc(ctx.board, "iq/tx", payload)) if payload else None,
        invalidated=invalidated,
    )


def _read_iq_tx(ctx):
    state = _rpc(ctx.board, "iq/tx")
    result = {}
    for a in ctx.sensors:
        row = state["sensors"][a]
        result[a] = dict(frequency_hz=row["frequency_hz"], sample_rate_hz=row.get("sample_rate_hz", 80000000), rf_gain=row["rf_gain"], bandwidth_hz=row["bandwidth_mhz"] * 1e6, feed=row["output"])
    return result


def configuration(selection, *, per_sensor=False):
    """Read the settings of the selected sensors under the names configure() accepts."""
    with _LOCK:
        readers = dict(_READERS)
    owner = selection._pool
    rows = {}
    with owner._lock:
        owner.open()
        for bi, board in enumerate(owner.boards):
            ids = tuple(a.index for a in selection.sensors if a.host == board.host)
            if not ids:
                continue
            snapshot = board.iq.get_config() if board.api_version[0] >= 4 else {"modes": ["wifi"] * 8}
            modes = tuple(snapshot["modes"])
            for role in dict.fromkeys(modes[a] for a in ids):
                if role not in readers:
                    raise ValueError(f"No configuration reader registered for {role!r}")
                ctx = ConfigurationContext(owner, board, bi, tuple(a for a in ids if modes[a] == role), modes, modes, snapshot)
                for a, row in readers[role](ctx).items():
                    rows[Sensor(board.host, a)] = {"mode": role, **row}
    rows = {sensor: rows[sensor] for sensor in selection.sensors}
    if per_sensor:
        return rows
    values = list(rows.values())
    modes = sorted({v["mode"] for v in values})
    if len(modes) > 1:
        raise ValueError(f"Selected sensors are in different modes ({', '.join(modes)}). Select sensors in one mode or pass per_sensor=True")
    for setting, names in _PER_SENSOR.items():
        # These are distinct per sensor by nature. Return them as {Sensor: value}, which configure() accepts back.
        if all(isinstance(v.get(setting), dict) for v in values):
            for name in names:
                entries = {sensor: row[setting].get(name) for sensor, row in rows.items()}
                if len(set(entries.values())) > 1:
                    values = [{**v, setting: {**v[setting], name: entries}} for v in values]
    differing = sorted(k for k in set().union(*values) if any(k not in v or v[k] != values[0].get(k) for v in values))
    if differing:
        distinct = {f"{setting}.{name}" for setting, names in _PER_SENSOR.items() for name in names}
        details = "; ".join(f"{name}: {where}" for name, where in setting_differences(rows, differing).items() if name not in distinct)
        raise ValueError(f"Selected sensors differ in {details}. Select sensors with common settings or pass per_sensor=True")
    return dict(values[0])


_UNSET = object()


def _flatten(value, prefix, out):
    if isinstance(value, dict) and value and not any(isinstance(k, Sensor) for k in value):
        for key, item in value.items():
            _flatten(item, f"{prefix}.{key}", out)
    else:
        out[prefix] = value
    return out


def _sensor_names(sensors, everyone):
    """Name whole boards by their address and parts of a board by address and sensor IDs."""
    names = []
    for host in dict.fromkeys(s.host for s in sensors):
        ids = sorted(s.index for s in sensors if s.host == host)
        whole = ids == sorted(s.index for s in everyone if s.host == host)
        names.append(host if whole else f"{host} sensor{'s' if len(ids) > 1 else ''} {', '.join(map(str, ids))}")
    return ", ".join(names)


def setting_differences(rows, settings=None):
    """Describe the settings that differ in a per-sensor configuration.

    ``rows`` is the result of ``configuration(per_sensor=True)``. The result
    maps each differing setting to a text that lists its values and where
    they apply, such as ``{"channel": "5 on 192.168.1.2, 10 on 192.168.1.3"}``.
    Entries of nested settings are named with dots, as in
    ``"gain.rx_gain_value"``. A setting with more than four values is
    summarized by their number. ``settings`` limits the comparison to the given
    top-level settings.
    """
    flat = {sensor: {} for sensor in rows}
    for sensor, row in rows.items():
        for key, value in row.items():
            if settings is None or key in settings:
                _flatten(value, key, flat[sensor])
    out = {}
    for name in sorted(set().union(*flat.values())) if flat else ():
        groups = []
        for sensor, entries in flat.items():
            value = entries.get(name, _UNSET)
            for known, members in groups:
                if known is value or (known is not _UNSET and value is not _UNSET and known == value):
                    members.append(sensor)
                    break
            else:
                groups.append((value, [sensor]))
        if len(groups) > 4:
            out[name] = f"{len(groups)} different values"
        elif len(groups) > 1:
            out[name] = ", ".join(f"{'not set' if value is _UNSET else repr(value)} on {_sensor_names(members, rows)}" for value, members in groups)
    return out


def configure(selection, mode=None, **options):
    options = {k: v for k, v in options.items() if v is not None}
    if "frequency_hz" in options and (not math.isfinite(options["frequency_hz"]) or options["frequency_hz"] <= 0):
        raise ValueError("frequency_hz must be positive and finite")
    for old in ("input", "output"):
        if old in options:
            raise ValueError(f"Use feed= instead of {old}= to select the RF path")
    if "feed" in options and options["feed"] not in _ROUTES:
        raise ValueError(f"feed must be one of {tuple(_ROUTES)}")
    with _LOCK:
        planners = dict(_PLANNERS)
    if mode is not None and mode not in planners:
        raise ValueError(f"No configuration planner registered for {mode!r}")
    owner = selection._pool
    with owner._lock:
        owner.open()
        plans, invalidated, switched = [], set(), False
        for bi, board in enumerate(owner.boards):
            ids = tuple(a.index for a in selection.sensors if a.host == board.host)
            if not ids:
                continue
            snapshot = board.iq.get_config() if board.api_version[0] >= 4 else {"modes": ["wifi"] * 8}
            before = tuple(snapshot["modes"])
            modes = tuple(mode if mode is not None and a in ids else before[a] for a in range(8))
            updates = []
            iq = {}
            for role in dict.fromkeys(modes[a] for a in ids):
                if role not in planners:
                    raise ValueError(f"No configuration planner registered for {role!r}")
                ctx = ConfigurationContext(owner, board, bi, tuple(a for a in ids if modes[a] == role), before, modes, snapshot)
                update = planners[role](ctx, dict(options))
                if not isinstance(update, ConfigurationUpdate):
                    raise TypeError("Configuration planner must return ConfigurationUpdate")
                if iq.keys() & update.iq_settings.keys():
                    raise ValueError("Configuration planners produced conflicting shared settings")
                iq.update(update.iq_settings)
                invalidated.update(update.invalidated)
                updates.append(update)
            for a in ids:
                if before[a] != modes[a]:
                    if before[a] in ("iq_rx", "iq_tx") and modes[a] in ("iq_rx", "iq_tx"):
                        switched = True
                    else:
                        invalidated.add(Sensor(board.host, a))
            if mode is not None:
                if board._resources.per_sensor_paths:
                    rows = {r["antid"]: r for r in iq.get("receivers", ())}
                    for a in ids:
                        rows.setdefault(a, {"antid": a})["mode"] = mode
                    iq["receivers"] = list(rows.values())
                else:
                    iq["modes"] = list(modes)
            plans.append((bi, board, ids, before, modes, iq, updates))
        # No writes occur until every board and mode planner has validated.
        owner._forget_calibration(invalidated)
        iq_receiver = owner._receivers.get("iq_rx")
        if iq_receiver is not None and invalidated:
            iq_receiver._invalidate_rx_phases(invalidated)
        try:
            for bi, board, ids, _, modes, iq, updates in plans:
                for update in updates:
                    if update.before_modes:
                        update.before_modes()
                if iq:
                    board.iq.set_config(iq)
                if mode is not None:
                    resource = "roles/sensors" if board._resources.per_sensor_paths else "iq/tx"
                    _wait(board, lambda s: all(s["sensors"][a].get("applied_mode") == modes[a] for a in ids), 10, resource=resource)
                for update in updates:
                    if update.after_modes:
                        update.after_modes()
        except Exception:
            owner._forget_calibration(selection.sensors)
            for _, board, *_ in plans:
                try:
                    _rpc(board, "iq/tx", {"muted": True})
                except Exception:
                    pass
            raise
        finally:
            for bi, board, _, before, modes, _, _ in plans:
                if before != modes:
                    for receiver in tuple(owner._receivers.values()):
                        receiver.modes_changed(bi, before, modes)
            if mode is not None:
                owner._refresh_receivers()
            if owner._tx is not None and not owner._tx.closed:
                owner._tx.read()
        if switched and owner._phase_delay_calibration.groups:
            owner.refresh_calibration()
    return selection
