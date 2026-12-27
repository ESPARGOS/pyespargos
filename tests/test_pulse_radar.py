"""Pulse timing, beamforming and compression tests."""

import importlib
import unittest
from unittest.mock import Mock, call
import numpy as np
from demos.common.settings import Schema, SettingsError, nested
from demos.iq.radar import processing as radar
from demo_settings import flat_settings

pulse = importlib.import_module("demos.iq.pulse-radar.pulse_processing")
PulseProcessor = pulse.PulseProcessor
SINGLE_BOARD = np.array([(x, y) for y in (-0.03, 0.03) for x in (-0.09, -0.03, 0.03, 0.09)])


def first_pulse(processor):
    """First pulse period of the replay buffer, which can hold two."""
    return processor.waveforms[0].synthesize(samples=processor.replay_samples)[: processor.tx_samples]


class PulseRadarTests(unittest.TestCase):
    def test_pulse_gain_applied_after_calibration_and_released_on_pause(self):
        app = importlib.import_module("demos.iq.pulse-radar.main").RadarApplication
        radar = Mock(pulse=True, _settings={"transmitter.gain_a": 6, "transmitter.gain_b": 5, "receiver.gain_mode": "manual"})
        radar._apply_tx_gain = lambda active: app._apply_tx_gain(radar, active)
        app._set_running(radar, True)
        app._set_running(radar, False)
        radar.assert_has_calls(
            [
                call._use_calibration(radar._pool.calibrations.snapshot),
                call._transmitters.start_transmission(),
                call._transmitters.configure(rf_gain={"a": 6, "b": 5}),
            ]
        )
        radar._transmitters.assert_has_calls([call.stop_transmission(), call.configure(rf_gain={"a": 0, "b": 0})])

    def test_outdated_sensors_stop_the_radar_instead_of_hiding_echoes(self):
        app = importlib.import_module("demos.iq.pulse-radar.main").PulseRadar

        def run(*windows):
            def subscribe(capture):
                for counts, alternating in windows:
                    capture(Mock(counts=np.array(counts), alternating=np.array(alternating)))
                return subscription

            subscription = Mock()
            radar_app = Mock(_index=np.arange(2))
            radar_app.stopping.is_set.return_value = False
            radar_app._pool.iq_rx.measurements = {"accumulate": Mock(subscribe=subscribe)}
            try:
                app._require_alternating_sums(radar_app, "accumulate", timeout=0.01)
            finally:
                subscription.close.assert_called_once()

        # A window from before the change can still arrive first.
        run(([64, 64], [False, False]), ([64, 64], [True, True]))
        for windows in ([([64, 64], [False, False])], [([64, 64], [True, False])]):
            with self.assertRaisesRegex(RuntimeError, "Update the sensor firmware"):
                run(*windows)
        # Other checks report missing captures.
        run(([64, 0], [True, False]))

    def test_rx_isolates_before_tx_connects(self):
        from espargos import Sensor

        app = importlib.import_module("demos.iq.pulse-radar.main").PulseRadar
        tx, rx = Sensor("panel", 4), Sensor("panel", 0)
        radar = Mock(_settings=flat_settings(app), _tx_antennas=[tx])
        radar._pool.boards = [Mock(api_version=(6, 5))]
        radar._pool.sensors = [rx, tx]
        radar._processor = PulseProcessor(SINGLE_BOARD, sample_rate=40e6, pulse_period_chunks=2)
        radar._rx_antennas = [rx]
        app._prepare_blanking(radar)
        radar._pool.calibrate.assert_called_once()
        procedure = radar._pool.calibrate.call_args.args[0]
        assert procedure._durations(tx) == (11400, 1400)
        assert procedure._durations(rx) == (1400, 11400)
        app._apply_blanking(radar, 0)
        tx_call, rx_call = radar._timings.blanking_timing.return_value.schedule.call_args_list
        radar._pool.configure.assert_called_once()
        assert set(radar._pool.configure.call_args.kwargs["blanking"]) == {rx, tx}
        assert tx_call.kwargs["offset_ns"] == 600
        assert tx_call.kwargs["blank_ns"] + tx_call.kwargs["active_ns"] == 12800
        assert rx_call.kwargs["offset_ns"] < tx_call.kwargs["offset_ns"] - tx_call.kwargs["active_ns"] < 0
        assert rx_call.kwargs["offset_ns"] + procedure.blank_ns == 750

        # At 80 MSa/s an odd pulse ends halfway between switch ticks.
        # Keep that half tick until the measured switch delay is subtracted.
        radar._processor = PulseProcessor(SINGLE_BOARD, sample_rate=80e6, pulse_samples=9, pulse_period_chunks=1)
        app._apply_blanking(radar, 0)
        tx_call = radar._timings.blanking_timing.return_value.schedule.call_args_list[-2]
        assert tx_call == call(offset_ns=112.5, blank_ns=2587.5, active_ns=612.5)

    def test_next_switch_transition_is_outside_the_listening_window(self):
        app = importlib.import_module("demos.iq.pulse-radar.main").PulseRadar
        for rate in radar.PULSE_RATES:
            cfg = flat_settings(app, {"transmitter.pulse_period_chunks": 1, "receiver.sample_rate_hz": rate})
            stop = PulseProcessor.sampling_for(cfg).listen_stop
            assert stop < 256
            assert PulseProcessor.sampling_for({**cfg, "transmitter.pulse_period_chunks": 2}).listen_stop == 256
            assert PulseProcessor.sampling_for({**cfg, "receiver.blank_samples": 0}).listen_stop == 256
            assert PulseProcessor.sampling_for({**cfg, "receiver.blanking": False, "transmitter.blanking": False}).listen_stop == 256
            p = PulseProcessor(SINGLE_BOARD, sample_rate=rate, blank_samples=40, listen_stop=stop, history=8)
            delays = np.array([0, 39, 200, 255])
            correction = np.exp(2j * np.pi * delays[:, None] * np.fft.fftfreq(256))
            raw = np.ones(256, complex)
            raw[stop:] = 511j
            iq = np.stack([np.roll(raw, d) for d in delays])
            assert p.listening_peak(iq, correction) == 1
            assert not p.channels(iq, correction).any()
            assert p.ranges[-1] == PulseProcessor.sampling_for(cfg).range_maximum
            assert radar._plot_processor(*p.plot_config).sampling.listen_stop == stop

    def test_gain_check_rejects_stale_frames_and_stops_on_overload(self):
        app = importlib.import_module("demos.iq.pulse-radar.main").PulseRadar
        radar = Mock(SATURATION_DBFS=app.SATURATION_DBFS, GAIN_OVERLOAD_FRACTION=app.GAIN_OVERLOAD_FRACTION, _index=slice(None), _epochs=[1], _generations=[2])
        radar.stopping.is_set.return_value = False
        radar._processor.listening_peak.side_effect = lambda iq, _: abs(iq).max()
        subscription = Mock()

        def subscribe(capture):
            for generation, value in [(1, 700), (2, np.nan), (2, 100)] + [(2, 511)] * 7:
                capture(Mock(fire_time_ns=np.array([1]), config_generation=np.array([generation]), iq=np.array([value])))
            return subscription

        radar._pool.iq_rx.measurements = {"interval": Mock(subscribe=subscribe)}
        self.assertAlmostEqual(app._raw_listening_peak(radar, 64, 0), 20 * np.log10(511 / 512))
        subscription.close.assert_called_once()

    def test_gain_ignores_rare_bursts_but_not_repeated_leakage(self):
        app = importlib.import_module("demos.iq.pulse-radar.main").PulseRadar
        for bursts, expected in ((6, 100), (7, 700)):
            radar = Mock(SATURATION_DBFS=app.SATURATION_DBFS, GAIN_OVERLOAD_FRACTION=app.GAIN_OVERLOAD_FRACTION, _index=slice(None), _epochs=[1], _generations=[2])
            radar.stopping.is_set.return_value = False
            radar._processor.listening_peak.side_effect = lambda iq, _: abs(iq).max()

            def subscribe(capture):
                for value in [700] * bursts + [100] * (64 - bursts):
                    capture(Mock(fire_time_ns=np.array([1]), config_generation=np.array([2]), iq=np.array([value])))
                return Mock()

            radar._pool.iq_rx.measurements = {"interval": Mock(subscribe=subscribe)}
            self.assertAlmostEqual(app._raw_listening_peak(radar, 64, 0), 20 * np.log10(expected / 512))

        # Receiver noise sets the floor long before the gain runs out.
        radar = Mock(GAIN_TARGET_DBFS=app.GAIN_TARGET_DBFS, SATURATION_DBFS=app.SATURATION_DBFS, MAX_AUTOMATIC_GAIN=app.MAX_AUTOMATIC_GAIN, _rx_gain=50)
        radar._sampling = Mock(sample_step=2)
        radar._set_gain.side_effect = lambda value: setattr(radar, "_rx_gain", value)
        radar._raw_listening_peak.side_effect = [-25, -15]
        app._tune_gain(radar)
        self.assertEqual(radar._rx_gain, app.MAX_AUTOMATIC_GAIN)

    def test_gain_check_restores_accumulation_even_on_timeout(self):
        app = importlib.import_module("demos.iq.pulse-radar.main").PulseRadar
        radar = Mock(GAIN_TARGET_DBFS=app.GAIN_TARGET_DBFS, SATURATION_DBFS=app.SATURATION_DBFS, MAX_AUTOMATIC_GAIN=app.MAX_AUTOMATIC_GAIN, _rx_gain=50)
        radar._sampling = Mock(sample_step=8)
        radar._accumulation_trigger = dict(mode="accumulate", vector_chunks=1, vector_period_chunks=4, vector_offset_chunks=0, interval_chunks=512)
        radar._set_gain.side_effect = lambda value: setattr(radar, "_rx_gain", value)
        radar._raw_listening_peak.side_effect = [1.0, -5.6, -1.5, -2.5]
        app._tune_gain(radar)
        assert radar._receivers.configure.call_args_list[0].kwargs["trigger"]["interval_chunks"] == 256
        self.assertEqual(radar._rx_gain, 46)
        self.assertTrue(radar._capturing)
        radar._receivers.configure.assert_called_with(trigger=radar._accumulation_trigger)

        radar._raw_listening_peak.side_effect = RuntimeError("timeout")
        with self.assertRaisesRegex(RuntimeError, "timeout"):
            app._tune_gain(radar)
        radar._receivers.configure.assert_called_with(trigger=radar._accumulation_trigger)
        self.assertFalse(radar._capturing)

    def test_chirp_sweeps_the_full_rx_band(self):
        for rate in radar.PULSE_RATES:
            with self.subTest(rate=rate):
                p = PulseProcessor(SINGLE_BOARD, sample_rate=rate, history=8)
                length = p.pulse_samples * p.sampling.sample_step
                chirp = first_pulse(p)[:length]
                # Phase differences measure frequency halfway between samples.
                hz = np.angle(chirp[1:] * chirp[:-1].conj()) * radar.RATE / (2 * np.pi)
                np.testing.assert_allclose(abs(chirp), 1, atol=0.01)
                self.assertTrue(np.all(np.diff(hz) > -0.01 * rate))
                np.testing.assert_allclose(hz[1:], -hz[:0:-1], atol=0.01 * rate)
                self.assertLess(hz[-1], rate / 2)
                self.assertGreater(hz[-1], 0.3 * rate)

    def test_range_sidelobes_stay_below_minus_20_db(self):
        for length in (24, 64):
            p = PulseProcessor(SINGLE_BOARD, sample_rate=40e6, history=8, pulse_samples=length)
            response = abs(np.fft.ifft(np.pad(np.fft.fftshift(abs(p.pilots[0]) ** 2), 15 * 128)))
            falling = np.flatnonzero(np.diff(response[:2048]) > 0)[0]
            self.assertLess(20 * np.log10(response[falling:2048].max() / response[0]), -20)

    def test_gaps_extend_replay_without_stretching_the_sweep(self):
        for rate in radar.PULSE_RATES:
            for period in (2,) if rate == 10e6 else (2, 4):
                p = PulseProcessor(SINGLE_BOARD, sample_rate=rate, history=8, pulse_period_chunks=period)
                data = first_pulse(p)[:: p.sampling.sample_step]
                self.assertEqual(len(data), 256 * period)
                self.assertGreater(abs(data[:24]).max(), 0)
                self.assertFalse(data[24:].any())
                self.assertEqual(p.interval_chunks % period, 0)
                sweep = pulse.AzimuthSweep(p, 10)
                self.assertEqual(sweep.window_samples, p.interval_chunks * 256 * p.sampling.sample_step)
                sweep.start(10 * sweep.window_samples)
                self.assertEqual(sweep.chunk, 10 * p.interval_chunks)

    def test_sweep_uses_the_dac_clock_and_keeps_only_complete_windows(self):
        for rate in radar.PULSE_RATES:
            with self.subTest(rate=rate):
                p = PulseProcessor(SINGLE_BOARD, sample_rate=rate, history=20)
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
                chirp = first_pulse(p)[:: p.sampling.sample_step]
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
                self.assertEqual(r, 2 * 167)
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
        p = PulseProcessor(SINGLE_BOARD, blank_samples=30)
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
        for rate in radar.PULSE_RATES:
            for length in range(1, 25):
                with self.subTest(rate=rate, length=length):
                    p = PulseProcessor(SINGLE_BOARD, sample_rate=rate, history=8, pulse_samples=length, blank_samples=length + 6)
                    tx = first_pulse(p)
                    self.assertEqual(np.count_nonzero(tx), length * p.sampling.sample_step)
                    echo = np.roll(tx[:: p.sampling.sample_step], 40)
                    for i in range(8):
                        iq = np.tile(echo * np.exp(2j * np.pi * i / 8), (4, 1))
                        p.push(p.channels(iq, 1), i * p.interval_chunks)
                    rd, _ = p.maps()
                    self.assertEqual(rd.max(axis=1).argmax(), 2 * 40)
                    worker = radar.render_maps(p.plot_config, p.range_weights, p.capture_window())
                    np.testing.assert_allclose(worker[0], p.display_maps(p.maps())[0])

    def test_one_chirp_per_chunk_at_each_rx_rate(self):
        for rate in radar.PULSE_RATES:
            with self.subTest(rate=rate):
                p = PulseProcessor(SINGLE_BOARD, sample_rate=rate, blank_samples=30, history=37)
                self.assertEqual(p.tx_samples * rate, radar.RATE * radar.SAMPLES)
                self.assertEqual(p.tx_samples.bit_count(), 1)
                self.assertAlmostEqual(p.ranges[-1], radar.C * radar.SAMPLES / (2 * rate))
                self.assertAlmostEqual(p.blind_range, radar.C * 30 / (2 * rate))
                tx = first_pulse(p)
                pulse = tx[:: p.sampling.sample_step]
                self.assertEqual(np.count_nonzero(pulse), radar.PULSE_SAMPLES)
                for i in range(p.history):
                    phase = np.exp(-4j * np.pi * p.frequency * 0.8 * p.dt * i / radar.C)
                    iq = pulse + phase * np.roll(pulse, 200) * 0.001
                    p.push(p.channels(np.tile(iq, (4, 1)), 1), i * p.interval_chunks)
                rd, _ = p.maps()
                r, d = np.unravel_index(rd.argmax(), rd.shape)
                self.assertEqual(r, 2 * 200)
                self.assertAlmostEqual(p.velocities[d], 0.8, delta=0.05)
        for rate in (8e6, 4e6):
            with self.assertRaises(ValueError):
                radar.Sampling(rate, pulse=True)

    def test_blanking_follows_each_receiver_across_period_boundary(self):
        p = PulseProcessor(SINGLE_BOARD, blank_samples=30)
        delays = np.array([0, 76, 250, 255])
        correction = np.exp(2j * np.pi * delays[:, None] * np.fft.fftfreq(256))
        raw = np.full((4, 256), 3 + 4j)
        raw[:, :30] = 511 + 511j
        raw = np.stack([np.roll(row, d) for row, d in zip(raw, delays)])
        self.assertEqual(p.listening_peak(raw, correction), 5)
        raw[2, 24] = 400
        self.assertEqual(p.listening_peak(raw, correction), 400)
        pulse = first_pulse(p)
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

    def test_guard_samples_do_not_wrap_into_the_measured_range(self):
        delays = np.array([0, 1, -2, 4])
        correction = np.exp(2j * np.pi * delays[:, None] * np.fft.fftfreq(256))
        for period in (2, 4):
            p = PulseProcessor(SINGLE_BOARD, pulse_period_chunks=period, blank_samples=30)
            raw = np.zeros((4, 256), complex)
            raw[1, 0] = raw[2, -2] = raw[3, :4] = 511
            self.assertEqual(p.listening_peak(raw, correction), 0)
            self.assertFalse(p.channels(raw, correction).any())
            raw[0, -1] = 1
            self.assertEqual(p.listening_peak(raw, correction), 1)

    def test_short_listening_interval_removes_only_dc(self):
        p = PulseProcessor(SINGLE_BOARD, blank_samples=231, pulse_period_chunks=2)
        delays = np.array([0, 1, -2, 26])
        correction = np.exp(2j * np.pi * delays[:, None] * np.fft.fftfreq(256))
        raw = np.full((4, 256), 3 + 4j)
        # A late receiver may have no usable samples after blanking.
        with np.errstate(all="raise"):
            self.assertFalse(p.channels(raw, correction).any())
            raw[0, 240] += 1
            self.assertTrue(p.channels(raw, correction)[0].any())

    def test_periodic_interference_does_not_mask_a_stationary_echo(self):
        delays = np.array([0, 3, 199, 255])
        correction = np.exp(2j * np.pi * delays[:, None] * np.fft.fftfreq(256))
        for rate in radar.PULSE_RATES:
            with self.subTest(rate=rate):
                p = PulseProcessor(SINGLE_BOARD, sample_rate=rate, blank_samples=31, history=8)
                pulse = first_pulse(p)[:: p.sampling.sample_step]
                echo = np.roll(pulse, 146) * 0.001
                clean = np.stack([np.roll(echo, d) for d in delays])
                t = np.arange(256) / rate
                spur = np.exp(-2j * np.pi * 5e6 * t) + 0.3j * np.exp(2j * np.pi * 15e6 * t)
                raw = clean + (1 + 1j * delays[:, None] / 256) * spur + (2 - 3j)
                raw[~p._listening_mask(correction)] = 511 + 511j
                channels = p.channels(raw, correction)
                np.testing.assert_allclose(channels, p.channels(clean, correction), atol=1e-12)
                for i in range(p.history):
                    p.push(channels, i * p.interval_chunks)
                rd, _ = p._window_maps(*p.capture_window(zero_doppler_filter=False))
                r, d = np.unravel_index(rd.argmax(), rd.shape)
                self.assertEqual((r, p.velocities[d]), (2 * 146, 0))
                self.assertAlmostEqual(np.sqrt(rd[r, d]), 0.001, delta=1e-5)

    def test_azimuth_uses_only_visible_velocities(self):
        p = PulseProcessor(SINGLE_BOARD, history=128, blank_samples=30)
        echo = np.roll(first_pulse(p), 120)
        channels = p.channels(np.tile(echo, (4, 1)), 1)
        # A much stronger echo at the same range lies outside ±2 m/s.
        for i in range(p.history):
            phase = np.exp(2j * np.pi * i / p.history)
            p.push(channels * (phase**8 + 10 * phase**48), i * p.interval_chunks)
        for enabled in (False, True):
            rd, full = p._window_maps(*p.capture_window(enabled, True))
            _, cropped = p._window_maps(*p.capture_window(enabled, False))
            self.assertAlmostEqual(full.max() / rd.max(), 1, delta=0.01)
            self.assertAlmostEqual(cropped.max() / rd[:, abs(p.velocities) <= 2].max(), 1, delta=0.01)
            self.assertLess(cropped.max(), 0.02 * full.max())

    def test_same_filter_for_stationary_and_moving_noise(self):
        p = PulseProcessor(SINGLE_BOARD, history=64, blank_samples=30)
        rng = np.random.default_rng(42)
        iq = rng.normal(size=(64, 4, 256)) + 1j * rng.normal(size=(64, 4, 256))
        # Broadband noise plus a strong interferer with random amplitude.
        iq += 30 * rng.normal(size=(64, 4, 1)) * np.exp(2j * np.pi * 41 * np.arange(256) / 256)
        tones = p.channels(iq, 1).transpose(1, 0, 2)
        weighted, _ = p._weighted_tones(np.ones(64, bool), tones, False)
        np.testing.assert_allclose(weighted, tones * (p.slow_window / p.slow_window.sum())[:, None], rtol=1e-6)

    def test_fast_echo_stays_focused_while_crossing_range_cells(self):
        for rate, pulse_samples in ((40e6, 24), (40e6, 64), (80e6, 24)):
            p = PulseProcessor(SINGLE_BOARD, sample_rate=rate, history=349, blank_samples=pulse_samples + 8, pulse_samples=pulse_samples, pulse_period_chunks=2)
            time = (np.arange(p.history) - (p.history - 1) / 2) * p.dt
            angle = np.exp(2j * np.pi * p.virtual_positions[:, 0] * np.sin(np.deg2rad(20)) * p.frequency / radar.C)
            for velocity in (-5, 0.8, 5):
                with self.subTest(rate=rate, pulse_samples=pulse_samples, velocity=velocity):
                    distance = 140 * radar.C / (2 * rate) + velocity * time
                    echo = p.pilots[0] * np.exp(-4j * np.pi / radar.C * (p.offsets * distance[:, None] + p.frequency * velocity * time[:, None]))
                    channels = p.channels(np.fft.ifft(echo)[:, None, :].repeat(4, axis=1).astype(np.complex64), 1)
                    window = np.ones(p.history, bool), channels.transpose(1, 0, 2) * angle[:, None, None]
                    # Without migration this echo would reach unit power at its angle.
                    beam = abs(angle.mean()) ** 2
                    with unittest.mock.patch.object(p, "_range_weights", return_value=1):
                        rd, ra = p._window_maps(*window, True)
                    r, d = np.unravel_index(rd.argmax(), rd.shape)
                    self.assertAlmostEqual(r, 2 * 140, delta=1)
                    self.assertAlmostEqual(p.velocities[d], velocity, delta=0.03)
                    self.assertGreater(rd[r, d] / beam, 0.9)
                    self.assertLess(rd[r, d] / beam, 1.1)
                    # The azimuth plot follows the same motion.
                    self.assertAlmostEqual(p.angles[ra[r].argmax()], 20, delta=2)
                    self.assertGreater(ra[r].max(), 0.9)
                    self.assertAlmostEqual(ra[r, len(p.angles) // 2] / rd[r, d], 1, delta=0.01)

    def test_replay_alternates_polarity_in_whole_pairs_per_window(self):
        app = importlib.import_module("demos.iq.pulse-radar.main").PulseRadar
        for rate in radar.PULSE_RATES:
            for period in (1, 2, 4):
                config = flat_settings(app, {"receiver.sample_rate_hz": int(rate), "transmitter.pulse_period_chunks": period})
                if (rate, period) == (10e6, 4):
                    # The replay buffer has no room for two pulses.
                    schema = Schema.of(app)
                    with self.assertRaisesRegex(SettingsError, "The closest value is 2"):
                        schema.adapt(nested(config), {"transmitter.pulse_period_chunks"})
                    self.assertEqual(schema.adapt(nested(config), ()), {"transmitter": {"pulse_period_chunks": 2}})
                    continue
                app.validate_config(config)
                for short_windows in (False, True):
                    with self.subTest(rate=rate, period=period, short_windows=short_windows):
                        p = PulseProcessor(SINGLE_BOARD, sample_rate=rate, history=8, pulse_period_chunks=period, short_windows=short_windows)
                        self.assertLessEqual(p.replay_samples, 8192)
                        tx = p.waveforms[0].synthesize(samples=p.replay_samples)
                        np.testing.assert_array_equal(tx[p.tx_samples :], -tx[: p.tx_samples])
                        # The sensors add and subtract equally many pulses.
                        self.assertEqual(p.interval_chunks % (2 * period), 0)

    def test_echo_between_samples_keeps_its_level(self):
        p = PulseProcessor(SINGLE_BOARD, sample_rate=40e6, history=64, blank_samples=32, pulse_period_chunks=2)
        slow = np.exp(2j * np.pi * 8 * np.arange(p.history) / p.history)
        levels = []
        for delay in np.arange(100, 101, 0.125):
            echo = np.fft.ifft(p.pilots[0] * np.exp(-2j * np.pi * p.offsets * delay / p.sample_rate))
            channels = p.channels((slow[:, None, None] * echo).repeat(4, axis=1).astype(np.complex64), 1)
            with unittest.mock.patch.object(p, "_range_weights", return_value=1):
                levels.append(p._window_maps(np.ones(p.history, bool), channels.transpose(1, 0, 2), True)[0].max())
        self.assertGreater(min(levels) / max(levels), 0.89)

    def test_ranges_with_a_truncated_echo_stay_dark(self):
        for pulse_samples in (24, 64):
            p = PulseProcessor(SINGLE_BOARD, sample_rate=40e6, history=64, blank_samples=pulse_samples + 8, pulse_samples=pulse_samples, pulse_period_chunks=2)
            rng = np.random.default_rng(42)
            iq = rng.normal(size=(64, 4, 256)) + 1j * rng.normal(size=(64, 4, 256))
            rd, _ = p._window_maps(np.ones(64, bool), p.channels(iq, 1).transpose(1, 0, 2), True)
            dark = ~rd.any(axis=1) & (p.ranges >= p.blind_range)
            self.assertTrue(dark[-3:].all())
            # At least half of the pulse fits into every remaining range.
            self.assertFalse(dark[: 256 - pulse_samples // 2].any())

    def test_noisy_receiver_does_not_raise_the_floor_of_the_beam(self):
        for history in (35, 349):
            with self.subTest(history=history):
                p = PulseProcessor(SINGLE_BOARD, sample_rate=40e6, history=history, blank_samples=32, pulse_period_chunks=2)
                rng = np.random.default_rng(42)
                noise = rng.normal(size=(history, 4, 256)) + 1j * rng.normal(size=(history, 4, 256))
                valid = np.ones(history, bool)

                def floor(iq, weighted):
                    tones = p.channels(iq, 1).transpose(1, 0, 2)
                    if weighted:
                        return np.median(p._window_maps(valid, tones, True)[0][80:400])
                    with unittest.mock.patch.object(p, "_range_weights", return_value=1):
                        return np.median(p._window_maps(valid, tones, True)[0][80:400])

                # Equal receivers must not lose sensitivity to the estimate.
                self.assertLess(floor(noise, True) / floor(noise, False), 1.05)
                noise[:, 1] *= 10
                self.assertLess(floor(noise, True) / floor(noise, False), 0.1)

    def test_narrow_analog_filter_does_not_reduce_the_pulse(self):
        p = PulseProcessor(SINGLE_BOARD, sample_rate=80e6, history=200, blank_samples=32, pulse_period_chunks=2)
        rng = np.random.default_rng(42)
        noise = rng.normal(size=(p.history, 4, 256)) + 1j * rng.normal(size=(p.history, 4, 256))
        noise = np.fft.ifft(np.fft.fft(noise) * (0.1 + 0.9 * (abs(p.offsets) < 20e6)))
        tones = p.channels(noise, 1).transpose(1, 0, 2)
        weights = np.broadcast_to(p._range_weights(np.ones(p.history, bool), tones), (4, 1, 256))[:, 0]
        center = weights[:, abs(p.offsets) < 18e6]
        self.assertGreater(center.min() / weights.max(), 0.5)

    def test_strong_stationary_echo_does_not_spread_across_range(self):
        p = PulseProcessor(SINGLE_BOARD, sample_rate=80e6, pulse_samples=9, blank_samples=25, history=32, pulse_period_chunks=2)
        chirp = first_pulse(p)[:256]
        iq = np.roll(chirp, 28) + 0.001 * np.roll(chirp, 83)
        channels = p.channels(np.tile(iq, (4, 1)), 1)
        for i in range(p.history):
            p.push(channels, i * p.interval_chunks)
        weights = np.ones(p.masks[0].sum())
        weights[12:22] = 0.1
        with unittest.mock.patch.object(p, "_range_weights", return_value=weights):
            rd, _ = p._window_maps(*p.capture_window(zero_doppler_filter=False))
        stationary = np.sqrt(rd[:, p.doppler_bins // 2])
        self.assertAlmostEqual(stationary[2 * 83], 0.001, delta=1e-5)
        self.assertLess(stationary[200:440:2].max(), 1e-5)
        # Interpolating between samples leaves a small ripple.
        self.assertLess(stationary[200:440].max(), 1e-3)

    def test_weak_echo_with_narrowband_interference(self):
        p = PulseProcessor(SINGLE_BOARD, sample_rate=40e6, history=128, blank_samples=32, pulse_period_chunks=2)
        rng = np.random.default_rng(42)
        chirp = first_pulse(p)[::2]
        echo = np.roll(chirp, 135)[:256]
        interference = np.exp(2j * np.pi * 41 * np.arange(256) / 256)
        for i in range(p.history):
            iq = np.exp(2j * np.pi * 12 * p.dt * i) * echo
            iq += 4 * (rng.normal() + 1j * rng.normal()) * interference
            iq += rng.normal(size=256) + 1j * rng.normal(size=256)
            p.push(p.channels(np.tile(iq, (4, 1)), 1), i * p.interval_chunks)
        filtered = p.display_maps(p.maps())[0]
        with unittest.mock.patch.object(p, "_range_weights", return_value=1):
            plain = p.display_maps(p.maps())[0]
        r, d = np.unravel_index(filtered.argmax(), filtered.shape)
        self.assertEqual(r, 2 * 135)
        self.assertGreater(filtered[r, d], plain[r, d] + 6)

    def test_moving_echo_sidelobes_stay_below_minus_20_db(self):
        for history in (35, 174):
            with self.subTest(history=history):
                p = PulseProcessor(SINGLE_BOARD, blank_samples=30, history=history)
                echo = np.roll(first_pulse(p), 120)
                channels = p.channels(np.tile(echo, (4, 1)), 1)
                for i in range(history):
                    phase = np.exp(2j * np.pi * 21 * i / p.doppler_bins)
                    p.push(channels * phase, i * p.interval_chunks)
                rd, _ = p.maps()
                row = rd[2 * 120]
                # Exclude the main lobe on the fourfold oversampled grid.
                outside = abs(np.arange(len(row)) - row.argmax()) > 6
                self.assertLess(row[outside].max(), 0.01 * row.max())

    def test_slow_echo_in_a_short_dwell_with_a_missing_window(self):
        p = PulseProcessor(SINGLE_BOARD, blank_samples=30, history=8)
        echo = np.roll(first_pulse(p), 120)
        for i in range(p.history):
            if i != 3:
                # The moving echo is one Doppler bin away from stationary clutter.
                iq = (10 + np.exp(2j * np.pi * i / p.doppler_bins)) * echo
                p.push(p.channels(np.tile(iq, (4, 1)), 1), i * p.interval_chunks)
        rd, ra = p.maps()
        dc = p.doppler_bins // 2
        self.assertFalse(rd[:, dc].any())
        self.assertEqual(np.unravel_index(rd.argmax(), rd.shape), (2 * 120, dc + 1))
        self.assertAlmostEqual(ra.max() / rd.max(), 1, delta=0.01)

    def test_short_dwell_echo_cannot_set_its_own_noise_floor(self):
        p = PulseProcessor(SINGLE_BOARD, history=8)
        power = np.ones((len(p.ranges), p.doppler_bins))
        power[120, :] = 100
        power[120, 10] = 1000
        power[180, 10] = 20
        display, _ = p.display_maps((power, power))
        self.assertEqual(display.max(axis=1).argmax(), 120)

    def test_filter_switch_preserves_existing_stationary_echo_and_history(self):
        p = PulseProcessor(SINGLE_BOARD, blank_samples=30)
        pulse = first_pulse(p)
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
                self.assertAlmostEqual(r, 2 * 245, delta=1)
                self.assertEqual(p.velocities[d], 0)
                self.assertGreater(rd[r, d], 1e-8)
                self.assertEqual(p.angles[ra[r].argmax()], 0)

    def test_velocity_limit_hides_slow_echoes_and_keeps_faster_ones(self):
        for history, gaps in [(305, False), (305, True), (174, False)]:

            def picture(slow, limit):
                """Echoes at 0, 0.3 and -0.45 m/s in one place, a weak one at 1.5 m/s in another."""
                rng = np.random.default_rng(3)
                p = PulseProcessor(SINGLE_BOARD, sample_rate=40e6, history=history, blank_samples=32, pulse_period_chunks=2, short_windows=True)
                chirp = first_pulse(p)[:256]
                for t in range(history):
                    noise = rng.normal(size=(4, 256)) + 1j * rng.normal(size=(4, 256))
                    if gaps and t % 9 == 4:
                        continue
                    still, slower, back, target = np.exp(4j * np.pi * p.frequency / radar.C * np.array([0, 0.3, -0.45, 1.5]) * t * p.dt)
                    iq = slow * (still + slower + back) * np.roll(chirp, 80) + 0.03 * target * np.roll(chirp, 120)
                    p.push(p.channels(iq + 0.1 * noise, 1), t * p.interval_chunks)
                levels, _ = p.display_maps(p._window_maps(*p.capture_window(minimum_velocity=limit)))
                return levels, abs(p.velocities[::-1])

            with self.subTest(history=history, gaps=gaps):
                near = slice(2 * 80 - 4, 2 * 80 + 5)
                everything, speed = picture(30, 0)
                self.assertGreater(everything[near, speed < 0.5].max(), 50)
                # Without slow echoes, the limit only leaves a band empty. It
                # must not count as quiet background, or noise looks stronger.
                clean, _ = picture(0, 0)
                limited, _ = picture(0, 0.5)
                self.assertTrue(np.all(limited[:, speed <= 0.5] == -200))
                self.assertAlmostEqual(np.median((limited - clean)[2 * 32 + 1 : 450, speed > 1]), 0, delta=0.1)
                # Slow echoes disappear without a trace at faster velocities.
                filtered, _ = picture(30, 0.5)
                self.assertLess(filtered[near].max(), 13)
                self.assertAlmostEqual(np.median((filtered - limited)[2 * 32 + 1 : 450, speed > 1]), 0, delta=0.2)
                self.assertAlmostEqual(speed[filtered[2 * 120].argmax()], 1.5, delta=0.08)
                self.assertAlmostEqual(filtered[2 * 120].max(), clean[2 * 120].max(), delta=0.5)

    def test_velocity_limit_works_at_the_extremes(self):
        for history in (8, 305):
            p = PulseProcessor(SINGLE_BOARD, sample_rate=40e6, history=history, blank_samples=32, pulse_period_chunks=2, short_windows=history == 305)
            weight = p.slow_window / p.slow_window.sum()
            hidden = []
            for limit in (0, 0.01, 0.5, 5):
                measure, restore, energy = p._slow_motion(weight, limit)
                np.testing.assert_allclose(measure @ restore, np.eye(len(measure)), atol=1e-5)
                self.assertTrue(np.all(energy >= 0.01))
                hidden.append(np.isinf(energy).sum())
            self.assertEqual(hidden[0], 1)
            self.assertEqual(hidden, sorted(hidden))
            # A recording that goes missing changes the fit at the same limit.
            weight[history // 2] = 0
            _, restore, _ = p._slow_motion(weight / weight.sum(), 5)
            self.assertFalse(restore[history // 2].any())
            # Everything can be hidden, for example in a short scan.
            power = np.zeros((len(p.ranges), p.doppler_bins))
            self.assertLess(p.display_maps((power, power))[0].max(), 0)

    def test_velocity_limit_applies_to_scans(self):
        p = PulseProcessor(SINGLE_BOARD, history=40, blank_samples=30)
        sweep = pulse.AzimuthSweep(p, 20)
        sweep.start(0)
        chirp = np.roll(first_pulse(p), 167)
        for limit, seen in ((0, True), (1.5, False)):
            for t in range((p.history + 2) * 8):
                velocity = np.exp(4j * np.pi * p.frequency / radar.C * 0.8 * t * p.dt)
                sample = t + (0 if seen else (p.history + 2) * 8)
                sweep.push(sample * p.interval_chunks, p.channels(np.tile(velocity * chirp, (4, 1)), 1), True, True, limit)
            visible = [m[2 * 167, abs(p.velocities[::-1]) < 1.5].max() > 0 for m in sweep.doppler]
            self.assertEqual(any(visible), seen)

    def test_boresight_echo_after_compression(self):
        for rows, cols in [(2, 4), (4, 6), (4, 8)]:
            with self.subTest(rows=rows, cols=cols):
                # Permute board and sensor order. The physical split stays the same.
                grid = np.indices((rows, cols)).reshape(2, -1).T
                positions = ((np.array([cols, rows]) - 1) / 2 - grid[:, ::-1]) * 0.06
                positions = np.random.default_rng(42).permutation(positions)
                p = PulseProcessor(positions, frequency=2385e6, range_maximum=15)
                self.assertTrue(np.all(positions[p.tx_indices, 1] < 0))
                self.assertTrue(np.all(positions[p.rx_indices, 1] > 0))
                pulse = first_pulse(p)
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
                self.assertAlmostEqual(rd[r].max() / ra[r].max(), 1, places=3)


def test_pulse_controls_without_hardware():
    import os
    from pathlib import Path
    import subprocess
    import sys

    script = """
import json
import sys
import time
from PyQt6 import QtCore
from main import PulseRadar
from demos.iq.radar.application import blank_samples, rx_bandwidth

PulseRadar._work = lambda self, config=None: self.stopping.wait()
app = PulseRadar(sys.argv)
root = app.engine.rootObjects()[0]
def drain():
    for _ in range(25):
        app.processEvents()
        time.sleep(.01)
def control(name):
    return root.findChild(QtCore.QObject, name)
def changed(name, value):
    drain()
    command, cfg = app.commands.get_nowait()
    assert command == "config" and cfg[name] == value and app.commands.empty(), (name, cfg[name])
    return cfg
def click(item):
    QtCore.QMetaObject.invokeMethod(control(item), "click")
def pick(item, index):
    control(item).setProperty("currentIndex", index)
    QtCore.QMetaObject.invokeMethod(control(item), "activated", QtCore.Q_ARG(int, index))
def slide(item, value):
    assert control(item).property("from") <= value
    control(item).setProperty("value", value)
    QtCore.QMetaObject.invokeMethod(control(item), "edited")
try:
    app._state("Receiving", True, False)
    drain()
    assert app.sampleRateValues == [80000000, 40000000, 20000000, 10000000]
    assert control("rxBandwidthInput").property("currentText") == "Auto"
    assert rx_bandwidth(app._settings) == 40
    # Automatic discard follows the ringing of the selected filter.
    for rate, width, expected in ((40, None, 32), (80, None, 40), (20, None, 34), (10, None, 34), (40, 20e6, 44), (80, 20e6, 64)):
        assert blank_samples({**app._settings, "receiver.sample_rate_hz": rate * 1e6, "receiver.bandwidth_hz": width}) == expected
    assert control("pulsePeriodInput").property("currentIndex") == 1
    assert abs(app.blindRange - 119.92) < .02
    assert not control("zeroDopplerFilter").property("checked")
    assert "Stationary echoes included" in root.findChild(QtCore.QObject, "echoReadout").property("text")
    click("zeroDopplerFilter")
    drain()
    assert app._requested_settings["display.zero_doppler_filter"]
    assert "Moving echoes only" in root.findChild(QtCore.QObject, "echoReadout").property("text")
    speed = control("minimumVelocityInput")
    assert speed.property("enabled") and speed.property("text") == "0 m/s"
    QtCore.QMetaObject.invokeMethod(speed, "commit", QtCore.Q_ARG("QVariant", 0.5))
    drain()
    assert app._view == (True, True, 0.5) and speed.property("text") == "0.5 m/s"
    assert "Echoes above 0.5 m/s only" in root.findChild(QtCore.QObject, "echoReadout").property("text")
    click("zeroDopplerFilter")
    drain()
    assert not speed.property("enabled")
    assert "Stationary echoes included" in root.findChild(QtCore.QObject, "echoReadout").property("text")
    click("zeroDopplerFilter")
    assert app.commands.empty()
    for enabled in (False, True):
        for item, name in (("tx_blankingSwitch", "transmitter.blanking"), ("rx_blankingSwitch", "receiver.blanking")):
            assert control(item).property("checked") != enabled
            click(item)
            cfg = changed(name, enabled)
            assert app._needs_calibration(cfg)
            app._apply_radar_settings(cfg)
            assert app._needs_calibration({**cfg, "transmitter.pulse_samples": 12}) == (cfg["transmitter.blanking"] or cfg["receiver.blanking"])
            app._state("Receiving", True, False)
    pick("sampleRateSelector", 2)
    cfg = changed("receiver.sample_rate_hz", 20000000)
    assert cfg["receiver.bandwidth_hz"] is None
    app._apply_radar_settings(cfg)
    assert rx_bandwidth(app._settings) == 20
    assert abs(app.blindRange - 254.82) < .02
    app._state("Receiving", True, False)
    pick("sweepSelector", 2)
    app._apply_radar_settings(changed("scan.step", 10))
    app._state("Sweeping", True, False)
    assert abs(app.sweepSeconds - 2.641) < .01
    assert control("sectorSelector").property("currentIndex") == 2
    pick("sectorSelector", 0)
    app._apply_radar_settings(changed("scan.limit", 20))
    app._state("Sweeping", True, False)
    assert abs(app.sweepSeconds - 1.016) < .01
    for item, position, name, value in [("sweepTimeInput", 8, "scan.integration_time", 8 * app.windowSeconds), ("pulseSamplesInput", 1, "transmitter.pulse_samples", 1), ("blank_samplesInput", 0, "receiver.blank_samples", 0)]:
        slide(item, position)
        app._apply_radar_settings(changed(name, value))
        app._state("Sweeping", True, False)
        assert app._history == 8 and abs(app.sweepSeconds - .08192) < 1e-6
        if name == "transmitter.pulse_samples":
            assert abs(app.blindRange - 82.44) < .02
        if name == "receiver.blank_samples":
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
    # Refused edits do not change anything: fewer than eight windows, and pulses that exceed the waveform memory
    app._apply_radar_settings({**app._requested_settings, "receiver.sample_rate_hz": 10000000})
    app._requested_settings = dict(app._settings)
    app.appconfig.set({"receiver": {"sample_rate_hz": 10000000}})
    drain()
    previous = app.appconfig.get()
    for edit in ({"scan": {"integration_time": .005}}, {"transmitter": {"pulse_period_chunks": 4}}):
        app.appconfig.setConfigFromUI(json.dumps(edit))
        drain()
        assert app.commands.empty() and app.appconfig.get() == previous, edit
    assert control("pulsePeriodInput").property("currentIndex") == 1
finally:
    app.onAboutToQuit()
    root.deleteLater()
    QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
"""
    result = subprocess.run(
        [sys.executable, "-c", script, "-s", "192.168.1.2", "-o", "display.zero_doppler_filter=false"],
        cwd=Path(__file__).resolve().parents[1] / "demos/iq/pulse-radar",
        env={**os.environ, "PYTHONPATH": str(Path(__file__).parent), "QT_QPA_PLATFORM": "offscreen", "QT_QUICK_BACKEND": ""},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "TypeError" not in result.stderr and "ReferenceError" not in result.stderr, result.stderr
