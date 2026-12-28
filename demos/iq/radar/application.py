#!/usr/bin/env python3
"""OFDM MIMO radar and NLFM pulse radar."""

import os
import math
import pathlib
import queue
import signal
import sys
import threading
import time

# Keep BLAS threads from competing with packet reception.
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import numpy as np
from PyQt6 import QtCore, QtGui, QtQuick, QtQml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3]))
from demos.common import shared_settings as shared
from demos.common.helper_process import helper_process
from demos.common.settings import ESSENTIAL, EXPERT, Choice, Group, Number, SettingsError, Switch, flatten, nested
from demos.iq.common.application import ESPARGOSIQApplication
import espargos
from espargos.calibration import CalibrationState
from espargos.steering import Bartlett, Beamspace
from .processing import C, RATE, SAMPLES, PULSE_SAMPLES, INTERVAL, DOPPLER_WINDOWS, SAMPLE_RATES, render_maps
from espargos.iq import control as iq_control


def rx_bandwidth(settings):
    """In MHz, 0 for the widest one."""
    width = settings.get("receiver.bandwidth_hz", 0)
    if width is not None:
        return width / 1e6
    # A wider filter lets noise fold into the sampled band.
    return {20e6: 20, 10e6: 13}.get(settings["receiver.sample_rate_hz"], 40)


def blank_samples(settings):
    count = settings.get("receiver.blank_samples", 0)
    if count is not None:
        return count
    rate, width = settings["receiver.sample_rate_hz"] / 1e6, rx_bandwidth(settings)
    recovery = 6
    if 0 < width < 40:
        # A narrow analog filter rings after the pulse.
        recovery = max(10, math.ceil(10 * rate / width))
    if settings.get("receiver.blanking"):
        # Allow 200 ns for RF reconnection.
        recovery = max(recovery, math.ceil(0.20 * rate))
    return settings["transmitter.pulse_samples"] + recovery


class RadarImages(QtQuick.QQuickImageProvider):
    """Pack radar power into textures for the heatmap shader."""

    def __init__(self):
        super().__init__(QtQml.QQmlImageProviderBase.ImageType.Image)
        self.lock = threading.Lock()
        self.images = {}
        self.maximum_db = 30
        self.revision = 0

    def update(self, maps_db, visible=slice(None)):
        images = {}
        maximum_db = -32.0
        for name, values in zip(("doppler", "azimuth"), maps_db):
            # Store the 16-bit power value in the red and green channels.
            values = np.nan_to_num(values, nan=-32, neginf=-32, posinf=96)
            if name == "doppler":
                maximum_db = float(np.clip(values[:, visible].max(), -32, 96))
            else:
                # Repeat the first bin to interpolate across the FFT wraparound.
                values = np.concatenate((values, values[:, :1]), axis=1)

            packed = np.rint(np.clip((values + 32) / 128, 0, 1) * 65535).astype(np.uint16)
            rgba = np.zeros((*packed.shape, 4), np.uint8)
            rgba[..., 0] = packed >> 8
            rgba[..., 1] = packed & 255
            rgba[..., 3] = 255
            h, w = packed.shape
            images[name] = QtGui.QImage(rgba.data, w, h, w * 4, QtGui.QImage.Format.Format_RGBA8888).copy()

        with self.lock:
            self.images = images
            self.maximum_db = maximum_db
            self.revision += 1

    def clear(self):
        with self.lock:
            self.images.clear()
            self.maximum_db = 24
            self.revision += 1

    def requestImage(self, name, requestedSize):
        with self.lock:
            image = self.images.get(name.split("/")[0])
            if image is None:
                image = QtGui.QImage(1, 1, QtGui.QImage.Format.Format_RGBA8888)
                image.fill(QtGui.QColor(0, 0, 0, 255))
            return image, image.size()


class RadarApplication(ESPARGOSIQApplication):
    stateChanged = QtCore.pyqtSignal()
    frameChanged = QtCore.pyqtSignal()
    workerState = QtCore.pyqtSignal(str, bool, bool)
    workerError = QtCore.pyqtSignal(str)

    def _add_config_arguments(self, parser):
        source = parser.add_mutually_exclusive_group(required=True)
        source.add_argument("-s", "--single-array", help="IP or hostname of one ESPARGOS array")
        source.add_argument("-c", "--config", help="Combined-array YAML configuration")

    SETTINGS = {
        "transmitter": Group(
            "Transmitter",
            frequency_hz=Number(2_385_000_000, "Frequency", range=(2_310_000_000, 2_640_000_000), step=1000, unit="MHz", scale=1e6, level=ESSENTIAL),
            amplitude=Number(0.4, "Amplitude", "Compared to full scale", range=(0.01, 1), step=0.01),
            feed=shared.feed(label="RF output", feeds=("antenna_r", "antenna_l")),
        ),
        "receiver": Group(
            "Receiver",
            sample_rate_hz=Choice(80_000_000, "Sample rate", "A higher rate separates distances better, a lower one reaches further", options={round(rate): f"{rate / 1e6:g} MSa/s" for rate in SAMPLE_RATES}, level=ESSENTIAL),
            feed=shared.feed(feeds=("antenna_r", "antenna_l")),
            gain_mode=Choice("auto", "Gain", "Automatic gain is set once, just below the level at which the signals clip", options={"auto": "Automatic", "manual": "Manual"}),
            rx_gain=Number(25, "Receiver gain", "Also the first value that the automatic gain tries", range=(0, 76), step=1, unit="dB", when={"receiver.gain_mode": ["manual"]}),
        ),
        "processing": Group(
            "Processing",
            integration_time=Number(DOPPLER_WINDOWS * INTERVAL * SAMPLES / RATE, "Integration time", "More time reveals weaker echoes and separates velocities better, but fast targets smear", range=(0.1, 2), step=0.05, unit="s", level=ESSENTIAL),
            range_maximum=Number(None, "Longest distance", none="Automatic", range=(1, 100_000), unit="m", level=ESSENTIAL),
        ),
        "display": Group(
            "Display",
            linear_scale=Switch(True, "Linear colors", "Otherwise the colors follow the power in dB"),
            floor_db=Number(12.0, "Darkest color", "Power above the noise", range=(0, 70), step=1, unit="dB", below="display.ceiling_db"),
            ceiling_db=Number(24.0, "Brightest color", "Power above the noise", range=(0, 70), step=1, unit="dB"),
            automatic_maximum=Switch(True, "Adapt to strong echoes", "Raise the brightest color as far as the strongest echo needs it"),
            full_velocity_range=Switch(False, "All velocities", "Otherwise the plot shows velocities up to 2 m/s"),
        ),
        "calibration": Group(
            "Calibration",
            method=Choice(
                "auto",
                "Transmitters",
                "How the array measures the phases of its transmitters. The monitor in the controller needs a reference connection in both directions. Otherwise the sensors measure each other",
                options={"auto": "Automatic", "monitor": "Controller monitor", "reciprocity": "Between the sensors"},
                level=EXPERT,
            ),
        ),
    }
    RECEIVER_PANEL = False  # The worker applies the settings of the receiver together with the others
    RECALIBRATION_SETTINGS = ("transmitter.frequency_hz", "receiver.sample_rate_hz", "calibration.method")
    PROCESSING_SETTINGS = ("processing.integration_time", "processing.range_maximum", "receiver.blank_samples")
    # What changes the level at the receivers
    GAIN_SETTINGS = {
        "receiver.gain_mode",
        "receiver.feed",
        "receiver.blank_samples",
        "transmitter.amplitude",
        "transmitter.gain_a",
        "transmitter.gain_b",
        "transmitter.feed",
        "transmitter.pulse_samples",
    }
    # The receivers see the transmitters' direct signal far above every echo. The noise floor is lowest
    # when that signal fills the converter's range. It rises by a few dB with 6 dB less gain or with clear clipping.
    GAIN_TARGET_DBFS = -0.8

    def _add_argparse_arguments(self, parser):
        # The radar has its own mutually exclusive array arguments.
        pass

    @QtCore.pyqtProperty(bool, constant=True)
    def pulse(self):
        return self.processor_type.pulse

    @QtCore.pyqtProperty(bool, constant=True)
    def duplex(self):
        return False

    @classmethod
    def validate_config(cls, config):
        """Check settings that depend on each other."""

    def _process_args(self):
        super()._process_args()
        try:
            self.validate_config(flatten({name: self.initial_config[name] for name in self.schema.root.members}))
        except ValueError as error:
            raise SettingsError(str(error)) from None

    @property
    def radar_settings(self):
        """Settings that the worker has to apply."""
        return [name for name in self.schema.settings if not name.startswith(("display.", "generic."))]

    def _apply_radar_settings(self, config):
        self._settings = dict(config)
        self._sampling = self.processor_type.sampling_for(config)

    def _on_update_app_state(self, newcfg):
        config = flatten(self.appconfig.get())
        try:
            self.schema.check(nested(config))
            self.schema.adapt({**self.schema.defaults(), **nested(config)}, config)
            self.validate_config(config)
            changed = any(config[key] != self._requested_settings[key] for key in self.radar_settings)
            if changed:
                if self._busy:
                    raise ValueError("Wait for the current radar operation to finish before changing radar settings.")
                self._busy = True
                self.stateChanged.emit()
                if self.worker.is_alive():
                    self.commands.put(("config", config))
                else:
                    self.worker = threading.Thread(target=self._work, args=(config,), name="radar")
                    self.worker.start()
            self._requested_settings = config
        except ValueError as error:
            self.appconfig.set(nested(self._requested_settings))
            self.appconfig.emitShowError("Invalid radar settings", str(error))
        finally:
            super()._on_update_app_state(newcfg)

    def __init__(self, argv):
        super().__init__(argv)
        if os.environ.get("QT_QUICK_BACKEND") == "software":
            raise RuntimeError("The radar plots require Qt shaders. Unset QT_QUICK_BACKEND=software before starting the demo.")
        self._requested_settings = flatten(self.appconfig.get())
        self._apply_radar_settings(self._requested_settings)

        self._setup_status = ""
        self._status = "Connecting…"
        self._running = False
        self._busy = True
        self._revision = 0
        self._maximum_db = 30.0
        self._beamspace_period = 2.0

        self.commands = queue.Queue()
        self.stopping = threading.Event()

        self.provider = RadarImages()
        self.engine.addImageProvider("radar", self.provider)
        self.workerState.connect(self._state)
        self.workerError.connect(self._error)
        self.initialize_qml(pathlib.Path(__file__).with_name("Main.qml"))
        if not self.engine.rootObjects():
            raise RuntimeError("Could not load radar interface")

        self.worker = threading.Thread(target=self._work, name="radar")
        self.worker.start()

        self.refresh_timer = QtCore.QTimer(self)
        self.refresh_timer.timeout.connect(self._plot)
        self.refresh_timer.start(33)

    def _calibration_message(self):
        return self._setup_status

    @QtCore.pyqtSlot(str, bool, bool)
    def _state(self, status, running, busy):
        self._status, self._running, self._busy = status, running, busy
        self._setup_status = status if busy else ""
        self.ready = not busy
        self.initComplete.emit()
        self.stateChanged.emit()

    @QtCore.pyqtSlot(str)
    def _error(self, message):
        self._state(message, False, False)
        self.engine.rootObjects()[0].showError("Radar stopped", message)

    @QtCore.pyqtSlot()
    def _plot(self):
        with self.provider.lock:
            if self._revision == self.provider.revision:
                return
            self._revision = self.provider.revision
            self._maximum_db = self.provider.maximum_db
        self.frameChanged.emit()

    @QtCore.pyqtProperty(str, notify=stateChanged)
    def status(self):
        return self._status

    @QtCore.pyqtProperty(bool, notify=stateChanged)
    def transmitting(self):
        return self._running

    @QtCore.pyqtProperty(bool, notify=stateChanged)
    def busy(self):
        return self._busy

    @QtCore.pyqtProperty(int, notify=frameChanged)
    def revision(self):
        return self._revision

    @QtCore.pyqtProperty(float, notify=frameChanged)
    def maximumDb(self):
        return self._maximum_db

    @QtCore.pyqtProperty(float, notify=stateChanged)
    def beamspacePeriod(self):
        return self._beamspace_period

    @property
    def _history(self):
        return self._sampling.history(self._settings["processing.integration_time"])

    @QtCore.pyqtProperty("QStringList", constant=True)
    def sampleRates(self):
        return list(self.schema.settings["receiver.sample_rate_hz"].options.values())

    @QtCore.pyqtProperty("QVariantList", constant=True)
    def sampleRateValues(self):
        return list(self.schema.settings["receiver.sample_rate_hz"].options)

    @QtCore.pyqtProperty(int, notify=stateChanged)
    def sweepStep(self):
        return self._settings.get("scan.step", 0)

    @QtCore.pyqtProperty(int, notify=stateChanged)
    def sweepLimit(self):
        return self._settings.get("scan.limit", 60)

    @QtCore.pyqtProperty(float, notify=stateChanged)
    def windowSeconds(self):
        return self._sampling.dt

    @QtCore.pyqtProperty(float, notify=stateChanged)
    def sweepSeconds(self):
        return (2 * self.sweepLimit // self.sweepStep + 1) * (self._history + 2) * self._sampling.dt if self.sweepStep else 0

    @QtCore.pyqtProperty(int, notify=frameChanged)
    def measuredAngle(self):
        sweep = getattr(self, "_sweep", None)
        return sweep.angle if sweep is not None and sweep.angle is not None else -180

    @QtCore.pyqtProperty(float, notify=stateChanged)
    def blindRange(self):
        return blank_samples(self._settings) * C / (2 * self._sampling.rate)

    @QtCore.pyqtProperty(str, notify=stateChanged)
    def pulseDescription(self):
        if self.duplex:
            return "Duplex · 8 TX/RX · 40 MHz sweep · approximate range"
        samples = self._settings.get("transmitter.pulse_samples", PULSE_SAMPLES)
        tx_samples = samples * self._sampling.sample_step
        if tx_samples < 3:
            return f"{tx_samples}-sample TX pulse"
        return f"{tx_samples}-sample NLFM pulse · {self._sampling.rate / 1e6:g} MHz sweep"

    @QtCore.pyqtProperty(float, notify=stateChanged)
    def rangeMaximum(self):
        return self._sampling.display_range(self._settings["processing.range_maximum"] or 0)

    @QtCore.pyqtProperty(float, notify=stateChanged)
    def unambiguousRange(self):
        return self._sampling.unambiguous_range

    @QtCore.pyqtProperty(float, notify=stateChanged)
    def velocityLimit(self):
        return C / (4 * self._settings["transmitter.frequency_hz"] * self._sampling.dt)

    @QtCore.pyqtProperty(float, notify=stateChanged)
    def velocityMinimum(self):
        return -self.velocityLimit * (1 - 2 / self._sampling.doppler_bins(self._history))

    @QtCore.pyqtSlot(str, float)
    def command(self, name, value):
        if self._busy:
            return
        if name not in ("run", "calibrate"):
            return
        restart = not self.worker.is_alive()
        if name == "calibrate":
            self._state("Preparing radar calibration…", False, True)
        elif restart:
            self._error("Calibrate RX + TX to restart the radar.")
            return
        else:
            self._busy = True
            self.stateChanged.emit()
        if restart:
            self.worker = threading.Thread(target=self._work, name="radar")
            self.worker.start()
            return
        self.commands.put((name, value))

    def _make_processor(self):
        return self.processor_type(
            self._pool.iq_tx.positions.reshape(-1, 2),
            self._frequency,
            history=self._history,
            sample_rate=self._sampling.rate,
            range_maximum=self._settings["processing.range_maximum"] or 0,
            blank_samples=blank_samples(self._settings),
            listen_stop=self._sampling.listen_stop,
            short_windows=self._sampling.short_windows,
            pulse_samples=self._settings.get("transmitter.pulse_samples", PULSE_SAMPLES),
            pulse_period_chunks=self._settings.get("transmitter.pulse_period_chunks", 1),
        )

    def _prepare_blanking(self):
        pass

    def _needs_calibration(self, config):
        return any(config[key] != self._settings[key] for key in self.RECALIBRATION_SETTINGS)

    def _open_radar(self):
        self._frequency = self._settings["transmitter.frequency_hz"]
        self._captures = queue.Queue(maxsize=1024)
        self._peak_dbfs = None
        self._peak_hold = -math.inf
        self._rx_gain = self._settings["receiver.rx_gain"]
        self._coverage = 0
        self._capturing = False
        self._callback = None
        self._generations = None

        def status(text):
            self.workerState.emit(text, False, True)

        if self.args.config:
            self._pool = self._make_pool(layout=self.initial_config)
        else:
            self._pool = self._make_pool(hosts=self.args.single_array)
        self._require_aperture(self._pool)
        self._pool.open()

        # Keep reading packets during setup so they do not build up.
        self._pool.start_processing()
        for board in self._pool.boards:
            if not board.transmit_authorized:
                raise PermissionError(f"Enable transmit authorization on {board.host} before starting this demo.")

        tx = self._pool.iq_tx
        self._processor = self._make_processor()
        antennas = list(self._pool.sensors)
        self._tx_antennas = [antennas[i] for i in self._processor.tx_indices]
        self._rx_antennas = [antennas[i] for i in self._processor.rx_indices]

        # Select the receiving antennas from IQ data ordered by board, row, and column.
        boards = {board.host: (i, board) for i, board in enumerate(self._pool.boards)}
        rx_positions = []
        for antenna in self._rx_antennas:
            board_index, board = boards[antenna.host]
            row, column = board.revision.sensor_index_to_row_col(antenna.index)
            rx_positions.append((board_index, row, column))
        self._index = tuple(np.array(rx_positions).T)

        status(f"Configuring {len(self._tx_antennas)} transmitters and {len(self._rx_antennas)} receivers…")
        self.request_mode(self._pool)
        # Capture settings are shared by a board's receivers, so every sensor receives before the transmitters are selected.
        self._pool.configure(
            mode="iq_rx",
            frequency_hz=self._frequency,
            rx_gain=self._settings["receiver.rx_gain"],
            capture_path="wifi",
            sample_rate_hz=self._sampling.rate,
            bandwidth_hz=rx_bandwidth(self._settings) * 1e6,
            feed=self._settings["receiver.feed"],
        )
        self._pool.configure(trigger={"mode": "interval"})
        self._receivers = self._pool.select(sensors=self._rx_antennas)

        self._transmitters = self._pool.select(sensors=self._tx_antennas)
        self._prepare_blanking()
        self._transmitters.configure(
            mode="iq_tx",
            frequency_hz=self._frequency,
            sample_rate_hz=int(RATE),
            # Calibration restores these gains between measurements. Even
            # muted replay powers the PA, so reserve pulse gain for playback.
            rf_gain={"a": 0, "b": 0} if self.pulse else {"a": 2, "b": 0},
            bandwidth_hz=0,
            feed=self._settings["transmitter.feed"],
        )
        try:
            with tx.update(samples=self._processor.replay_samples):
                if self.pulse:
                    tx.signals.add(
                        waveform=self._processor.waveforms[0],
                        amplitude=self._settings["transmitter.amplitude"],
                        sensors=self._tx_antennas,
                        steering=Bartlett(Beamspace.from_angles(0, 0)),
                    )
                else:
                    for antenna, waveform in zip(self._tx_antennas, self._processor.waveforms):
                        tx.signals.add(waveform=waveform, amplitude=self._settings["transmitter.amplitude"], sensors=[antenna])
        except espargos.EspargosHTTPStatusError as error:
            if self.pulse and error.status == 400 and "invalid waveform recipe" in (error.body or ""):
                raise RuntimeError("This controller cannot generate the radar pulse. Update the controller and sensor firmware.") from error
            raise

        # Receivers, transmitters and the delay between them. Without arguments the pool chooses the transmitter method.
        tx_method = self._settings["calibration.method"]
        status(f"Calibrating RX, TX and TX–RX timing through Reference ({tx_method})…")
        if tx_method == "auto":
            self._pool.calibrate()
        else:
            self._pool.calibrate(espargos.IQMonitor() if tx_method == "monitor" else espargos.IQReciprocity(), espargos.IQTxRxLink())
        self._pool.require_calibration("FR+FT+F-delay")

        trigger = {"mode": "accumulate", "vector_chunks": 1, "interval_chunks": self._sampling.accumulation_chunks}
        if self._sampling.short_windows:
            # Request batches back to back. The automatic schedule leaves
            # gaps because it assumes that all eight sensors receive. Sensors
            # hold each batch until it is complete. Batches of 26 ms keep
            # the display smooth.
            interval, count = self._sampling.interval_chunks, 16
            trigger = {"mode": "batched_accumulate", "profile_length_chunks": 1, "profile_period_chunks": interval, "profiles_per_batch": count, "batch_period_chunks": interval * count}
        period = self._settings.get("transmitter.pulse_period_chunks", 1)
        if period > 1:
            trigger.update(vector_period_chunks=period, vector_offset_chunks=0)
        if self.pulse:
            trigger["alternate"] = True
        # Checksums take time that the sensors need for averaging.
        trigger["checksum"] = False
        try:
            self._receivers.configure(trigger=trigger)
        except espargos.EspargosHTTPStatusError as error:
            if self.pulse and error.status == 400 and "unknown field for trigger mode" in (error.body or ""):
                raise RuntimeError("This controller cannot average alternating pulses. Update the controller and sensor firmware.") from error
            raise
        self._accumulation_trigger = trigger
        if self.pulse:
            self._require_alternating_sums(trigger["mode"])
        self._callback = self._pool.iq_rx.measurements[trigger["mode"]].subscribe(self._capture, accept_when=lambda w: w.coverage_consistent)
        self._set_running(True)

        if not self.pulse:
            status("Measuring receiver frequency response…")
            self._measure_range_response()
        self.logger.info("TX–RX hardware delays (ns): %s", {str(a): round(d * 1e9, 3) for a, d in self._tx_rx_delays.items()})

    def _require_alternating_sums(self, mode, timeout=2):
        """Older sensors ignore the setting and add all pulses, which cancels every echo."""
        reports = queue.SimpleQueue()
        idx = self._index

        def capture(cluster):
            if np.all(cluster.counts[idx] > 0):
                reports.put(bool(cluster.alternating[idx].all()))

        subscription = self._pool.iq_rx.measurements[mode].subscribe(capture)
        deadline = time.monotonic() + timeout
        received = False
        try:
            # Windows from before the change can still arrive.
            while not self.stopping.is_set():
                if reports.get(timeout=max(0, deadline - time.monotonic())):
                    return
                received = True
        except queue.Empty:
            pass
        finally:
            subscription.close()
        if received:
            raise RuntimeError("The sensors do not subtract alternating pulses, so all echoes would cancel. Update the sensor firmware.")

    def _use_calibration(self, calibration):
        """Update RX corrections and check that range zero is still valid."""
        rx_calibration = calibration.select(sensors=self._rx_antennas, direction="rx")
        tx_calibration = calibration.select(sensors=self._tx_antennas, direction="tx")
        states = {c.state.sensor: c.state for g in rx_calibration.groups for c in g.corrections}
        tx_states = {c.state.sensor: c.state for g in tx_calibration.groups for c in g.corrections}
        if set(states) != set(self._rx_antennas) or set(tx_states) != set(self._tx_antennas):
            raise RuntimeError("Calibration is no longer valid. Recalibrate the radar.")

        # The hardware delay that remains from each transmitter to the corrected receivers. Removing it puts range zero at the antennas.
        rx_states = [states[a] for a in self._rx_antennas]
        try:
            self._tx_rx_delays = {a: calibration.tx_rx_offset(tx_states[a], rx_states)[0] for a in self._tx_antennas}
        except espargos.CalibrationError as error:
            raise RuntimeError(f"TX–RX timing is no longer valid. Recalibrate the radar. ({error})") from error
        frequencies = self._frequency + self._processor.offsets
        tx_response = np.exp(2j * np.pi * np.outer([self._tx_rx_delays[a] for a in self._tx_antennas], self._processor.offsets))
        # Coherent transmitters share the same chirp. Match their combined
        # response, whereas interleaved OFDM assigns each tone to one TX.
        timing_response = tx_response.mean(axis=0) if self.pulse else np.sum(tx_response * self._processor.masks, axis=0)

        self._calibration = rx_calibration.merge(tx_calibration)
        self._epochs = np.array([states[a].epoch for a in self._rx_antennas], np.uint64)
        rx_response = rx_calibration.response([states[a] for a in self._rx_antennas], frequencies)
        self._correction = (rx_response * timing_response).astype(np.complex64)

    def _measure_range_response(self, timeout=5):
        """Measure the filter rolloff for the range-response correction."""
        if not self._capturing:
            raise RuntimeError("Start transmission before measuring the range response")
        p = self._processor
        self._clear_history()

        captures = {}
        deadline = time.monotonic() + timeout
        try:
            while len(captures) < 32:
                index, channels = self._next_frame(timeout=max(0, deadline - time.monotonic()))
                captures.setdefault(index, channels)
        except queue.Empty as error:
            raise RuntimeError(f"Timed out measuring the range response: received {len(captures)}/32 usable windows from all {p.receiver_count} receivers") from error

        self._check_transmitters()
        p.set_range_response(np.mean(list(captures.values()), axis=0))

        # Drop the backlog collected while checking transmitter status.
        self._clear_history()

    def _check_transmitters(self):
        statuses = dict(zip(self._pool.hosts, self._pool.iq_tx.read()))
        for antenna in self._tx_antennas:
            state = CalibrationState.from_tx_status(antenna.host, statuses[antenna.host]["sensors"][antenna.index])
            if not self._calibration.covers([state]):
                raise RuntimeError("TX timing changed. Recalibrate RX + TX.")

    def _capture(self, cluster):
        if not self._capturing:
            return

        idx = self._index
        counts, hashes = cluster.counts[idx], cluster.coverage_hashes[idx]
        if (
            cluster.vector_chunks != 1
            or cluster.sample_rate_hz != self._processor.sample_rate
            or cluster.center_freq_hz != self._frequency
            or not np.array_equal(cluster.fire_time_ns[idx], self._epochs)
            or not np.array_equal(cluster.config_generation[idx], self._generations)
        ):
            return

        # Only RX sensors contribute samples.
        if np.any(counts <= 0) or not np.all(counts == counts[0]) or not np.all(hashes == hashes[0]) or np.any(cluster.flags[idx] & 3):
            return

        iq = cluster.iq[idx].copy()
        if not np.all(np.isfinite(iq)):
            return

        if self.pulse:
            peak = self._processor.listening_peak(iq, self._correction)
        else:
            peak = float(np.max(cluster.adc_peak[idx]))
        self._peak_dbfs = 20 * math.log10(peak / 512) if peak > 0 else -math.inf
        self._peak_hold = max(self._peak_hold, self._peak_dbfs)
        self._coverage = float(counts[0, 0]) / self._processor.interval_chunks
        try:
            self._captures.put_nowait((cluster.source_chunk_start, iq))
        except queue.Full:
            pass

    def _apply_tx_gain(self, active):
        gain = {"a": self._settings["transmitter.gain_a"], "b": self._settings["transmitter.gain_b"]} if active else {"a": 0, "b": 0}
        self._transmitters.configure(rf_gain=gain)

    def _set_running(self, running):
        self._capturing = False
        if running:
            self._use_calibration(self._pool.calibrations.snapshot)
            self._transmitters.start_transmission()
            if self.pulse:
                self._apply_tx_gain(True)
            self._check_transmitters()
            self._capture_boundary()
        else:
            self._transmitters.stop_transmission()
            if self.pulse:
                self._apply_tx_gain(False)
            self._clear_history()
        self._capturing = running
        if running and self._settings["receiver.gain_mode"] == "auto":
            self._tune_gain()

    def _set_gain(self, gain):
        self._rx_gain = int(gain)
        self._receivers.configure(rx_gain=self._rx_gain)

    def _tune_gain(self, windows=24, timeout=3):
        """Set the RX gain so that the strongest receiver's peak is just below full scale."""
        for _ in range(6):
            self._clear_history()
            self._peak_hold = -math.inf
            try:
                for _ in range(windows):
                    self._captures.get(timeout=timeout)
            except queue.Empty as error:
                raise RuntimeError("No coherent accumulated IQ while adjusting the RX gain. Check the array and recalibrate.") from error
            peak = self._peak_hold
            # A clipped peak says nothing about the level above full scale.
            step = -4 if peak >= -0.3 else math.floor(self.GAIN_TARGET_DBFS - peak) if math.isfinite(peak) else 0
            gain = min(max(self._rx_gain + step, 0), 76)
            if gain == self._rx_gain:
                break
            self._set_gain(gain)
            self._capture_boundary()
        self._clear_history()
        self.logger.info("RX gain %d, peak %.1f dBFS", self._rx_gain, self._peak_hold)

    def _clear_history(self):
        self._peak_dbfs = None
        for _ in range(self._captures.qsize()):
            self._captures.get_nowait()
        self._processor.reset()

    def _capture_boundary(self):
        # Advance the generation so buffered captures can be rejected. An empty write changes no setting.
        for board in self._pool.boards:
            iq_control.set_config(board, {})
        generations = {b.host: iq_control.get_config(b)["config_generation"] for b in self._pool.boards}
        self._generations = np.array([generations[a.host] for a in self._rx_antennas], np.uint32)
        self._pool.iq_rx.clear_chunks()
        self._clear_history()

    def _update_live_settings(self, config):
        changed = {key for key in self.radar_settings if config[key] != self._settings[key]}
        running = self._capturing
        self._capturing = False
        self._apply_radar_settings(config)
        if changed.intersection(self.PROCESSING_SETTINGS):
            previous = self._processor
            self._processor = self._make_processor()
            self._processor.range_weights = previous.range_weights.copy()
        if changed & {"transmitter.amplitude", "transmitter.pulse_samples"}:
            with self._pool.iq_tx.update():
                for tx_signal in self._pool.iq_tx.signals:
                    if "transmitter.pulse_samples" in changed:
                        tx_signal.waveform = self._processor.waveforms[0]
                    tx_signal.amplitude = config["transmitter.amplitude"]
            if not running:
                self._transmitters.stop_transmission()
            self._check_transmitters()
        if running and changed & {"transmitter.gain_a", "transmitter.gain_b"}:
            self._apply_tx_gain(True)
        if changed & {"receiver.rx_gain", "receiver.gain_mode"} and config["receiver.gain_mode"] == "manual":
            self._set_gain(config["receiver.rx_gain"])
        if "transmitter.feed" in changed:
            self._transmitters.configure(feed=self._settings["transmitter.feed"])
        if "receiver.feed" in changed:
            self._receivers.configure(feed=self._settings["receiver.feed"])
        if "transmitter.pulse_samples" in changed or changed.difference(self.PROCESSING_SETTINGS):
            self._capture_boundary()
        else:
            self._clear_history()
        self._capturing = running
        if running and config["receiver.gain_mode"] == "auto" and changed & self.GAIN_SETTINGS:
            self._tune_gain()

    def _headroom_text(self):
        if self._peak_dbfs is None:
            return "Est. RX headroom: —"
        gain = f"RX gain {self._rx_gain}{' (automatic)' if self._settings['receiver.gain_mode'] == 'auto' else ''}"
        if self._sampling.pulse:
            return f"{gain} | Averaged listening peak {self._peak_dbfs:.1f} dBFS"
        return f"{gain} · Est. RX headroom {-self._peak_dbfs:.1f} dB (peak {self._peak_dbfs:.1f} dBFS)"

    def _next_frame(self, timeout=1):
        index, iq = self._captures.get(timeout=timeout)
        channels = self._processor.channels(iq, self._correction)
        return index, channels

    def _process_frame(self, index, channels):
        self._processor.push(channels, index)

    def _close_radar(self):
        self._capturing = False
        pool, self._pool = self._pool, None
        if pool is not None:
            try:
                if self._callback is not None:
                    self._callback.close()
                    if self.pulse:
                        # The next calibration switches these sensors back to RX.
                        try:
                            self._apply_tx_gain(False)
                        except Exception as error:
                            self.logger.warning("Could not lower RF gain before muting: %s", error)
            finally:
                pool.close()

    def _plot_window(self):
        return self._processor.capture_window()

    def _work(self, config=None):
        # Apply settings in the worker that handles hardware I/O.
        if config is not None:
            self._apply_radar_settings(config)
        self._pool = None
        plot_worker = helper_process()
        pending_plot = None
        plot_valid = False

        try:
            # A sweep processes only one beam per turn. Leave the separate
            # plotting process dormant until we need sliding windows.
            if not self._settings.get("scan.step"):
                plot_worker.submit(os.getpid).result()
            self._open_radar()
            p = self._processor
            self._beamspace_period = p.beamspace_period
            last_plot = last_status = 0
            plot_times = []
            last_capture = time.monotonic()
            self.workerState.emit("Building the first Doppler window…", True, False)

            while not self.stopping.is_set():
                while not self.commands.empty():
                    name, value = self.commands.get_nowait()
                    # Let the current calculation finish, but discard its old data.
                    plot_valid = False
                    if name == "run":
                        self._set_running(bool(value))
                    elif name in ("calibrate", "config"):
                        self.provider.clear()
                        running = self._capturing
                        recalibrate = name == "calibrate" or self._needs_calibration(value)
                        if recalibrate:
                            self._close_radar()
                            if name == "config":
                                self._apply_radar_settings(value)
                            self._open_radar()
                            if not running:
                                self._set_running(False)
                        else:
                            self._update_live_settings(value)
                        p = self._processor
                        self._beamspace_period = p.beamspace_period
                        plot_times.clear()
                    if name in ("run", "calibrate", "config"):
                        last_capture = time.monotonic()
                        self.workerState.emit("Collecting…" if self._capturing else "Transmission paused", self._capturing, False)

                if not self._capturing:
                    self.stopping.wait(0.05)
                    continue

                try:
                    frame = self._next_frame(timeout=0.05)
                    last_capture = time.monotonic()
                except queue.Empty:
                    if time.monotonic() - last_capture > 5:
                        raise RuntimeError("No coherent accumulated IQ for five seconds. Check the array and recalibrate.")
                    continue

                # A sweep produces a complete plot at each beam change.
                # Sliding windows are more expensive and render asynchronously.
                for remaining in range(self._captures.qsize(), -1, -1):
                    maps_db = self._process_frame(*frame)
                    if maps_db is not None:
                        self.provider.update(maps_db)
                    if remaining:
                        # A host-steered sweep discards queued windows
                        # from the previous direction on each beam change.
                        try:
                            frame = self._next_frame(timeout=0)
                        except queue.Empty:
                            break

                now = time.monotonic()
                if pending_plot is not None and pending_plot.done():
                    maps_db = pending_plot.result()
                    pending_plot = None
                    if plot_valid and maps_db is not None:
                        visible = slice(None) if self._requested_settings["display.full_velocity_range"] else p.walking_bins[::-1]
                        self.provider.update(maps_db, visible)
                        plot_times.append(now)

                if pending_plot is None and now - last_plot >= 0.05 and len(p.frames) == p.history:
                    window = self._plot_window()
                    if window is not None:
                        pending_plot = plot_worker.submit(render_maps, p.plot_config, p.range_weights, window)
                        plot_valid = True
                    last_plot = now

                if now - last_status >= 0.5:
                    if self.sweepStep:
                        cadence = f"{p.history} windows · {p.history * p.dt * 1000:.1f} ms integration per angle"
                        plot_times.clear()
                    else:
                        plot_times = [t for t in plot_times if now - t < 2]
                        fps = (len(plot_times) - 1) / max(plot_times[-1] - plot_times[0], 0.01) if len(plot_times) > 1 else 0
                        cadence = f"{fps:.0f} plots/s"
                    coverage = f"Input coverage {self._coverage:.1%}"
                    if self.pulse:
                        coverage += f" ({self._coverage * self._settings['transmitter.pulse_period_chunks']:.1%} of pulses)"
                    self.workerState.emit(f"{coverage} · {cadence} · {p.missing} missing windows · {self._headroom_text()}", True, False)
                    last_status = now
        except Exception as error:
            self.logger.exception("Radar stopped")
            self.workerError.emit(str(error))
        finally:
            if self._pool is not None:
                try:
                    self._close_radar()
                except Exception as error:
                    self.workerError.emit(f"Could not confirm TX shutdown: {error}")
            plot_worker.shutdown(wait=True, cancel_futures=True)

    def onAboutToQuit(self):
        self.stopping.set()
        if hasattr(self, "worker"):
            self.worker.join()
        super().onAboutToQuit()


def run(application):
    app = application(sys.argv)
    signal.signal(signal.SIGINT, lambda *_: app.quit())
    signal.signal(signal.SIGTERM, lambda *_: app.quit())
    sys.exit(app.exec())
