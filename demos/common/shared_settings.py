"""Settings that several demos have in common. Those of the receivers have the names and units of ``pool.configure()``."""

from .settings import ESSENTIAL, Choice, Number, mac_address

FEEDS = {
    "isolated": "Isolated",
    "reference": "Reference network",
    "antenna_r": "Antennas, first polarization",
    "antenna_l": "Antennas, second polarization",
    "random": "Antennas, random polarization",
}


def wifi_channel(count=13):
    frequencies = {channel: 2484 if channel == 14 else 2407 + 5 * channel for channel in range(1, count + 1)}
    return Choice(13, "Channel", level=ESSENTIAL, stored=True, options={channel: f"{channel} ({mhz / 1000:.3f} GHz)" for channel, mhz in frequencies.items()})


# The secondary channel is four channels away. Channel 14 has none
SECONDARY_CHANNELS = {channel: [0, *(offset for offset in (1, -1) if channel < 14 and 1 <= channel + 4 * offset <= 13)] for channel in range(1, 15)}


def secondary_channel(count=13):
    options = {0: "None (20 MHz)", 1: "Above (40 MHz)", -1: "Below (40 MHz)"}
    return Choice(
        -1,
        "Secondary channel",
        "Needed to receive 40 MHz wide packets",
        level=ESSENTIAL,
        stored=True,
        options=options,
        limited_by="receiver.channel",
        limits={channel: allowed for channel, allowed in SECONDARY_CHANNELS.items() if channel <= count},
    )


def complete_channel(chosen, stored):
    """
    A chosen channel may not fit the secondary channel that the array has stored.

    :param chosen: Settings that the user chose
    :param stored: Settings of the array
    :return: The chosen settings, without a secondary channel if the stored one is impossible
    """
    if "channel" in chosen and "secondary_channel" not in chosen and stored.get("secondary_channel") not in (None, *SECONDARY_CHANNELS[chosen["channel"]]):
        return {**chosen, "secondary_channel": 0}
    return chosen


# Only packet receivers can change between both polarizations from packet to packet
FIXED_FEEDS = ("isolated", "reference", "antenna_r", "antenna_l")


def feed(default="antenna_r", label="RF input", *, feeds=tuple(FEEDS), **details):
    """:param feeds: Those that make sense for the demo"""
    options = {name: FEEDS[name] for name in feeds}
    return Choice(default, label, "The feed of the patch antennas selects the polarization", options=options, control="feed", **details)


def gain_mode(default="auto", **details):
    return Choice(default, "Gain", "Automatic gain follows the strength of each packet", options={"auto": "Automatic", "manual": "Manual"}, **details)


def rx_gain(default=32, **details):
    return Number(default, "Receiver gain", "Reduce it if strong signals clip", range=(0, 76), step=1, unit="dB", when={"receiver.gain_mode": ["manual"]}, **details)


def mac_filter(**details):
    return mac_address("", "Only this sender", "MAC address of the only device to listen to. Leave empty to receive every device", **details)


def time_span():
    return Number(10, "Time shown", "Length of the time axis", range=(1, 60), step=1, unit="s")


def max_delay(when, maximum=2.8):
    return Number(0.2, "Largest delay", "Delay after the strongest path at which the color no longer changes", range=(0.01, maximum), step=0.01, unit="samples", when=when)
