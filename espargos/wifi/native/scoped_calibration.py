"""WiFi calibration for antenna subsets, grouped by their actual RX channels."""

from contextlib import ExitStack
from dataclasses import dataclass, replace

from espargos.hardware.controller_reference import prepare_packet_reference
import time
import numpy as np

from espargos.calibration import Sensor, SensorCorrection, Calibration, CalibrationGroup, CalibrationState
from espargos.wifi import processing as csi_processing
from espargos.hardware import sensor
from espargos.sensor_calibration import compute_reference_path_delays
from espargos.wifi.native import control as wifi_control


@dataclass(frozen=True)
class CSIAlignment:
    reference_id: str
    channel: tuple[int, int]
    delay: float
    phase: float


def channels(config, overrides):
    """Return primary/secondary pairs in hardware antenna-ID order."""
    return [(int(overrides["channel-primary"][a]), int(overrides["channel-secondary"][a])) if overrides["override_active"] else (int(config["channel-primary"]), int(config["channel-secondary"])) for a in range(8)]


def states(pool):
    """Read current WiFi settings without reconciling or changing boards.

    WiFi CSI has no hardware calibration epoch. The epoch here is pool-local:
    callers must invalidate after changes made outside this pool, even when
    restoring the same channel. Boot IDs and observed config changes are checked.
    """
    result = {}
    for b in pool.boards:
        config = wifi_control.get_config(b)
        if b.api_version[0] >= 4:
            pairs = channels(config, wifi_control.get_channel_overrides(b))
            status = b.api.read("iq/tx")
        else:
            # API 3 has board-wide WiFi settings and no hardware boot IDs.
            # Its receive-stream clock checks maintain the pool-local epoch.
            pairs = channels(config, {"override_active": False})
            status = {"sensors": [{"applied_mode": "wifi", "boot_id": 0}] * 8}
        for a, (primary, secondary) in enumerate(pairs):
            s = status["sensors"][a]
            if s["applied_mode"] != "wifi":
                continue
            relative = -1 if secondary == 2 else secondary
            center = csi_processing.get_center_frequency(primary, primary + 4 * relative)
            state = CalibrationState(
                Sensor(b.host, a), "wifi", center, 40e6 if relative else 20e6, s["boot_id"], pool._wifi_calibration_epochs[Sensor(b.host, a)], (("primary", primary), ("secondary", relative), ("gain_phase", pool._gain_phase_enabled))
            )
            result[state.sensor] = state
    fingerprint = {a: (s.frequency_hz, s.boot_id, s.settings) for a, s in result.items()}
    previous = getattr(pool, "_wifi_calibration_fingerprint", None)
    pool._wifi_calibration_fingerprint = fingerprint
    if previous is not None and previous != fingerprint:
        changed = {a for a in previous.keys() | fingerprint.keys() if previous.get(a) != fingerprint.get(a)}
        pool._invalidate_association_timebase("WiFi sensor configuration changed", sensors=changed)
        result = {a: replace(s, epoch=pool._wifi_calibration_epochs[a]) for a, s in result.items()}
    return result


def frequencies(state, csi_format):
    settings = dict(state.settings)
    if state.mode != "wifi":
        raise ValueError("A WiFi RX calibration state is required")
    primary, secondary = settings["primary"], settings["secondary"]
    if csi_format == "ht40":
        if not secondary:
            raise ValueError("HT40 requires a bonded channel")
        return csi_processing.get_frequencies_ht40(primary, primary + 4 * secondary)
    if csi_format == "he20" and secondary:
        raise ValueError("HE20 requires a 20 MHz receiver configuration")
    functions = {"lltf": csi_processing.get_frequencies_lltf, "ht20": csi_processing.get_frequencies_ht20, "he20": csi_processing.get_frequencies_he20}
    if csi_format not in functions:
        raise ValueError(f"Unknown CSI format {csi_format!r}")
    return functions[csi_format](primary)


def apply_csi(calibration, state, values, csi_format="lltf"):
    """Correct one antenna's deserialized CSI using an explicitly checked state.

    Leading batch dimensions are allowed. Values must already include the same
    timestamp and gain-phase corrections used by CSICluster deserialization.
    Unmeasured/stale states raise KeyError rather than applying identity gains.
    """
    grid = frequencies(state, csi_format)
    values = np.asarray(values)
    if values.ndim == 0 or values.shape[-1] != len(grid):
        raise ValueError("CSI length does not match its preamble format")
    return values * calibration.correction(state).response(grid)


class _WiFiGroupResponse:
    """Cache per-format correction vectors for one coherent group."""

    def __init__(self, boards, corrections, group=None):
        positions = {board.host: (i, board.revision) for i, board in enumerate(boards)}
        self.group = group
        self.mask = np.zeros((len(boards), 2, 4), bool)
        self.members = []
        self.weights = {}
        for correction in corrections:
            antenna = correction.state.sensor
            bi, revision = positions[antenna.host]
            pos = bi, *revision.sensor_index_to_row_col(antenna.index)
            self.members.append((pos, correction))
            self.mask[pos] = True

    @classmethod
    def joined(cls, responses):
        """Corrections of several groups on one channel side by side, without a common reference."""
        joined = cls.__new__(cls)
        joined.group = None
        joined.mask = np.any([response.mask for response in responses], axis=0)
        joined.members = [member for response in responses for member in response.members]
        joined.weights = {}
        return joined

    def for_format(self, fmt):
        """Correction weights of shape ``(boards, rows, columns, subcarriers)``, NaN where unmeasured."""
        if fmt not in self.weights:
            grid = frequencies(self.members[0][1].state, fmt)
            weights = np.full((*self.mask.shape, len(grid)), np.nan, np.complex64)
            for pos, correction in self.members:
                weights[pos] = correction.response(grid)
            weights.flags.writeable = False
            self.weights[fmt] = weights
        return self.weights[fmt]

    def apply(self, fmt, values):
        self.for_format(fmt)
        return values * self.weights[fmt]

    def apply_lltf(self, values):
        return self.apply("lltf", values)

    def apply_ht20(self, values):
        return self.apply("ht20", values)

    def apply_ht40(self, values):
        return self.apply("ht40", values)

    def apply_he20(self, values):
        return self.apply("he20", values)


class WiFiPacketCalibrations:
    """Channel and reference groups available at the time of packet reception."""

    def __init__(self, boards, calibration, states):
        self.by_channel = {}
        self._combined = {}
        for group in calibration.partition(s for s in states.values() if s.mode == "wifi"):
            settings = dict(group.corrections[0].state.settings)
            channel = settings["primary"], settings["secondary"]
            self.by_channel.setdefault(channel, []).append(_WiFiGroupResponse(boards, group.corrections, group))

    def matching(self, cluster):
        groups = self.by_channel.get((cluster.primary_channel, cluster.secondary_channel_relative), ())
        return [group for group in groups if np.any(group.mask & cluster.completion)]

    def for_cluster(self, cluster):
        matches = self.matching(cluster)
        return matches[0] if len(matches) == 1 else None

    def per_reference(self, cluster):
        """Correct every reporting sensor against the reference of its own group.

        Unlike :meth:`for_cluster`, this also covers a packet received by
        several groups. The result is then only coherent within each group.
        """
        matches = self.matching(cluster)
        if len(matches) < 2:
            return matches[0] if matches else None
        key = tuple(map(id, matches))
        if key not in self._combined:
            self._combined[key] = _WiFiGroupResponse.joined(matches)
        return self._combined[key]


def alignments(boards, calibration, states, paths):
    """Per-sensor clock and phase alignment derived from the stored groups.

    Sensors of one resolved group share a timebase (its reference ID), so
    groups joined through a shared sensor also associate frames by timestamp.
    """
    positions = {board.host: (i, board.revision) for i, board in enumerate(boards)}
    result = {}
    for group in calibration.partition(s for s in states.values() if s.mode == "wifi"):
        for correction in group.corrections:
            state = correction.state
            settings = dict(state.settings)
            bi, revision = positions[state.sensor.host]
            path = paths[(bi, *revision.sensor_index_to_row_col(state.sensor.index))]
            result[state.sensor] = CSIAlignment(group.reference_id, (settings["primary"], settings["secondary"]), float(path - correction.delay_s), float(-correction.phase_rad - 2 * np.pi * state.frequency_hz * path))
    return result


def estimate(clusters, positions, primary, secondary, minimum=5):
    """Estimate only the selected sensors, never require unrelated sensors."""
    formats = [("ht40", "has_ht40ltf", "deserialize_csi_ht40ltf"), ("ht20", "has_ht20ltf", "deserialize_csi_ht20ltf"), ("lltf", "has_lltf", "deserialize_csi_lltf")]
    matching = [c for c in clusters if c.primary_channel == primary and c.secondary_channel_relative == secondary and all(c.completion[p] for p in positions)]
    for name, available, deserialize in formats:
        usable = [c for c in matching if getattr(c, available)]
        if len(usable) < minimum:
            continue
        decoded = [getattr(c, deserialize)() for c in usable]
        values = np.array([[v[p] for p in positions] for v in decoded])[:, None, None]
        timestamps = np.array([[c.sensor_timestamps[p] for p in positions] for c in usable])[:, None, None]
        good = np.isfinite(values).all(axis=(1, 2, 3, 4)) & (np.max(abs(values), axis=-1) > 0).all(axis=(1, 2, 3))
        if good.sum() < minimum:
            continue
        values, timestamps = values[good], timestamps[good]
        grid, valid = csi_processing.get_csi_sto_correction_frequencies(name, secondary)
        delay, phase = csi_processing.estimate_phase_time_offsets(values, timestamps, grid, valid)
        return delay.ravel(), np.angle(phase.ravel())
    from espargos.wifi.transceiver import CalibrationError

    raise CalibrationError(f"Channel {primary}/{secondary}: need {minimum} complete reference packets for the selected {len(positions)} sensors; received {len(matching)} matching packets")


RECEPTION_WAIT_S = 10.0


def calibrate(pool, *, sensors, duration=2, cable_lengths=None, cable_velocity_factors=None, run_in_thread=True):
    """Measure the selected WiFi sensors on their existing channels.

    One reference capture per channel, without retuning receivers. ``duration``
    is per channel and counts from the first complete reference packet, which
    is awaited for up to ``RECEPTION_WAIT_S`` (sensors pause after a retune). Different channels and independent boards remain separate
    phase-reference groups. All reference/filter settings are restored on failure.
    """
    if not np.isfinite(duration) or duration <= 0:
        raise ValueError("duration must be positive and finite")
    current = states(pool)
    selected = list(sensors)
    if not selected or len(set(selected)) != len(selected) or any(a not in current for a in selected):
        raise ValueError("Select distinct sensors currently in WiFi mode")
    indices = {b.host: i for i, b in enumerate(pool.boards)}
    positions = {a: (indices[a.host], *pool.boards[indices[a.host]].revision.sensor_index_to_row_col(a.index)) for a in selected}
    # Keep the array-shaped model’s original time origin at its first measured position.
    selected.sort(key=positions.__getitem__)
    pool._invalidate_association_timebase("new WiFi calibration started", warn=False, invalidate_scoped=False, sensors=selected)
    current = states(pool)
    groups = {}
    for a in selected:
        cfg = dict(current[a].settings)
        key = (cfg["primary"], cfg["secondary"])
        groups.setdefault(key, []).append(a)
    paths = compute_reference_path_delays(pool.boards, cable_lengths, cable_velocity_factors)
    measured = []
    boards = [b for b in pool.boards if any(a.host == b.host for a in selected)]
    clock = pool._owner._selected_clock(selected)
    controller = pool._owner.master_for(clock)
    with ExitStack() as restore:
        for b in boards:
            config = wifi_control.get_config(b)
            restore.callback(wifi_control.set_reference_config, b, {"channel-primary": config["channel-primary"], "channel-secondary": config["channel-secondary"]})
            restore.callback(wifi_control.set_rf_switch, b, wifi_control.get_rf_switch(b))
            restore.callback(wifi_control.set_mac_filter, b, wifi_control.get_mac_filter(b))
            wifi_control.clear_mac_filter(b)
        for (primary, secondary), members in groups.items():
            prepare_packet_reference(restore, controller, "wifi", primary, 2 if secondary == -1 else secondary)
            for b in boards:
                wifi_control.set_rf_switch(b, sensor.RFSwitchState.SENSOR_RFSWITCH_ISOLATION)
                wifi_control.set_reference_config(b, {"channel-primary": primary, "channel-secondary": 2 if secondary == -1 else secondary})
            if run_in_thread:
                # Process the old channel's backlog before starting the capture
                # timer. A slow consumer must still get a full fresh capture.
                pool._run(timeout=0)
            pool._clear_cluster_cache("calibration")
            for b in boards:
                wifi_control.set_rf_switch(b, sensor.RFSwitchState.SENSOR_RFSWITCH_REFERENCE)
            # Sensors receive nothing for a few seconds after a retune. The
            # capture time counts from the first complete reference packet.
            where = [positions[a] for a in members]
            start = last_check = time.monotonic()
            first = None
            while True:
                now = time.monotonic()
                if first is None and now - last_check >= 0.1:
                    last_check = now
                    if any(c.primary_channel == primary and c.secondary_channel_relative == secondary and all(c.completion[p] for p in where) for c in pool._get_cluster_cache_snapshot("calibration")):
                        first = now
                if now - (start if first is None else first) >= (RECEPTION_WAIT_S if first is None else duration):
                    break
                if run_in_thread:
                    pool._run(timeout=0.05)
                else:
                    time.sleep(0.01)
            for b in boards:
                wifi_control.set_rf_switch(b, sensor.RFSwitchState.SENSOR_RFSWITCH_ISOLATION)
            clusters = pool._get_cluster_cache_snapshot("calibration")
            delay, phase = estimate(clusters, [positions[a] for a in members], primary, secondary)
            corrections = []
            for a, d, phi in zip(members, delay, phase):
                path = paths[positions[a]]
                state = current[a]
                corrections.append(SensorCorrection(state, -phi - 2 * np.pi * state.frequency_hz * path, path - d))
            measured.append(CalibrationGroup(tuple(corrections), clock_group=clock, method="wifi-reference", reference_path_s={a: float(paths[positions[a]]) for a in members}))
    pool._clear_cluster_cache("ota")
    after = states(pool)
    if any(after.get(a) != current[a] for a in selected):
        from espargos.wifi.transceiver import CalibrationError

        changed = [f"{a.host}/{a.index}" for a in selected if after.get(a) != current[a]]
        raise CalibrationError(f"WiFi configuration or clock changed during calibration: {', '.join(changed)}")
    with pool._cluster_lock:
        if any(pool._wifi_calibration_epochs[a] != current[a].epoch for a in selected):
            from espargos.wifi.transceiver import CalibrationError

            raise CalibrationError("WiFi clock changed while publishing the calibration")
        # The alignment and dense views are derived from the store once the pool publishes this result.
        pool._capture_states = {**getattr(pool, "_capture_states", {}), **{a: current[a] for a in selected}}
    result = Calibration(tuple(measured), {"method": "wifi-reference"})
    return result


def check_options(options):
    import math

    duration = options["wifi"]["duration"]
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("duration must be positive and finite")


def plan(context, sensors):
    """Return the function that measures the WiFi reference of ``sensors`` and publishes it."""
    owner = context.pool
    selected = set(sensors)

    def measure():
        receiver = owner.wifi
        try:
            measured = calibrate(receiver, sensors=selected, duration=context.options["wifi"]["duration"], run_in_thread=not receiver.processing, **owner.reference_cables)
        except Exception:
            owner._forget_calibration(selected, mode="wifi")
            raise
        return owner._publish_calibration(measured)

    return measure
