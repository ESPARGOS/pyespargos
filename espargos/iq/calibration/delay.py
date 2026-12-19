"""Measure TX–RX delay using a known reference path."""

import logging
import math
import random
import numpy as np

from espargos.calibration import Sensor
from .capture import _Captures, _grid_origin
from espargos.calibration import Calibration
from espargos.iq.tx.control import _rpc, _waveform
from .pilots import pilots
from .reference import _map
from espargos.sensor_calibration import compute_reference_path_delays
from espargos.iq import control as iq_control

_GROUP_TOLERANCE_S = 0.25 / 80e6


def _delay(response, sample_rate):
    """Estimate probe delay from the peak of its impulse response."""
    samples = response.shape[-1]
    padding = 15 * samples
    spectrum = np.pad(np.fft.fftshift(response, axes=-1), [(0, 0)] * (response.ndim - 1) + [(padding // 2, padding - padding // 2)])
    impulse = np.fft.ifft(np.fft.ifftshift(spectrum, axes=-1), axis=-1)
    power = np.mean(abs(impulse.reshape(-1, 16 * samples)) ** 2, axis=0)
    index = int(np.argmax(power))
    if not np.isfinite(power).all() or power[index] <= 0 or power[index] < 8 * np.median(power):
        raise ValueError("No clear reference path for TX–RX timing")
    left, middle, right = power[(index - 1) % len(power)], power[index], power[(index + 1) % len(power)]
    curvature = left - 2 * middle + right
    fraction = 0.5 * (left - right) / curvature if curvature < 0 else 0
    return float((index + fraction) / (16 * sample_rate)) % (samples / sample_rate)


def _delay_cluster(values, period):
    """Largest set of delays spanning at most a quarter of an ADC sample."""
    if not len(values):
        return np.empty(0)
    values = np.sort(np.asarray(values) % period)
    wrapped = np.concatenate((values, values + period))
    # Search on the circle: two estimates on either side of sample zero agree.
    ends = np.searchsorted(wrapped, values + _GROUP_TOLERANCE_S, side="right")
    counts = ends - np.arange(len(values))
    start = int(np.argmax(counts))
    return wrapped[start : ends[start]]


def _group_probe_delay(responses, capture_period, ambiguity):
    """Estimate each link independently, checking it against held-out frames."""
    links = []
    for h in responses:
        first, second = h.reshape(2, -1, capture_period).mean(axis=1)
        try:
            a, b = _delay(first, 80e6), _delay(second, 80e6)
        except ValueError:
            continue  # No clear impulse peak in one of the batches.
        delta = (b - a + ambiguity / 2) % ambiguity - ambiguity / 2
        if abs(delta) <= _GROUP_TOLERANCE_S:
            links.append((a + delta / 2) % ambiguity)
    cluster = _delay_cluster(links, ambiguity)
    if len(cluster) > len(links) // 2:
        return float(np.median(cluster) % ambiguity)
    return None


def check(owner, sensors, path, reference_delays_s, method):
    """Validate a TX–RX delay measurement without changing hardware."""
    _plan(owner, sensors, path, reference_delays_s, method)


def _plan(owner, sensors, path, reference_delays_s, method):
    if method not in ("group", "per_tx"):
        raise ValueError("Choose group or per_tx timing calibration")
    group = method == "group"
    routes = {"reference": 1, "antenna_r": 2, "antenna_l": 3}
    if path not in routes:
        raise ValueError("Choose reference, antenna_r or antenna_l")
    if path != "reference" and reference_delays_s is None:
        raise ValueError("Antenna-path timing requires reference_delays_s for each TX/RX pair")
    boards = owner.boards
    configs = _map(iq_control.get_config, boards)
    tx_states = _map(lambda b: _rpc(b, "iq/tx"), boards)
    roles = _map(lambda b: b.sensor_modes(), boards)
    tx = [Sensor(b.host, a) for b, modes in zip(boards, roles) for a, mode in enumerate(modes) if mode == "iq_tx" and Sensor(b.host, a) in sensors]
    rx = [Sensor(b.host, a) for b, modes in zip(boards, roles) for a, mode in enumerate(modes) if mode == "iq_rx" and Sensor(b.host, a) in sensors]
    if not rx or not tx:
        raise ValueError("Timing calibration needs running IQ receivers and transmitters")
    board_index = {b.host: i for i, b in enumerate(boards)}
    for bi, b in enumerate(boards):
        if any(a.host == b.host for a in rx) and configs[bi]["adc_decimation"] != 1 and any(mode == "iq_rx" and Sensor(b.host, a) not in rx for a, mode in enumerate(roles[bi])):
            raise ValueError("Full-rate timing probes require all active receivers on each affected board")
    ids = [8 * board_index[a.host] + a.index for a in rx]
    paths = compute_reference_path_delays(boards, owner.reference_cables["cable_lengths"], owner.reference_cables["cable_velocity_factors"]) if reference_delays_s is None else None

    def propagation(transmitter, receiver):
        if reference_delays_s is not None:
            return float(reference_delays_s[transmitter, receiver])
        total = 0
        for a in (transmitter, receiver):
            bi = board_index[a.host]
            total += paths[(bi, *boards[bi].revision.sensor_index_to_row_col(a.index))]
        return total

    delays = {(transmitter, receiver): propagation(transmitter, receiver) for transmitter in tx for receiver in rx if not group or reference_delays_s is None or (transmitter, receiver) in reference_delays_s}
    if any(not np.isfinite(v) or v < 0 for v in delays.values()):
        raise ValueError("Reference propagation delays must be finite and nonnegative")
    probe_tx = [a for a in tx if any((a, r) in delays for r in rx)]
    minimum_tx = min(3, len(tx))
    if group:
        if len(probe_tx) < minimum_tx:
            raise ValueError(f"Group timing needs known paths from at least {minimum_tx} transmitters")
        random.shuffle(probe_tx)
    _corrections(owner, rx, tx)
    return boards, configs, tx_states, tx, rx, board_index, ids, delays, probe_tx, minimum_tx, group, routes


def _corrections(owner, rx, tx):
    """The stored calibration and the corrections in use for these receivers and transmitters, each side in one reference."""
    calibration = owner.calibrations.snapshot
    tracked = owner._tracked_states()
    states = {}
    for members, role in ((rx, "rx"), (tx, "tx")):
        for a in members:
            state = tracked.get(a)
            if state is None or state.direction != role or not calibration.covers([state]):
                raise ValueError("Calibrate all selected IQ receivers and transmitters first")
            states[a, role] = state
    if len({state.frequency_hz for state in states.values()}) != 1:
        raise ValueError("TX–RX timing requires one carrier frequency")
    corrections = {}
    for members, role in ((rx, "rx"), (tx, "tx")):
        try:
            resolved = calibration.resolve([states[a, role] for a in members])
        except ValueError as error:
            raise ValueError(f"The selected IQ {'receivers' if role == 'rx' else 'transmitters'} need one calibration reference: {error}") from None
        corrections.update({(a, role): c for a, c in zip(members, resolved.corrections)})
    if any(corrections[a, "rx"].state.sample_origin_ns is None for a in rx):
        raise ValueError("Timing probes require calibrated RX sample origins")
    return calibration, corrections


def measure(owner, sensors, path, reference_delays_s, timeout, *, method="per_tx", captures=16, simultaneous=1):
    """Measure with calibration probes, then restore the application waveforms. Returns the measured relations as a Calibration."""
    boards, configs, tx_states, tx, rx, board_index, ids, delays, probe_tx, minimum_tx, group, routes = _plan(owner, sensors, path, reference_delays_s, method)
    owner._calibrate_sample_origins(timeout)
    calibration, corrections = _corrections(owner, rx, tx)
    # A 32 MSa/s pilot can occupy a fractional number of 256-sample RX
    # chunks. Collect whole pilot periods and whole transport chunks.
    periods = {}
    period_limit = 1024
    if group:
        shortest = min(tx_states[board_index[a.host]]["sensors"][a.index]["samples"] for a in probe_tx)
        period_limit = min(shortest, period_limit)
    for transmitter in probe_tx:
        state = tx_states[board_index[transmitter.host]]["sensors"][transmitter.index]
        period = min(state["samples"], period_limit)
        rate = state.get("sample_rate_hz", 80000000)
        # Longer bursts exceed the receiver's reliable eight-chunk copy window.
        while period * 80000000 // rate > 2048:
            period //= 2
        rx_period = period * 80000000 // rate
        periods[transmitter] = (period, rx_period, math.lcm(rx_period, 256))
    # Non-power-of-two windows need not align with the interval trigger.
    burst_chunks = max(v[2] for v in periods.values()) // 256
    capture = _Captures(boards)
    prepared = set()
    measured, deviation, ambiguities = {}, {}, []
    success = False
    try:

        def prepare(bi):
            b = boards[bi]
            settings = {"muted": True, "steering": {"phase_deg": [0] * 8, "delay_samples": [0] * 8}}
            blanked = [a.index for a in probe_tx if a.host == b.host and tx_states[bi]["sensors"][a.index].get("blanking")]
            if blanked:
                settings["transmitters"] = [dict(antid=a, blanking=None) for a in blanked]
            _rpc(b, "iq/tx", settings)
            receivers = []
            for a in rx:
                if a.host == b.host:
                    receiver = dict(antid=a.index, rx_gain=24, gain_mode="manual")
                    if configs[bi]["receivers"][a.index].get("blanking"):
                        receiver["blanking"] = None
                    receivers.append(receiver)
            decimation = 1 if any(a.host == b.host for a in rx) else configs[bi]["adc_decimation"]
            iq_control.set_config(
                b,
                {
                    "adc_decimation": decimation,
                    "rf_switch": routes[path],
                    "receivers": receivers,
                    # Bursts of up to four chunks fit the uplink at twice the capture rate.
                    "trigger": {"mode": "interval", "interval_chunks": 4096 if burst_chunks <= 4 else 8192, "burst_chunks": burst_chunks},
                },
            )

        _map(prepare, range(len(boards)))
        # Transmitters with equal waveform lengths can share a capture, also across boards: each then
        # sends its own comb of every eighth tone instead of all tones. A comb repeats its impulse
        # response eight times within the pilot period, which can be shorter than the hardware delay.
        # The first transmitter of each kind is therefore measured alone on all tones, and the
        # others are placed on the repetition nearest to it.
        batches = []
        anchors = {}
        for transmitter in probe_tx:
            bi = board_index[transmitter.host]
            key = (tx_states[bi]["sensors"][transmitter.index]["samples"], periods[transmitter])
            shared = not group and simultaneous > 1 and key in anchors
            if shared and batches[-1][0] == key and batches[-1][1][0] is not anchors[key] and len(batches[-1][1]) < simultaneous:
                batches[-1][1].append(transmitter)
            else:
                anchors.setdefault(key, transmitter)
                batches.append((key, [transmitter]))
        for (length, (period, rx_period, capture_period)), members in batches:
            dense = len(members) == 1
            prepared.update(members)
            # Several transmitters add up at the receivers. Their level is lowered to keep the sum in range.
            level = min(0.25, 0.4 / math.sqrt(len(members)))
            emitting = sorted({board_index[a.host] for a in members})

            def start(bi):
                b = boards[bi]
                request = {"type": "calibration", "samples": length, "amplitude": level, "pilot_samples": period}
                active = [a.index for a in members if a.host == b.host]
                if len(emitting) == 1:
                    # The comb of a transmitter follows its position in the list.
                    _waveform(b, {**request, "pilot_mask": 255 if dense else 0, "antennas": active}, timeout, wait=capture.wait)
                else:
                    # Combs are numbered across the boards, so each transmitter is given its own.
                    for slot, a in enumerate(members):
                        if a.host == b.host:
                            _waveform(b, {**request, "pilot_mask": 1 << slot, "antennas": [a.index]}, timeout, wait=capture.wait)
                _rpc(b, "iq/tx", {"muted": False, "transmitters": [{"antid": a, "amplitude": 1 if a in active else 0, "output": path, "rf_gain": {"a": 0, "b": 0}} for a in range(8)]})
                capture.wait(b, lambda s: all(abs(s["sensors"][a]["applied_amplitude"] - 1) < 1e-6 for a in active), timeout)

            _map(start, emitting)
            board_generations = _map(lambda b: iq_control.get_config(b)["config_generation"], boards)
            generations = {i: board_generations[i // 8] for i in ids}
            # Discard buffered captures from before the pilot started.
            # The short pilot repeats without changing the replay buffer length.
            active_ids = [i for r, i in zip(rx, ids) if any((t, r) in delays for t in members)]
            settled = capture.collect(active_ids, capture_period, 2, timeout, generations, allow_missing=group)
            frames = capture.collect(list(settled), capture_period, captures, timeout, generations, allow_missing=group)
            models = pilots(period, peak=128, mask=255) if dense else pilots(period, peak=128)
            frequencies = np.fft.fftfreq(capture_period, 1 / 80e6)
            received = {}
            for receiver, i in zip(rx, ids):
                if i not in frames:
                    continue
                correction = corrections[receiver, "rx"]
                chunks = frames[i]
                origins = [_grid_origin(frame[0]) for frame in chunks]
                wrap_ns = 53687091200
                if any((origin - origins[0]) % wrap_ns for origin in origins):
                    raise RuntimeError("RX origin changed during timing calibration")
                # Refer full-rate probes back to the calibrated receive grid.
                delta = (origins[0] - correction.state.sample_origin_ns + wrap_ns // 2) % wrap_ns - wrap_ns // 2
                shift_s = ((2 * int(delta) + 12) // 25) / 80e6
                z = np.asarray([np.concatenate([p.decode_iq() for p in frame]) for frame in chunks])
                if max(abs(z.real).max(), abs(z.imag).max()) >= 500:
                    if group:
                        continue
                    raise ValueError("Timing calibration clips the receiver")
                received[receiver] = np.fft.fft(z, axis=-1) * correction.response(correction.state.frequency_hz + frequencies) * np.exp(-2j * np.pi * frequencies * shift_s)
            _map(lambda bi: _rpc(boards[bi], "iq/tx", {"muted": True}), emitting)
            # A comb of every eighth tone repeats its impulse response eight times within the pilot period.
            ambiguity = rx_period / 80e6 / (1 if dense else 8)
            ambiguities.append(rx_period / 80e6)
            for slot, transmitter in enumerate(members):
                bins, spectrum, _ = models[slot]
                capture_bins = bins * (capture_period // rx_period)
                responses = []
                for receiver in rx:
                    if receiver not in received or (transmitter, receiver) not in delays:
                        continue
                    h = np.zeros(received[receiver].shape, complex)
                    h[:, capture_bins % capture_period] = received[receiver][:, capture_bins % capture_period] / spectrum[bins % period]
                    h *= np.exp(2j * np.pi * frequencies * delays[transmitter, receiver])
                    responses.append(h)
                if group:
                    delay = _group_probe_delay(responses, capture_period, ambiguity)
                    if delay is not None:
                        measured[transmitter] = delay
                    cluster = _delay_cluster(list(measured.values()), ambiguity)
                    support = len(cluster)
                    dissent = len(measured) - support
                    if support >= minimum_tx and support > dissent:
                        logging.getLogger(__name__).info("Group range zero: %d TX agree after probing %d of %d", support, len(prepared), len(tx))
                        measured = dict.fromkeys(tx, float(np.median(cluster) % ambiguity))
                        break
                    # Even unanimous remaining probes cannot rescue this measurement.
                    remaining = len(probe_tx) - len(prepared)
                    if support + remaining < minimum_tx or support + remaining <= dissent:
                        raise ValueError(f"No common TX–RX delay: {support} agreeing TXs, {len(measured)} usable, {len(prepared)} probed")
                else:
                    first, second = np.asarray(responses).reshape(len(responses), 2, captures // 2, capture_period).mean(axis=2).transpose(1, 0, 2)
                    delay, checked = _delay(first, 80e6) % ambiguity, _delay(second, 80e6) % ambiguity
                    if abs((checked - delay + ambiguity / 2) % ambiguity - ambiguity / 2) > 1 / 80e6:
                        raise ValueError("TX–RX timing changed between reference captures")
                    if not dense:
                        nearby = measured[anchors[length, (period, rx_period, capture_period)]]
                        delay = nearby + (delay - nearby + ambiguity / 2) % ambiguity - ambiguity / 2
                    measured[transmitter] = delay
                    deviation[transmitter] = abs((checked - delay + ambiguity / 2) % ambiguity - ambiguity / 2) / 2
            else:
                continue
            break
        final = _map(lambda b: _rpc(b, "iq/tx"), boards)
        if any((s["boot_id"], s["origin_ns"]) != (v["boot_id"], v["origin_ns"]) for old, new in zip(tx_states, final) for s, v in zip(old["sensors"], new["sensors"])):
            raise RuntimeError("Sensor restarted during timing calibration")
        # The corrections in use relate each measured delay to the chains of the transmitter and one receiver.
        states = {a: corrections[a, "tx"].state for a in measured}
        relations = calibration.tx_rx_relations(
            {states[a]: delay for a, delay in measured.items()},
            [corrections[a, "rx"].state for a in rx],
            period_s=min(ambiguities),
            stds_s={states[a]: max(deviation.get(a, 0.0), 20e-12) for a in measured},
            method=f"iq-tx-rx-{method}",
        )
        # Receiving at another rate for the measurement restarts capture on another clock tick once the rate is restored.
        rate_changed = any(configs[board_index[a.host]]["adc_decimation"] != 1 for a in rx)
        result = Calibration(relations=relations, diagnostics={"method": f"iq-tx-rx-{method}", "path": path, "delays_s": {a: float(v) for a, v in measured.items()}, "rate_changed": rate_changed})
        success = True
        return result
    finally:
        errors = []

        def attempt(action, *args, **kwargs):
            try:
                action(*args, **kwargs)
            except Exception as error:
                errors.append(error)

        # Try every board even if one fails. Keep TX muted if restoration fails.
        def restore(bi):
            b = boards[bi]
            attempt(_rpc, b, "iq/tx", {"muted": True})
            # Transmitters with the same replay length are restored together.
            lengths = {}
            for transmitter in prepared:
                if transmitter.host == b.host:
                    lengths.setdefault(tx_states[bi]["sensors"][transmitter.index]["samples"], []).append(transmitter.index)
            for length, antennas in lengths.items():
                attempt(_waveform, b, {"type": "restore", "samples": length, "antennas": sorted(antennas)}, timeout, wait=capture.wait)
            keys = ("antid", "output", "amplitude", "rf_gain")
            if "blanking" in tx_states[bi]["sensors"][0]:
                keys += ("blanking",)
            attempt(_rpc, b, "iq/tx", {"steering": tx_states[bi]["steering"], "transmitters": [{k: s[k] for k in keys} for s in tx_states[bi]["sensors"]]})
            attempt(iq_control.set_config, b, {k: configs[bi][k] for k in ("rf_switch", "receivers", "trigger", "adc_decimation")})

        _map(restore, range(len(boards)))
        attempt(capture.close)
        if success and not errors:
            _map(lambda pair: attempt(_rpc, pair[0], "iq/tx", {"muted": pair[1]["muted"]}), zip(boards, tx_states))
        if errors:
            _map(lambda b: attempt(_rpc, b, "iq/tx", {"muted": True}), boards)
            raise ExceptionGroup("Could not restore settings after TX–RX delay calibration", errors)


_TICK_S = 1 / 80e6


def tick_slips(delays_s, *, tolerance_s=2.5e-9):
    """Transmitters whose TX–RX delay is whole sample-clock ticks away from the others.

    ``delays_s`` maps transmitters of one transmit calibration to the delay
    that remained to the receivers. They should all be equal. A replay that
    started one tick off the reported origin shows as a delay that differs
    from the rest by a multiple of 12.5 ns. Returns ``{transmitter: seconds}``
    with that multiple, relative to the largest group of transmitters that
    agree (the earliest one if two are equally large). Nothing is returned
    unless every transmitter is within the tolerance of a whole number of
    ticks from that group: other disagreements are not tick slips.
    """
    if len(delays_s) < 3:
        return {}
    values = np.array(list(delays_s.values()))
    members = [np.abs(values - value) <= tolerance_s for value in values]
    best = max(range(len(values)), key=lambda i: (members[i].sum(), -values[i]))
    if members[best].sum() < 2:
        return {}
    deviation = values - np.mean(values[members[best]])
    ticks = np.rint(deviation / _TICK_S)
    if np.any(np.abs(deviation - ticks * _TICK_S) > tolerance_s) or np.any(np.abs(ticks) > 4):
        return {}
    return {a: float(k * _TICK_S) for a, k in zip(delays_s, ticks) if k}


def repair_tick_slips(owner, slips, timeout):
    """Move the transmit corrections of ``{transmitter: seconds}`` earlier by that time, on the sensors and in the store."""
    tracked = owner._tracked_states()
    shifts = {tracked[a]: -slip for a, slip in slips.items()}
    owner.calibrations.update(lambda current: current.shifted(shifts))
    updated = owner.calibrations.snapshot
    capture = _Captures(owner.boards)
    try:
        for b in owner.boards:
            members = [a for a in slips if a.host == b.host]
            if not members:
                continue
            state = _rpc(b, "iq/tx")
            correction = {k: list(v) for k, v in state["calibration"].items()}
            for a in members:
                correction["delay_samples"][a.index] = updated.correction(tracked[a]).delay_s * tracked[a].sample_rate_hz
            _rpc(b, "iq/tx", {"calibration": correction})
            steering = state["steering"]
            capture.wait(b, lambda s: all(abs(s["sensors"][a.index]["delay_samples"] - correction["delay_samples"][a.index] - steering["delay_samples"][a.index]) < 1e-3 for a in members), timeout)
    finally:
        capture.close()
    return updated
