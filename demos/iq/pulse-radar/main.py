#!/usr/bin/env python3
import math
import pathlib
import queue
import sys
import time

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from demos.common.settings import ESSENTIAL, EXPERT, Choice, Group, Number, Switch
from demos.iq.radar.application import RadarApplication, blank_samples, run
from demos.iq.radar.processing import C, MAX_PULSE_SAMPLES, PULSE_RATES, PULSE_SAMPLES, RATE, SAMPLES
from PyQt6 import QtCore
from espargos import IQBlanking
from espargos.iq.blanking import round_to_tick
from espargos.steering import Bartlett, Beamspace
from pulse_processing import AzimuthSweep, PulseProcessor, RX_LEAD_NS, TX_LEAD_NS, RX_RECOVERY_NS


class PulseRadar(RadarApplication):
    processor_type = PulseProcessor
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
    SETTINGS = {
        "transmitter": Group(
            gain_a=Number(6, "Gain A", range=(0, 7), step=1),
            gain_b=Number(5, "Gain B", range=(0, 7), step=1),
            pulse_samples=Number(
                PULSE_SAMPLES,
                "Pulse length",
                "In samples of the receiver. Longer pulses reveal weaker echoes, but hide those from nearby. Very short pulses can take more bandwidth than selected",
                range=(1, MAX_PULSE_SAMPLES),
                step=1,
            ),
            pulse_period_chunks=Choice(
                2,
                "Pulse interval",
                "In samples of the receiver",
                options={1: "256 samples", 2: "512 samples", 4: "1024 samples"},
                limited_by="receiver.sample_rate_hz",
                limits={10_000_000: [1, 2]},  # The waveform memory holds two pulses
                level=EXPERT,
            ),
            blanking=Switch(True, "Disconnect between pulses", "Keeps the noise of the transmitters away from the receivers", level=EXPERT),
        ),
        "receiver": Group(
            sample_rate_hz=Choice(40_000_000, "Sample rate", "A higher rate separates distances better, a lower one reaches further", options={round(rate): f"{rate / 1e6:g} MSa/s" for rate in PULSE_RATES}, level=ESSENTIAL),
            bandwidth_hz=Choice(None, "Analog filter", none="Automatic", options={0: "Open", **{mhz * 1_000_000: f"{mhz} MHz" for mhz in (13, 20, 30, 40)}}, level=EXPERT),
            blanking=Switch(True, "Disconnect during pulses", "Protects the receivers from the direct signal of the transmitters", level=EXPERT),
            blank_samples=Number(
                None,
                "Samples to discard",
                "Automatic skips the pulse, the recovery of the receiver and the switching before the next pulse. A number only applies to the start of a recording",
                none="Automatic",
                range=(0, SAMPLES - PULSE_SAMPLES - 1),
                step=1,
                level=EXPERT,
            ),
        ),
        "scan": Group(
            "Scan",
            "Point the beam in different directions",
            step=Choice(0, "Azimuth", options={0: "Fixed, straight ahead", 5: "Steps of 5°", 10: "Steps of 10°", 20: "Steps of 20°"}, level=ESSENTIAL),
            limit=Choice(60, "Sector", options={angle: f"−{angle}° to +{angle}°" for angle in (20, 40, 60)}, when={"scan.step": [5, 10, 20]}),
            integration_time=Number(0.2, "Time per angle", "More time reveals weaker echoes and separates velocities better", range=(0.005, 4), step=0.0001, unit="ms", scale=1e-3, when={"scan.step": [5, 10, 20]}),
        ),
        "processing": Group(
            # Fast targets rarely hold their speed. Accelerating by 0.5 m/s² already
            # spreads an echo over many Doppler bins within two seconds.
            integration_time=Number(0.5, "Integration time", "More time reveals weaker echoes and separates velocities better, but fast targets smear", range=(0.1, 4), step=0.05, unit="s", when={"scan.step": [0]}, level=ESSENTIAL),
            short_windows=Switch(True, "Fast targets", "Measure velocities up to 19 m/s. Turn it off for slow targets"),
        ),
        "display": Group(
            zero_doppler_filter=Switch(True, "Hide what does not move"),
            minimum_velocity=Number(
                0.0, "Hide slow movement", "Up to this speed towards or away from the array. The integration time sets how sharp the limit is", range=(0, 5), step=0.1, unit="m/s", texts={0: "Off"}, when={"display.zero_doppler_filter": [True]}
            ),
        ),
    }
    DEFAULTS = {
        "receiver": {"rx_gain": 50},
        "display": {"floor_db": 13.0, "ceiling_db": 19.0, "automatic_maximum": False, "linear_scale": False, "full_velocity_range": True},
    }
    RECALIBRATION_SETTINGS = RadarApplication.RECALIBRATION_SETTINGS + ("transmitter.pulse_period_chunks", "processing.short_windows", "receiver.bandwidth_hz", "transmitter.blanking", "receiver.blanking")
    PROCESSING_SETTINGS = RadarApplication.PROCESSING_SETTINGS + ("transmitter.pulse_samples", "scan.step", "scan.limit", "scan.integration_time")
    _run = None
    _sweep = None

    @classmethod
    def validate_config(cls, config):
        sampling = cls.processor_type.sampling_for(config)
        if blank_samples(config) * C / (2 * sampling.rate) >= sampling.display_range(config["processing.range_maximum"] or 0):
            raise ValueError("Everything up to the longest distance is discarded. Increase processing.range_maximum, or reduce receiver.blank_samples or the length of the pulse")
        minimum = 8 * sampling.dt
        if config["scan.integration_time"] < minimum:
            raise ValueError(f"scan.integration_time must be at least {minimum:.7f} s (8 windows)")

    @property
    def _history(self):
        if self._settings["scan.step"]:
            return self._sampling.history(self._settings["scan.integration_time"])
        return super()._history

    def _make_processor(self):
        p = super()._make_processor()
        if self.sweepStep:
            p.beamspace_period = 2.0
        return p

    def _needs_calibration(self, config):
        return super()._needs_calibration(config) or ((config["transmitter.blanking"] or config["receiver.blanking"]) and config["transmitter.pulse_samples"] != self._settings["transmitter.pulse_samples"])

    def _prepare_blanking(self):
        if not (self._settings["transmitter.blanking"] or self._settings["receiver.blanking"]):
            return
        # All sensors still receive here. Measure both switch directions
        # together before assigning transmitters and calibrating phase.
        self.workerState.emit("Measuring RF switch timing…", False, True)
        p = self._processor
        isolated = round_to_tick(RX_LEAD_NS + p.pulse_ns + RX_RECOVERY_NS)
        self._timings = self._pool.calibrate(IQBlanking(blank_ns=isolated, active_ns=p.period_ns - isolated, inverted=self._tx_antennas))

    def _apply_blanking(self, arrival_ns):
        if not self._settings["transmitter.blanking"] and not self._settings["receiver.blanking"]:
            # Clear schedules left by a previous run, including in mixed firmware pools.
            boards = [b for b in self._pool.boards if b.api_version >= (6, 5)]
            if boards:
                self._pool.select(boards=boards).configure(blanking=None)
            return

        schedules = dict.fromkeys(self._pool.sensors)
        if self._settings["transmitter.blanking"]:
            # Connect TX after RX isolates and disconnect at the end of
            # the chirp. Round the two corrected edges only once, in schedule().
            p = self._processor
            active = TX_LEAD_NS + p.pulse_ns
            for sensor in self._tx_antennas:
                timing = self._timings.blanking_timing(sensor)
                schedules[sensor] = timing.schedule(offset_ns=arrival_ns + p.pulse_ns, blank_ns=p.period_ns - active, active_ns=active)
        if self._settings["receiver.blanking"]:
            for sensor in self._rx_antennas:
                timing = self._timings.blanking_timing(sensor)
                schedules[sensor] = timing.schedule(offset_ns=arrival_ns - RX_LEAD_NS)
        self._pool.configure(blanking=schedules)

    def _use_calibration(self, calibration):
        super()._use_calibration(calibration)
        delay = np.mean(list(self._tx_rx_delays.values()))
        if self._settings["transmitter.pulse_period_chunks"] == 1:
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

    def _resume_capture(self):
        if not self._capturing or not self.sweepStep or self.stopping.is_set():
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
        if self.sweepStep and not config["scan.step"]:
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

    @property
    def _view(self):
        settings = self._requested_settings
        return tuple(settings[f"display.{name}"] for name in ("zero_doppler_filter", "full_velocity_range", "minimum_velocity"))

    def _process_frame(self, index, channels):
        if self._sweep is not None:
            return self._sweep.push(index, channels, *self._view)
        return super()._process_frame(index, channels)

    @QtCore.pyqtSlot(bool, float, float, float, result="QVariantMap")
    def inspectEcho(self, polar, distance, coordinate, velocity_width):
        sweep = self._sweep
        return sweep.inspect(polar, distance, coordinate, velocity_width) if sweep is not None else {}

    def _plot_window(self):
        return self._processor.capture_window(*self._view)


if __name__ == "__main__":
    run(PulseRadar)
