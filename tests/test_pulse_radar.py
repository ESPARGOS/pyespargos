"""Pulse timing, beamforming and compression tests."""

import importlib
import unittest
import numpy as np
from demos.iq.radar import processing as radar

pulse = importlib.import_module("demos.iq.pulse-radar.pulse_processing")
PulseProcessor = pulse.PulseProcessor


class PulseRadarTests(unittest.TestCase):
    def test_gaps_extend_replay_without_stretching_the_sweep(self):
        positions = np.array([(x, y) for y in (-0.03, 0.03) for x in (-0.09, -0.03, 0.03, 0.09)])
        for rate in radar.PULSE_RATES:
            for period in (2, 4):
                p = PulseProcessor(positions, sample_rate=rate, history=8, pulse_period_chunks=period)
                data = p.waveforms[0].synthesize(samples=p.tx_samples)[:: p.sampling.sample_step]
                self.assertEqual(len(data), 256 * period)
                self.assertGreater(abs(data[:24]).max(), 0)
                self.assertFalse(data[24:].any())
                self.assertEqual(p.interval_chunks % period, 0)
                sweep = pulse.AzimuthSweep(p, 10)
                self.assertEqual(sweep.window_samples, p.interval_chunks * 256 * p.sampling.sample_step)
                sweep.start(10 * sweep.window_samples)
                self.assertEqual(sweep.chunk, 10 * p.interval_chunks)

    def test_sweep_uses_the_dac_clock_and_keeps_only_complete_windows(self):
        positions = np.array([(x, y) for y in (-0.03, 0.03) for x in (-0.09, -0.03, 0.03, 0.09)])
        for rate in radar.PULSE_RATES:
            with self.subTest(rate=rate):
                p = PulseProcessor(positions, sample_rate=rate, history=20)
                sweep = pulse.AzimuthSweep(p, 10)
                # The first switch cuts an accumulation in two. The 32-bit
                # counter wraps halfway through the first useful burst.
                first = 3 * 2**32 - p.interval_chunks * 10
                sweep.start(first * p.tx_samples - sweep.window_samples // 4)
                good = np.ones((4, 256), np.complex64)
                bad = good * 1e5

                def feed(t, frame):
                    return sweep.push((first + t * p.interval_chunks) % 2**32, frame, True)

                for t in (-2, -1, 0):
                    self.assertIsNone(feed(t, bad))
                for t in [1, 3, 2, 3, *range(5, 21)]:
                    self.assertIsNone(feed(t, good))
                self.assertIsNone(feed(21, bad))
                self.assertIsNone(feed(22, bad))
                self.assertEqual(sweep.valid.sum(), 19)
                self.assertFalse(sweep.valid[3])
                self.assertLessEqual(abs(sweep.burst).max(), 1)
                self.assertIsNotNone(feed(23, good))
                self.assertEqual(sweep.angle, -60)
                self.assertEqual(p.missing, 1)
                self.assertIsNone(feed(17, bad))
                self.assertEqual(sweep.valid.sum(), 1)
                feed(23 + 3 * 22, good)
                self.assertEqual(sweep.number, 4)
                self.assertIsNone(sweep.angle)
                self.assertEqual(p.missing, 60)

    def test_steered_echo_in_one_board_and_both_kit_sizes(self):
        rng = np.random.default_rng(42)
        for rows, cols, angle in [(2, 4, -30), (4, 6, 20), (4, 8, 40)]:
            with self.subTest(shape=(rows, cols)):
                positions = np.array([(x, y) for y in range(rows) for x in range(cols)], float)
                positions = (positions - positions.mean(axis=0)) * 0.06
                p = PulseProcessor(positions, sample_rate=40e6, history=40, blank_samples=30)
                sweep = pulse.AzimuthSweep(p, 10)
                sweep.start(0)
                # A plane wave arrives earlier at elements towards the source.
                phase = 2j * np.pi * p.frequency / radar.C
                path = np.exp(phase * positions[:, 0] * np.sin(np.deg2rad(angle)))
                chirp = p.waveforms[0].synthesize(samples=p.tx_samples)[:: p.sampling.sample_step]
                echo = path[p.rx_indices, None] * np.roll(chirp, 167)
                for i, azimuth in enumerate(sweep.angles):
                    tx = np.exp(-phase * positions[p.tx_indices, 0] * np.sin(np.deg2rad(azimuth)))
                    gain = np.mean(path[p.tx_indices] * tx)
                    for t in range(1, p.history + 1):
                        sample = i * (p.history + 2) + t
                        velocity = np.exp(-2 * phase * 0.8 * sample * p.dt)
                        noise = rng.normal(size=echo.shape) + 1j * rng.normal(size=echo.shape)
                        channels = p.channels(velocity * gain * echo + 0.1 * noise, 1)
                        sweep.push(sample * p.interval_chunks, channels, True)
                rd, ra = sweep.push((sample + 3) * p.interval_chunks, channels, True)
                r, d = np.unravel_index(rd.argmax(), rd.shape)
                self.assertEqual(r, 167)
                self.assertAlmostEqual(p.velocities[::-1][d], 0.8, delta=0.06)
                self.assertEqual(sweep.angles[np.argmax([m[r, d] for m in sweep.doppler])], angle)
                self.assertEqual(ra[r, round(256 * (1 + np.sin(np.deg2rad(angle))))], ra.max())
                self.assertTrue(np.all(ra[:, ~sweep.sector] < -100))
                reading = sweep.inspect(True, p.ranges[r], angle)
                self.assertEqual(reading["angle"], angle)
                self.assertEqual(reading["level"], rd.max())
                self.assertEqual(reading, sweep.inspect(False, p.ranges[r], p.velocities[::-1][d]))
                self.assertEqual(reading, sweep.inspect(False, p.ranges[r], 0.7, 0.4))
                self.assertEqual(sweep.inspect(True, p.ranges[r], -80), {})
                self.assertEqual(sweep.inspect(False, 0, 0.8), {})
                self.assertEqual(sweep.number, len(sweep.angles))
                sweep.push((sample + 4) * p.interval_chunks, channels, False)
                self.assertTrue(all(m is sweep.empty for m in sweep.doppler))

    def test_high_noise_at_end_of_chunk_does_not_hide_a_weak_echo(self):
        positions = np.array([(x, y) for y in (-0.03, 0.03) for x in (-0.09, -0.03, 0.03, 0.09)])
        p = PulseProcessor(positions, blank_samples=30)
        rd = np.ones((len(p.ranges), p.doppler_bins))
        ra = np.ones((len(p.ranges), len(p.angles)))
        rd[-5:] *= 100
        rd[180, 0] = 50
        rd[200] *= 0.01
        doppler, _ = p.display_maps((rd, ra))
        self.assertAlmostEqual(doppler[-5:].max(), 0)
        self.assertEqual(doppler.max(axis=1).argmax(), 180)
        self.assertAlmostEqual(doppler[200].max(), -20)

    def test_short_pulses_use_the_same_chirp_in_the_plot_worker(self):
        positions = np.array([(x, y) for y in (-0.03, 0.03) for x in (-0.09, -0.03, 0.03, 0.09)])
        for rate in radar.PULSE_RATES:
            for length in range(1, 25):
                with self.subTest(rate=rate, length=length):
                    p = PulseProcessor(positions, sample_rate=rate, history=8, pulse_samples=length, blank_samples=length + 6)
                    tx = p.waveforms[0].synthesize(samples=p.tx_samples)
                    self.assertEqual(np.count_nonzero(tx), length * p.sampling.sample_step)
                    echo = np.roll(tx[:: p.sampling.sample_step], 40)
                    for i in range(8):
                        iq = np.tile(echo * np.exp(2j * np.pi * i / 8), (4, 1))
                        p.push(p.channels(iq, 1), i * p.interval_chunks)
                    rd, _ = p.maps()
                    self.assertEqual(rd.max(axis=1).argmax(), 40)
                    worker = radar.render_maps(p.plot_config, p.range_weights, p.capture_window())
                    np.testing.assert_allclose(worker[0], p.display_maps(p.maps())[0])

    def test_one_chirp_per_chunk_at_each_rx_rate(self):
        positions = np.array([(x, y) for y in (-0.03, 0.03) for x in (-0.09, -0.03, 0.03, 0.09)])
        for rate in radar.PULSE_RATES:
            with self.subTest(rate=rate):
                p = PulseProcessor(positions, sample_rate=rate, blank_samples=30, history=37)
                self.assertEqual(p.tx_samples * rate, radar.RATE * radar.SAMPLES)
                self.assertEqual(p.tx_samples.bit_count(), 1)
                self.assertAlmostEqual(p.ranges[-1], radar.C * radar.SAMPLES / (2 * rate))
                self.assertAlmostEqual(p.blind_range, radar.C * 30 / (2 * rate))
                tx = p.waveforms[0].synthesize(samples=p.tx_samples)
                pulse = tx[:: p.sampling.sample_step]
                self.assertEqual(np.count_nonzero(pulse), radar.PULSE_SAMPLES)
                for i in range(p.history):
                    phase = np.exp(-4j * np.pi * p.frequency * 0.8 * p.dt * i / radar.C)
                    iq = pulse + phase * np.roll(pulse, 200) * 0.001
                    p.push(p.channels(np.tile(iq, (4, 1)), 1), i * p.interval_chunks)
                rd, _ = p.maps()
                r, d = np.unravel_index(rd.argmax(), rd.shape)
                self.assertEqual(r, 200)
                self.assertAlmostEqual(p.velocities[d], 0.8, delta=0.05)
        for rate in (8e6, 4e6):
            with self.assertRaises(ValueError):
                radar.Sampling(rate, pulse=True)

    def test_blanking_follows_each_receiver_across_period_boundary(self):
        positions = np.array([(x, y) for y in (-0.03, 0.03) for x in (-0.09, -0.03, 0.03, 0.09)])
        p = PulseProcessor(positions, blank_samples=30)
        delays = np.array([0, 76, 250, 255])
        correction = np.exp(2j * np.pi * delays[:, None] * np.fft.fftfreq(256))
        raw = np.full((4, 256), 3 + 4j)
        raw[:, :30] = 511 + 511j
        raw = np.stack([np.roll(row, d) for row, d in zip(raw, delays)])
        self.assertEqual(p.listening_peak(raw, correction), 5)
        raw[2, 24] = 400
        self.assertEqual(p.listening_peak(raw, correction), 400)
        pulse = p.waveforms[0].synthesize(samples=256)
        for i in range(p.history):
            # A varying overload during transmission and recovery must
            # disappear without attenuating the much weaker delayed echo.
            phase = np.exp(-4j * np.pi * p.frequency * 0.6 * p.dt * i / radar.C)
            received = 0.001 * phase * np.roll(pulse, 64)
            received += (i % 7) * (0.03 - 0.02j)  # Drifting receiver offset
            received[:30] = (-1) ** i * (1 + 1j)
            channels = p.channels(np.stack([np.roll(received, d) for d in delays]), correction)
            peak = channels @ np.exp(2j * np.pi * 64 * np.fft.fftfreq(256))
            np.testing.assert_allclose(peak, 0.001 * phase, rtol=0.005)
            p.push(channels, i * p.interval_chunks)
        rd, ra = p.maps()
        for power in (rd, ra):
            self.assertFalse(power[p.ranges < p.blind_range].any())
        r, d = np.unravel_index(rd.argmax(), rd.shape)
        self.assertAlmostEqual(p.ranges[r], 64 * radar.C / (2 * radar.RATE))
        self.assertAlmostEqual(p.velocities[d], 0.6, delta=0.04)

    def test_filter_switch_preserves_existing_stationary_echo_and_history(self):
        positions = np.array([(x, y) for y in (-0.03, 0.03) for x in (-0.09, -0.03, 0.03, 0.09)])
        p = PulseProcessor(positions, blank_samples=30)
        pulse = p.waveforms[0].synthesize(samples=256)
        # Present from the first frame, overlapping the following transmission.
        iq = pulse + 0.001 * np.roll(pulse, 245)
        for i in range(p.history):
            p.push(p.channels(np.tile(iq, (4, 1)), 1), i * p.interval_chunks)
        for enabled in (True, False, True):
            window = p.capture_window(zero_doppler_filter=enabled)
            rd, ra = p._window_maps(*window)
            if enabled:
                self.assertLess(rd.max(), 1e-18)
                self.assertLess(ra.max(), 1e-18)
            else:
                r, d = np.unravel_index(rd.argmax(), rd.shape)
                self.assertAlmostEqual(r, 245, delta=1)
                self.assertEqual(p.velocities[d], 0)
                self.assertGreater(rd[r, d], 1e-8)
                self.assertEqual(p.angles[ra[r].argmax()], 0)

    def test_boresight_echo_after_compression(self):
        for rows, cols in [(2, 4), (4, 6), (4, 8)]:
            with self.subTest(rows=rows, cols=cols):
                # Permute board and sensor order. The physical split stays the same.
                grid = np.indices((rows, cols)).reshape(2, -1).T
                positions = ((np.array([cols, rows]) - 1) / 2 - grid[:, ::-1]) * 0.06
                positions = np.random.default_rng(42).permutation(positions)
                p = PulseProcessor(positions, frequency=2385e6, range_maximum=15)
                self.assertTrue(np.all(positions[p.tx_indices, 1] > 0))
                self.assertTrue(np.all(positions[p.rx_indices, 1] < 0))
                pulse = p.waveforms[0].synthesize(samples=256)
                self.assertEqual(np.count_nonzero(pulse), 24)
                self.assertAlmostEqual(p.sampling.unambiguous_range, radar.C * 256 / (2 * radar.RATE))
                # Direct coupling plus a moving echo four samples later.
                for i in range(p.history):
                    phase = -4j * np.pi * p.frequency * 0.6 * p.dt * i / radar.C
                    received = pulse + 0.01 * np.exp(phase) * np.roll(pulse, 4)
                    channels = p.channels(np.tile(received, (p.receiver_count, 1)), 1)
                    p.push(channels, i * p.interval_chunks)
                rd, ra = p.maps()
                r, d = np.unravel_index(rd.argmax(), rd.shape)
                self.assertAlmostEqual(p.ranges[r], 4 * radar.C / (2 * radar.RATE), delta=0.14)
                self.assertAlmostEqual(p.velocities[d], 0.6, delta=0.04)
                self.assertEqual(p.angles[ra[r].argmax()], 0)
                self.assertAlmostEqual(rd[r].max() / ra[r].max(), 1, places=5)


def test_pulse_controls_without_hardware():
    import os
    from pathlib import Path
    import subprocess
    import sys

    script = """
import sys
import time
from PyQt6 import QtCore
from main import PulseRadar

PulseRadar._work = lambda self, config=None: self.stopping.wait()
app = PulseRadar(sys.argv)
root = app.engine.rootObjects()[0]
def drain():
    for _ in range(25):
        app.processEvents()
        time.sleep(.01)
try:
    app._state("Receiving", True, False)
    drain()
    assert app.sampleRateValues == [80, 40, 20, 10]
    assert root.findChild(QtCore.QObject, "pulsePeriodInput").property("currentIndex") == 1
    assert abs(app.blindRange - 112.42) < .02
    switch = root.findChild(QtCore.QObject, "zeroDopplerFilter")
    assert not switch.property("checked")
    assert "Stationary echoes included" in root.findChild(QtCore.QObject, "echoReadout").property("text")
    QtCore.QMetaObject.invokeMethod(switch, "click")
    drain()
    assert app._requested_settings["zero_doppler_filter"]
    assert "Moving echoes only" in root.findChild(QtCore.QObject, "echoReadout").property("text")
    assert app.commands.empty()
    selector = root.findChild(QtCore.QObject, "sampleRateSelector")
    selector.setProperty("currentIndex", 2)
    QtCore.QMetaObject.invokeMethod(selector, "activated", QtCore.Q_ARG(int, 2))
    drain()
    name, cfg = app.commands.get_nowait()
    assert name == "config" and cfg["sample_rate"] == 20
    app._apply_radar_settings(cfg)
    assert abs(app.blindRange - 224.84) < .02
    app._state("Receiving", True, False)
    azimuth = root.findChild(QtCore.QObject, "sweepSelector")
    azimuth.setProperty("currentIndex", 2)
    QtCore.QMetaObject.invokeMethod(azimuth, "activated", QtCore.Q_ARG(int, 2))
    drain()
    name, cfg = app.commands.get_nowait()
    assert name == "config" and cfg["sweep_step"] == 10
    app._apply_radar_settings(cfg)
    app._state("Sweeping", True, False)
    assert abs(app.sweepSeconds - 2.758) < .01
    sector = root.findChild(QtCore.QObject, "sectorSelector")
    assert sector.property("currentIndex") == 2
    sector.setProperty("currentIndex", 0)
    QtCore.QMetaObject.invokeMethod(sector, "activated", QtCore.Q_ARG(int, 0))
    drain()
    name, cfg = app.commands.get_nowait()
    assert name == "config" and cfg["sweep_limit"] == 20
    app._apply_radar_settings(cfg)
    app._state("Sweeping", True, False)
    assert abs(app.sweepSeconds - 1.06) < .01
    for control, value in [("sweepTimeInput", 8), ("pulseSamplesInput", 1), ("blank_samplesInput", 0)]:
        item = root.findChild(QtCore.QObject, control)
        assert item.property("from") <= value
        item.setProperty("value", value)
        QtCore.QMetaObject.invokeMethod(item, "edited")
        drain()
        name, cfg = app.commands.get_nowait()
        assert name == "config"
        app._apply_radar_settings(cfg)
        app._state("Sweeping", True, False)
        assert app._history == 8 and abs(app.sweepSeconds - .28672) < 1e-6
        if control == "pulseSamplesInput":
            assert abs(app.blindRange - 52.46) < .02
        if control == "blank_samplesInput":
            assert app.blindRange == 0
    from types import SimpleNamespace
    from PyQt6.QtTest import QTest
    app._sweep = SimpleNamespace(angle=10, inspect=lambda polar, r, x, width: dict(distance=300., angle=10, velocity=.5, level=23.))
    app.provider.clear()
    drain()
    for name in ("azimuthCursor", "dopplerCursor"):
        item = root.findChild(QtCore.QObject, name)
        pt = item.mapToScene(QtCore.QPointF(item.width()/2, item.height()/2)).toPoint()
        QTest.mouseMove(root, pt)
        drain()
        info = root.findChild(QtCore.QObject, "echoReadout").property("text")
        assert "300.0 m" in info and "0.50 m/s" in info, info
finally:
    app.onAboutToQuit()
    root.deleteLater()
    QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
"""
    result = subprocess.run(
        [sys.executable, "-c", script, "-s", "192.168.1.2", "-o", "app.sample_rate=40", "-o", "app.zero_doppler_filter=false"],
        cwd=Path(__file__).resolve().parents[1] / "demos/iq/pulse-radar",
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "QT_QUICK_BACKEND": ""},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "TypeError" not in result.stderr and "ReferenceError" not in result.stderr, result.stderr
