"""Measure the WiFi TX–RX delay over a path of known length."""

import time

import numpy as np

from espargos.calibration import Calibration, CalibrationError, Sensor, fit_phase_delay
from espargos.sensor_calibration import compute_reference_path_delays
from espargos.wifi.processing import get_frequencies_lltf
from .schedule import correct_csi_tx_timestamps
from espargos.wifi.tx import control as wifi_tx_control

_SLOT_S = 0.004


def estimate_delay(response, offsets_hz):
    """Delay of a frequency response, within one period of the subcarrier spacing.

    The peak of the impulse response resolves the phase wraps between
    subcarriers. A phase fit of the remainder refines it.
    """
    response, offsets_hz = np.asarray(response), np.asarray(offsets_hz, dtype=np.float64)
    spacing = offsets_hz[1] - offsets_hz[0]
    period = 1 / spacing
    bins = np.rint((offsets_hz - offsets_hz[0]) / spacing).astype(int)
    grid = np.zeros(16 * (bins[-1] + 1), dtype=complex)
    grid[bins] = np.where(np.isfinite(response), response, 0)
    coarse = int(np.argmax(abs(np.fft.ifft(grid)))) / len(grid) * period
    _, fine = fit_phase_delay(response * np.exp(2j * np.pi * offsets_hz * coarse), offsets_hz)
    return (coarse + fine) % period


def _circular_median(values, period):
    values = np.asarray(values)
    center = np.angle(np.mean(np.exp(2j * np.pi * values / period))) * period / (2 * np.pi)
    return float(np.median((values - center + period / 2) % period - period / 2) + center) % period


def check(owner, sensors, path, reference_delays_s, method, transmitters=None):
    """Validate a WiFi TX–RX delay measurement without changing hardware."""
    _plan(owner, sensors, path, reference_delays_s, method, transmitters)


def _plan(owner, sensors, path, reference_delays_s, method, allowed=None):
    if method not in ("group", "per_tx"):
        raise ValueError("Choose group or per_tx timing calibration")
    if path not in ("reference", "antenna_r", "antenna_l"):
        raise ValueError("Choose reference, antenna_r or antenna_l")
    if path != "reference" and reference_delays_s is None:
        raise ValueError("Antenna-path timing requires reference_delays_s for each TX/RX pair")
    sensors = list(sensors)
    if len(sensors) < 2:
        raise ValueError("WiFi timing calibration needs at least two WiFi sensors")
    receiver = owner.wifi
    boards = owner.boards
    board_index = {b.host: i for i, b in enumerate(boards)}
    position = {}  # Sensor -> (board, row, column)
    for a in sensors:
        position[a] = (board_index[a.host], *boards[board_index[a.host]].revision.sensor_index_to_row_col(a.index))

    calibration = owner.calibrations.snapshot
    tracked = receiver._tracked_states()
    states = {a: tracked.get(a) for a in sensors}
    if any(state is None or not calibration.covers([state]) for state in states.values()):
        raise ValueError("Calibrate the selected WiFi sensors first")
    try:
        calibration.resolve([states[a] for a in sensors])
    except ValueError as error:
        raise ValueError(f"The selected WiFi sensors need one calibration reference: {error}") from None

    if reference_delays_s is None:
        paths = compute_reference_path_delays(boards, owner.reference_cables["cable_lengths"], owner.reference_cables["cable_velocity_factors"])
        known = {(t, r): float(paths[position[t]] + paths[position[r]]) for t in sensors for r in sensors if t != r}
    else:
        known = {(t, r): float(v) for (t, r), v in reference_delays_s.items() if t in position and r in position and t != r}
    if any(not np.isfinite(v) or v < 0 for v in known.values()):
        raise ValueError("Reference propagation delays must be finite and nonnegative")
    wanted = [t for t in sensors if allowed is None or t in allowed]
    if not wanted:
        raise ValueError("None of the transmitters is among the selected WiFi sensors")
    transmitters = [t for t in wanted if any((t, r) in known for r in sensors)]
    if not transmitters:
        raise ValueError("No known path between the selected sensors")
    if method == "per_tx" and len(transmitters) < len(wanted):
        raise ValueError("Some transmitting sensors have no known path to a receiver")
    return sensors, receiver, boards, board_index, position, calibration, states, known, transmitters


def measure(owner, sensors, path, reference_delays_s, timeout, *, method="per_tx", packets=8, transmitters=None):
    """Send scheduled packets from each selected sensor in turn and time them at the others. Returns the measured relations as a Calibration."""
    sensors, receiver, boards, board_index, position, calibration, states, known, transmitters = _plan(owner, sensors, path, reference_delays_s, method, transmitters)
    shape = receiver.shape
    flat = {a: int(np.ravel_multi_index(p, shape)) for a, p in position.items()}
    by_flat = {i: a for a, i in flat.items()}
    _PACKETS = packets

    selection = owner.select(sensors=sensors)
    previous = selection.configuration(per_sensor=True)
    involved = [b for b in boards if any(a.host == b.host for a in sensors)]
    saved_tx = {b: wifi_tx_control.get_config(b) for b in involved}
    period_s = max(0.1, _SLOT_S * len(transmitters) + 0.02)
    clusters = []
    subscription = receiver.measurements.subscribe(
        on_final=clusters.append,
        accept_when=lambda c: c.is_scheduled_tx and c.has_tx_report and c.has_lltf and c.tx_index in by_flat,
    )
    try:
        selection.configure(feed=path)
        owner.select(sensors=transmitters).configure(
            tx_schedule={
                "period_s": period_s,
                "offset_s": {t: 0.01 + _SLOT_S * i for i, t in enumerate(transmitters)},
                "mac": {t: f"72:78:64:{board_index[t.host]:02x}:00:{t.index:02x}" for t in transmitters},
                "feed": path,
            }
        )
        owner.select(sensors=transmitters).start_transmission()
        deadline = time.monotonic() + timeout + _PACKETS * period_s
        while time.monotonic() < deadline:
            if receiver.processing:
                time.sleep(0.02)
            else:
                receiver._run(timeout=0.02)
            counts = {}
            for c in list(clusters):
                counts[c.tx_index] = counts.get(c.tx_index, 0) + 1
            if all(counts.get(flat[t], 0) >= _PACKETS for t in transmitters):
                break
    finally:
        subscription.close()
        try:
            owner.select(sensors=transmitters).stop_transmission()
        finally:
            for b, config in saved_tx.items():
                wifi_tx_control.set_config(b, {k: config[k] for k in ("active_by_antid", "start_by_antid", "period_by_antid", "mac_by_antid", "rfswitch_state", "tx_power", "tx_phymode", "tx_rate") if k in config})
            feeds = {}
            for a, settings in previous.items():
                feeds.setdefault(settings["feed"], []).append(a)
            for feed, members in feeds.items():
                owner.select(sensors=members).configure(feed=feed)

    estimates = {t: {} for t in transmitters}
    baseband = None
    for c in clusters:
        offsets = c.clock_offsets
        if offsets is None:
            continue
        t = by_flat[c.tx_index]
        frequencies = get_frequencies_lltf(c.primary_channel)
        baseband = frequencies - np.mean(frequencies)
        csi = receiver.apply_calibration(c, "lltf")
        stamp = c.tx_report.get_hardware_tx_timestamp_ns() / 1e9
        csi = correct_csi_tx_timestamps(csi[np.newaxis], np.asarray([stamp]), np.asarray([c.tx_index]), baseband, offsets)[0]
        for r in sensors:
            row = csi[position[r]]
            if (t, r) in known and c.completion[position[r]] and np.isfinite(row).all():
                estimates[t].setdefault(r, []).append(estimate_delay(row, baseband) - known[t, r])
    if clusters and baseband is None:
        raise CalibrationError("The packets carry no clock offsets. Calibrate the WiFi receivers of all sensors of the pool on one channel first")
    period = 1 / (baseband[1] - baseband[0]) if clusters else 0
    measured, spread = {}, {}
    for t, links in estimates.items():
        per_link = [_circular_median(v, period) for v in links.values() if len(v) >= _PACKETS // 2]
        if not per_link:
            raise RuntimeError(f"{t.host} sensor {t.index}: no packets received over the {path} path. Check transmit authorization and the MAC filter")
        measured[t] = _circular_median(per_link, period)
        spread[t] = float(np.max(np.abs((np.asarray(per_link) - measured[t] + period / 2) % period - period / 2)))
    if method == "group":
        common = _circular_median(list(measured.values()), period)
        measured = {t: common for t in transmitters}
    # The packets were corrected with the receive calibration of all selected sensors in one reference.
    relations = calibration.tx_rx_relations(
        {states[t]: delay for t, delay in measured.items()},
        [states[a] for a in sensors],
        period_s=period,
        stds_s={states[t]: max(spread.get(t, 0.0) / 2, 50e-12) for t in measured},
        method=f"wifi-tx-rx-{method}",
    )
    return Calibration(relations=relations, diagnostics={"method": f"wifi-tx-rx-{method}", "path": path, "delays_s": dict(measured), "spread_s": dict(spread)})
