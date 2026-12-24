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


def secondary_channel():
    options = {0: "None (20 MHz)", 1: "Above (40 MHz)", -1: "Below (40 MHz)"}
    return Choice(-1, "Secondary channel", "Needed to receive 40 MHz wide packets", level=ESSENTIAL, stored=True, options=options)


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


def max_delay(when):
    return Number(0.2, "Largest delay", "Delay after the strongest path at which the color no longer changes", range=(0.01, 2.8), step=0.01, unit="samples", when=when)
