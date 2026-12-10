"""The description of settings that differ between sensors."""

from espargos import Sensor
from espargos.configuration import setting_differences


def _rows(**per_host):
    return {Sensor(host, index): row(index) for host, row in per_host.items() for index in range(8)}


def test_names_the_values_and_the_boards():
    rows = {Sensor(host, index): {"channel": channel, "gain": {"rx_gain_value": 32, "fft_scale_value": 0}} for host, channel in (("a", 5), ("b", 10)) for index in range(8)}
    assert setting_differences(rows) == {"channel": "5 on a, 10 on b"}


def test_names_nested_entries_and_single_sensors():
    rows = {Sensor("a", index): {"gain": {"rx_gain_value": 40 if index == 3 else 32}, "feed": "antenna_r"} for index in range(8)}
    assert setting_differences(rows) == {"gain.rx_gain_value": "32 on a sensors 0, 1, 2, 4, 5, 6, 7, 40 on a sensor 3"}


def test_limits_the_settings_and_reports_missing_ones():
    rows = {Sensor("a", 0): {"channel": 1, "feed": "antenna_r"}, Sensor("a", 1): {"feed": "antenna_l"}}
    assert setting_differences(rows, ["channel"]) == {"channel": "1 on a sensor 0, not set on a sensor 1"}
    assert set(setting_differences(rows)) == {"channel", "feed"}


def test_summarizes_many_values():
    rows = {Sensor("a", index): {"offset": index} for index in range(8)}
    assert setting_differences(rows) == {"offset": "8 different values"}
    assert setting_differences({}) == {}
