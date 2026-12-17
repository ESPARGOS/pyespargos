"""IQ capture settings, sync anchors and the IQ reference source of one board.

``pool.configure()`` is the usual way to change settings. These functions talk
to one controller directly and take the :class:`Board <espargos.board.Board>`
as their first argument. They need controller API 4 or later.
"""

import json
import math
import time


def _writable(config):
    # The line monitor is read-only. Accept snapshots from either generation.
    return {k: v for k, v in config.items() if k not in ("trigger_released", "trigger_line_high")}


def set_config(board, config: dict):
    """Apply a partial IQ-capture configuration.

    Receiver updates use the canonical ``receivers`` list. Each entry must
    contain an ``antid`` and may contain ``rf_freq_hz``, ``gain_mode``
    (``"auto"``, ``"manual"`` or ``"expert"``), ``rx_gain``, and
    ``expert_gain_words``. Use a scalar ``rf_switch`` to set all inputs
    or a mapping by sensor index to change selected inputs.
    Capture-wide settings such as ``adc_decimation`` and ``trigger``
    apply to the whole board.

    ``trigger`` is a named object, e.g. ``{"mode": "interval",
    "interval_chunks": 16384, "burst_chunks": 4}``. Changing one field retains
    the other settings for that trigger mode. Changing modes starts from
    the new mode's defaults. Controllers with older firmware start from
    defaults on every trigger write. ``get_config()`` returns all applied
    defaults. The controller validates field names, types, and ranges.
    """
    board.api.write_radio("iq/rx", _writable(config))


def set_config_and_wait(board, config: dict, timeout: float = 5.0) -> int:
    """Apply settings and wait for every selected IQ receiver to report the generation.

    This also works for a quiet trigger that produces no samples. Requires
    firmware supporting generation receipts and sensor acknowledgements.
    Raises if a newer configuration supersedes the requested generation.
    """
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be positive and finite")
    response = board.api.write_radio("iq/rx", {**_writable(config), "return_generation": True})
    if response is None:
        raise RuntimeError("Controller accepted IQ settings but does not support generation receipts")
    generation = response["config_generation"]
    deadline = time.monotonic() + timeout
    while True:
        current = get_rx_status(board)
        if current["config_generation"] != generation:
            raise RuntimeError(f"IQ generation {generation} was superseded by {current['config_generation']}")
        pending = [a for a, applied in enumerate(current["applied_generations"]) if current["receiver_mask"] & (1 << a) and applied != generation]
        if not pending:
            return generation
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"IQ generation {generation} unconfirmed on sensors {pending}")
        time.sleep(min(0.1, remaining))


def get_rx_status(board) -> dict:
    """Return the selected receiver mask and last generation reported by each antenna.

    An entry is null until the controller receives status from a sensor
    supporting RX acknowledgements. Zero denotes an inactive receiver.
    Controllers exposing report_age_ms give the age of the corresponding
    acknowledgement in milliseconds, indexed by antenna ID.
    """
    return board.api.read("iq/rx/status")


def get_config(board) -> dict:
    """Return the controller's canonical eight-receiver IQ configuration."""
    result = dict(board.api.read_radio("iq/rx"))
    for wire, name in (("boot_line_high", "trigger_line_high"), ("boot_released", "trigger_released")):
        if wire in result:
            result[name] = result.pop(wire)
    return result


def get_config_json(board) -> str:
    """Return the raw IQ configuration JSON string (e.g. for QML consumers)."""
    return json.dumps(get_config(board))


def rearm_signal_capture(board):
    """Atomically discard retained Signal state on all eight sensors.

    Starts a new capture generation and resumes acquisition together on
    this board. Other boards are unaffected. This does not synchronize
    Signal triggers across the boards of a pool.
    """
    board.api.write_radio("iq/rx", {"rearm_signal": True})


def acknowledge_signal_capture(board, config_generation: int, capture_id: int):
    """Acknowledge one fully validated Signal event to all sensors of this board.

    Call this after validating a complete capture to release its retained
    samples. The acknowledgement applies only to this board.
    """

    board.api.command(
        "iq/rx/signal/ack",
        {
            "config_generation": int(config_generation),
            "capture_id": int(capture_id),
        },
    )


def set_receiver(board, sensor_index: int, **settings):
    """Apply a partial update to one IQ receiver."""
    if not isinstance(sensor_index, int) or not 0 <= sensor_index < 8:
        raise ValueError("sensor_index must be an integer in the range 0..7")
    set_config(board, {"receivers": [{"antid": sensor_index, **settings}]})


def set_all_receivers(board, **settings):
    """Apply the same receiver settings to all eight IQ receivers."""
    set_config(board, {"receivers": [{"antid": sensor_index, **settings} for sensor_index in range(8)]})


def set_sync_anchor(board, anchor_ns: list, seq=None, *, boot_ids=None) -> str:
    """Post CPU-cycle reference timestamps (one per antenna ID, encoded in ns).

    The controller schedules a coordinated IQ engine (re)start based on the
    anchors. Pass the eight ``boot_ids`` from RX status before acquiring
    the reference to reject a sensor restart during the measurement.
    Returns the controller response (the new sync sequence).
    """
    if len(anchor_ns) != 8:
        raise ValueError("anchor_ns must contain one entry per antenna ID (8)")
    payload = {"anchor_ns": [int(value) for value in anchor_ns]}
    if boot_ids is not None:
        if len(boot_ids) != 8:
            raise ValueError("boot_ids must contain one entry per antenna ID (8)")
        payload["boot_ids"] = [None if boot is None else int(boot) for boot in boot_ids]
    if seq is not None:
        payload["seq"] = int(seq)
    return board.api.post("iq/rx/sync-anchor", payload)


def set_reference(board, mode="off", freq_hz=None, backoff_qdb=30, cw_tuning=None):
    """Set the controller reference source: off, cw, or broadband iq.

    Reference generation is independent of sensor modes.
    WiFi reference packets pause while CW/noise owns the radio and resume
    when disabled. Stop reference monitoring before enabling this source.
    """
    payload = {"mode": mode}
    if mode != "off":
        if freq_hz is None:
            raise ValueError(f"Reference mode {mode!r} needs freq_hz")
        payload.update(freq_khz=round(freq_hz / 1000), backoff_qdb=backoff_qdb)
        if cw_tuning is not None:
            payload["cw_tuning"] = cw_tuning
    return board.api.post("reference/iq", payload)


def get_reference(board):
    """Return the reference source state."""
    return board.api.read("reference/iq")
