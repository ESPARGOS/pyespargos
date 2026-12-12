"""The ``wifi_iq`` sensor mode: time-domain captures of WiFi packets."""

from espargos.configuration import ConfigurationUpdate, check_names, feed_of, per_sensor_value, selected_paths
from espargos.modes import Mode
from espargos.wifi.mode import wifi_channel
from espargos.wifi.processing import get_center_frequency
from espargos.wifi.iq import control as wifi_iq_control

__all__ = ["WiFiIQMode"]

_WIFI_IQ_NATIVE = ("deadline_us", "ofdm_words", "dsss_words", "max_pps", "filter_bw_mhz", "boot_trigger_mask", "expert_gain_words")


class WiFiIQMode(Mode):
    name = "wifi_iq"
    min_api = 5

    def open(self, pool):
        from .receiver import WiFiIQReceiver

        return WiFiIQReceiver(pool)

    def default_procedures(self, context, sensors):
        from .calibration_procedures import WiFiIQReference

        return (WiFiIQReference(),) if any(context.roles[a] == self.name for a in sensors) else ()

    def plan(self, ctx, options):
        check_names(options, ("channel", "secondary_channel", "frequency_hz", "sample_rate_hz", "rx_gain", "gain_mode", "feed", "boot_sync", *_WIFI_IQ_NATIVE), "wifi_iq")
        primary = wifi_channel(options)
        settings = dict(options)
        settings.pop("frequency_hz", None)
        if primary is not None:
            settings["channel"] = primary
        secondary = settings.pop("secondary_channel", None)
        rate = settings.pop("sample_rate_hz", None)
        if secondary is not None and (type(secondary) is not int or secondary not in (-1, 0, 1)):
            raise ValueError("secondary_channel must be -1, 0 or 1")
        if rate is not None:
            if secondary is None and rate == 20e6:
                secondary = 0
            if rate != (40e6 if secondary else 20e6):
                raise ValueError("WiFi IQ uses 20 MSa/s without a secondary channel and 40 MSa/s with one")
        if secondary is not None:
            if secondary and primary is not None and not 1 <= primary + 4 * secondary <= 13:
                raise ValueError("Secondary WiFi channel must be in the range 1–13")
            if secondary and primary == 14:
                raise ValueError("Channel 14 cannot be used for HT40")
            if tuple(ctx.board.api_version) >= (6, 4):
                settings["secondary"] = 2 if secondary == -1 else secondary
            elif secondary:
                raise ValueError("WiFi IQ HT40 requires controller API 6.4 or newer")
        if "rx_gain" in settings:
            if type(settings["rx_gain"]) is not int or not 0 <= settings["rx_gain"] <= 76:
                raise ValueError("WiFi IQ gain must be 0–76")
            settings.setdefault("gain_mode", "manual")
        if "gain_mode" in settings and settings["gain_mode"] not in ("manual", "auto", "expert"):
            raise ValueError("Unknown WiFi IQ gain mode")
        if "boot_sync" in settings and type(settings["boot_sync"]) is not bool:
            raise ValueError("boot_sync must be a boolean")
        if "feed" in settings:
            settings["rf_switch"] = selected_paths(ctx, settings.pop("feed"))
        subset = any(mode == "wifi_iq" and a not in ctx.sensors for a, mode in enumerate(ctx.modes))
        if subset:
            shared = settings.keys() - {"rf_switch", "gain_mode", "rx_gain"}
            if shared:
                raise ValueError("Select every WiFi IQ sensor on the board to change shared capture settings")
        if len(ctx.sensors) != 8 and (subset or ctx.board.api.per_sensor_paths):
            for key in ("gain_mode", "rx_gain"):
                if key in settings:
                    if not ctx.board.api.per_sensor_paths:
                        raise ValueError("This controller requires a board-wide WiFi IQ gain")
                    settings[key] = {a: settings[key] for a in ctx.sensors}

        def apply():
            receiver = ctx.pool.open_endpoint("wifi_iq")
            if receiver is None:
                wifi_iq_control.set_config(ctx.board, settings)
            else:
                receiver._apply_settings(settings, ctx.board_index)

        return ConfigurationUpdate(before_modes=apply if settings else None)

    def read(self, ctx):
        config = wifi_iq_control.get_config(ctx.board)
        common = {k: config[k] for k in ("channel", "boot_sync", *_WIFI_IQ_NATIVE) if k in config and k != "expert_gain_words"}
        common["frequency_hz"] = get_center_frequency(config["channel"])
        secondary = config.get("secondary", 0)
        common["secondary_channel"] = -1 if secondary == 2 else secondary
        common["sample_rate_hz"] = config.get("sample_rate", 20e6)
        result = {}
        for a in ctx.sensors:
            row = dict(common, feed=feed_of(config["rf_switch"], a))
            for key in ("gain_mode", "rx_gain"):
                row[key] = per_sensor_value(config[key], a)
            if "expert_gain_words" in config:
                words = config["expert_gain_words"]
                row["expert_gain_words"] = list(words[a] if words and isinstance(words[0], (list, tuple)) else words)
            result[a] = row
        return result
