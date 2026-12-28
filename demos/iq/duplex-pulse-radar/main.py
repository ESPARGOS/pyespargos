#!/usr/bin/env python3
"""Live range, Doppler and azimuth from all eight pulse radar sensors."""

import math
import pathlib
import queue
import sys
from contextlib import ExitStack
from importlib import import_module

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from PyQt6 import QtCore
from demos.common.settings import EXPERT, Choice, Group, Number, Switch
from demos.iq.radar.application import RadarApplication, run
from demos.iq.radar.processing import C
from espargos.iq import control
from espargos.iq.pulse_radar import PulseScan, RATE, STEP
from duplex_processing import DuplexProcessor, DuplexSweep

PulseRadar = import_module("demos.iq.pulse-radar.main").PulseRadar


def discard(config):
    count = config["receiver.blank_samples"]
    return 56 if count is None else count


class DuplexPulseRadar(PulseRadar):
    processor_type = DuplexProcessor
    SETTINGS = {
        "transmitter": Group(pulse_period_chunks=Choice(STEP, "Pulse interval", options={STEP: "1536 samples"}, level=EXPERT)),
        "receiver": Group(
            sample_rate_hz=Choice(RATE, "Sample rate", options={RATE: "40 MSa/s"}, level=EXPERT),
            rx_gain=Number(42, "Receiver gain", "Changing gain repeats calibration", range=(0, 76), step=1, unit="dB"),
            blank_samples=Number(None, "Samples to discard", "Automatic skips the first 56 samples to suppress leakage", none="Automatic", range=(0, 231), step=1, level=EXPERT),
        ),
        "processing": Group(short_windows=Switch(False, "Fast targets", "Use 3.072 ms windows in batches of eight instead of 11.52 ms windows")),
    }
    REMOVED_SETTINGS = ("calibration", "transmitter.blanking", "transmitter.pulse_samples", "transmitter.feed", "receiver.blanking", "receiver.gain_mode", "receiver.bandwidth_hz")
    DEFAULTS = {"transmitter": {"frequency_hz": 2_442_000_000, "amplitude": 0.1}, "receiver": {"rx_gain": 42, "feed": "antenna_r"}}
    RECALIBRATION_SETTINGS = ("transmitter.frequency_hz", "transmitter.gain_a", "transmitter.gain_b", "receiver.rx_gain", "receiver.feed")

    @QtCore.pyqtProperty(bool, constant=True)
    def duplex(self):
        return True

    def _apply_radar_settings(self, config):
        super()._apply_radar_settings(config)
        # Keep the automatic setting in the UI and apply the hardware
        # recovery interval when computing the range axis.
        self._settings["receiver.blank_samples"] = discard(config)

    @classmethod
    def validate_config(cls, config):
        sampling = cls.processor_type.sampling_for(config)
        if discard(config) * C / (2 * RATE) >= sampling.display_range(config["processing.range_maximum"] or 0):
            raise ValueError("Increase processing.range_maximum or reduce receiver.blank_samples")
        if config["scan.step"] and sampling.history(config["scan.integration_time"]) < 8:
            raise ValueError(f"scan.integration_time needs at least eight windows ({8 * sampling.dt:g} s)")

    def _needs_calibration(self, config):
        return RadarApplication._needs_calibration(self, config)

    def _make_processor(self):
        # Calibration uses a 512-point FFT of a short reference pulse. Take
        # alternate frequencies to obtain its 256-point spectrum.
        p = DuplexProcessor(
            self._scan.matched[::2].conj(), self._scan.positions, self._frequency,
            history=self._history, sample_rate=RATE, range_maximum=self._settings["processing.range_maximum"] or 0,
            blank_samples=discard(self._settings), short_windows=self._sampling.short_windows, pulse_period_chunks=STEP,
        )
        if self.sweepStep:
            p.beamspace_period = 2.0
        return p

    def _open_radar(self):
        self._resources = ExitStack()
        self._capturing = False
        self._callback = self._epochs = self._sweep = None
        self._coverage = 0
        self._peak_hold = -math.inf
        self._captures = queue.Queue(maxsize=1024)
        self._frequency = self._settings["transmitter.frequency_hz"]
        self._rx_gain = self._settings["receiver.rx_gain"]
        self._pool = self._make_pool(layout=self.initial_config) if self.args.config else self._make_pool(hosts=self.args.single_array)
        if len(self._pool.hosts) != 1:
            raise ValueError("This demo needs one eight-sensor array")
        pool = self._resources.enter_context(self._pool)
        self._require_aperture(pool)
        gain = self._settings["transmitter.gain_a"], self._settings["transmitter.gain_b"]
        session = PulseScan(pool, self._frequency, self._rx_gain, rf_gain=gain, feed=self._settings["receiver.feed"], stop_event=self.stopping)
        if not session.board.transmit_authorized:
            raise PermissionError("Enable transmit authorization on the array before using duplex pulse radar.")
        self.request_mode(pool)
        self.workerState.emit("Synchronizing all eight receivers…", False, True)
        self._scan = self._resources.enter_context(session)
        self.workerState.emit("Calibrating and verifying eight transmitters by reciprocity…", False, True)
        phase, delay = session.calibrate()
        self.logger.info("Worst residual TX phase %.2f°, delay %.3f samples", np.max(abs(phase)), np.max(abs(delay)))
        self._correction = session.correction[:, ::2].astype(np.complex64)
        self._index = tuple(np.array([(0, *session.board.revision.sensor_index_to_row_col(i)) for i in range(8)]).T)
        pool.pulse_radar.gain_phase_compensation = False  # Already measured at the operating gain.
        pool.start_processing()
        self._configure_capture()
        if not getattr(self, "_paused", False):
            self._set_running(True)

    def _configure_capture(self):
        if self._callback is not None:
            self._callback.close()
        self._processor = self._make_processor()
        trigger = self._sampling.trigger()
        self._pool.configure(mode="pulse_radar", trigger=trigger)
        self._callback = self._pool.pulse_radar.measurements[trigger["mode"]].subscribe(self._capture, accept_when=lambda w: w.coverage_consistent)

    def _capture(self, cluster):
        if not self._capturing or not np.all(cluster.config_generation == self._generation):
            return
        if not np.all(cluster.alternating) or not np.all(cluster.counts == cluster.nominal_chunks):
            return
        if self._epochs is None:
            self._epochs = cluster.fire_time_ns[self._index].copy()
        if self._settle:
            self._settle -= 1
            return
        super()._capture(cluster)

    def _point(self, start=False):
        self._capturing = False
        self._scan.steer(self._sweep.direction if self._sweep else 0)
        if start:
            self._pool.start_transmission(amplitude=self._settings["transmitter.amplitude"])
        # Steer between integrations. Fence off old batches by generation
        # and discard the first two new windows for chirp handover.
        self._generation = control.set_config_and_wait(self._scan.board, {})
        self._generations = np.full(8, self._generation)
        self._settle = 2
        while not self._captures.empty():
            self._captures.get_nowait()
        self._capturing = True

    def _set_running(self, running):
        self._paused = not running
        self._capturing = False
        self._sweep = None
        self._clear_history()
        if running and not self.stopping.is_set():
            if self.sweepStep:
                self._sweep = DuplexSweep(self._processor, self.sweepStep, self.sweepLimit)
            self._point(start=True)
        else:
            self._pool.stop_transmission()

    def _update_live_settings(self, config):
        running = self._capturing
        self._set_running(False)
        self._apply_radar_settings(config)
        self._configure_capture()
        if running:
            self._set_running(True)

    def _process_frame(self, index, channels):
        maps = super()._process_frame(index, channels)
        if maps is not None and not self.stopping.is_set():
            self._point()
        return maps

    def _headroom_text(self):
        return f"RX gain {self._rx_gain} · Listening peak {self._peak_dbfs:.1f} dBFS" if self._peak_dbfs is not None else "Waiting for a pulse"

    def _close_radar(self):
        self._capturing = False
        self._sweep = None
        self._pool = None
        try:
            if self._callback is not None:
                self._callback.close()
        finally:
            self._resources.close()


if __name__ == "__main__":
    run(DuplexPulseRadar)
