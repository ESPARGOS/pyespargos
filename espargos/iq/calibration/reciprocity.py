"""TX calibration using reciprocal links between sensors.

After RX synchronization, sensors take turns transmitting and receiving pilots.
Ratios of RX-corrected measurements in both directions cancel the reciprocal
propagation response and determine relative TX phase and delay corrections.
Pilots use REF by default, or ``antenna_l`` / ``antenna_r`` for over-the-air links.

Unlike ``monitor``, this method uses sensor receivers rather
than the controller's monitor. REF signals travel between splitter outputs,
so no reverse RF path through the amplifier to the controller is needed.
The sensor links must provide sufficient reciprocal connectivity.

Configure IQ TX roles and source waveforms before calling ``pool.calibrate(IQReciprocity())``.
The boards must share their sample clock and REF source.
"""

import copy
from .reference import _map
from . import tx_settings
from .scope import request_modes
from .reciprocity_fit import DisconnectedLinks, additional_reference, fit_links, validate_links
from espargos.iq.tx.control import TXStatus, _rpc, _wait, _waveform


import numpy as np


from .capture import _Captures, _grid_origin
from espargos.wifi.native import control as wifi_control
from espargos.iq import control as iq_control


def calibrate(pool, *, rx_gain=None, cable_lengths=None, cable_velocity_factors=None, timeout=10.0, pilot_output="reference", scope=None, validate=True, captures=8, amplitude=None, share_boards=True):
    """Calibrate the currently selected transmitters and restore RX/TX operation.

    Selected transmitters need a waveform with a common replay length and
    center frequency. Active receivers must use that frequency too. This
    preserves uploaded/synthesized waveforms, gain, steering and mute settings.
    On failure transmitters become silent receivers, and calibration is invalid.

    Returns per-board calibration dictionaries and link-fit residuals. The
    corrections are already applied. RX calibration remains available on the
    pool for sensors restored to IQ RX mode.

    Pilots use REF by default. Select ``antenna_l`` or ``antenna_r`` explicitly
    for over-the-air calibration. Both directions use the selected RF path.
    """
    routes = {"reference": 1, "antenna_r": 2, "antenna_l": 3}
    if pilot_output not in routes:
        raise ValueError(f"pilot_output must be one of {tuple(routes)}")
    if pool._calibrating:
        raise RuntimeError("Calibration is already running")
    from .scope import CalibrationScope

    scope = scope or CalibrationScope(pool)
    boards = pool.boards
    saved_rx, saved_tx, roles = tx_settings.snapshot(boards)
    targets = [(bi, a) for bi, a in scope.pairs if roles[bi][a] == "iq_tx"]
    if len(targets) < 2:
        raise ValueError("Reciprocity calibration requires at least two selected IQ transmitters")
    source = [saved_tx[bi]["sensors"][a] for bi, a in targets]
    if any(s.get("sample_rate_hz", 80000000) != 80000000 for s in source):
        # Half-rate replay starts have an unresolved sample ambiguity after
        # RX/TX transitions. A good reciprocal fit cannot detect the later jump.
        raise ValueError("Reciprocity calibration requires 80 MSa/s. Use IQMonitor() at lower playback rates, including 16 MSa/s for TX streaming.")
    length = source[0]["samples"]
    center = source[0]["frequency_hz"]
    if not length or any(s["samples"] != length for s in source):
        raise ValueError("Prepare TX waveforms with one common sample count before calibrating")
    if any(s["frequency_hz"] != center for s in source):
        raise ValueError("Selected transmitters must use one common frequency")
    receivers = [(bi, a) for bi, a in scope.pairs if roles[bi][a] == "iq_rx"]
    if any(saved_rx[bi]["receivers"][a]["rf_freq_hz"] != center for bi, a in receivers):
        raise ValueError("Active receivers and transmitters must use one common frequency")
    if len({saved_rx[bi]["adc_decimation"] for bi, _ in receivers}) > 1:
        raise ValueError("Active receivers must use one common sample rate")
    # Pilot density must not depend on the user's replay length. Short combs
    # leave too few coherent tones on weak inter-board REF links. Pilots use a
    # temporary RX-mode buffer; the original source is restored afterwards.
    period = 1024
    bins = np.array([k for k in range(-period * 3 // 16, period * 3 // 16 + 1) if abs(k) >= 8])
    owners = np.where(abs(bins) == period // 16 + 1, 0, abs(bins) % 8)
    frequencies = bins * 80e6 / period
    target_ids = [8 * bi + a for bi, a in targets]
    positions = [(bi, *boards[bi].revision.sensor_index_to_row_col(a)) for bi, a in targets]
    initial_corrections = [copy.deepcopy(s["calibration"]) for s in saved_tx]
    steering = [copy.deepcopy(s["steering"]) for s in saved_tx]
    for bi, a in targets:
        for table in (initial_corrections[bi], steering[bi]):
            for values in table.values():
                values[a] = 0
    rx_modes = [scope.modes(bi, modes) for bi, modes in enumerate(roles)]
    pilots = set()
    monitors = _map(lambda b: _rpc(b, "iq/monitor"), boards)
    capture = _Captures(boards)
    success = False
    try:

        def prepare(bi):
            b = boards[bi]
            selected = [a for j, a in targets if j == bi]
            silence = [a for a, mode in enumerate(roles[bi]) if mode == "iq_tx" and a not in scope.ids[bi]]
            tx_settings.prepare_board(b, rx_modes[bi], selected, saved_tx[bi], bandwidth_mhz=40, silence=silence, calibration=initial_corrections[bi], steering=steering[bi])

            scope.suspend_blanking(bi, saved_rx[bi])

        _map(prepare, scope.active)
        if rx_gain is None:
            rx_gain = 42 if pilot_output != "reference" or wifi_control.get_config(pool.master_board)["calib-source"] else 30
        scope.apply_rx(
            {
                "mode": "iq",
                "rf_freq_hz": center,
                "adc_decimation": 1,
                "gain_mode": "manual",
                "rx_gain": rx_gain,
                "rf_switch": routes[pilot_output],
                "trigger": {"mode": "interval", "interval_chunks": 4096, "burst_chunks": 4},
            }
        )
        rx_cal = pool._sync(
            center_hz=center,
            # REF onset detection uses its own path-dependent gain.
            # The pilot receiver gain is restored by sync before measurements.
            cable_lengths=cable_lengths,
            cable_velocity_factors=cable_velocity_factors,
            scope=scope,
            publish=False,
        )
        pool._calibrating = True
        rx_origins = pool._fit().grid_origin.copy()
        pool._fit().model = None
        reference = np.array([rx_origins[p] for p in positions], dtype=np.int64)
        phases = np.array([rx_cal.phase_offsets[p] for p in positions])
        timing = np.array([rx_cal.timing_offsets[p] for p in positions])
        paths = np.array([rx_cal.reference_path_delays[p] for p in positions])
        paths -= paths[0]
        boot_ids = [[x["boot_id"] for x in state["sensors"]] for state in saved_tx]
        count = len(targets)
        response = np.zeros((len(bins), count, count), complex)
        valid = np.zeros(response.shape, bool)
        validation = np.zeros_like(response)
        validation_valid = np.zeros_like(valid)
        # Two reference sensors provide redundant reciprocal paths. A whole
        # board's remaining sensors transmit orthogonal combs in one capture.
        hubs = [0]
        if count > 1:
            hubs.append(next((i for i, (bi, _) in enumerate(targets) if bi != targets[0][0]), 1))
        groups = [[i] for i in hubs]
        # The other transmitters only exchange pilots with the hubs, so those of several boards
        # can share a capture as long as each gets one of the eight combs. A hub cannot listen
        # while its own board transmits at the level that reaches other boards, so the boards
        # of the hubs keep their own captures: each is then heard by the other hub.
        hub_boards = {targets[i][0] for i in hubs}
        shared = None
        for bi in range(len(boards)):
            rest = [i for i, (j, _) in enumerate(targets) if j == bi and i not in hubs]
            if not rest:
                continue
            if not share_boards or bi in hub_boards:
                groups.append(rest)
            elif shared is not None and len(shared) + len(rest) <= 8:
                shared += rest
            else:
                shared = rest
                groups.append(shared)

        def prepare_group(group, dense, only=None):
            members = sorted({targets[i][0] for i in group})
            for bi in members:
                if only is not None and bi != only:
                    continue
                ants = [targets[i][1] for i in group if targets[i][0] == bi]
                pilots.update((bi, a) for a in ants)
                # Dense pilots spread their power over eight times as many tones.
                # Links between boards pass the reference distribution and are much weaker than links within a board.
                level = 0.1
                if len({board for board, _ in targets}) > 1:
                    level = 0.4 if pilot_output == "reference" else (0.2 if dense else 0.1)
                if amplitude is not None:
                    level = amplitude
                request = {"type": "calibration", "samples": period, "amplitude": level}
                if len(members) == 1:
                    # The comb of a transmitter follows its position in the list.
                    _waveform(boards[bi], {**request, "pilot_mask": 255 if dense else 0, "antennas": ants}, timeout, wait=capture.wait)
                    continue
                # Combs are numbered across the boards, so each transmitter is given its own.
                for slot, i in enumerate(group):
                    if targets[i][0] == bi:
                        _waveform(boards[bi], {**request, "pilot_mask": 1 << slot, "antennas": [targets[i][1]]}, timeout, wait=capture.wait)

        def prepare_pilots(bi):
            for group in groups:
                prepare_group(group, group[0] in hubs, only=bi)

        _map(prepare_pilots, range(len(boards)))

        def measure(group, dense):
            members = sorted({targets[i][0] for i in group})
            sending = {bi: [targets[i][1] for i in group if targets[i][0] == bi] for bi in members}
            receiving = [i for i in range(count) if i not in group]
            pool._logger.info("TX calibration: simultaneous sensors %s", {boards[bi].host: ants for bi, ants in sending.items()})

            def start(bi):
                ants = sending[bi]
                # The pilots must start with the senders' replay, whose origin dates them. A role
                # change through roles/sensors leaves the board muted, so the transmit settings
                # enable the senders and unmute the board in one step.
                enabled = [a in ants or mode == "iq_tx" for a, mode in enumerate(rx_modes[bi])]
                _rpc(boards[bi], "iq/tx", {"muted": False, "enabled": enabled, "transmitters": [{"antid": a, "output": pilot_output, "amplitude": 1} for a in ants]})
                # Mode/enable status can precede the first synchronized replay.
                # Wait for the origin too instead of rejecting that transient state.
                return capture.wait(
                    boards[bi],
                    lambda s: all(s["sensors"][a]["enabled"] and s["sensors"][a]["applied_mode"] == "iq_tx" and s["sensors"][a].get("origin_ns", 0) for a in ants),
                    timeout,
                )

            started = dict(zip(members, _map(start, members)))
            origins = [started[targets[i][0]]["sensors"][targets[i][1]].get("origin_ns", 0) for i in group]
            earliest = {target_ids[rx]: max(int(reference[rx]) + origin - int(reference[tx]) for tx, origin in zip(group, origins)) + period * 12.5 for rx in receiving}
            repeats = captures
            frames = capture.collect(list(earliest), period, (2 if validate else 1) * repeats, timeout, not_before=earliest)
            # Disjoint captures fit and validate the same fixed corrections.
            # Keep rejected captures in their original split to avoid overlap.
            for rx in receiving:
                spectra = [[], []]
                for frame_index, frame in enumerate(frames[target_ids[rx]]):
                    z = np.concatenate([p.decode_iq() for p in frame])
                    if max(abs(z.real).max(), abs(z.imag).max()) >= 500:
                        continue
                    p = frame[0]
                    if any(q.fire_time_ns != p.fire_time_ns for q in frame):
                        continue
                    delta_ns = p.fire_time_ns - int(reference[rx]) + (p.chunk_counter % (period // 256)) * 3200
                    delta = ((delta_ns + period * 6.25) % (period * 12.5) - period * 6.25) * 1e-9
                    rx_phase = phases[rx] + 2 * np.pi * frequencies * (-timing[rx] + delta) + 2 * np.pi * (center + frequencies) * paths[rx]
                    spectra[frame_index >= repeats].append(np.fft.fft(z)[bins % period] / period * np.exp(-1j * rx_phase))
                for samples, output, accepted in list(zip(spectra, (response, validation), (valid, validation_valid)))[: 2 if validate else 1]:
                    # A later dense pilot replaces earlier sparse observations.
                    for tx in group:
                        accepted[:, rx, tx] = False
                    if len(samples) < repeats:
                        continue
                    samples = np.array(samples)
                    mean = samples.mean(axis=0)
                    coherent = abs(mean) ** 2 > 0.9 * np.mean(abs(samples) ** 2, axis=0)
                    for slot, (tx, origin) in enumerate(zip(group, origins)):
                        selected = np.ones(len(bins), bool) if dense else owners == slot
                        latency = ((origin - int(reference[tx]) + period * 6.25) % (period * 12.5) - period * 6.25) * 1e-9
                        output[:, rx, tx] = mean * np.exp(2j * np.pi * frequencies * latency)
                        accepted[:, rx, tx] = selected & coherent

            def stop(bi):
                check = capture.wait(boards[bi], lambda s: True, timeout)
                if [s["boot_id"] for s in check["sensors"]] != boot_ids[bi] or any(check["sensors"][a]["origin_ns"] != started[bi]["sensors"][a]["origin_ns"] for a in sending[bi]):
                    raise RuntimeError("A transmitter restarted during calibration")
                _rpc(boards[bi], "iq/tx", {"muted": True})
                request_modes(boards[bi], rx_modes[bi])
                capture.wait(boards[bi], lambda s: all(s["sensors"][a]["applied_mode"] == "iq_rx" for a in scope.ids[bi]), timeout)

            _map(stop, members)

        for group in groups:
            measure(group, group[0] in hubs)
        extra_references = 0
        while True:
            try:
                phase, delay, quality = fit_links(frequencies, response, valid)
                # Without the validation captures, the fit is only checked against the captures it was made from.
                checked = validate_links(frequencies, validation, validation_valid, phase, delay) if validate else validate_links(frequencies, response, valid, phase, delay)
                break
            except DisconnectedLinks as error:
                # Usually no extra measurements are needed. If a fixed pilot
                # cannot reach a sensor, complete reciprocal links elsewhere.
                candidate = additional_reference(error.components, hubs, valid & validation_valid if validate else valid)
                if candidate is None or extra_references >= 2:
                    raise
                pool._logger.info("TX calibration: adding reference sensor %s", targets[candidate])
                hubs.append(candidate)
                prepare_group([candidate], True)
                measure([candidate], True)
                # Its former simultaneous peers could not listen to it. Send
                # their pilots again with the new reference now receiving.
                peers = next((g for g in groups if candidate in g), [])
                peers = [i for i in peers if i not in hubs]
                if peers:
                    prepare_group(peers, False)
                    measure(peers, False)
                extra_references += 1
        quality.update({"validation_" + key: value for key, value in checked.items()})
        quality["additional_references"] = extra_references
        if any(q["phase_residual_deg"] > 5 or q["delay_residual_samples"] > 0.3 for q in (quality, checked)):
            raise RuntimeError(f"Reciprocal calibration did not validate: {quality}")

        def restore(pair):
            bi, b = pair
            capture.wait(b, lambda s: all(s["sensors"][a]["applied_mode"] == "iq_rx" for a in scope.ids[bi]), timeout)
            ants = [a for j, a in pilots if j == bi]
            if ants:
                _waveform(b, {"type": "restore", "samples": length, "antennas": ants}, timeout, wait=capture.wait)
            tx_settings.restore_tx(b, saved_tx[bi])
            s = saved_rx[bi]
            # Restore the roles before the receiver preferences. Retuning a
            # still-receiving TX sensor to its saved RX frequency would lose
            # the PLL phase measured above.
            request_modes(b, roles[bi])
            iq_control.set_config(
                b,
                {
                    "receivers": [s["receivers"][a] for a in scope.ids[bi]],
                    "rf_switch": s["rf_switch"],
                    "adc_decimation": s["adc_decimation"],
                    "trigger": {"mode": "interval", "interval_chunks": 8192, "burst_chunks": 1},
                },
            )

        _map(restore, [(bi, boards[bi]) for bi in scope.active])
        final = dict(
            zip(
                scope.active,
                _map(
                    lambda pair: capture.wait(
                        pair[1],
                        lambda s: all(x["applied_mode"] == roles[pair[0]][a] and (x["applied_mode"] != "iq_tx" or x["enabled"] and x.get("origin_ns")) for a, x in enumerate(s["sensors"])),
                        timeout,
                    ),
                    [(bi, boards[bi]) for bi in scope.active],
                ),
            )
        )
        latency = np.array([((final[bi]["sensors"][a]["origin_ns"] - int(reference[i]) + length * 6.25) % (length * 12.5) - length * 6.25) / 12.5 for i, (bi, a) in enumerate(targets)])
        delay -= latency - latency[0]
        corrections = [copy.deepcopy(s["calibration"]) for s in saved_tx]
        for i, (bi, a) in enumerate(targets):
            corrections[bi]["phase_deg"][a] = float(phase[i])
            corrections[bi]["delay_samples"][a] = float(delay[i])

        def apply(pair):
            bi, b = pair
            _rpc(b, "iq/tx", {"calibration": corrections[bi]})
            ants = [a for j, a in targets if j == bi]
            state = capture.wait(
                b,
                lambda s: all(
                    abs(s["sensors"][a]["phase_deg"] - corrections[bi]["phase_deg"][a] - saved_tx[bi]["steering"]["phase_deg"][a]) < 0.02
                    and abs(s["sensors"][a]["delay_samples"] - corrections[bi]["delay_samples"][a] - saved_tx[bi]["steering"]["delay_samples"][a]) < 1e-4
                    for a in ants
                ),
                timeout,
            )
            if [s["boot_id"] for s in state["sensors"]] != boot_ids[bi] or any(state["sensors"][a]["origin_ns"] != final[bi]["sensors"][a]["origin_ns"] for a in ants):
                raise RuntimeError("A transmitter restarted while applying calibration")

        _map(apply, [(bi, boards[bi]) for bi in scope.active])
        # Retain valid RX calibration when restoring a lower receive sample rate.
        generations = _map(lambda b: iq_control.get_config(b)["config_generation"], boards)
        packets = capture.collect([8 * bi + a for bi, a in receivers], 256, 1, timeout, {8 * bi + a: generations[bi] for bi, a in receivers})
        epoch = np.zeros(rx_cal.sensor_shape, np.uint64)
        grid = np.zeros(rx_cal.sensor_shape, np.int64)
        changes = []
        for bi, a in receivers:
            p = packets[8 * bi + a][0][0]
            pos = (bi, *boards[bi].revision.sensor_index_to_row_col(a))
            epoch[pos] = p.fire_time_ns
            grid[pos] = _grid_origin(p)
            changes.append((pos, ((int(grid[pos]) - int(rx_origins[pos]) + 26843545600) % 53687091200 - 26843545600) * 1e-9))
        reference_change = changes[0][1] if changes else 0
        for pos, change in changes:
            rx_cal.timing_offsets[pos] -= change - reference_change

        def resume(pair):
            bi, b = pair
            iq_control.set_config(b, {"trigger": saved_rx[bi]["trigger"]})
            _rpc(b, "iq/tx", {"muted": saved_tx[bi]["muted"]})

        _map(resume, [(bi, boards[bi]) for bi in scope.active])
        fit = pool._fit()
        fit.epoch = epoch.tobytes()
        fit.grid_origin = grid
        if receivers:
            from espargos.iq.rx.packet import DECIM_TO_FS

            fit.sample_rate = DECIM_TO_FS[saved_rx[receivers[0][0]]["adc_decimation"]]
        fit.model = rx_cal if receivers else None
        success = True
        return {"calibration": corrections, **quality, "_center_hz": center, "_tx_states": {(bi, a): (final[bi]["sensors"][a]["boot_id"], final[bi]["sensors"][a]["epoch"]) for bi, a in targets}}
    finally:
        errors = []
        if not success:
            pool._fit().model = None
            for bi in scope.active:
                b = boards[bi]
                try:
                    _rpc(b, "iq/tx", {"muted": True})
                    request_modes(b, rx_modes[bi])
                    ants = [a for j, a in pilots if j == bi]
                    if ants:
                        _wait(b, lambda state: all(state["sensors"][a]["applied_mode"] == "iq_rx" for a in ants), timeout)
                        _waveform(b, {"type": "restore", "samples": length, "antennas": ants}, timeout)
                    tx_settings.restore_tx(b, saved_tx[bi])
                    iq_control.set_config(b, {**{k: saved_rx[bi][k] for k in ("rf_switch", "adc_decimation", "trigger")}, "receivers": [saved_rx[bi]["receivers"][a] for a in scope.ids[bi]]})
                except Exception as error:
                    errors.append(f"{b.host}: {error}")
        try:
            iq_control.set_reference(pool.master_board)
        except Exception as error:
            errors.append(str(error))
        for bi in scope.active:
            b, monitor = boards[bi], monitors[bi]
            try:
                tx_settings.restore_monitor(b, monitor)
            except Exception as error:
                errors.append(f"{b.host}: {error}")
        capture.close()
        pool._calibrating = False
        if errors:
            pool._fit().model = None
            for b in [boards[bi] for bi in scope.active]:
                try:
                    _rpc(b, "iq/tx", {"muted": True})
                except Exception as error:
                    errors.append(f"{b.host}: could not mute TX ({error})")
            raise RuntimeError("Calibration settings could not be restored: " + "; ".join(errors))
