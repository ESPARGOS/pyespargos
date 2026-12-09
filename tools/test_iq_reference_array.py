#!/usr/bin/env python3
"""Repeated real-array broadband sync/calibration and settings-restoration test.

Run with the checkout on PYTHONPATH, or directly from tools/. Requires matching controller and sensor firmware. Saves timings and failures as JSON.
"""

import argparse
import json
from pathlib import Path
import sys
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import espargos
from espargos.iq.calibration import reference as iq_reference
from espargos.iq.rx.packet import DECIM_TO_FS
from espargos.sensor_calibration import compute_reference_path_delays


def verify_tones(pool):
    """Independent CW checks of the broadband result after settings restore.

    Measure the actual carrier frequency rather than assuming the requested
    transmitter setting is exact.
    """
    receiver = pool.iq_rx
    board = pool.boards[0]
    group = pool.calibrations.select(mode="iq_rx").groups[0]
    fs = group.states[0].sample_rate_hz
    center = group.frequency_hz
    row, col = board.revision.sensor_index_to_row_col(0)
    ref = row * 4 + col
    # Corrections refer to the antenna ports. The tone arrives over the reference path, so add its delays back.
    paths = compute_reference_path_delays(pool.boards, pool.reference_cables["cable_lengths"], pool.reference_cables["cable_velocity_factors"]).reshape(-1)
    phase, delay = np.full(8, np.nan), np.full(8, np.nan)
    for correction in group.corrections:
        row, col = board.revision.sensor_index_to_row_col(correction.state.sensor.index)
        phase[row * 4 + col], delay[row * 4 + col] = correction.phase_rad, correction.delay_s
    settings = pool.configuration()
    errors = []
    try:
        pool.configure(gain_mode="manual", rx_gain=40, feed="reference", trigger={"mode": "interval", "interval_chunks": max(128, 2 ** round(np.log2(fs / 256 / 100))), "burst_chunks": 4})
        for offset in (-min(fs * 0.15, 12e6), min(fs * 0.30, 12e6)):
            pool.reference.configure("tone", frequency_hz=center + offset, backoff_db=12.5)
            clusters = iq_reference.collect(receiver, count=24)
            if not all(receiver.reference_id(c) is not None for c in clusters):
                raise AssertionError("Calibration was invalidated by settings restoration")
            x = np.stack([c.iq.reshape(-1, 256) for c in clusters])
            x -= x.mean(axis=-1, keepdims=True)
            carrier = np.angle(np.sum(x[:, ref, 1:] * np.conj(x[:, ref, :-1]), axis=-1)) * fs / (2 * np.pi)
            cross = np.mean(x * np.conj(x[:, ref : ref + 1]), axis=-1)
            measured = np.angle(cross)
            predicted = -phase + 2 * np.pi * carrier[:, None] * delay - 2 * np.pi * (center + carrier[:, None]) * paths
            predicted -= predicted[:, ref : ref + 1]
            residual = np.angle(np.exp(1j * (measured - predicted)))
            errors.append(float(np.nanmax(np.abs(np.mean(residual, axis=0)))))
        if max(errors) > 0.15:
            raise AssertionError(f"Independent CW phase residual {max(errors):.3f} rad")
        return errors
    finally:
        pool.reference.configure("off")
        pool.configure(**{key: settings[key] for key in ("gain_mode", "rx_gain", "feed", "trigger")})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host")
    parser.add_argument("--cycles", type=int, default=20)
    parser.add_argument("--frequencies-mhz", type=float, nargs="+", help="Sweep receiver/calibration center frequencies (defaults to current setting)")
    parser.add_argument("--decimations", type=int, nargs="+", default=[1, 2, 4, 6, 8, 10])
    parser.add_argument("--transport", choices=["websocket", "udp"], default="websocket")
    parser.add_argument("--output", default="/tmp/iq-reference-results.json")
    parser.add_argument("--verify-tones", action="store_true")
    parser.add_argument("--gain-mode", choices=["manual", "auto"], default="manual")
    parser.add_argument("--gain-index", type=int, default=40)
    parser.add_argument("--trigger-mode", choices=["interval", "accumulate", "signal"], default="interval")
    args = parser.parse_args()
    pool = espargos.Pool(args.host).open(transports=[args.transport])
    board = pool.boards[0]
    pool.start_processing()
    saved = board.iq.get_config()
    controller_mode = board.control.get_json("get_controller_mode")
    reference = pool.reference.configuration()["details"]
    monitor = board.control.get_json("get_iq_monitor")
    results = []
    try:
        board.control.post_json("set_controller_mode", {"mode": "iq"})
        if monitor["enabled"]:
            board.control.post_json("set_iq_monitor", {"enabled": False})
        pool.reference.configure("off")
        for frequency in args.frequencies_mhz or [saved["receivers"][0]["rf_freq_hz"] / 1e6]:
            pool.configure(mode="iq_rx", capture_path="wifi", trigger={"mode": "interval"}, frequency_hz=round(frequency * 1e6))
            for decimation in args.decimations:
                pool.configure(mode="iq_rx", sample_rate_hz=DECIM_TO_FS[decimation], gain_mode=args.gain_mode, rx_gain=args.gain_index, feed="antenna_r")
                pool.configure(trigger={"mode": args.trigger_mode})
                expected = board.iq.get_config()
                for cycle in range(args.cycles):
                    result = {"frequency_mhz": frequency, "decimation": decimation, "cycle": cycle}
                    try:
                        start = time.monotonic()
                        pool.calibrate()
                        result["sync_seconds"] = time.monotonic() - start
                        actual = board.iq.get_config()
                        for key in ("receivers", "rf_switch", "adc_decimation", "trigger"):
                            if expected[key] != actual[key]:
                                raise AssertionError(f"{key} was not restored")
                        if args.verify_tones:
                            result["tone_residual_radians"] = verify_tones(pool)
                        result["ok"] = True
                    except Exception as error:
                        result.update(ok=False, error=str(error))
                    results.append(result)
                    Path(args.output).write_text(json.dumps(results, indent=2) + "\n")
                    print(json.dumps(result), flush=True)
    finally:
        try:
            pool.reference.configure("off")
            board.iq.set_config_and_wait({key: saved[key] for key in ("modes", "receivers", "rf_switch", "capture_path", "adc_decimation", "trigger")})
            if reference["mode"] != "off":
                board.control.post_json("set_iq_reference", {k: reference[k] for k in ("mode", "freq_khz", "backoff_qdb", "cw_tuning") if k in reference})
                if reference.get("gate_open") is False:
                    board.control.command("gate_iq_reference", {"open": False})
            if monitor["enabled"]:
                board.control.post_json("set_iq_monitor", {"enabled": True})
            if controller_mode["mode"] != "iq":
                board.control.post_json("set_controller_mode", controller_mode)
        finally:
            pool.close()
    if not all(result["ok"] for result in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
