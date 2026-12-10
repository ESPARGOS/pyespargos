"""Common entry point for controller-monitor and sensor-reciprocity calibration."""

import numpy as np
from espargos.calibration import Sensor, SensorCorrection, Calibration, CalibrationGroup, CalibrationState
from espargos.iq.rx.stream import receive_sample_rate
from .reference import _map
from espargos.iq.tx.control import _rpc
from espargos.iq import control as iq_control


def snapshot(pool, tx_result=None, method="rx", scope=None):
    """Bind measured corrections to the restored, currently running sensors."""
    from .scope import CalibrationScope

    scope = scope or CalibrationScope(pool)
    configs = _map(lambda b: iq_control.get_config(b), pool.boards)
    states = _map(lambda b: _rpc(b, "iq/tx"), pool.boards)
    rx, tx, paths = [], [], {}
    if tx_result is not None:
        selected = {(bi, a) for bi, c in enumerate(configs) for a, mode in enumerate(c["modes"]) if mode == "iq_tx" and a in scope.ids[bi]}
        if selected != set(tx_result["_tx_states"]):
            raise RuntimeError("Sensor roles changed while publishing calibration")
    fit = pool._fit()
    model = fit.model
    epochs = None if fit.epoch is None else np.frombuffer(fit.epoch, np.uint64).reshape((len(pool.boards), 2, 4))
    for bi, board in enumerate(pool.boards):
        for a, mode in enumerate(configs[bi]["modes"]):
            antenna = Sensor(board.host, a)
            if antenna not in scope.sensors:
                continue
            sensor = states[bi]["sensors"][a]
            pos = (bi, *board.revision.sensor_index_to_row_col(a))
            if mode == "iq_rx" and model is not None and epochs is not None:
                center = configs[bi]["receivers"][a]["rf_freq_hz"]
                rate = receive_sample_rate(configs[bi])
                if center != model.phase_reference_frequency or rate != fit.sample_rate:
                    continue
                origin = None if fit.grid_origin is None else int(fit.grid_origin[pos])
                state = CalibrationState(antenna, "iq_rx", center, rate, sensor["boot_id"], int(epochs[pos]), sample_origin_ns=origin, valid_from_generation=configs[bi].get("config_generation"))
                phase = -model.phase_offsets[pos] - 2 * np.pi * center * model.reference_path_delays[pos]
                delay = model.reference_path_delays[pos] - model.timing_offsets[pos]
                rx.append(SensorCorrection(state, float(phase), float(delay)))
                paths[antenna] = float(model.reference_path_delays[pos])
            elif mode == "iq_tx" and tx_result is not None:
                if not sensor.get("origin_ns") or not sensor["enabled"]:
                    raise RuntimeError(f"{antenna}: transmitter has no replay timestamp")
                if (sensor["boot_id"], sensor["epoch"]) != tx_result["_tx_states"][bi, a] or sensor["frequency_hz"] != tx_result["_center_hz"]:
                    raise RuntimeError(f"{antenna}: configuration changed while publishing calibration")
                state = CalibrationState.from_tx_status(board.host, sensor)
                correction = tx_result["calibration"][bi]
                tx.append(SensorCorrection(state, np.deg2rad(correction["phase_deg"][a]), correction["delay_samples"][a] / state.sample_rate_hz))
    clock = pool._owner._selected_clock(scope.sensors)
    groups = []
    if rx:
        groups.append(CalibrationGroup(tuple(rx), clock_group=clock, method="iq-reference", reference_path_s=paths))
    if tx:
        groups.append(CalibrationGroup(tuple(tx), clock_group=clock, method=f"iq-{method}"))
    groups = tuple(groups)
    diagnostics = {k: v for k, v in (tx_result or {}).items() if k != "calibration" and not k.startswith("_")}
    result = Calibration(groups, {"method": method, **diagnostics})
    return result


def calibrate(pool, *, method="monitor", path="reference", scope=None, **kwargs):
    """Calibrate current IQ TX sensors, preserving waveforms and receiver roles.

    ``monitor`` needs a bidirectional RF path back to the master controller.
    ``reciprocity`` measures two-way sensor links. ``path`` can be ``reference``
    (default), ``antenna_l`` or ``antenna_r``. Both methods require a shared
    reference clock and forward RX reference. Each run uses one frequency.
    Returns a scoped :class:`Calibration`. Corrections are already applied.
    """
    if method not in ("monitor", "reciprocity"):
        raise ValueError("method must be monitor or reciprocity")
    if path not in ("reference", "antenna_l", "antenna_r") or method == "monitor" and path != "reference":
        raise ValueError("Monitor calibration requires reference; reciprocity also supports antenna_l/antenna_r")
    if method == "monitor":
        from .monitor import calibrate as run

        result = run(pool, scope=scope, **kwargs)
    else:
        from .reciprocity import calibrate as run

        result = run(pool, pilot_output=path, scope=scope, **kwargs)
    try:
        result["path"] = path
        return snapshot(pool, result, method, scope)
    except Exception:
        # A result without verified hardware scope must never leave TX active.
        _map(lambda b: _rpc(b, "iq/tx", {"muted": True}), pool.boards if scope is None else [pool.boards[bi] for bi in scope.active])
        raise


def check_options(options):
    method, path = options["iq_tx"]["method"], options["iq_tx"]["path"]
    if method not in ("monitor", "reciprocity") or path not in ("reference", "antenna_l", "antenna_r"):
        raise ValueError("Unknown TX calibration method or signal path")
    if method == "monitor" and path != "reference":
        raise ValueError("Monitor calibration requires the reference path")


def plan(context, sensors):
    """Validate an IQ RX/TX measurement of ``sensors`` and return the function that performs it."""
    from .scope import CalibrationScope

    owner, roles = context.pool, context.roles
    method, path = context.options["iq_tx"]["method"], context.options["iq_tx"]["path"]
    selected = set(sensors)
    tx_states = [_rpc(b, "iq/tx") for b in owner.boards]
    configs = [iq_control.get_config(b) for b in owner.boards]
    keys, rates = [], set()
    for bi, (board, config) in enumerate(zip(owner.boards, configs)):
        if "iq_tx" in config["modes"] and any(a.host == board.host for a in selected) and any(s.get("stream_session") or s.get("steer_active_beams") for s in tx_states[bi]["sensors"]):
            raise RuntimeError(f"{board.host}: close the TX stream writer and stop any steering sweep before calibrating")
        for a in range(8):
            sensor = Sensor(board.host, a)
            if sensor in selected:
                direction = "tx" if roles[sensor] == "iq_tx" else "rx"
                frequency = tx_states[bi]["sensors"][a]["frequency_hz"] if direction == "tx" else config["receivers"][a]["rf_freq_hz"]
                keys.append((sensor, direction, frequency))
                if direction == "rx":
                    rates.add(receive_sample_rate(config))
    # The measurement re-locks its sensors, so it cannot extend a group it only partly covers.
    owner.calibrations.snapshot._check_replacement(keys)
    transmitters = [a for a in sensors if roles[a] == "iq_tx"]
    if transmitters and method == "reciprocity" and len(transmitters) < 2:
        raise ValueError("Reciprocity calibration requires at least two selected IQ transmitters")
    centers = {frequency for _, _, frequency in keys}
    if len(centers) != 1 or len(rates) > 1:
        raise ValueError("Selected IQ sensors require one frequency and RX sample rate")

    def measure():
        receiver = owner.iq_rx
        scope = CalibrationScope(receiver, selected)
        scope.check_sync(configs)
        cables = owner.reference_cables
        try:
            if transmitters:
                measured = calibrate(receiver, method=method, path=path, scope=scope, **cables)
            else:
                receiver._sync(center_hz=next(iter(centers)), scope=scope, publish=False, **cables)
                measured = snapshot(receiver, scope=scope)
        except Exception:
            owner._forget_calibration(selected)
            raise
        measured = owner._publish_calibration(measured)
        wifi = owner.open_endpoint("wifi")
        if wifi is not None:
            wifi.invalidate_calibration(sensors=selected)
        return measured

    return measure
