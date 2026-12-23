#!/usr/bin/env python3
import math
import pathlib
import queue
import sys
import time

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from demos.iq.radar.application import RadarApplication, run
from demos.iq.radar.processing import COUNTER_MODULUS, PULSE_RATES, PULSE_SAMPLES, RATE, SAMPLES
from PyQt6 import QtCore
from espargos import IQBlanking
from espargos.iq.blanking import round_to_tick
from espargos.steering import Bartlett, Beamspace
from pulse_processing import AzimuthSweep, PulseProcessor, RX_LEAD_NS, TX_LEAD_NS, RX_RECOVERY_NS


class PulseRadar(RadarApplication):
    processor_type = PulseProcessor
    supported_rates = PULSE_RATES
    # Leave margin for variation between pulses and steering directions.
    GAIN_TARGET_DBFS = -2.0
    # From about 52 upwards the receiver's own noise sets the floor. In
    # paired measurements SNR was best at 68, by 0.25 dB over 60 and 0.35 dB
    # over 76. Going higher only costs headroom.
    MAX_AUTOMATIC_GAIN = 68
    # Direct leakage appears in every pulse, radio traffic only in a few.
    # Averaging hundreds of pulses tolerates an occasional overload, while
    # reducing the gain for it would hide weak echoes all the time.
    GAIN_OVERLOAD_FRACTION = 0.1
    SATURATION_DBFS = -0.3
    DEFAULT_CONFIG = dict(
        RadarApplication.DEFAULT_CONFIG,
        sample_rate=40.0,
        rx_bandwidth=-1,
        amplitude=0.4,
        automatic_gain=True,
        rx_gain=50,
        tx_gain_a=6,
        tx_gain_b=5,
        pulse_samples=PULSE_SAMPLES,
        pulse_period_chunks=2,
        short_windows=True,
        full_velocity_range=True,
        blank_samples=-1,
        tx_blanking=True,
        rx_blanking=True,
        sweep_step=0,
        sweep_limit=60,
        sweep_integration_time=0.2,
        # Fast targets rarely hold their speed. Accelerating by 0.5 m/s² already
        # spreads an echo over many Doppler bins within two seconds.
        integration_time=0.5,
        floor_db=13.0,
        ceiling_db=19.0,
        automatic_maximum=False,
        linear_scale=False,
        zero_doppler_filter=True,
    )
    SWEEP_SETTINGS = ("sweep_step", "sweep_limit", "sweep_integration_time")
    RADAR_SETTINGS = RadarApplication.RADAR_SETTINGS + ("tx_gain_a", "tx_gain_b", "tx_blanking", "rx_blanking", "blank_samples", "pulse_samples", "pulse_period_chunks", "short_windows", "rx_bandwidth") + SWEEP_SETTINGS
    RECALIBRATION_SETTINGS = RadarApplication.RECALIBRATION_SETTINGS + ("pulse_period_chunks", "short_windows", "rx_bandwidth", "tx_blanking", "rx_blanking")
    PROCESSING_SETTINGS = RadarApplication.PROCESSING_SETTINGS + ("pulse_samples",) + SWEEP_SETTINGS
    _run = None
    _sweep = None

    @classmethod
    def validate_config(cls, config):
        super().validate_config(config)
        if isinstance(config["rx_bandwidth"], bool) or config["rx_bandwidth"] not in (-1, 0, 13, 20, 30, 40):
            raise ValueError("app.rx_bandwidth must be -1 (automatic), 0 (wide open), 13, 20, 30 or 40 MHz")
        period = config["pulse_period_chunks"]
        if isinstance(period, bool) or period not in (1, 2, 4):
            raise ValueError("app.pulse_period_chunks must be 1, 2 or 4")
        for key in ("zero_doppler_filter", "tx_blanking", "rx_blanking", "short_windows"):
            if not isinstance(config[key], bool):
                raise ValueError(f"app.{key} must be a boolean")

        step = config["sweep_step"]
        if isinstance(step, bool) or step not in (0, 5, 10, 20):
            raise ValueError("app.sweep_step must be 0 (fixed), 5, 10 or 20 degrees")
        if config["sweep_limit"] not in (20, 40, 60):
            raise ValueError("app.sweep_limit must be 20, 40 or 60 degrees")
        minimum = 8 * cls.processor_type.sampling_for(config).dt
        seconds = config["sweep_integration_time"]
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not minimum <= seconds <= 4:
            raise ValueError(f"app.sweep_integration_time must be between {minimum:.7f} seconds (8 windows) and 4 seconds")

    @property
    def _history(self):
        if self._settings["sweep_step"]:
            return self._sampling.history(self._settings["sweep_integration_time"])
        return super()._history

    def _make_processor(self):
        p = super()._make_processor()
        if self.sweepStep:
            p.beamspace_period = 2.0
        return p

    def _needs_calibration(self, config):
        return super()._needs_calibration(config) or ((config["tx_blanking"] or config["rx_blanking"]) and config["pulse_samples"] != self._settings["pulse_samples"])

    def _prepare_blanking(self):
        self._background_key = None
        if not (self._settings["tx_blanking"] or self._settings["rx_blanking"]):
            return
        # All sensors still receive here. Measure both switch directions
        # together before assigning transmitters and calibrating phase.
        self.workerState.emit("Measuring RF switch timing…", False, True)
        p = self._processor
        isolated = round_to_tick(RX_LEAD_NS + p.pulse_ns + RX_RECOVERY_NS)
        self._timings = self._pool.calibrate(IQBlanking(blank_ns=isolated, active_ns=p.period_ns - isolated, inverted=self._tx_antennas))

    def _apply_blanking(self, arrival_ns):
        if not self._settings["tx_blanking"] and not self._settings["rx_blanking"]:
            # Clear schedules left by a previous run, including in mixed firmware pools.
            boards = [b for b in self._pool.boards if b.api_version >= (6, 5)]
            if boards:
                self._pool.select(boards=boards).configure(blanking=None)
            return

        schedules = dict.fromkeys(self._pool.sensors)
        if self._settings["tx_blanking"]:
            # Connect TX after RX isolates and disconnect at the end of
            # the chirp. Round the two corrected edges only once, in schedule().
            p = self._processor
            active = TX_LEAD_NS + p.pulse_ns
            for sensor in self._tx_antennas:
                timing = self._timings.blanking_timing(sensor)
                schedules[sensor] = timing.schedule(offset_ns=arrival_ns + p.pulse_ns, blank_ns=p.period_ns - active, active_ns=active)
        if self._settings["rx_blanking"]:
            for sensor in self._rx_antennas:
                timing = self._timings.blanking_timing(sensor)
                schedules[sensor] = timing.schedule(offset_ns=arrival_ns - RX_LEAD_NS)
        self._pool.configure(blanking=schedules)

    def _use_calibration(self, calibration):
        super()._use_calibration(calibration)
        delay = np.mean(list(self._tx_rx_delays.values()))
        if self._settings["pulse_period_chunks"] == 1:
            self._apply_blanking(delay * 1e9)
            return
        # The receiver discards the next chunk. Correcting a late pulse in
        # software alone would lose the end of the range profile. Advance
        # all transmitters together and retain only the residual RX delay.
        advance = round(delay * RATE)
        (beam,) = self._pool.iq_tx.signals
        delays = dict.fromkeys(self._tx_antennas, -advance)
        if beam.delay_samples != delays:
            beam.delay_samples = delays
        self._apply_blanking((delay - advance / RATE) * 1e9)
        self._correction *= np.exp(-2j * np.pi * self._processor.offsets * advance / RATE)

    def _raw_listening_peak(self, windows, timeout):
        peaks = queue.SimpleQueue()
        idx = self._index

        def capture(cluster):
            if not np.array_equal(cluster.fire_time_ns[idx], self._epochs) or not np.array_equal(cluster.config_generation[idx], self._generations):
                return
            iq = cluster.iq[idx]
            if np.all(np.isfinite(iq)):
                peaks.put(self._processor.listening_peak(iq, self._correction))

        subscription = self._pool.iq_rx.measurements["interval"].subscribe(capture)
        try:
            allowed = int(windows * self.GAIN_OVERLOAD_FRACTION)
            strongest = []
            for _ in range(windows):
                if self.stopping.is_set():
                    return None
                # Keep one more peak than we may ignore. The smallest of
                # them is the level that the remaining pulses stay below.
                strongest = sorted([*strongest, peaks.get(timeout=timeout)])[-allowed - 1 :]
                # Once saturated, more samples cannot tell us how far
                # above full scale the signal was.
                if len(strongest) > allowed and strongest[0] >= 512 * 10 ** (self.SATURATION_DBFS / 20):
                    break
            peak = strongest[0]
        except queue.Empty as error:
            raise RuntimeError("No complete raw IQ captures while adjusting RX gain. Check the array and recalibrate.") from error
        finally:
            subscription.close()
        if peak <= 0:
            raise RuntimeError("No signal while adjusting RX gain. Check the receivers.")
        return 20 * math.log10(peak / 512)

    def _tune_gain(self, windows=64, timeout=3):
        """Check individual pulses before coherent averaging can hide overload."""
        # Sample one pulse every 6.55 ms at every RX rate. All pulse periods
        # divide this interval, so we see the same chunk as accumulation.
        interval = {"mode": "interval", "interval_chunks": 2048 // self._sampling.sample_step, "burst_chunks": 1, "offset_chunks": 0}
        self._capturing = False
        try:
            self._receivers.configure(trigger=interval)
            ceiling = self.MAX_AUTOMATIC_GAIN
            for _ in range(16):
                self._capture_boundary()
                dbfs = self._raw_listening_peak(windows, timeout)
                if dbfs is None:
                    return
                self.logger.info("RX gain %d, raw listening peak %.1f dBFS", self._rx_gain, dbfs)
                # Never revisit a gain that failed the headroom check.
                if dbfs > self.GAIN_TARGET_DBFS:
                    ceiling = self._rx_gain - 1
                    if ceiling < 0:
                        raise RuntimeError("RX overload at minimum gain. Reduce TX power.")
                step = -6 if dbfs >= self.SATURATION_DBFS else math.floor(self.GAIN_TARGET_DBFS - dbfs)
                gain = min(max(self._rx_gain + step, 0), ceiling)
                if gain == self._rx_gain:
                    break
                self._set_gain(gain)
            else:
                raise RuntimeError("RX levels did not settle. Try a lower manual gain.")
        finally:
            self._receivers.configure(trigger=self._accumulation_trigger)
            self._capture_boundary()
        self._capturing = True

    def _measure_background(self):
        # Keep the RF switches running at the same gain. Muting the waveform
        # keeps both stationary and moving echoes out of the reference.
        self.workerState.emit("Measuring receiver background…", False, True)
        self._transmitters.stop_transmission()
        self._capture_boundary()
        p = self._processor
        first = None
        captures = np.zeros((round(0.734 / p.dt), p.receiver_count, SAMPLES), dtype=np.complex64)
        deadline = time.monotonic() + 2
        while not self.stopping.is_set() and time.monotonic() < deadline:
            try:
                index, iq = self._captures.get(timeout=0.1)
            except queue.Empty:
                continue
            if first is None:
                first = int(index)
            delta = (int(index) - first) % COUNTER_MODULUS
            slot, remainder = divmod(delta, p.interval_chunks)
            if delta >= COUNTER_MODULUS // 2 or remainder:
                continue
            if slot >= len(captures):
                break
            captures[slot] = iq
        if self.stopping.is_set():
            return None
        if first is None:
            raise RuntimeError("No complete IQ captures while measuring the receiver background. Check the array and recalibrate.")
        background = p.measure_background(captures, self._correction)
        if self.stopping.is_set():
            return None
        self._transmitters.start_transmission()
        self._check_transmitters()
        self._capture_boundary()
        return background

    def _resume_capture(self):
        if not self._capturing or self.stopping.is_set():
            return
        # A new calibration invalidates the reference in _prepare_blanking.
        # Changes to integration time or sweep direction can reuse it.
        if self._settings["blank_samples"] == -1:
            key = self._rx_gain, self._settings["rx_feed"], self._processor.blank_samples
            if self._background_key != key:
                self._background = self._measure_background()
                self._background_key = key
            self._processor.background = self._background
        else:
            self._processor.background = None
        if not self.sweepStep or self.stopping.is_set():
            return
        tx = self._pool.iq_tx
        (beam,) = tx.signals
        sweep = AzimuthSweep(self._processor, self.sweepStep, self.sweepLimit)
        program = tx.prepare_steering((sweep.dwell_samples, {beam: Bartlett(Beamspace.from_angles(angle))}) for angle in sweep.angles)
        self._run = program.start(passes=None)
        sweep.start(self._run.start_sample)
        self._sweep = sweep
        self._next_check = time.monotonic() + 2

    def _stop_sweep(self):
        if self._run is not None:
            self._run.stop()
            self._run = self._sweep = None

    def _set_running(self, running):
        if not running:
            self._stop_sweep()
        super()._set_running(running)
        if running:
            self._resume_capture()

    def _update_live_settings(self, config):
        self._stop_sweep()
        if self.sweepStep and not config["sweep_step"]:
            # Cancellation holds the last angle. Schedule the original beam
            # on a common boundary so even the longest replay fits in time.
            tx = self._pool.iq_tx
            (beam,) = tx.signals
            program = tx.prepare_steering([(tx.samples, {beam: beam.steering})])
            program.start().wait(timeout=3)
            self._capture_boundary()
        super()._update_live_settings(config)
        self._resume_capture()

    def _close_radar(self):
        # The pool mutes TX before cancelling its steering programs.
        # Let it handle both, including when a sensor has stopped answering.
        try:
            super()._close_radar()
        finally:
            self._run = self._sweep = None

    def _next_frame(self, timeout=1):
        # A TX fault may leave RX running or interrupt it. Check the
        # autonomous program even while waiting for the next capture.
        if self._run is not None and time.monotonic() >= self._next_check:
            self._run.check()
            self._next_check = time.monotonic() + 2
        return super()._next_frame(timeout)

    def _process_frame(self, index, channels):
        if self._sweep is not None:
            return self._sweep.push(index, channels, self._requested_settings["zero_doppler_filter"], self._requested_settings["full_velocity_range"])
        return super()._process_frame(index, channels)

    @QtCore.pyqtSlot(bool, float, float, float, result="QVariantMap")
    def inspectEcho(self, polar, distance, coordinate, velocity_width):
        sweep = self._sweep
        return sweep.inspect(polar, distance, coordinate, velocity_width) if sweep is not None else {}

    def _plot_window(self):
        return self._processor.capture_window(self._requested_settings["zero_doppler_filter"], self._requested_settings["full_velocity_range"])


if __name__ == "__main__":
    run(PulseRadar)
