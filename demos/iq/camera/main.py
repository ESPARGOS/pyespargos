#!/usr/bin/env python
"""Live direction-finding overlay for arbitrary signals, computed from raw IQ.

The camera combines all calibrated observations in each selected frequency band
before estimating arrival directions.
"""

import argparse
import multiprocessing
import os
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
import pathlib
import sys
import threading
import queue
import time

sys.path.append(str(pathlib.Path(__file__).absolute().parents[3]))

# The DSP worker solves many small covariance matrices. Extra BLAS threads
# compete with packet reception and video decoding on the same machine.
if __name__ == "__main__":
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import numpy as np
import PyQt6.QtCore

import espargos
from demos.common.camera.view import CameraView
from demos.common.application import CombinedArrayMixin
from espargos import CHUNK_SAMPLES
from espargos.iq.rx.packet import IQ_SYNC_INFO_GRID_SYNCED
from demos.iq.common.application import IQCaptureApplication, configure_capture
from demos.iq.camera.processing import DirectionHistory, channelize, peak_directions
from demos.iq.camera.worker import process_capture, process_captures, initialize_processor
from demos.iq.common.iq_waterfall import WaterfallImageProvider

try:
    from .iq_overlay import IQCameraOverlay
except ImportError:
    from iq_overlay import IQCameraOverlay


ADC_FULL_SCALE = 512.0
WATERFALL_HEIGHT = 180
STATE_POLL_INTERVAL_S = 2.0
SIGNAL_PREVIEW_STRIDE = 8
# Interval captures that may wait for the DSP worker.
INTERVAL_QUEUE_CAPTURES = 64
# Signal-mode trigger threshold in standard deviations of the noise in I and Q.
# The sensors compare single samples, and captures are a scarce resource (about
# ten per second): a lower threshold spends them on noise and marginal signals.
TRIGGER_THRESHOLD_SIGMA = 12.0


def _is_signal_preview(source):
    return isinstance(source, espargos.IQCluster) and source.signal_board_index is not None


@dataclass
class StreamFrame:
    block: espargos.IQStreamCluster  # Shared calibration and timing metadata.
    iq: np.ndarray


class StreamFrames:
    """Group synchronized 128-sample blocks for one camera update (~32 ms)."""

    def __init__(self):
        self.epoch = None
        self.index = -1
        self.blocks = {}

    def add(self, block, epoch):
        length = espargos.IQStreamPacket.SAMPLE_COUNT
        count = max(1, round(0.032 * block.sample_rate_hz / length))
        index, slot = divmod(block.first_sample // length, count)
        if epoch != self.epoch:
            self.blocks.clear()
            self.index = -1
            self.epoch = epoch
        if index < self.index:
            return None
        frame = None
        if index != self.index:
            if self.blocks:
                frame = self._finish()
            self.index = index
        self.blocks[slot] = block
        if len(self.blocks) == count:
            frame = self._finish()
            self.index += 1
        return frame

    def _finish(self):
        ordered = [self.blocks[i] for i in sorted(self.blocks)]
        self.blocks.clear()
        # Each block becomes its own FFT row, including when a block was lost.
        return StreamFrame(ordered[0], np.concatenate([b.iq for b in ordered], axis=-1))


class EspargosIQCamera(CombinedArrayMixin, IQCaptureApplication):
    """IQ camera for a rectangular ESPARGOS combined array."""

    triggerModeChanged = PyQt6.QtCore.pyqtSignal()
    autoThresholdChanged = PyQt6.QtCore.pyqtSignal()

    DEFAULT_CONFIG = {
        "camera": CameraView.DEFAULT_CONFIG,
        "capture": {
            "frequency_hz": 2472000000,
            "capture_path": "wifi",
            "sample_rate_hz": 80000000,
            "adc_source_sel": 15,
            "bandwidth_hz": 20000000,
            "gain_mode": "manual",
            "rx_gain": 35,
            "feed": "antenna_r",
            "trigger": {"mode": "auto", "threshold": 64, "antennas": list(range(8)), "holdoff_ms": 1, "capture_chunks": 56, "quiet_threshold": 0},
        },
        "receiver": {
            "auto_threshold": True,
        },
        "beamformer": {
            "type": "Root-MUSIC",
            "resolve_multiple_arrivals": True,
            "interval_bursts": 16,
            "stream_frames": 16,
            "accumulation_windows": 1,
            "signal_triggers": 1,
            "source_dynamic_range_db": 12.0,
            "min_purity": 0.3,
            "min_bandwidth_mhz": 0.0,
            "reject_dc": True,
            "band_limit": False,
            "band_low_mhz": 2400.0,
            "band_high_mhz": 2500.0,
            "persistence_s": 0.20,
            "resolution_azimuth": 128,
            "resolution_elevation": 64,
        },
        "visualization": {
            "space": "camera",
            "waterfall": True,
            "markers": True,
            "edge_markers": True,
            "dynamic_range_db": 12.0,
            "display_mode": "flashes",
            "flash_width_deg": 4.0,
            "azimuth_correction": 0.0,
            "elevation_correction": 0.0,
        },
    }

    def _add_argparse_arguments(self, parser):
        super()._add_argparse_arguments(parser)
        parser.add_argument("--no-camera", action="store_true", help="Show the radio overlay without a video camera")

    def __init__(self, argv):
        CameraView.configure_rendering()
        parser = argparse.ArgumentParser(description="ESPARGOS Demo: IQ camera overlay for arbitrary signals", add_help=False)
        super().__init__(argv, argparse_parent=parser)
        if self.args.no_camera:
            self.appconfig.set({"camera": {"enable": False}})

        self.iqcontrol = None
        self._window = (np.hanning(CHUNK_SAMPLES) / (np.sum(np.hanning(CHUNK_SAMPLES)) * ADC_FULL_SCALE)).astype(np.float32)
        self._lock = threading.Lock()
        self._stream_frames = StreamFrames()
        stream_window = np.hanning(espargos.IQStreamPacket.SAMPLE_COUNT)
        self._stream_window = (stream_window / (stream_window.sum() * ADC_FULL_SCALE)).astype(np.float32)
        self._stop = threading.Event()
        self._pending = queue.Queue(maxsize=1)
        # Interval captures wait here in order. Each one supplies a waterfall
        # row and joins the beamforming backlog, which costs little. The image
        # is rendered from the newest one, as often as the worker manages.
        self._interval_pending = deque()
        self._wake = threading.Event()
        self._dsp_executor = ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn"))
        self._dsp_executor.submit(initialize_processor)
        self.dsp_ms = 0.0
        self._processor = threading.Thread(target=self._process_pending, daemon=True)
        self.processed_captures = 0
        self.dropped_captures = 0
        self.queue_dropped_captures = 0
        self.late_captures = 0
        self.capture_to_process_ms = 0.0
        self._manager = threading.Thread(target=self._manage_capture, daemon=True)
        self._status = "Synchronizing"  # overrides the calibration status while set
        self._noise_power = None
        self._capture_time = 0.0
        self._latest_signal_position = None
        self._reset_image()
        self.appConfigChanged.connect(self._view_changed)

        self.waterfall = WaterfallImageProvider(CHUNK_SAMPLES, WATERFALL_HEIGHT)
        self.engine.addImageProvider("iq-camera-waterfall", self.waterfall)
        self.camera_view = CameraView(self.appconfig, parent=self, update_signal=self.appConfigChanged)
        self.video_camera = self.camera_view.initialize()

    def _reset_image(self, clear_backlog=True):
        self._cleared_at = time.perf_counter()
        self._history = DirectionHistory()
        self._render_key = None
        self._emission_time = 0.0
        if clear_backlog:
            self._backlog_since = self._cleared_at
            self._waterfall_dirty = False
            self._waterfall_row_us = 0.0
            self._span_mhz = (0.0, 0.0)
        self._strongest = None  # (weight, power, low MHz, high MHz, purity) within the current GUI tick

    @PyQt6.QtCore.pyqtProperty("QVariantMap", constant=True)
    def triggerDefaults(self):
        timing = {"vector_period_chunks": 0, "vector_offset_chunks": 0}
        return {
            "interval": {"interval_chunks": 4096, "burst_chunks": 1, "offset_chunks": 0},
            "accumulate": {"interval_chunks": 4096, "vector_chunks": 4, "offset_chunks": 0, **timing},
            "batched_accumulate": {"profile_length_chunks": 1, "profile_period_chunks": 24, "profiles_per_batch": 256, "batch_period_chunks": 0, **timing},
            "downsample": {"sample_rate_hz": 16000},
            "signal": self.DEFAULT_CONFIG["capture"]["trigger"],
        }

    def _create_receiver(self, owner):
        capture = dict(self.appconfig.get("capture"))
        trigger = capture["trigger"]
        # ConfigManager merges dictionaries, so changing just the mode on the
        # command line otherwise leaves the default Signal-only fields behind.
        defaults = self.triggerDefaults
        mode = trigger["mode"]
        if mode == "auto":
            mode = "signal" if len(owner.boards) == 1 else "interval"
        if mode not in defaults:
            raise ValueError(f"Unknown capture trigger mode: {mode}")
        capture["trigger"] = {"mode": mode, **{key: trigger.get(key, value) for key, value in defaults[mode].items() if key != "mode"}}
        if mode == "downsample":
            # Digital downsampling reads the Bluetooth path through its 1.2 MHz filter. Its output rate is the sample rate.
            capture.update(capture_path="bluetooth", sample_rate_hz=capture["trigger"]["sample_rate_hz"], bandwidth_hz=1200000)
        if len(owner.boards) > 1 and capture["trigger"]["mode"] == "signal":
            raise ValueError("Signal trigger requires one board; choose capture.trigger.mode=interval or accumulate for a combined array")
        try:
            receiver = super()._create_receiver(owner)
            configure_capture(owner, **capture)
        except Exception as error:
            # initialize_pool closes the connection when receiver setup fails.
            # Release the sensors while the controller is still reachable.
            try:
                self.restore_wifi(owner)
            except Exception as cleanup:
                error.add_note(f"Could not restore WiFi mode: {cleanup}")
            raise
        self._capture_trigger = capture["trigger"]
        self._initial_capture = capture
        self._display_feed = capture["feed"]
        return receiver

    # ---- capture events (pool processing thread) ----

    def _on_signal_preview(self, cluster):
        if self.appconfig.get("beamformer", "signal_triggers") > 1:
            return
        # A 56-chunk event takes about 110 ms to arrive. Sample the live
        # transfer while leaving verification and ACK of the full event to
        # the receiver. A preview must never displace a queued full capture.
        offset = int(cluster.capture_chunk_offset.flat[0])
        if offset % SIGNAL_PREVIEW_STRIDE != SIGNAL_PREVIEW_STRIDE // 2 or self._pending.full():
            return
        if not cluster.complete or not np.all(cluster.source_chunk_index == cluster.source_chunk_index.flat[0]):
            return
        sync = int(cluster.sync_info.flat[0])
        if not sync & IQ_SYNC_INFO_GRID_SYNCED or not np.all(cluster.sync_info == sync):
            return
        self._on_capture(cluster)

    def _on_capture(self, source):
        received_at = time.perf_counter()
        self._capture_time = received_at
        if self._stop.is_set() or self.receiver.calibrating or self.receiver.reference_id(source) is None:
            return
        preview = _is_signal_preview(source)
        if preview or isinstance(source, espargos.IQSignalCluster):
            generation = int(source.config_generation.flat[0])
            capture = int(source.capture_id.flat[0]) if preview else source.capture_id
            offset = int(source.capture_chunk_offset.flat[0]) if preview else source.chunk_count
            previous = self._latest_signal_position
            if previous is not None:
                # Both firmware counters wrap. Compare the capture ID only
                # within its generation; a new configuration restarts IDs.
                advance = (generation - previous[0] if generation != previous[0] else capture - previous[1]) & 0xFFFFFFFF
                if advance >= 0x80000000 or (advance == 0 and offset <= previous[2]):
                    # Repaired chunks and full events can arrive after a newer one.
                    self.dropped_captures += 1
                    self.late_captures += 1
                    return
            self._latest_signal_position = (generation, capture, offset)
        elif isinstance(source, espargos.IQStreamCluster):
            epoch = (source.config_generation.tobytes(), source.sync_info, source.center_freq_hz, source.sample_rate_hz, self.receiver.reference_id(source), self._backlog_since)
            source = self._stream_frames.add(source, epoch)
            if source is None:
                return
        elif isinstance(source, espargos.IQCluster):
            if len(self._interval_pending) >= INTERVAL_QUEUE_CAPTURES:
                try:
                    self._interval_pending.popleft()
                except IndexError:
                    pass
                self.dropped_captures += 1
                self.queue_dropped_captures += 1
            self._interval_pending.append((received_at, source))
            self._wake.set()
            return
        try:
            self._pending.put_nowait((received_at, source))
        except queue.Full:
            try:
                self._pending.get_nowait()
            except queue.Empty:
                pass
            self.dropped_captures += 1
            self.queue_dropped_captures += 1
            self._pending.put_nowait((received_at, source))
        self._wake.set()

    def _process_pending(self):
        while not self._stop.is_set():
            if not self._interval_pending and self._pending.empty():
                self._wake.wait(0.1)
            self._wake.clear()
            while self._interval_pending and not self._stop.is_set():
                # Everything that waited shares one exchange and one image, so
                # falling behind makes the batches larger, not the delay.
                captures = []
                while self._interval_pending:
                    captures.append(self._interval_pending.popleft())
                try:
                    self._locate_batch([c for c in captures if c[0] >= self._cleared_at])
                except Exception:
                    self.logger.exception("Could not process captures")
            try:
                received_at, source = self._pending.get_nowait()
            except queue.Empty:
                continue
            self._process(received_at, source, True)

    def _process(self, received_at, source, render):
        try:
            if received_at < self._cleared_at:
                return
            if self._locate_emissions(source, received_at, render):
                self.processed_captures += 1
        except Exception:
            self.logger.exception("Could not process a capture")
        self.capture_to_process_ms = (time.perf_counter() - received_at) * 1000

    def _locate_emissions(self, source, received_at, render=True):
        """Locate the emissions in one capture event and add them to the image."""

        prepared = self._prepare_capture(source, received_at, render)
        if prepared is None:
            return
        args, context = prepared
        return self._apply_result(self._dsp_executor.submit(process_capture, *args).result(), context)

    def _locate_batch(self, captures):
        """Process waiting captures in one exchange with the DSP worker. The last one renders the image."""

        prepared = []
        for index, (received_at, source) in enumerate(captures):
            try:
                item = self._prepare_capture(source, received_at, index == len(captures) - 1)
            except Exception:
                self.logger.exception("Could not process a capture")
                item = None
            if item is not None:
                prepared.append(item)
        if not prepared:
            return
        results = self._dsp_executor.submit(process_captures, [args for args, _ in prepared]).result()
        for result, (_, context) in zip(results, prepared):
            if self._apply_result(result, context):
                self.processed_captures += 1
        self.capture_to_process_ms = (time.perf_counter() - prepared[-1][1][0]) * 1000

    def _prepare_capture(self, source, received_at, render):
        """Spectra and settings of one capture, as the DSP worker takes them."""

        backlog_since = self._backlog_since
        if received_at < self._cleared_at:
            return
        if isinstance(source, StreamFrame):
            iq, source = source.iq, source.block
            window = self._stream_window
        else:
            iq = source.iq
            window = self._window
        bins = len(window)
        generations = np.asarray(source.config_generation).reshape(len(source.config_generation), -1)
        if self.receiver.calibrating or not np.all(generations == generations[:, :1]):
            return
        now = time.perf_counter()
        beamformer = self.appconfig.get("beamformer")
        sample_rate = float(np.ravel(source.sample_rate_hz)[0])
        center = float(np.ravel(source.center_freq_hz)[0])

        # The SDK corrects the spectra the worker beamforms, so calibration costs one multiplication.
        windows = np.asarray(iq).reshape(*np.shape(iq)[:3], -1, bins)
        try:
            spectra = self._combine(self.receiver.apply_calibration(source, spectrum=channelize(windows, window, beamformer["reject_dc"])))
        except espargos.IQCalibrationError:
            return
        # AGC can choose a new gain on every chunk. Reset the noise estimator
        # for commanded hardware changes, never for one sensor's first sample.
        preview = _is_signal_preview(source)
        kind = "interval"
        if preview or isinstance(source, espargos.IQSignalCluster):
            kind = "signal"
        elif isinstance(source, espargos.IQStreamCluster):
            kind = "stream"
        elif isinstance(source, espargos.IQAccumCluster):
            kind = "accumulate"
        noise_key = (kind, sample_rate, center, tuple(generations[:, 0]), self.receiver.reference_id(source))
        visualization = dict(self.appconfig.get("visualization"))
        if preview:
            visualization["waterfall"] = False  # The full event supplies every waterfall row once.
        event_id = None
        event_count = 1
        if isinstance(source, espargos.IQCluster) and not preview and self.captureTriggerMode == "interval":
            trigger = self._capture_trigger
            event_count = int(beamformer["interval_bursts"])
            period = max(1, trigger["interval_chunks"])
            # The firmware schedules bursts on a wrapping 24-bit chunk grid.
            # Subtract the position within the burst from the SDK's unwrapped index.
            raw = int(source.source_chunk_index.flat[0]) & 0xFFFFFF
            event_id = source.chunk_index - (raw - trigger.get("offset_chunks", 0)) % period
        elif isinstance(source, espargos.IQSignalCluster):
            event_count = int(beamformer["signal_triggers"])
            event_id = received_at  # Complete captures are delivered in acquisition order.
        elif isinstance(source, espargos.IQStreamCluster):
            event_count = int(beamformer["stream_frames"])
            event_id = source.first_sample
        elif isinstance(source, espargos.IQAccumCluster):
            event_count = int(beamformer["accumulation_windows"])
            event_id = received_at
        part_id = source.chunk_index if isinstance(source, espargos.IQCluster) else None
        args = (spectra, self._aperture_shape, center, sample_rate, noise_key, dict(beamformer), visualization, now, backlog_since, event_id, event_count, self._occupied_cells, part_id, render)
        return args, (received_at, render, bins, sample_rate, beamformer)

    def _apply_result(self, result, context):
        received_at, render, bins, sample_rate, beamformer = context
        if render:
            self.dsp_ms = result["dsp_ms"]
        with self._lock:
            if received_at < self._cleared_at:
                return
            self._noise_power = result["noise"]
            if result["rows"] is not None:
                self.waterfall.add_rows(result["rows"])
                self._waterfall_dirty = True
            self._waterfall_row_us = bins / sample_rate * 1e6
            self._span_mhz = result["span"]
            if result["image"] is not None:
                self._history.add(result["image"], received_at, max(beamformer["persistence_s"], 1e-3))
            strongest = result["strongest"]
            if strongest is not None and (self._strongest is None or strongest[0] > self._strongest[0]):
                self._strongest = strongest
        return True

    def _combine(self, data):
        """Return measured antennas in row-major order across the aperture."""
        return self.pool.geometry.in_grid_order(np.asarray(data)[None])[0]

    # ---- display (GUI thread) ----

    @PyQt6.QtCore.pyqtSlot()
    def updateSpatialSpectrum(self):
        if self._stop.is_set():
            return
        now = time.perf_counter()
        with self._lock:
            image = self._history.power
            opacity = self._history.opacity(now, max(self.appconfig.get("beamformer", "persistence_s"), 1e-3))
            render_key = (self._history.received, round(255 * opacity))
            waterfall_dirty, strongest = self._waterfall_dirty, self._strongest
            span, row_us = self._span_mhz, self._waterfall_row_us
            self._waterfall_dirty = False
            self._strongest = None

        if self._status is not None:
            self.overlay.set_capture_status(self._status)
        elif self.iqcontrol.referenceBusy or self.receiver.calibrating:
            self.overlay.set_capture_status("Calibrating")
        elif self.iqcontrol.calibrationError:
            self.overlay.set_capture_status("Calibration failed · open RX for details")
        elif self.iqcontrol.syncNeeded or not self.pool.calibrations.select(mode="iq_rx").groups:
            self.overlay.set_capture_status("Calibration needed · open RX to calibrate")
        else:
            self.overlay.set_capture_status("Calibrated")

        if image is not None and render_key != self._render_key:
            self._render_key = render_key
            peak = float(image.max())
            self.overlay.publish_spatial_spectrum(image, peak, opacity)
            visible = peak * 10.0 ** (-self.appconfig.get("visualization", "dynamic_range_db") / 10.0)
            markers = opacity > 0.1 and self.appconfig.get("visualization", "markers") and self.appconfig.get("visualization", "display_mode") != "azimuth"
            self.overlay.publish_markers(peak_directions(image, visible, array_rows=self._aperture_shape[0]) if markers else [])
        if waterfall_dirty:
            self.overlay.publish_waterfall(*span, row_us)
        if strongest is not None:
            _weight, power, low, high, purity = strongest
            self.overlay.publish_emission(10.0 * np.log10(max(power, 1e-12)), low, high, purity)
            self._emission_time = now
        elif self._emission_time and now - self._emission_time > 2.0:
            self._emission_time = 0.0
            self.overlay.publish_emission(float("-inf"), None, None, None)

    @PyQt6.QtCore.pyqtSlot()
    def clearImage(self):
        self._clear_display(clear_backlog=True)

    def _clear_display(self, clear_backlog):
        with self._lock:
            self._reset_image(clear_backlog)
            if clear_backlog:
                self.waterfall.clear()
        if clear_backlog:
            self.overlay.publish_waterfall(0.0, 0.0, 0.0)
        self.overlay.publish_emission(-np.inf, None, None, None)
        self.overlay.publish_spatial_spectrum(np.zeros((self.overlay.resolutionAzimuth, self.overlay.resolutionElevation)), 1)
        self.overlay.publish_markers([])

    def _view_changed(self, config):
        self._render_key = None
        if "beamformer" in config or "display_mode" in config.get("visualization", {}):
            self._clear_display(clear_backlog=False)

    # ---- capture management (worker thread) ----

    @PyQt6.QtCore.pyqtProperty(str, notify=triggerModeChanged)
    def captureTriggerMode(self):
        return getattr(self, "_capture_trigger", {}).get("mode", "")

    def _update_capture_trigger(self, config):
        if "trigger" in config:
            previous = self.captureTriggerMode
            self._capture_trigger = {**self._capture_trigger, **config["trigger"]}
            if self.captureTriggerMode != previous:
                self.triggerModeChanged.emit()

    def _capture_config_applied(self, patch):
        feed = patch.get("feed", self._display_feed)
        changed_feed = feed != self._display_feed
        self._display_feed = feed
        if changed_feed or self.iqcontrol.syncNeeded:
            self.clearImage()

    def _reconnect_capture(self):
        """Restore the camera settings if a reboot returned sensors to WiFi."""
        with self.iqcontrol._reference_io_lock:
            self.pool.reconnect()
            self.receiver.clear_chunks()
            self._latest_signal_position = None
            self.iqcontrol.ensure_capture_mode()

    def _read_capture(self):
        """Mode and settings of each sensor on the first board. All boards share one capture configuration."""
        return list(self.pool.select(boards=self.pool.hosts[:1]).configuration(per_sensor=True).values())

    @staticmethod
    def _capture_settings(rows):
        return next((row for row in rows if row["mode"] == "iq_rx"), {})

    def _receiver_status(self, rows):
        """Distinguish an idle RF scene from missing scheduled array captures."""
        wrong_mode = any(row["mode"] != "iq_rx" for row in rows)
        config = self._capture_settings(rows)
        trigger = config.get("trigger", {})
        if not wrong_mode and trigger.get("mode") == "interval" and not self.iqcontrol.syncNeeded:
            interval = trigger["interval_chunks"] * CHUNK_SAMPLES / config["sample_rate_hz"]
            if time.perf_counter() - self._capture_time > max(2 * STATE_POLL_INTERVAL_S, 3 * interval):
                others = self.pool.hosts[1:]
                wrong_mode = bool(others) and any(row["mode"] != "iq_rx" for row in self.pool.select(boards=others).configuration(per_sensor=True).values())
                if not wrong_mode:
                    return "Waiting for synchronized interval captures"
        if wrong_mode:
            self.iqcontrol._set_sync_needed(True)
            return "Receiver left IQ mode · open RX to resume"

    def _manage_capture(self):
        """Monitor receiver state without blocking capture or the GUI."""
        reconnect = False
        while not self._stop.wait(STATE_POLL_INTERVAL_S):
            try:
                if self.iqcontrol.referenceBusy or self.receiver.calibrating:
                    continue
                reconnect = reconnect or not all(board.is_stream_connected for board in self.pool.boards)
                if reconnect:
                    self._status = "Reconnecting receiver"
                    self._reconnect_capture()
                    reconnect = False
                rows = self._read_capture()
                config = self._capture_settings(rows)
                self.iqcontrol._check_calibration_config(config)
                self._status = self._receiver_status(rows)
                if self._status is None and not self.iqcontrol.syncNeeded and self.autoThreshold:
                    self._adjust_trigger_threshold(config)
            except Exception as error:
                self._status = str(error)
                self.logger.warning("Capture management: %s", error)

    @PyQt6.QtCore.pyqtProperty(bool, notify=autoThresholdChanged)
    def autoThreshold(self):
        return self.appconfig.get("receiver", "auto_threshold")

    @PyQt6.QtCore.pyqtSlot(bool)
    def setAutoThreshold(self, enabled):
        if enabled != self.autoThreshold:
            self.appconfig.set({"receiver": {"auto_threshold": enabled}})
            self.autoThresholdChanged.emit()

    def _adjust_trigger_threshold(self, config):
        trigger = dict(config.get("trigger", {}))
        if trigger.get("mode") != "signal":
            return
        previous = trigger["threshold"]
        noise = self._noise_power
        if time.perf_counter() > self._capture_time + 3.0:
            threshold = max(8, previous // 2)
        elif noise is not None:
            threshold = int(TRIGGER_THRESHOLD_SIGMA * ADC_FULL_SCALE * np.sqrt(np.sum(noise) / 3.0))
        else:
            return
        threshold = int(np.clip(threshold, max(8, trigger.get("quiet_threshold", 0) + 1), 511))
        if abs(threshold - previous) > 0.2 * previous:
            with self.iqcontrol._reference_io_lock:
                if self.iqcontrol.referenceBusy or not self.autoThreshold:
                    return
                # A GUI edit can have changed mode or trigger settings since
                # the poll. Never restore that stale snapshot over the edit.
                current = self._capture_settings(self._read_capture()).get("trigger", {})
                if current != trigger:
                    return
                self.iqcontrol.apply_capture_patch({"trigger": {**current, "threshold": threshold}})

    def _on_calibration_changed(self):
        self._latest_signal_position = None
        self._status = None
        self.clearImage()

    def _start_iq_camera(self):
        # Qt can deliver the queued initialization signal during shutdown.
        if self._stop.is_set():
            return
        self.triggerModeChanged.emit()
        self.iqcontrol = self.create_iq_controller(capture_config=self._initial_capture)
        self.iqcontrol.calibrationChanged.connect(self._on_calibration_changed)
        self.iqcontrol.configApplied.connect(self._capture_config_applied)
        self.iqcontrol.configChanged.connect(self._update_capture_trigger)
        self.engine.rootContext().setContextProperty("iqcontrol", self.iqcontrol)

        def usable(measurement):
            if measurement.trigger_mode == "signal":
                return len(self.pool.boards) == 1
            if isinstance(measurement, espargos.IQAccumCluster):
                return measurement.coverage_consistent
            return measurement.expected_sensors_present

        self.receiver.measurements.subscribe(self._on_capture, accept_when=usable)
        if len(self.pool.boards) == 1:
            self.receiver.measurements["signal"].chunks.subscribe(self._on_signal_preview, accept_when=lambda c: c.expected_sensors_present)
        self._processor.start()
        self.iqcontrol.sync_async()
        self._manager.start()

    def onAboutToQuit(self):
        if self._stop.is_set():
            return
        # Stop capture management before closing the pool.
        self._stop.set()
        if self._manager.is_alive():
            self._manager.join()
        if self._processor.is_alive():
            self._processor.join()
        self._dsp_executor.shutdown(wait=True, cancel_futures=True)
        self.camera_view.stop()
        super().onAboutToQuit()

    def exec(self):
        try:
            return self._exec_camera()
        finally:
            self.onAboutToQuit()

    def _exec_camera(self):
        self.initComplete.connect(self._start_iq_camera)
        self.initialize_pool(calibrate=False)
        occupied = self.pool.geometry.occupancy_mask
        root_shape = espargos.DirectionEstimator.root_music_shape(occupied)
        self._aperture_shape = root_shape or occupied.shape
        self._occupied_cells = None if root_shape or occupied.all() else tuple(np.flatnonzero(occupied))
        if root_shape is None and self.appconfig.get("beamformer", "type") == "Root-MUSIC":
            self.appconfig.set({"beamformer": {"type": "Bartlett"}})
        self.overlay = IQCameraOverlay(self.appconfig, parent=self, update_signal=self.appConfigChanged)
        self.overlay.attach_to_engine(self.engine)
        self.initialize_qml(
            pathlib.Path(__file__).resolve().parent / "Main.qml",
            context_props={
                "iqcontrol": None,
                "rootMusicAvailable": root_shape is not None,
                "CameraView": self.camera_view,
                "overlayModel": self.overlay,
                "WebCam": self.video_camera,
            },
        )
        self.camera_view.start()
        return super().exec()


if __name__ == "__main__":
    application = EspargosIQCamera(sys.argv)
    sys.exit(application.exec())
