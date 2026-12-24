"""Settings of the transmit beams, and how the controller names them."""

from demos.common import shared_settings as shared
from demos.common.settings import ESSENTIAL, EXPERT, Choice, Group, Number, Switch, Text, flatten

MAX_BEAMS = 4
SAMPLES = (256, 512, 1024, 2048, 4096, 8192)


def _limited(low, high):
    return {"limited_by": "transmitter.high_power", "limits": {False: (low, high)}}


def _offset(default, label, *waveforms, **details):
    return Number(default, label, "Relative to the frequency of the transmitter", range=(-40e6, 40e6), unit="MHz", scale=1e6, when={"waveform": waveforms}, **details)


def _duration(default, label, low, *waveforms):
    return Number(default, label, range=(low, 102.4e-6), unit="µs", scale=1e-6, when={"waveform": waveforms})


def beam(number):
    chirps = ("lfm", "nlfm")
    group = Group(
        f"Beam {number}",
        waveform=Choice(
            "cw",
            "Waveform",
            options={"cw": "Tone", "two-tone": "Two tones", "lfm": "Linear chirp", "nlfm": "Nonlinear chirp", "noise": "Random noise", "qpsk": "QPSK", "file": "I/Q file"},
        ),
        amplitude=Number(0.1, "Amplitude", "Peak amplitude, compared to full scale", range=(0, 1), step=0.01, **_limited(0, 0.4)),
        offset_hz=_offset(1e6, "Offset", "cw"),
        first_hz=_offset(-1e6, "First offset", "two-tone"),
        second_hz=_offset(1e6, "Second offset", "two-tone"),
        start_hz=_offset(-40e6, "Start of the sweep", *chirps),
        stop_hz=_offset(40e6, "End of the sweep", *chirps),
        duration_s=_duration(0.4e-6, "Duration", 0.0125e-6, *chirps),
        delay_s=_duration(0.0, "Delay", 0, *chirps),
        file=Text("", "File", "Complex samples as .npy, .csv or .txt, as many as the waveform is long", when={"waveform": ["file"]}),
        u=Number(0.0, "Direction, horizontal", "0 is straight ahead, 1 and -1 are along the array", range=(-1, 1), step=0.01),
        v=Number(0.0, "Direction, vertical", "0 is straight ahead, 1 and -1 are along the array", range=(-1, 1), step=0.01),
        focus=Switch(False, "Focus on a point", "For a receiver that is close to the array"),
        distance_m=Number(1.0, "Distance", "Of the point from the array", range=(0.05, 100), unit="m", when={"focus": [True]}),
        beamformer=Choice("bartlett", "Beamformer", "MVDR places nulls in other directions", options={"bartlett": "Bartlett", "mvdr": "MVDR"}),
        taper=Choice("none", "Taper", "Lower sidelobes, but a wider beam", options={"none": "None", "chebyshev": "Chebyshev", "hamming": "Hamming"}, when={"beamformer": ["bartlett"]}, level=EXPERT),
        sidelobe_db=Number(30.0, "Sidelobe level", range=(10, 60), step=1, unit="dB", when={"beamformer": ["bartlett"], "taper": ["chebyshev"]}, level=EXPERT),
        null_others=Switch(True, "Suppress the other beams", "Do not transmit in the directions of the other beams", when={"beamformer": ["mvdr"]}),
    )
    for setting in group.members.values():
        setting.when = {"beams.count": list(range(number, MAX_BEAMS + 1)), **{f"beams.beam_{number}.{name}": list(values) for name, values in setting.when.items()}}
    return group


SETTINGS = {
    "transmitter": Group(
        "Transmitter",
        "The array stores some of these settings itself",
        frequency_hz=Number(2_380_000_000, "Frequency", range=(2_300_000_000, 2_600_000_000), step=1000, unit="MHz", scale=1e6, stored=True, level=ESSENTIAL),
        feed=shared.feed(label="RF output", feeds=shared.FIXED_FEEDS),
        high_power=Switch(False, "Allow high power", "Transmitting with all sensors at more power can overload the supply of the array, which then restarts"),
        gain_a=Number(0, "Gain A", range=(0, 7), step=1, stored=True, **_limited(0, 2)),
        gain_b=Number(0, "Gain B", range=(0, 7), step=1, when={"transmitter.high_power": [True]}),
        bandwidth_hz=Choice(40_000_000, "Analog filter", options={0: "Open", **{mhz * 1_000_000: f"{mhz} MHz" for mhz in (13, 20, 40, 60)}}, stored=True, level=EXPERT),
        samples=Choice(1024, "Length of the waveform", "It repeats after this number of samples, at 80 MSa/s", options={count: f"{count} samples" for count in SAMPLES}, stored=True),
    ),
    "calibration": Group(
        "Calibration",
        "How the array measures the phases of its transmitters",
        method=Choice(
            "auto",
            "Method",
            "The monitor in the controller needs a reference connection in both directions. Otherwise the sensors measure each other",
            options={"auto": "Automatic", "monitor": "Controller monitor", "reciprocity": "Between the sensors"},
        ),
        feed=shared.feed("reference", label="Path between the sensors", feeds=("reference", "antenna_r", "antenna_l"), when={"calibration.method": ["auto", "reciprocity"]}, level=EXPERT),
    ),
    "beams": Group("Beams", count=Number(1, "Number of beams", range=(1, MAX_BEAMS), step=1, level=ESSENTIAL), **{f"beam_{number}": beam(number) for number in range(1, MAX_BEAMS + 1)}),
    "monitor": Group(
        "Reference monitor",
        "The controller receives what arrives at its reference input",
        enable=Switch(True, "Show the monitor"),
        rx_gain=Number(12, "Receiver gain", range=(0, 72), step=1, unit="dB"),
        sample_rate_hz=Choice(80_000_000, "Sample rate", options={mhz * 1_000_000: f"{mhz} MSa/s" for mhz in (80, 40, 16)}),
        bandwidth_hz=Choice(40_000_000, "Analog filter", options={0: "Automatic", **{mhz * 1_000_000: f"{mhz} MHz" for mhz in range(12, 68)}}, level=EXPERT),
        samples=Choice(1024, "Length of a recording", options={count: f"{count} samples" for count in SAMPLES[:-1]}, level=EXPERT),
        interval_s=Number(0.05, "Interval", "Time from one recording to the next", range=(0.001, 10), unit="ms", scale=1e-3, level=EXPERT),
        offset_s=Number(0.0, "Offset", "Shifts the recordings within the interval", range=(0, 10), unit="ms", scale=1e-3, level=EXPERT),
    ),
}

# The names in IQTxController.data, and the units there
_MHZ, _US = 1e6, 1e-6
CONTROLS = {
    "transmitter.high_power": ("unlocked", 1),
    "transmitter.frequency_hz": ("frequency", _MHZ),
    "transmitter.feed": ("output", 1),
    "transmitter.gain_a": ("gain_a", 1),
    "transmitter.gain_b": ("gain_b", 1),
    "transmitter.bandwidth_hz": ("bandwidth", _MHZ),
    "transmitter.samples": ("samples", 1),
    "calibration.method": ("calibration_method", 1),
    "calibration.feed": ("calibration_path", 1),
    "beams.count": ("count", 1),
    "monitor.enable": ("monitor_enabled", 1),
    "monitor.rx_gain": ("monitor_gain", 1),
    "monitor.sample_rate_hz": ("monitor_rate", 1),
    "monitor.bandwidth_hz": ("monitor_bw", _MHZ),
    "monitor.samples": ("monitor_samples", 1),
    "monitor.interval_s": ("monitor_interval", _US),
    "monitor.offset_s": ("monitor_offset", _US),
}
WHOLE = ("bandwidth", "monitor_bw", "monitor_interval", "monitor_offset")
BEAM_CONTROLS = {
    **{name: (name, 1) for name in ("amplitude", "file", "u", "v", "focus", "distance_m", "beamformer", "taper", "sidelobe_db", "null_others")},
    "waveform": ("type", 1),
    **{f"{name}_hz": (f"{name}_mhz", _MHZ) for name in ("offset", "first", "second", "start", "stop")},
    **{f"{name}_s": (f"{name}_us", _US) for name in ("duration", "delay")},
}


def _scaled(value, factor):
    """Change the unit without leaving rounding errors behind."""
    return value if factor == 1 else float(f"{value * factor:.10g}")


def to_control(name, value):
    """Where the controller keeps a setting: the number of the beam or None, the key and the value."""
    if name in CONTROLS:
        key, unit = CONTROLS[name]
        value = _scaled(value, 1 / unit)
        return None, key, round(value) if key in WHOLE else value
    _, group, field = name.split(".")
    key, unit = BEAM_CONTROLS[field]
    return int(group.removeprefix("beam_")) - 1, key, _scaled(value, 1 / unit)


def from_control(data):
    """All settings by name, from ``IQTxController.data``."""
    settings = {name: _scaled(data[key], unit) for name, (key, unit) in CONTROLS.items()}
    for index, values in enumerate(data["beams"]):
        settings.update({f"beams.beam_{index + 1}.{name}": _scaled(values[key], unit) for name, (key, unit) in BEAM_CONTROLS.items()})
    return settings


def control_data(config):
    """The part of ``IQTxController.data`` that a configuration determines. The array decides about settings without a value."""
    data = {"beams": [{} for _ in range(MAX_BEAMS)]}
    for name, value in flatten(config).items():
        if value is not None and (name in CONTROLS or name.startswith("beams.")):
            index, key, value = to_control(name, value)
            (data if index is None else data["beams"][index])[key] = value
    return data


def default_beam_settings():
    return {BEAM_CONTROLS[name][0]: _scaled(setting.default, 1 / BEAM_CONTROLS[name][1]) for name, setting in beam(1).members.items()}
