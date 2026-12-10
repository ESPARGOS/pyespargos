"""The ``ble`` sensor mode: Bluetooth Low Energy packet reception."""

from espargos.configuration import ConfigurationUpdate, check_names, feed_of, require_all_sensors, selected_paths
from espargos.modes import Mode

from .packet import channel_frequency
from espargos.ble import control as ble_control

__all__ = ["BLEMode"]

_BLE_NATIVE = ("phy", "decimation", "sensor_filter", "expert_gain_words")


class BLEMode(Mode):
    name = "ble"
    min_api = 5
    calibration_options = {"ble": {"samples": 8, "timeout": 8.0, "reference_address": None}}

    def open(self, pool):
        from .receiver import BLEReceiver

        return BLEReceiver(pool)

    def needs_reference(self, options):
        # An external BLE reference generator needs no controller reference.
        return options["ble"]["reference_address"] is None

    def plan_calibration(self, context, sensors):
        return lambda: context.pool.ble._calibrate(sensors, **context.options["ble"])

    def plan(self, ctx, options):
        check_names(options, ("channel", "frequency_hz", "rx_gain", "gain_mode", "feed", *_BLE_NATIVE), "ble")
        settings = {k: v for k, v in options.items() if k in ("channel", "rx_gain", "gain_mode", *_BLE_NATIVE)}
        if "rx_gain" in options:
            settings["gain_mode"] = options.get("gain_mode", "manual")
        if "feed" in options:
            settings["rf_switch"] = selected_paths(ctx, options["feed"])
        if "frequency_hz" in options:
            channel = next((c for c in range(40) if channel_frequency(c) == options["frequency_hz"]), None)
            if channel is None or "channel" in settings and settings["channel"] != channel:
                raise ValueError("BLE frequency must match a channel center")
            settings["channel"] = channel
        if "channel" in settings and (type(settings["channel"]) is not int or not 0 <= settings["channel"] <= 39):
            raise ValueError("BLE channel must be 0–39")
        if settings.keys() - {"rf_switch"}:
            require_all_sensors(ctx, "ble")

        def apply():
            receiver = ctx.pool.open_endpoint("ble")
            if receiver is not None:
                receiver._apply_settings(settings, [ctx.board_index])
            else:
                ble_control.set_config(ctx.board, settings)

        return ConfigurationUpdate(before_modes=apply if settings else None)

    def read(self, ctx):
        config = ble_control.get_config(ctx.board)
        common = {k: config[k] for k in ("channel", "rx_gain", "gain_mode", *_BLE_NATIVE) if k in config}
        common["frequency_hz"] = channel_frequency(config["channel"])
        return {a: {**common, "feed": feed_of(config["rf_switch"], a)} for a in ctx.sensors}
