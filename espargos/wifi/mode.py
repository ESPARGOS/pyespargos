"""The ``wifi`` sensor mode: channel state information of WiFi packets and scheduled WiFi transmissions."""

import math

from espargos.calibration import Sensor
from espargos.configuration import ConfigurationUpdate, FEEDS, check_names, feed_of, identities, per_sensor_value, require_all_sensors, selected_paths
from espargos.modes import Mode

from . import cfo
from .processing import get_center_frequency
from espargos.wifi.tx import control as wifi_tx_control
from espargos.wifi.native import control as wifi_control

__all__ = ["WiFiMode", "wifi_channel"]

_WIFI_SCHEDULE = ("period_s", "offset_s", "mac", "power", "phy", "rate", "feed")


def wifi_channel(options):
    """The primary channel named by ``channel`` or ``frequency_hz``, validated."""
    primary = options.get("channel")
    if "frequency_hz" in options:
        found = next((c for c in range(1, 15) if get_center_frequency(c) == options["frequency_hz"]), None)
        if found is None or primary is not None and primary != found:
            raise ValueError("WiFi frequency must match the primary channel center")
        primary = found
    if primary is not None and (type(primary) is not int or not 1 <= primary <= 14):
        raise ValueError("WiFi channel must be 1–14")
    return primary


def _wifi_schedule(ctx, schedule):
    """Prepare the scheduled WiFi transmissions of the selected sensors. start_transmission() activates them."""
    if not isinstance(schedule, dict):
        raise ValueError("tx_schedule must be a mapping")
    check_names(schedule, _WIFI_SCHEDULE, "wifi tx_schedule")
    current = wifi_tx_control.get_config(ctx.board)
    config = {}

    def per_sensor(key, default):
        return list(current.get(key) or [default] * 8)

    if "period_s" in schedule:
        period = schedule["period_s"]
        if not math.isfinite(period) or period <= 0:
            raise ValueError("tx_schedule period_s must be positive and finite")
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
                raise ValueError("tx_schedule offset_s must be finite")
            # The schedule repeats, so the start is the offset in the sensor's own clock, within one period.
            period_us = (config.get("period_by_antid") or per_sensor("period_by_antid", 0))[a]
            if period_us <= 0:
                raise ValueError("tx_schedule offset_s needs a period. Set period_s")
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
        if feed not in FEEDS:
            raise ValueError(f"tx_schedule feed must be one of {', '.join(FEEDS)}")
        paths = current.get("rfswitch_state", 0)
        paths = list(paths) if isinstance(paths, (list, tuple)) else [paths] * 8
        for a in ctx.sensors:
            paths[a] = FEEDS[feed]
        config["rfswitch_state"] = paths[0] if len(set(paths)) == 1 else paths
    return config


class WiFiMode(Mode):
    name = "wifi"
    per_sensor_settings = {"tx_schedule": ("mac", "offset_s")}

    def open(self, pool):
        from .transceiver import WiFiTransceiver

        return WiFiTransceiver(pool)

    def close(self, pool):
        # Only the schedules this pool started are stopped.
        for board in pool.mode_state(self).get("transmitting", ()):
            wifi_tx_control.set_config(board, {"active_by_antid": [False] * 8})

    def default_procedures(self, context, sensors):
        from .calibration_procedures import WiFiReference, WiFiTxRxLink

        members = [a for a in sensors if context.roles[a] == self.name]
        if not members:
            return ()
        procedures = [WiFiReference()]
        # The transmit delay is only measured for sensors that are transmitting their schedule, so that receive-only setups stay silent.
        scheduled = set()
        for board in context.pool.boards:
            ids = [a.index for a in members if a.host == board.host]
            if ids and board.transmit_authorized:
                config = wifi_tx_control.get_config(board)
                scheduled.update(a for a in members if a.host == board.host and config.get("active_by_antid", [False] * 8)[a.index])
        if scheduled and len(members) >= 2:
            procedures.append(WiFiTxRxLink(transmitters=tuple(a for a in members if a in scheduled)))
        return tuple(procedures)

    transmits = True

    def start_transmission(self, pool, sensors, *, amplitude):
        self._set_transmission(pool, sensors, True)

    def stop_transmission(self, pool, sensors):
        self._set_transmission(pool, sensors, False)

    def _set_transmission(self, pool, sensors, active):
        for board in pool.boards:
            ids = {a.index for a in sensors if a.host == board.host}
            if not ids:
                continue
            current = wifi_tx_control.get_config(board)
            if active:
                if not board.transmit_authorized:
                    raise PermissionError(f"{board.host}: transmission is not authorized")
                if any(current["period_by_antid"][a] <= 0 for a in ids):
                    raise ValueError("Prepare a WiFi schedule with configure(tx_schedule={...}) before starting transmission")
                pool.mode_state(self).setdefault("transmitting", set()).add(board)
            wifi_tx_control.set_config(board, {"active_by_antid": [active if a in ids else bool(v) for a, v in enumerate(current["active_by_antid"])]})

    def plan(self, ctx, options):
        check_names(options, ("frequency_hz", "channel", "secondary_channel", "feed", "mac_filter", "csi_acquisition", "cfo_correction_hz", "gain", "tx_schedule"), "wifi")
        primary = wifi_channel(options) if "frequency_hz" in options or "channel" in options else None
        secondary = options.get("secondary_channel")
        if secondary not in (None, -1, 0, 1):
            raise ValueError("secondary_channel must be -1, 0 or 1")
        channel = {}
        if primary is not None:
            channel["primary"] = primary
        if secondary is not None:
            channel["secondary"] = 2 if secondary == -1 else secondary
        paths = selected_paths(ctx, options["feed"]) if "feed" in options else None
        sensors = identities(ctx) if channel else set()
        board_wide = options.keys() & {"mac_filter", "csi_acquisition", "cfo_correction_hz", "gain"}
        if board_wide:
            require_all_sensors(ctx, "wifi")
        writes = []
        if "mac_filter" in options:
            value = options["mac_filter"]
            if value is False:
                value = {"enable": False}
            elif isinstance(value, str):
                value = {"enable": True, "mac": value}
            elif not isinstance(value, dict):
                raise ValueError("mac_filter must be a MAC address, a filter mapping or False")
            writes.append(lambda value=value: wifi_control.set_mac_filter(ctx.board, value))
        if "csi_acquisition" in options:
            if not isinstance(options["csi_acquisition"], dict):
                raise ValueError("csi_acquisition must be a mapping")
            writes.append(lambda value=dict(options["csi_acquisition"]): wifi_control.set_csi_acquisition_config(ctx.board, value))
        if "cfo_correction_hz" in options:
            value = options["cfo_correction_hz"]
            raw = 0 if value == "auto" else cfo.correction_hz_to_raw(value)
            writes.append(lambda auto=value == "auto", raw=raw: wifi_control.set_cfo_correction(ctx.board, auto, raw))
        if "gain" in options:
            if not isinstance(options["gain"], dict):
                raise ValueError("gain must be a mapping")
            writes.append(lambda value=dict(options["gain"]): wifi_control.set_gain_settings(ctx.board, value))
        schedule = _wifi_schedule(ctx, options["tx_schedule"]) if "tx_schedule" in options else None

        def apply():
            try:
                if channel or paths is not None:
                    ctx.board.api.write_wifi_selection(ctx.sensors, channel, paths)
            finally:
                receiver = ctx.pool.open_endpoint("wifi")
                if receiver is not None and sensors:
                    receiver.invalidate_calibration(sensors=sensors)
            for write in writes:
                write()
            if schedule:
                wifi_tx_control.set_config(ctx.board, schedule)

        return ConfigurationUpdate(after_modes=apply if channel or paths is not None or writes or schedule else None, invalidated=sensors)

    def read(self, ctx):
        overrides = wifi_control.get_channel_overrides(ctx.board)
        paths = wifi_control.get_rf_switch(ctx.board)
        correction = wifi_control.get_cfo_correction(ctx.board)
        gain = wifi_control.get_gain_settings(ctx.board)
        common = dict(
            mac_filter=wifi_control.get_mac_filter(ctx.board),
            csi_acquisition=wifi_control.get_csi_acquisition_config(ctx.board),
            cfo_correction_hz="auto" if correction["auto"] else cfo.correction_raw_to_hz(correction["value"]),
        )
        tx = wifi_tx_control.get_config(ctx.board)
        # Schedule offsets are in the calibration's reference time, so they are readable only with a WiFi calibration.
        receiver = ctx.pool.open_endpoint("wifi")
        alignment = receiver._alignment() if receiver is not None else {}
        result = {}
        for a in ctx.sensors:
            primary, secondary = overrides["channel-primary"][a], overrides["channel-secondary"][a]
            row = dict(common, channel=primary, secondary_channel=-1 if secondary == 2 else secondary, frequency_hz=get_center_frequency(primary), feed=feed_of(paths, a))
            row["gain"] = {key: per_sensor_value(value, a) for key, value in gain.items()}
            row["tx_schedule"] = dict(period_s=tx["period_by_antid"][a] / 1e6, mac=tx["mac_by_antid"][a], power=tx["tx_power"], phy=tx["tx_phymode"], rate=tx["tx_rate"], feed=feed_of(tx["rfswitch_state"], a))
            sensor = Sensor(ctx.board.host, a)
            if sensor in alignment:
                row["tx_schedule"]["offset_s"] = (tx["start_by_antid"][a] - round(alignment[sensor].delay * 1e6)) % max(tx["period_by_antid"][a], 1) / 1e6
            result[a] = row
        return result
