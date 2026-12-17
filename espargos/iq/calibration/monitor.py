"""TX calibration using the master controller's reference monitor.

After RX synchronization, sensors transmit pilots through REF to the master
controller's monitor. Relative pilot phases and delays, corrected for known
reference-path delays, determine the TX phase and delay corrections.

Unlike ``reciprocity``, this method measures all transmitters
at one common receiver instead of exchanging pilots between sensors. It needs
a reverse RF path from every sensor to the master. Amplified splitters without
that path are not supported. Reciprocity instead cancels the propagation
response using two-way sensor links and also supports antenna paths.
"""

import copy
import numpy as np
from espargos.iq.tx.control import TXStatus, _rpc, _waveform
from .pilots import pilots
from .monitor_fit import measure
from espargos.sensor_calibration import compute_reference_path_delays
from .reference import _map
from . import tx_settings
from .scope import request_modes
from .reference_monitor import ReferenceMonitor
from espargos.iq import control as iq_control


def calibrate(pool, *, rx_gain=None, cable_lengths=None, cable_velocity_factors=None, timeout=10.0, scope=None):
    """Synchronize RX, measure TX through REF, and restore user waveforms.

    All selected transmitters use one frequency and replay length. Combined
    arrays need at least two transmitters on one board to link pilot groups.
    Failures leave TX muted. The monitor's saved configuration is restored.
    """

    if pool._calibrating:
        raise RuntimeError("Calibration is already running")
    from .scope import CalibrationScope

    scope = scope or CalibrationScope(pool)
    boards = pool.boards
    saved_rx, saved_tx, roles = tx_settings.snapshot(boards)
    targets = [[a for a in scope.ids[bi] if roles[bi][a] == "iq_tx"] for bi in range(len(boards))]
    selected = [(bi, a) for bi, ants in enumerate(targets) for a in ants]
    if not selected:
        raise ValueError("Select at least one IQ TX sensor")
    sources = [saved_tx[bi]["sensors"][a] for bi, a in selected]
    length, center = sources[0]["samples"], sources[0]["frequency_hz"]
    if not length or any(s["samples"] != length or s["frequency_hz"] != center for s in sources):
        raise ValueError("Prepare transmitters with one common frequency and sample count")
    rate = sources[0].get("sample_rate_hz", 80000000)
    if any(s.get("sample_rate_hz", 80000000) != rate for s in sources):
        raise ValueError("Transmitters must share a sample rate")
    # Capture at the DAC clock: monitor subsampling would alias replay images
    # into the pilots, with phase depending on the ADC's subsample alignment.
    monitor_rate = 80000000
    active = [bi for bi, ants in enumerate(targets) if ants]
    anchors = [bi for bi in active if len(targets[bi]) >= 2]
    base = next((bi for bi in anchors if boards[bi] is pool.master_board), (anchors or active)[0])
    if len(active) > 1 and len(targets[base]) < 2:
        raise ValueError("Combined calibration needs at least two TX sensors on one board")
    # At the live stream's DAC rate the monitor takes five ADC samples per
    # DAC sample. Concentrate pilot power in fewer bins and average complete
    # periods so weak inter-board reference paths stay above the noise floor.
    combined_live = rate == 16_000_000 and len(active) > 1
    pilot_length = 256 if combined_live else min(length, 1024)
    pilot_peak = 448 if combined_live else 192
    iterations = 5 if combined_live else 3
    if any(r["rf_freq_hz"] != center for bi, c in enumerate(saved_rx) for a, r in enumerate(c["receivers"]) if a in scope.ids[bi] and roles[bi][a] == "iq_rx"):
        raise ValueError("Active receivers must use the TX frequency")
    paths = compute_reference_path_delays(boards, cable_lengths, cable_velocity_factors)

    def path(sensor):
        bi, a = sensor
        return paths[(bi, *boards[bi].revision.sensor_index_to_row_col(a))]

    steering = [copy.deepcopy(s["steering"]) for s in saved_tx]
    for bi, a in scope.pairs:
        for values in steering[bi].values():
            values[a] = 0
    corrections = [copy.deepcopy(s["calibration"]) for s in saved_tx]
    monitored_boards = list(dict.fromkeys([boards[i] for i in scope.active] + [pool.master_board]))
    monitors = {b: _rpc(b, "iq/monitor") for b in monitored_boards}
    status = TXStatus(boards)
    monitor = ReferenceMonitor(pool.master_board)
    prepared = set()
    success = False
    phase_error = delay_error = 0.0
    epochs = {}

    def wait_modes(bi, modes):
        return status.wait(boards[bi], lambda s: all(s["sensors"][a]["applied_mode"] == modes[a] for a in scope.ids[bi]), timeout)

    def weights(bi):
        cal = corrections[bi]
        return status.wait(
            boards[bi],
            lambda s: all(s["sensors"][a]["enabled"] and abs(s["sensors"][a]["phase_deg"] - cal["phase_deg"][a]) < 0.01 and abs(s["sensors"][a]["delay_samples"] - cal["delay_samples"][a]) < 0.001 for a in targets[bi]),
            timeout,
        )

    try:

        def prepare(bi):
            b = boards[bi]
            # The pilots span ±3/8 of the replay rate.
            # A narrower TX filter bends their phase enough to hide the origin.
            modes = scope.modes(bi, roles[bi])
            tx_settings.prepare_board(b, modes, targets[bi], saved_tx[bi], bandwidth_mhz=60)
            wait_modes(bi, modes)

        _map(prepare, scope.active)
        scope.apply_rx({"rf_freq_hz": center})
        rx_cal = pool._sync(center_hz=center, rx_gain=rx_gain, cable_lengths=cable_lengths, cable_velocity_factors=cable_velocity_factors, scope=scope, publish=False)
        pool._calibrating = True
        for bi in active:
            b = boards[bi]
            for a in targets[bi]:
                corrections[bi]["phase_deg"][a] = corrections[bi]["delay_samples"][a] = 0
            _waveform(b, {"type": "calibration", "samples": length, "pilot_samples": pilot_length, "amplitude": pilot_peak / 511, "antennas": targets[bi]}, timeout, wait=status.wait)
            prepared.add(bi)
            _rpc(
                b,
                "iq/tx",
                {
                    "muted": True,
                    "calibration": corrections[bi],
                    "steering": steering[bi],
                    "transmitters": [{"antid": a, "output": "reference", "amplitude": 1} for a in targets[bi]] + [{"antid": a, "amplitude": 0} for a, m in enumerate(roles[bi]) if m == "iq_tx" and a not in targets[bi]],
                },
            )
            # The transmitters return to their role with the reference output and their corrections in place.
            request_modes(b, roles[bi])
            wait_modes(bi, roles[bi])
            state = weights(bi)
            for a in targets[bi]:
                if state["sensors"][a]["boot_id"] != saved_tx[bi]["sensors"][a]["boot_id"]:
                    raise RuntimeError("A transmitter rebooted during calibration")
                epochs[bi, a] = state["sensors"][a]["epoch"]
        _rpc(
            pool.master_board,
            "iq/monitor",
            {
                "enabled": True,
                "frequency_hz": center,
                "sample_rate_hz": monitor_rate,
                "bandwidth_mhz": 60,
                "gain_mode": "manual",
                # Resolve the wideband pilots above monitor quantization noise.
                "gain": 32 if combined_live else 12,
                "samples": 7680 if combined_live else max(4096, pilot_length * monitor_rate // rate),
                "interval_us": 8000,
                "offset_us": 0,
            },
        )
        models = pilots(pilot_length, peak=pilot_peak)
        anchor = (base, targets[base][0])
        groups = [([(base, a, slot) for slot, a in enumerate(targets[base])], anchor, set((base, a) for a in targets[base]))]
        for bi in active:
            if bi == base:
                continue
            if len(targets[bi]) > 1:
                group = [(*anchor, 0)] + [(bi, a, slot) for slot, a in enumerate(targets[bi]) if slot]
                groups.append((group, anchor, set((bi, a) for a in targets[bi][1:])))
            groups.append(([(bi, targets[bi][0], 0), (base, targets[base][1], 1)], (base, targets[base][1]), {(bi, targets[bi][0])}))
        for group, reference, adjust in groups:
            emitting = {(bi, a) for bi, a, _ in group}
            for bi in active:
                _rpc(boards[bi], "iq/tx", {"muted": False, "transmitters": [{"antid": a, "amplitude": int((bi, a) in emitting)} for a in targets[bi]]})
                status.wait(boards[bi], lambda s, bi=bi: all(abs(s["sensors"][a]["applied_amplitude"] - int((bi, a) in emitting)) < 1e-6 for a in targets[bi]), timeout)
            index = next(j for j, (bi, a, _) in enumerate(group) if (bi, a) == reference)
            delays = np.array([path((bi, a)) for bi, a, _ in group])
            delays -= delays[index]
            for iteration in range(iterations):
                # Dense pilots need enough ADC resolution per tone. Set gain from
                # the received peak, leaving headroom when several TXs add together.
                monitor_config = _rpc(pool.master_board, "iq/monitor")
                gain = monitor_config["gain"]
                for _ in range(10):
                    captures = monitor.collect(3, timeout)
                    peak = float(np.median([max(abs(z.real).max(), abs(z.imag).max()) for z in captures]))
                    if 100 <= peak <= 400:
                        break
                    adjusted = int(np.clip(gain + (4 if peak < 100 else -4), 0, monitor_config["gain_max"]))
                    if adjusted == gain:
                        break
                    gain = adjusted
                    _rpc(pool.master_board, "iq/monitor", {"gain": gain})
                phase, delay = measure(monitor, [models[slot] for _, _, slot in group], timeout, monitor_rate / rate, coherent_captures=12 if combined_live else 1)
                phase = np.angle(np.exp(1j * (phase - phase[index] + 2 * np.pi * center * delays)))
                delay = delay - delay[index] - rate * delays
                indices = [j for j, (bi, a, _) in enumerate(group) if (bi, a) in adjust]
                pe = float(np.max(abs(np.rad2deg(phase[indices]))))
                de = float(np.max(abs(delay[indices])))
                if iteration and pe <= 3 and de <= 0.05:
                    break
                if iteration == iterations - 1:
                    if pe > 10 or de > 0.3:
                        raise RuntimeError(f"Controller-monitor calibration did not validate: {pe:.1f} degrees, {de:.3f} samples")
                    break
                for j, (bi, a, _) in enumerate(group):
                    if (bi, a) in adjust:
                        corrections[bi]["phase_deg"][a] -= float(np.rad2deg(phase[j]))
                        corrections[bi]["delay_samples"][a] -= float(delay[j])
                for bi in {bi for bi, a in adjust}:
                    _rpc(boards[bi], "iq/tx", {"calibration": corrections[bi]})
                    weights(bi)
            phase_error = max(phase_error, pe)
            delay_error = max(delay_error, de)
        for bi in active:
            current = _rpc(boards[bi], "iq/tx")
            for a in targets[bi]:
                sensor = current["sensors"][a]
                if sensor["boot_id"] != saved_tx[bi]["sensors"][a]["boot_id"] or sensor["epoch"] != epochs[bi, a]:
                    raise RuntimeError("A transmitter restarted during calibration")
        success = True
        pool._fit().model = rx_cal
        return {
            "calibration": corrections,
            "phase_residual_deg": phase_error,
            "delay_residual_samples": delay_error,
            "groups": len(groups),
            "_center_hz": center,
            "_tx_states": {(bi, a): (saved_tx[bi]["sensors"][a]["boot_id"], epochs[bi, a]) for bi, a in selected},
        }
    finally:
        errors = []
        try:
            _rpc(pool.master_board, "iq/monitor", {"enabled": False})
        except Exception as error:
            errors.append(str(error))
        for bi in scope.active:
            b = boards[bi]
            try:
                _rpc(b, "iq/tx", {"muted": True})
                status.wait(b, lambda s: all(not x["enabled"] or abs(x["applied_amplitude"]) < 1e-8 for x in s["sensors"]), timeout)
                if bi in prepared:
                    _waveform(b, {"type": "restore", "samples": length, "antennas": targets[bi]}, timeout, wait=status.wait)
                tx_settings.restore_tx(b, saved_tx[bi], calibration=corrections[bi] if success else saved_tx[bi]["calibration"])
                request_modes(b, roles[bi])
                iq_control.set_config(b, {**{k: saved_rx[bi][k] for k in ("rf_switch", "adc_decimation", "trigger")}, "receivers": [saved_rx[bi]["receivers"][a] for a in scope.ids[bi]]})
                if success and targets[bi]:
                    restored = _rpc(b, "iq/tx")
                    if any(restored["sensors"][a]["epoch"] != epochs[bi, a] or restored["sensors"][a]["boot_id"] != saved_tx[bi]["sensors"][a]["boot_id"] for a in targets[bi]):
                        raise RuntimeError("Restoring settings restarted a calibrated transmitter")
            except Exception as error:
                errors.append(f"{b.host}: {error}")
        try:
            iq_control.set_reference(pool.master_board)
        except Exception as error:
            errors.append(str(error))
        for b, c in monitors.items():
            try:
                tx_settings.restore_monitor(b, c)
            except Exception as error:
                errors.append(f"{b.host}: {error}")
        status.close()
        monitor.close()
        pool._calibrating = False
        if not success or errors:
            pool._fit().model = None
        if success and not errors:
            try:
                _map(lambda pair: _rpc(pair[1], "iq/tx", {"muted": saved_tx[pair[0]]["muted"]}), [(bi, boards[bi]) for bi in scope.active])
            except Exception as error:
                errors.append(str(error))
                for b in [boards[bi] for bi in scope.active]:
                    try:
                        _rpc(b, "iq/tx", {"muted": True})
                    except Exception as mute_error:
                        errors.append(str(mute_error))
        if errors:
            raise RuntimeError("Could not restore calibration settings: " + "; ".join(errors))
