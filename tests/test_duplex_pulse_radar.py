"""One physical aperture, a measured pilot and host-steered pulse captures."""

import importlib
import threading
from unittest.mock import Mock, patch

import numpy as np
import pytest

from demo_settings import flat_settings
from demos.iq.radar.processing import C, render_maps
from espargos.iq.pulse_radar import PulseScan, RATE, STEP

demo = importlib.import_module("demos.iq.duplex-pulse-radar.main")
positions = np.array([(x, y) for y in (-0.03, 0.03) for x in (-0.09, -0.03, 0.03, 0.09)])


def processor(short=False):
    pilot = np.exp(1j * np.pi * (np.arange(24) - 12) ** 2 / 24)
    return demo.DuplexProcessor(np.fft.fft(pilot, 256), positions, 2442e6, history=40, sample_rate=RATE, blank_samples=56, pulse_period_chunks=STEP, short_windows=short)


@pytest.mark.parametrize("short, chunks", [(False, 1800), (True, 480)])
def test_duplex_clock_and_plot_process(short, chunks):
    p = processor(short)
    assert p.receiver_count == p.path_count == 8
    assert np.array_equal(p.tx_indices, p.rx_indices)
    assert p.dt == pytest.approx(chunks * 256 / RATE)
    assert p.interval_chunks == chunks
    trigger = p.sampling.trigger()
    assert trigger["mode"] == ("batched_accumulate" if short else "accumulate")
    assert trigger.get("profile_period_chunks", trigger.get("interval_chunks")) == chunks
    wave = np.fft.ifft(p.pilots[0])
    iq = np.tile(np.roll(wave, 100), (8, 1))
    correction = np.ones_like(iq)
    for t in range(p.history):
        path = iq * np.exp(-2j * np.pi * 16 * t / p.doppler_bins)
        p.push(p.channels(path, correction), t * chunks)
    rd, ra = render_maps(p.plot_config, p.range_weights, p.capture_window(False))
    r, d = np.unravel_index(rd.argmax(), rd.shape)
    assert r == 200 and p.angles[ra[r].argmax()] == pytest.approx(0)
    assert p.velocities[::-1][d] == pytest.approx(16 * C / (2 * p.frequency * p.dt * p.doppler_bins))


def test_sweep_keeps_beam_directions_separate_across_counter_wrap():
    p = processor()
    rng = np.random.default_rng(42)
    sweep = demo.DuplexSweep(p, 20, 20)
    phase = 2j * np.pi * p.frequency / C
    path = np.exp(phase * positions[:, 0] * np.sin(np.deg2rad(20)))
    scan = PulseScan(Mock(boards=[Mock()]), p.frequency)
    scan.positions = positions
    scan.calibrated = True
    first = 2**32 - p.interval_chunks * 10
    for angle in (-20, 0, 20):
        assert sweep.direction == angle
        with patch("espargos.iq.pulse_radar._rpc") as rpc:
            tx = scan.steer(angle)
            np.testing.assert_allclose(np.exp(1j * np.radians(rpc.call_args.args[2]["steering"]["phase_deg"])), tx)
        gain = np.mean(path * tx)
        echo = gain * path[:, None] * np.roll(np.fft.ifft(p.pilots[0]), 140)
        for t in range(p.history):
            if t == 5:
                continue
            # Each beam estimates noise independently. Supply a common
            # noise floor so the echo itself does not set the reference.
            noise = rng.normal(size=echo.shape) + 1j * rng.normal(size=echo.shape)
            channels = p.channels(echo * np.exp(-2 * phase * 0.8 * t * p.dt) + 0.1 * noise, 1)
            result = sweep.push((first + t * p.interval_chunks) % 2**32, channels, True, True, 0.0)
        assert result is not None and sweep.angle == angle
        first += (p.history + 11) * p.interval_chunks
    assert p.missing == 3
    assert sweep.direction == -20
    reading = sweep.inspect(False, p.ranges[280], 0.8)
    assert reading["angle"] == 20
    assert reading["velocity"] == pytest.approx(0.8, abs=0.03)


def test_settings_match_hardware():
    config = flat_settings(demo.DuplexPulseRadar)
    demo.DuplexPulseRadar.validate_config(config)
    assert config["receiver.sample_rate_hz"] == RATE
    assert config["transmitter.pulse_period_chunks"] == STEP
    assert "receiver.blanking" not in config and "calibration.method" not in config
    with pytest.raises(ValueError, match="range_maximum"):
        demo.DuplexPulseRadar.validate_config({**config, "processing.range_maximum": 20})
    with pytest.raises(ValueError, match="eight windows"):
        demo.DuplexPulseRadar.validate_config({**config, "scan.step": 10, "scan.integration_time": 0.01})


def test_stop_during_calibration_mutes_and_removes_subscription():
    board = Mock()
    pool = Mock(boards=[board])
    stop = threading.Event()
    scan = PulseScan(pool, 2442e6, stop_event=stop)
    board.subscribe.side_effect = lambda *args: (stop.set(), 123)[1]
    with pytest.raises(InterruptedError):
        scan._links()
    pool.stop_transmission.assert_called()
    board.unsubscribe.assert_called_once_with(123)


def test_duplex_window_without_radio():
    import os
    from pathlib import Path
    import subprocess
    import sys

    script = """
import sys
from PyQt6 import QtCore
from main import DuplexPulseRadar
DuplexPulseRadar._work = lambda self, config=None: self.stopping.wait()
app = DuplexPulseRadar(sys.argv)
root = app.engine.rootObjects()[0]
try:
    app._state("Receiving", True, False)
    app.processEvents()
    assert root.property("title") == "Duplex Pulse Radar"
    assert abs(app.blindRange - 209.85) < 0.1
    assert abs(app.windowSeconds - .003072) < 1e-8
    assert app.sweepStep == 20
    assert root.findChild(QtCore.QObject, "rx_gainInput").property("enabled")
    assert not root.findChild(QtCore.QObject, "txCalibrationSelector").property("visible")
    assert root.findChild(QtCore.QObject, "short_windowsSwitch").property("checked")
    app.command("run", 0)
    assert app.commands.get_nowait() == ("run", 0)
finally:
    app.onAboutToQuit()
    root.deleteLater()
    QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
"""
    result = subprocess.run(
        [sys.executable, "-c", script, "-s", "192.168.1.2", "-o", "scan.step=20", "-o", "processing.short_windows=true"],
        cwd=Path(__file__).resolve().parents[1] / "demos/iq/duplex-pulse-radar",
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "QT_QUICK_BACKEND": ""},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "TypeError" not in result.stderr and "ReferenceError" not in result.stderr, result.stderr
