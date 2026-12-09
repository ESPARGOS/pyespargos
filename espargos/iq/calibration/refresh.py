"""Transfer existing IQ corrections after a same-frequency RX/TX mode switch.

The pool reads the new sample origins and adjusts stored delays without
remeasuring RF phase. This requires a previously measured correction for each
direction. Retuning or rebooting invalidates it. Capture settings are restored
before returning. Radar timing references remain separate from this transfer.
"""

import numpy as np

from espargos.calibration import Sensor, CalibrationState
from .capture import _Captures
from espargos.iq.tx.control import _rpc
from espargos.iq.rx.packet import IQ_SYNC_INFO_GRID_SYNCED, IQ_SYNC_INFO_FIRE_TIME_VALID


def refresh(owner, timeout):
    """Read sample start times and update the stored RX/TX corrections."""
    boards = owner.boards
    configs = [b.iq.get_config() for b in boards]
    before = [_rpc(b, "iq/tx") for b in boards]
    calibration = owner._phase_delay_calibration
    known = {(c.state.antenna, c.state.direction) for g in calibration.phase_delay_groups for c in g.corrections}
    receivers = [(bi, a) for bi, (b, config) in enumerate(zip(boards, configs)) for a, mode in enumerate(config["modes"]) if mode == "iq_rx" and (Sensor(b.host, a), "rx") in known]
    states = []
    capture = _Captures(boards)
    changed = []
    try:
        generations = {}
        for bi in sorted({bi for bi, _ in receivers}):
            changed.append(bi)
            boards[bi].iq.set_config({"trigger": {"mode": "interval", "interval_chunks": 2048, "burst_chunks": 1}})
            generation = boards[bi].iq.get_config()["config_generation"]
            generations.update({8 * bi + a: generation for j, a in receivers if j == bi})
        packets = capture.collect(list(generations), 256, 1, timeout, generations)
        after = [_rpc(b, "iq/tx") for b in boards]
        rebooted = {Sensor(b.host, a) for bi, b in enumerate(boards) for a in range(8) if before[bi]["sensors"][a]["boot_id"] != after[bi]["sensors"][a]["boot_id"]}
        # A reboot invalidates both RX and TX calibration, even if one is inactive.
        for g in calibration.phase_delay_groups:
            for c in g.corrections:
                bi = owner.hosts.index(c.state.antenna.host)
                if c.state.boot_id != after[bi]["sensors"][c.state.antenna.index]["boot_id"]:
                    rebooted.add(c.state.antenna)
        calibration = calibration.without(rebooted)
        for bi, a in receivers:
            packet = packets[8 * bi + a][0][0]
            required = IQ_SYNC_INFO_GRID_SYNCED | IQ_SYNC_INFO_FIRE_TIME_VALID
            if packet.sync_info & required != required:
                raise RuntimeError("RX sample origin is not synchronized")
            states.append(CalibrationState.from_iq_packet(boards[bi].host, a, packet, after[bi]["sensors"][a]["boot_id"]))
        for bi, b in enumerate(boards):
            for sensor in after[bi]["sensors"]:
                if sensor["applied_mode"] == "iq_tx" and sensor["enabled"] and sensor.get("origin_ns"):
                    states.append(CalibrationState.from_tx_status(b.host, sensor))
        updated = calibration.retime(states)
        for bi, b in enumerate(boards):
            correction = {k: list(v) for k, v in after[bi]["calibration"].items()}
            touched = []
            for state in states:
                if state.direction != "tx" or state.antenna.host != b.host or not updated.covers([state]):
                    continue
                c = updated.correction(state)
                a = state.antenna.index
                phase, delay = float(np.rad2deg(c.phase_rad)), c.delay_s * c.state.sample_rate_hz
                if abs(correction["phase_deg"][a] - phase) > 1e-5 or abs(correction["delay_samples"][a] - delay) > 1e-5:
                    correction["phase_deg"][a], correction["delay_samples"][a] = phase, delay
                    touched.append(a)
            if touched:
                _rpc(b, "iq/tx", {"calibration": correction})
                steering = after[bi]["steering"]
                capture.wait(
                    b,
                    lambda s: all(
                        abs(s["sensors"][a]["delay_samples"] - correction["delay_samples"][a] - steering["delay_samples"][a]) < 1e-3 and abs(s["sensors"][a]["phase_deg"] - correction["phase_deg"][a] - steering["phase_deg"][a]) < 0.02 for a in touched
                    ),
                    timeout,
                )
        # Check for a restart while the TX corrections were being applied.
        final = [_rpc(b, "iq/tx") for b in boards]
        if any((x["boot_id"], x["origin_ns"]) != (y["boot_id"], y["origin_ns"]) for old, new in zip(after, final) for x, y in zip(old["sensors"], new["sensors"])):
            raise RuntimeError("Sensor restarted while transferring calibration")
        with owner._calibration_lock:
            if owner._phase_delay_calibration is not calibration:
                raise RuntimeError("A calibration was invalidated while transferring sample origins")
            owner._phase_delay_calibration = updated
        receiver = owner._receivers.get("iq_rx")
        for group, fit in (receiver._fits.items() if receiver is not None else ()):
            if fit.model is None:
                continue
            epochs = np.zeros((len(boards), 2, 4), np.uint64)
            grid = np.zeros_like(epochs, dtype=np.int64)
            model = fit.model
            for state in states:
                if state.antenna.host not in group.hosts or state.direction != "rx" or not updated.covers([state]) or state.frequency_hz != fit.center_frequency or state.sample_rate_hz != fit.sample_rate:
                    continue
                bi = owner.hosts.index(state.antenna.host)
                pos = (bi, *boards[bi].revision.sensor_index_to_row_col(state.antenna.index))
                c = updated.correction(state)
                model.timing_offsets[pos] = model.reference_path_delays[pos] - c.delay_s
                model.phase_offsets[pos] = -c.phase_rad - 2 * np.pi * state.frequency_hz * model.reference_path_delays[pos]
                epochs[pos], grid[pos] = state.epoch, state.sample_origin_ns
            fit.epoch = epochs.tobytes()
            fit.grid_origin = grid
        return updated
    except Exception:
        owner._forget_calibration(owner.sensors)
        for b in boards:
            try:
                _rpc(b, "iq/tx", {"muted": True})
            except Exception:
                pass
        raise
    finally:
        errors = []
        for bi in changed:
            try:
                boards[bi].iq.set_config({"trigger": configs[bi]["trigger"]})
            except Exception as error:
                errors.append(error)
        try:
            capture.close()
        except Exception as error:
            errors.append(error)
        if errors:
            raise ExceptionGroup("Could not restore capture triggers", errors)
