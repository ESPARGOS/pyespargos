"""Descriptions of settings, and the configurations that they allow."""

import pytest

from demos.common.settings import Choice, Group, Number, Schema, Sensors, SettingsError, Switch, Text, as_yaml, flatten, mac_address


class Base:
    SETTINGS = {
        "receiver": Group(
            "Receiver",
            channel=Number(6, "Channel", range=(1, 14), step=1, stored=True),
            rate=Choice(80, "Rate", options=[80, 40, 10]),
            period=Choice(2, "Period", options=[1, 2, 4], limited_by="receiver.rate", limits={10: [1, 2]}),
        ),
        "display": Group("Display", low=Number(12.0, "Low", range=(0, 70), below="display.high"), high=Number(24.0, "High", range=(0, 70)), color=Text(None, "Color", none="Automatic")),
    }


class Demo(Base):
    SETTINGS = {"receiver": Group(gain=Number(0.5, "Gain", range=(0, 1), limited_by="receiver.unlocked", limits={False: (0, 0.4)}), unlocked=Switch(False, "Unlocked")), "scan": Group("Scan", trigger=Group("Trigger", sensors=Sensors([0], "Sensors")))}
    DEFAULTS = {"display": {"low": 5}}
    REMOVED_SETTINGS = ("display.color",)


def test_classes_add_change_and_remove_settings_without_affecting_their_base():
    schema = Schema.of(Demo)
    assert list(schema.settings) == ["receiver.channel", "receiver.rate", "receiver.period", "receiver.gain", "receiver.unlocked", "display.low", "display.high", "scan.trigger.sensors"]
    assert schema.settings["display.low"].default == 5
    base = Schema.of(Base)
    assert base.settings["display.low"].default == 12 and "display.color" in base.settings and "receiver.gain" not in base.settings


def test_the_array_decides_about_stored_settings_until_the_user_chooses():
    schema = Schema.of(Base)
    assert schema.defaults()["receiver"] == {"channel": None, "rate": 80, "period": 2}
    assert schema.check({"receiver": {"channel": 11}}) == {"receiver.channel": 11}
    assert schema.check({"receiver": {"channel": None}}) == {"receiver.channel": None}
    with pytest.raises(SettingsError, match="receiver.rate must be 80, 40 or 10, not None"):
        schema.check({"receiver": {"rate": None}})


@pytest.mark.parametrize(
    "config, message",
    [
        ({"receiver": {"chanel": 6}}, "There is no setting receiver.chanel. Did you mean receiver.channel?"),
        ({"channel": 6}, "Did you mean receiver.channel?"),
        ({"receiver": {"channel": 15}}, "receiver.channel must be 1 to 14, not 15"),
        ({"receiver": {"channel": 6.5}}, "must be a whole number"),
        ({"receiver": {"channel": True}}, "must be a number"),
        ({"receiver": {"channel": float("nan")}}, "must be a number"),
        ({"receiver": {"rate": 20}}, "must be 80, 40 or 10"),
        ({"receiver": 6}, "receiver is a group of settings: receiver.channel"),
        ({"receiver": {"unlocked": 1}}, "must be true or false"),
        ({"scan": {"trigger": {"sensors": [8]}}}, "sensors from 0 to 7"),
        ({"scan": {"trigger": {"sensors": []}}}, "sensors from 0 to 7"),
    ],
)
def test_mistakes_are_named(config, message):
    with pytest.raises(SettingsError) as error:
        Schema.of(Demo).check(config)
    assert message in str(error.value)


def test_values_take_their_proper_type():
    schema = Schema.of(Demo)
    assert schema.check({"receiver": {"channel": "6"}, "scan": {"trigger": {"sensors": "3, 1,1"}}}) == {"receiver.channel": 6, "scan.trigger.sensors": [1, 3]}
    assert isinstance(schema.check({"receiver": {"channel": 6.0}})["receiver.channel"], int)
    assert Number(2.4e9, "Frequency", range=(0, 1e10)).check("2.4e9") == 2.4e9
    address = mac_address("", "Sender")
    assert address.check("12:34:56:78:9A:bc") and address.check("") == ""
    with pytest.raises(SettingsError, match="12:34"):
        address.check("12:34")
    assert mac_address([], "Senders", several=True).check("12:34:56:78:9a:bc, 00:00:00:00:00:01") == ["12:34:56:78:9a:bc", "00:00:00:00:00:01"]


def test_settings_that_limit_others():
    schema = Schema.of(Demo)
    config = schema.defaults()
    # Defaults follow what the user chose, but a choice that is not possible is refused
    assert schema.adapt(config, ()) == {"receiver": {"gain": 0.4}}
    config["receiver"].update(rate=10, period=4, gain=0.7)
    assert schema.adapt(config, {"receiver.rate"}) == {"receiver": {"gain": 0.4, "period": 2}}
    with pytest.raises(SettingsError, match="receiver.period cannot be 4 while receiver.rate is 10. The closest value is 2"):
        schema.adapt(config, {"receiver.rate", "receiver.period"})
    config["receiver"].update(rate=80, unlocked=True)
    assert schema.adapt(config, {"receiver.gain"}) == {}
    config["display"].update(low=30)
    with pytest.raises(SettingsError, match=r"display.low \(30\) must be less than display.high \(24\)"):
        schema.adapt(config, ())


def test_descriptions_are_plain_data_for_the_launcher():
    import json

    groups = json.loads(json.dumps(Schema.of(Demo).describe()))
    assert [group["key"] for group in groups] == ["receiver", "display", "scan.trigger"]
    channel, _, period, gain, _ = groups[0]["settings"]
    assert channel["none"] == "As set on the array" and channel["whole"]
    assert period["limits"] == [{"value": 10, "allowed": [1, 2]}] and gain["limits"] == [{"value": False, "allowed": [0, 0.4]}]
    assert groups[1]["settings"][1]["above"] == "display.low"


def test_configurations_survive_yaml():
    import yaml

    for value in (True, None, 6, 0.25, "auto", "", "12:34:56:78:9a:bc", [0, 3], []):
        assert yaml.safe_load(as_yaml(value)) == value and "\n" not in as_yaml(value)
    assert flatten({"a": {"b": {"c": 1}}, "d": []}) == {"a.b.c": 1, "d": []}
