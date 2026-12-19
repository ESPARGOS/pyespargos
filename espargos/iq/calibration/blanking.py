"""Time the RF switch against a continuous tone on the reference network."""

from contextlib import closing
import math

import numpy as np

from espargos.calibration import BlankingCalibration, Calibration, CalibrationError, Sensor
from espargos.iq import control
from espargos.iq.rx.stream import receive_sample_rate
from .capture import _Captures
from .reference import _map, acquire_grid, reference_session
from .scope import CalibrationScope


def _edges(power, blank_samples):
    """Find both half-power crossings, including a late active edge wrapping into the next cycle."""
    n = len(power)
    p = (np.roll(power, 1) + power + np.roll(power, -1)) / 3
    # The command durations give the approximate occupancy of the two states.
    # Estimate levels from the outer quartiles, ignoring short spikes.
    ordered = np.sort(power)
    low = ordered[blank_samples // 4]
    high = ordered[-1 - (n - blank_samples) // 4]
    threshold = (low + high) / 2
    if not np.isfinite(p).all() or high < max(16, 4 * low) or not p.min() < threshold < p.max():
        raise CalibrationError("Insufficient RF blanking contrast. Check the reference path and lengthen the short interval.")
    # Match the entire isolated interval first, then interpolate the nearest crossing on each side.
    sums = np.cumsum(np.r_[0, p, p])
    start = np.argmin(sums[blank_samples : blank_samples + n] - sums[:n])

    def crossing(target, sign):
        indices = np.flatnonzero((sign * (p - threshold) <= 0) & (sign * (np.roll(p, -1) - threshold) > 0))
        i = indices[np.argmin(abs((indices - target + n / 2) % n - n / 2))]
        return i + (threshold - p[i]) / (p[(i + 1) % n] - p[i])

    # Keep both edges on the same turn of the clock. A crossing just
    # before sample zero otherwise looks like a delay of a whole period.
    isolate = (crossing(start, -1) + n / 2) % n - n / 2
    width = (crossing(start + blank_samples, 1) - isolate) % n
    error = width - blank_samples
    if abs(error) >= min(blank_samples, n - blank_samples):
        raise CalibrationError("Measured RF switch edges are inconsistent with the requested blanking interval.")
    return isolate, isolate + error


def _estimate(frames, rate, samples, blank_samples):
    x = np.array([np.concatenate([p.decode_iq() for p in frame]) for frame in frames])
    indices = np.array([frame[0].source_chunk_index for frame in frames], dtype=np.int64) * 256
    # The reference repeats at constant power. A brief interfering signal
    # can shift both crossings even when it stays below the ADC rails.
    clipped = np.maximum(abs(x.real), abs(x.imag)).max(axis=1) >= 510
    x = x - x.mean(axis=1, keepdims=True)
    power = np.mean(abs(x) ** 2, axis=1)
    clean = ~clipped & (power <= 4 * np.median(power))
    if clean.sum() <= len(frames) // 2:
        raise CalibrationError("Too many clipped or noisy bursts during RF blanking calibration")
    # Align the reference phase across bursts before averaging.
    z = x[clean] * np.exp(-2j * np.pi * 2.5e6 / rate * np.arange(x.shape[1]))
    z *= np.exp(-1j * np.angle(z.mean(axis=1, keepdims=True)))
    indices = indices[clean]
    phase = (indices[:, None] + np.arange(x.shape[1])) % samples
    envelope = np.zeros(samples, complex)
    np.add.at(envelope, phase.ravel(), z.ravel())
    envelope /= np.bincount(phase.ravel(), minlength=samples)
    return _edges(abs(envelope) ** 2, blank_samples)


def measure(owner, sensors, procedure):
    blank_ns, active_ns = procedure.blank_ns, procedure.active_ns
    receiver = owner.iq_rx
    scope = CalibrationScope(receiver, sensors)
    configs = _map(control.get_config, receiver.boards)
    scope.check_sync(configs, scope.roles())
    if any(configs[i].get("capture_path") == "bluetooth" for i in scope.active):
        raise ValueError("RF blanking calibration requires the WiFi IQ capture path")
    rates = {int(receive_sample_rate(configs[i])) for i in scope.active}
    if len(rates) != 1:
        raise ValueError("RF blanking calibration requires the same RX sample rate on all selected boards in a clock group")
    rate = rates.pop()
    samples, rem = divmod((blank_ns + active_ns) * rate, 10**9)
    blank_samples = round(blank_ns * rate / 1e9)
    if rem or min(blank_samples, samples - blank_samples) < 4:
        raise ValueError("Use a whole number of samples per period and at least four samples per interval")
    burst_samples = max(256, 1 << (samples - 1).bit_length())
    # Aim for 160 chunks/s per receiver at every rate. Keep burst starts
    # aligned to whole bursts so the collector can group chunks by index.
    chunks = burst_samples // 256
    interval = chunks * math.ceil(rate / (256 * 160))
    trigger = dict(mode="interval", burst_chunks=chunks, interval_chunks=min(8192, interval), offset_chunks=0)
    schedules = {}
    for i, a in scope.pairs:
        sensor = Sensor(receiver.boards[i].host, a)
        blank, active = procedure._durations(sensor)
        schedules[i, a] = dict(blank_ns=blank, active_ns=active, offset_ns=0)
    with reference_session(receiver, scope=scope) as (center, _):
        if not scope.has_grid(configs):
            acquire_grid(receiver, center, scope=scope)
        control.set_reference(receiver.master_board, "cw", center + 2500000, backoff_qdb=50)

        def configure(i):
            rows = [dict(antid=a, blanking=schedules[i, a]) for a in scope.ids[i]]
            return control.set_config_and_wait(receiver.boards[i], dict(receivers=rows, adc_decimation=configs[i]["adc_decimation"], trigger=trigger))

        def estimate(i, a, frames):
            sensor = Sensor(receiver.boards[i].host, a)
            schedule = schedules[i, a]
            duration = round(schedule["blank_ns"] * rate / 1e9)
            try:
                isolate, activate = _estimate(frames, rate, samples, duration)
            except CalibrationError as error:
                raise CalibrationError(f"{sensor.host}/{a}: {error}") from error
            return BlankingCalibration(sensor, rate, schedule["blank_ns"], schedule["active_ns"], float(isolate / rate), float(activate / rate))

        with closing(_Captures(receiver.boards)) as capture:
            generations = dict(zip(scope.active, _map(configure, scope.active)))
            expected = {8 * i + a: generations[i] for i, a in scope.pairs}

            def measure_edges():
                frames = capture.collect(expected.keys(), burst_samples, 12, 5, generations=expected)
                return tuple(estimate(i, a, frames[8 * i + a]) for i, a in scope.pairs)

            try:
                records = measure_edges()
            except CalibrationError:
                # The reference can briefly disappear on one receiver.
                # Collect fresh bursts before restoring the original settings.
                records = measure_edges()
    return owner._publish_calibration(Calibration(blanking=records))
