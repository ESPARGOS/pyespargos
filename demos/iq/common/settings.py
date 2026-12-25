"""Receiver settings of the demos that record IQ samples."""

from demos.common import shared_settings as shared
from demos.common.settings import ESSENTIAL, EXPERT, Choice, Group, Number, Sensors, Switch

WIFI_RATES = [80_000_000, 40_000_000, 20_000_000, 10_000_000, 8_000_000, 4_000_000]
BLUETOOTH_RATES = [32_000_000, 16_000_000, 8_000_000, 4_000_000, 3_200_000, 1_600_000]
WIFI_FILTERS = [0, *(mhz * 1_000_000 for mhz in range(13, 55))]
BLUETOOTH_FILTERS = [1_200_000, 1_500_000, 2_100_000, 2_900_000, 3_800_000, 5_200_000, 8_300_000]
STREAM_RATES = [16_000, 32_000, 64_000, 80_000, 100_000]

# These three settings belong together. Digital downsampling chooses them itself.
PATH = ("capture_path", "sample_rate_hz", "bandwidth_hz")
DOWNSAMPLING_PATH = {"capture_path": "bluetooth", "bandwidth_hz": 1_200_000}

_VECTOR = ("vector_period_chunks", "vector_offset_chunks")
TRIGGER_FIELDS = {
    "interval": ("interval_chunks", "offset_chunks", "burst_chunks"),
    "accumulate": ("vector_chunks", "interval_chunks", "offset_chunks", *_VECTOR),
    "batched_accumulate": ("profile_length_chunks", "profile_period_chunks", "profiles_per_batch", "batch_period_chunks", *_VECTOR),
    "signal": ("threshold", "antennas", "holdoff_ms", "capture_chunks", "quiet_threshold"),
    "downsample": ("sample_rate_hz",),
}
TRIGGER_MODES = {
    "interval": "Regular intervals",
    "accumulate": "Accumulate",
    "batched_accumulate": "Accumulate in batches",
    "signal": "Strong signals",
    "downsample": "Continuous, narrow band",
}


def mhz(hz, unit="MHz"):
    return f"{hz / 1e6:g} {unit}"


def frequency(default, label="Frequency", help="", **details):
    return Number(default, label, help, range=(2_000_000_000, 7_000_000_000), step=1000, unit="MHz", scale=1e6, **details)


def receiver_settings(*, frequency_hz, bandwidth_hz, gain_mode, rx_gain, interval_chunks, burst_chunks, stored=False, automatic=False):
    """
    :param stored: Whether the settings of the array apply unless the user chooses others
    :param automatic: Whether the demo can choose the trigger and its threshold itself
    """

    def trigger(*modes):
        return {"when": {"receiver.trigger.mode": ["auto", *modes] if automatic and "signal" in modes else list(modes)}, "stored": stored}

    def chunks(default, label, help="", *modes, minimum=1):
        return Number(default, label, help, range=(minimum, 0xFFFFFF), step=1, level=EXPERT, **trigger(*modes))

    # Digital downsampling has a path of its own
    path = {"when": {"receiver.trigger.mode": [None, *(["auto"] if automatic else []), *(mode for mode in TRIGGER_MODES if mode != "downsample")]}, "stored": stored}
    threshold = trigger("signal")
    if automatic:
        threshold["when"] = {**threshold["when"], "receiver.trigger.automatic_threshold": [False]}
    return Group(
        "Receiver",
        "What the array listens to" + (". It stores these settings itself" if stored else ""),
        frequency_hz=frequency(frequency_hz, help="Center of the received band", level=ESSENTIAL, stored=stored),
        feed=shared.feed(feeds=shared.FIXED_FEEDS, stored=stored),
        gain_mode=shared.gain_mode(gain_mode, stored=stored),
        rx_gain=shared.rx_gain(rx_gain, stored=stored),
        capture_path=Choice("wifi", "Signal path", "The Bluetooth path has narrower filters", options={"wifi": "WiFi", "bluetooth": "Bluetooth"}, **path),
        sample_rate_hz=Choice(
            WIFI_RATES[0],
            "Sample rate",
            "The array sees this much bandwidth around the frequency",
            options={rate: mhz(rate, "MSa/s") for rate in sorted({*WIFI_RATES, *BLUETOOTH_RATES}, reverse=True)},
            limited_by="receiver.capture_path",
            limits={"wifi": WIFI_RATES, "bluetooth": BLUETOOTH_RATES},
            **path,
        ),
        bandwidth_hz=Choice(
            bandwidth_hz,
            "Analog filter",
            "Suppresses signals further away from the frequency",
            options={0: "Open", **{rate: mhz(rate) for rate in sorted({*WIFI_FILTERS[1:], *BLUETOOTH_FILTERS})}},
            limited_by="receiver.capture_path",
            limits={"wifi": WIFI_FILTERS, "bluetooth": BLUETOOTH_FILTERS},
            **path,
        ),
        gain_phase_compensation=Switch(True, "Correct gain phase jumps", "Automatic gain changes the phase by known steps, which can be removed", when={"receiver.gain_mode": [None, "auto"]}, level=EXPERT),
        trigger=Group(
            "Trigger",
            "When the array records. Times are in chunks of 256 samples",
            mode=Choice(
                "auto" if automatic else "interval",
                "Record",
                "Strong signals start a recording as soon as one sensor receives them, which only works with a single board. Accumulating averages the signals on the sensors",
                options={"auto": "Automatic", **TRIGGER_MODES} if automatic else TRIGGER_MODES,
                stored=stored,
            ),
            **({"automatic_threshold": Switch(True, "Automatic threshold", "Follow the noise", when=trigger("signal")["when"])} if automatic else {}),
            threshold=Number(64, "Threshold", "Amplitude that starts a recording. The converter reaches 512", range=(1, 511), step=1, **threshold),
            antennas=Sensors(list(range(8)), "Trigger sensors", "Each of these sensors can start a recording", level=EXPERT, **trigger("signal")),
            holdoff_ms=Number(1, "Pause", "Shortest time between two recordings", range=(0, 10_000), step=0.1, unit="ms", level=EXPERT, **trigger("signal")),
            capture_chunks=Number(56, "Length of a recording", "In chunks", range=(40, 120), step=1, level=EXPERT, **trigger("signal")),
            quiet_threshold=Number(0, "Quiet threshold", "The amplitude has to fall below it before the next recording. 0 switches this off", range=(0, 511), step=1, below="receiver.trigger.threshold", level=EXPERT, **trigger("signal")),
            interval_chunks=chunks(interval_chunks, "Interval", "Chunks from one recording to the next", "interval", "accumulate"),
            burst_chunks=chunks(burst_chunks, "Length of a recording", "In chunks", "interval"),
            vector_chunks=Number(4, "Accumulated length", "In chunks", range=(1, 4), step=1, level=EXPERT, **trigger("accumulate")),
            offset_chunks=chunks(0, "Offset", "Shifts the recordings within the interval, in chunks", "interval", "accumulate", minimum=0),
            profile_length_chunks=Choice(1, "Accumulated length", "In chunks", options=[1, 2, 4], level=EXPERT, **trigger("batched_accumulate")),
            profile_period_chunks=chunks(24, "Interval", "Chunks from one profile to the next", "batched_accumulate"),
            profiles_per_batch=chunks(256, "Profiles per batch", "", "batched_accumulate"),
            batch_period_chunks=chunks(0, "Batch interval", "Chunks from one batch to the next. 0 selects the shortest one", "batched_accumulate", minimum=0),
            vector_period_chunks=chunks(0, "Vector interval", "Chunks between the accumulated vectors. 0 means without a gap", "accumulate", "batched_accumulate", minimum=0),
            vector_offset_chunks=chunks(0, "Vector offset", "In chunks", "accumulate", "batched_accumulate", minimum=0),
            sample_rate_hz=Choice(STREAM_RATES[0], "Sample rate", "The array sees this much bandwidth around the frequency", options={rate: f"{rate // 1000} kSa/s" for rate in STREAM_RATES}, **trigger("downsample")),
        ),
    )


def to_pool(changes, current, settings):
    """
    Receiver settings as ``pool.configure()`` takes them. All names are relative to the receiver, such as ``trigger.mode``.

    :param changes: New values by name. None keeps what the array has
    :param current: The values so far, as far as they are known
    :param settings: Descriptions of all settings by name, whose defaults complete a trigger
    """
    changes = {name: value for name, value in changes.items() if value is not None}

    def value(name):
        known = changes.get(name, current.get(name))
        return settings[name].default if known is None else known

    mode = value("trigger.mode")
    result = {name: value for name, value in changes.items() if "." not in name and name != "gain_phase_compensation"}
    if mode == "downsample":
        for name in PATH:
            result.pop(name, None)
    elif "capture_path" in changes or current.get("trigger.mode") == "downsample":
        path = value("capture_path")
        result.update({name: value(name) if name == "capture_path" else settings[name].closest(value(name), path) for name in PATH})
    # The array takes a trigger as a whole
    if changes.keys() & {"trigger.mode", *(f"trigger.{name}" for name in TRIGGER_FIELDS[mode])}:
        result["trigger"] = {"mode": mode, **{name: value(f"trigger.{name}") for name in TRIGGER_FIELDS[mode]}}
        if mode == "downsample":
            result.update(DOWNSAMPLING_PATH, sample_rate_hz=result["trigger"]["sample_rate_hz"])
    if result.get("capture_path") == "wifi":
        result["adc_source_sel"] = 15
    return result


def from_pool(config, settings):
    """Settings as the pool reports them, with the names of the receiver settings."""
    trigger = dict(config.get("trigger") or {})
    result = {name: value for name, value in config.items() if name in settings}
    if trigger.get("mode") == "downsample":
        # The settings of the path keep what applies without downsampling
        if "sample_rate_hz" in config:
            trigger["sample_rate_hz"] = config["sample_rate_hz"]
        for name in PATH:
            result.pop(name, None)
    if result.get("gain_mode") not in (None, "auto"):
        result["gain_mode"] = "manual"  # there also are manual settings of the single amplifiers
    result.update({f"trigger.{name}": list(value) if isinstance(value, tuple) else value for name, value in trigger.items() if f"trigger.{name}" in settings})
    return result


def comparable(rows, settings):
    """The settings of each sensor by name for :func:`take_over`, except for the RF input, which may differ."""
    host = next(iter(rows)).host
    result = {}
    for sensor, row in rows.items():
        values = {**from_pool(row, settings), "gain_mode": row["gain_mode"]}
        values.pop("feed", None)
        # Without the path of a downsampling array, it would keep that path when it takes over another trigger
        path = {} if sensor.host == host else {name: row[name] for name in PATH if name in row}
        result[sensor] = {**path, **values}
    return result
