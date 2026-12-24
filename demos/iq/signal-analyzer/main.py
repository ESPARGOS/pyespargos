#!/usr/bin/env python
"""ESPARGOS demo: live IQ signal analyzer.

Puts the array into IQ sampling mode and renders, per sensor, one of three live
displays, built from INDEX-MATCHED chunk sets (the array-wide time sync makes
equal source_chunk_index the same instant, so rows/traces line up in time
across all sensors):

  - power waterfall: FFT rows on a fixed -90..0 dBFS scale (viridis)
  - relative-phase waterfall vs sensor 0 (twilight), with the fine per-sensor
    time/phase calibration applied unless it is switched off
  - time-domain I/Q trace (all sensors show the same instant)
  - I/Q constellation (the same synchronized sample window per sensor)
  - amplitude spectrum over absolute RF frequency

Capture control (frequency, sample rate, analog filter bandwidth, RF switch,
gain, triggers), array time sync and phase calibration come from the reusable
espargos interfaces: IQReceiver assembles the chunk streams into
synchronized clusters and manages the IQ lifecycle, IQController adapts it to
the receiver drawer.

With several comma-separated hosts (a coherent multi-board setup, e.g. the
Aperture Kit) a tab bar selects which board's sensors are displayed — every
cluster spans all boards, so the tab switch just changes which slice is
rendered; config, broadband synchronization and calibration
(global, via the master's reference tone) always apply to the whole array.

Usage: main.py <controller-host>[,<controller-host>,...]
(tests live in the repository tests/ directory)
"""

from collections import deque
import pathlib
import sys
import threading
import time

# pyespargos repository root
sys.path.append(str(pathlib.Path(__file__).absolute().parents[3]))

import numpy as np
import matplotlib.cm
import matplotlib.colors

import PyQt6.QtCore
import PyQt6.QtCharts


from espargos import CHUNK_SAMPLES, DECIM_TO_FS, IQAccumCluster, IQStreamCluster, SENSOR_COUNT
from demos.common.settings import ESSENTIAL, Choice, Group, Switch
from demos.iq.common.application import IQCaptureApplication
from demos.iq.common.settings import receiver_settings
from demos.iq.common.iq_waterfall import WaterfallImageProvider, power_db_row

DISPLAY_SETTLE_SECONDS = 0.2
WATERFALL_HEIGHT = 300
ADC_FULL_SCALE = 512.0
DB_MIN, DB_MAX = -90.0, 0.0

PHASE_MAPPER = matplotlib.cm.ScalarMappable(norm=matplotlib.colors.Normalize(vmin=-np.pi, vmax=np.pi, clip=True), cmap="twilight")


def pool_complex_to_width(z, w):
    """Reduce/expand a complex spectrum to w pixels by coherent averaging."""
    n = z.shape[-1]
    if w == n:
        return z
    if w < n:
        edges = (np.arange(w) * n) // w
        return np.add.reduceat(z, edges, axis=-1)
    return z[..., (np.arange(w) * n) // w]


def maximum_fft_size(trigger):
    """Use only samples that belong to one contiguous measurement."""
    field = {"interval": "burst_chunks", "accumulate": "vector_chunks", "batched_accumulate": "profile_length_chunks", "signal": "capture_chunks"}.get(trigger.get("mode"))
    chunks = int(trigger.get(field, 4))
    return 1024 if chunks >= 4 else 512 if chunks >= 2 else 256


def interval_row(index, schedule, width):
    """Number full FFT windows consecutively across the 24-bit sensor clock wrap."""
    period, offset, length = schedule
    if length >= period:
        return divmod(index, width)
    epoch, local = divmod(index, 1 << 24)
    burst, position = divmod(local - offset, period)
    rows = length // width
    if burst < 0 or position >= rows * width:
        return None
    periods, tail = divmod((1 << 24) - offset, period)
    rows_per_epoch = periods * rows + min(tail, length) // width
    row, slot = divmod(position, width)
    return epoch * rows_per_epoch + burst * rows + row, slot


class EspargosSignalAnalyzer(IQCaptureApplication):
    waterfallFrameReady = PyQt6.QtCore.pyqtSignal()
    displayModeChanged = PyQt6.QtCore.pyqtSignal()
    traceSampleCountChanged = PyQt6.QtCore.pyqtSignal()

    SETTINGS = {
        "receiver": receiver_settings(stored=True, frequency_hz=2_437_000_000, bandwidth_hz=40_000_000, gain_mode="manual", rx_gain=60, interval_chunks=16384, burst_chunks=4),
        "display": Group(
            "Display",
            mode=Choice(
                "power",
                "Show",
                options={"power": "Power waterfall", "phase": "Relative phase", "time": "Samples over time", "constellation": "I/Q constellation", "spectrum": "Amplitude spectrum"},
                level=ESSENTIAL,
            ),
            fft_size=Choice(0, "FFT size", "Automatic uses the largest one that fits into a recording", options={0: "Automatic", 1024: "1024", 512: "512", 256: "256"}),
            calibrated=Switch(True, "Use the calibration", "Correct the phases with the last calibration", when={"display.mode": ["phase"]}),
            complete_only=Switch(False, "Only complete recordings", "Leave out recordings that one of the sensors did not deliver. Otherwise the sensor stays grey"),
        ),
    }

    def __init__(self, argv):
        super().__init__(argv)

        self.iqcontrol = None  # IQController QML adapter, created once the pool is up
        self.active_board = 0
        # clusters delivered by the pool's processing worker, drained by the
        # render thread (bounded so a stalled render cannot grow it unboundedly)
        self._pending_lock = threading.Lock()
        self._pending_clusters = {}
        self._display_config = {}
        self._display_schedule = None
        self._display_capture = None
        self._display_epoch = None
        self._stream_epochs = deque(maxlen=8)
        self._display_epoch_time = -1.0
        self.display_mode = self.appconfig.get("display", "mode")
        self._fft_choice = self.appconfig.get("display", "fft_size")
        self.fft_size = self._fft_choice or 1024
        self.complete_only = self.appconfig.get("display", "complete_only")
        self.display_chunk_samples = CHUNK_SAMPLES
        self.display_width = CHUNK_SAMPLES
        self._win = np.hanning(self.fft_size).astype(np.float32)
        self._fft_scale = max(float(np.sum(self._win)) * ADC_FULL_SCALE, 1.0)
        self.block_acc = {}  # block_id -> {antid: {slot: iq}}
        self.last_display_block = -1
        self.block_time = {}  # block_id -> last-update monotonic time (stale eviction)
        self.rows_rendered = [0] * SENSOR_COUNT
        self.render_running = False
        self._first_sets_logged = False
        self._sample_window_lock = threading.Lock()
        self._sample_windows = [np.zeros(self.fft_size, dtype=np.complex64) for _ in range(SENSOR_COUNT)]
        self._sample_window_present = [False] * SENSOR_COUNT
        self._sample_window_generation = 0
        self._time_trace_consumed = [-1] * SENSOR_COUNT
        self._constellation_consumed = [-1] * SENSOR_COUNT
        self._spectrum_consumed = [-1] * SENSOR_COUNT
        self._spectrum_sample_rate_hz = DECIM_TO_FS[1]
        self._spectrum_center_hz = 2437e6
        self._spectrum_config_read_at = 0.0

        self.providers = [WaterfallImageProvider(CHUNK_SAMPLES, WATERFALL_HEIGHT) for _ in range(SENSOR_COUNT)]
        for antid in range(SENSOR_COUNT):
            self.engine.addImageProvider(f"display{antid}", self.providers[antid])

        self.appConfigChanged.connect(self._on_app_config_changed)

    # ---- configuration ----

    def _on_app_config_changed(self, newcfg):
        display = newcfg.get("display", {})
        if "mode" in display:
            self._set_display_mode(display["mode"])
        self._fft_choice = display.get("fft_size", self._fft_choice)
        self.complete_only = display.get("complete_only", self.complete_only)
        if "calibrated" in display and self.iqcontrol is not None:
            self.iqcontrol.set_apply_calibration(display["calibrated"])

    def _set_display_mode(self, mode):
        if mode != self.display_mode:
            self.display_mode = mode
            for p in self.providers:
                p.clear()
            if mode in ("time", "constellation", "spectrum"):
                self._publish_sample_windows({})
            self.waterfallFrameReady.emit()
            self.displayModeChanged.emit()

    @property
    def maximumFftSize(self):
        return maximum_fft_size(self._display_config.get("trigger", {}))

    def _set_fft_size(self, n):
        if n == self.fft_size or n < CHUNK_SAMPLES or n % CHUNK_SAMPLES != 0:
            return
        self.fft_size = n
        self._win = np.hanning(n).astype(np.float32)
        self._fft_scale = max(float(np.sum(self._win)) * ADC_FULL_SCALE, 1.0)
        self.block_acc = {}
        self.last_display_block = -1
        self.block_time = {}
        for p in self.providers:
            p.clear()
        self._publish_sample_windows({})
        self.waterfallFrameReady.emit()
        self.traceSampleCountChanged.emit()

    @PyQt6.QtCore.pyqtSlot(int)
    def set_display_width(self, w):
        """Follow the window size: waterfall pixel width per sensor."""
        w = max(128, min(2048, (int(w) // 32) * 32))
        if w == self.display_width:
            return
        self.display_width = w
        for p in self.providers:
            p.resize(w)
        self.waterfallFrameReady.emit()

    @PyQt6.QtCore.pyqtProperty(int, constant=True)
    def sensorCount(self):
        return SENSOR_COUNT

    @PyQt6.QtCore.pyqtProperty(bool, notify=displayModeChanged)
    def timeDomain(self):
        return self.display_mode == "time"

    @PyQt6.QtCore.pyqtProperty(bool, notify=displayModeChanged)
    def constellation(self):
        return self.display_mode == "constellation"

    @PyQt6.QtCore.pyqtProperty(bool, notify=displayModeChanged)
    def spectrum(self):
        return self.display_mode == "spectrum"

    @PyQt6.QtCore.pyqtProperty(int, notify=traceSampleCountChanged)
    def traceSampleCount(self):
        return self.fft_size

    @PyQt6.QtCore.pyqtProperty(float, constant=True)
    def adcFullScale(self):
        return ADC_FULL_SCALE

    @PyQt6.QtCore.pyqtProperty(int, constant=True)
    def boardCount(self):
        return len(self.receiver.boards) if hasattr(self, "pool") else 1

    @PyQt6.QtCore.pyqtProperty("QVariantList", constant=True)
    def boardHosts(self):
        return [b.host for b in self.receiver.boards] if hasattr(self, "pool") else []

    @PyQt6.QtCore.pyqtSlot(int)
    def set_active_board(self, index):
        """Tab switch: render this board's waterfalls (only the active board
        is rendered — with 4+ boards rendering everything is too costly; the
        clusters span all boards, so switching just changes the slice)."""
        if index == self.active_board or not hasattr(self, "pool") or not (0 <= index < len(self.receiver.boards)):
            return
        self.active_board = index
        self._stream_epochs.clear()
        self._display_capture = None
        self._display_epoch = None
        self.block_acc = {}
        self.last_display_block = -1
        self.block_time = {}
        for p in self.providers:
            p.clear()
        if self.display_mode in ("time", "constellation", "spectrum"):
            self._publish_sample_windows({})

        self.waterfallFrameReady.emit()

    # ---- rendering ----

    def _placeholder_row(self):
        return np.full((self.display_width, 4), (40, 40, 46, 255), dtype=np.uint8)

    def _display_spectrum(self, x):
        """Windowed, fftshifted FFT; x must be fft_size samples long."""
        return np.fft.fftshift(np.fft.fft(x * self._win))

    def _power_row(self, spec):
        db = 20 * np.log10(np.maximum(np.abs(spec) / self._fft_scale, 1e-12))
        return power_db_row(db, self.display_width, DB_MIN, DB_MAX)

    def _phase_row(self, rel):
        pooled = pool_complex_to_width(rel, self.display_width)
        return (PHASE_MAPPER.to_rgba(np.angle(pooled)[np.newaxis, :]) * 255).astype(np.uint8)[0]

    def start_render(self):
        if self.render_running:
            return
        self.render_running = True
        threading.Thread(target=self._render, daemon=True).start()

    def _publish_sample_windows(self, traces):
        """Publish coherent display windows for the GUI-thread Qt Charts.

        IQ assembly stays in the render worker; chart-series updates happen
        only when QML calls the update slots on the GUI thread.
        """
        with self._sample_window_lock:
            self._sample_window_present = [antid in traces for antid in range(SENSOR_COUNT)]
            self._sample_windows = [np.asarray(traces.get(antid, np.zeros(self.fft_size, dtype=np.complex64))).copy() for antid in range(SENSOR_COUNT)]
            self._sample_window_generation += 1

    @PyQt6.QtCore.pyqtSlot(int, PyQt6.QtCharts.QLineSeries, PyQt6.QtCharts.QLineSeries, result="QVariantMap")
    def updateTimeChart(self, antid, i_series, q_series):
        """Replace one chart's I/Q series and return window RMS/peak dBFS."""
        if not (0 <= antid < SENSOR_COUNT):
            return {}
        with self._sample_window_lock:
            generation = self._sample_window_generation
            if self._time_trace_consumed[antid] == generation:
                return {}
            iq = self._sample_windows[antid].copy()
            self._time_trace_consumed[antid] = generation
        i_series.replace([PyQt6.QtCore.QPointF(x, float(y)) for x, y in enumerate(iq.real)])
        q_series.replace([PyQt6.QtCore.QPointF(x, float(y)) for x, y in enumerate(iq.imag)])
        magnitude = np.abs(iq)
        rms = float(np.sqrt(np.mean(np.square(magnitude), dtype=np.float64)))
        peak = float(np.max(magnitude)) if magnitude.size else 0.0

        def dbfs(value):
            return float(20 * np.log10(value / ADC_FULL_SCALE)) if value > 0 else float("-inf")

        return {"rmsDbfs": dbfs(rms), "peakDbfs": dbfs(peak)}

    @PyQt6.QtCore.pyqtSlot(int, PyQt6.QtCharts.QScatterSeries)
    def updateConstellationChart(self, antid, series):
        """Replace one sensor's constellation from the newest IQ window."""
        if not (0 <= antid < SENSOR_COUNT):
            return
        with self._sample_window_lock:
            generation = self._sample_window_generation
            if self._constellation_consumed[antid] == generation:
                return
            present = self._sample_window_present[antid]
            iq = self._sample_windows[antid].copy()
            self._constellation_consumed[antid] = generation
        if not present:
            series.replace([])
            return
        series.replace([PyQt6.QtCore.QPointF(float(value.real), float(value.imag)) for value in iq])

    @PyQt6.QtCore.pyqtSlot(int, PyQt6.QtCharts.QLineSeries, PyQt6.QtCharts.QValueAxis)
    def updateSpectrumChart(self, antid, series, frequency_axis):
        """Replace one sensor's two-sided, windowed amplitude spectrum."""
        if not (0 <= antid < SENSOR_COUNT):
            return
        with self._sample_window_lock:
            generation = self._sample_window_generation
            if self._spectrum_consumed[antid] == generation:
                return
            present = self._sample_window_present[antid]
            iq = self._sample_windows[antid].copy()
            sample_rate_hz = self._spectrum_sample_rate_hz
            center_hz = self._spectrum_center_hz
            self._spectrum_consumed[antid] = generation
        frequency_axis.setLabelFormat("%.3f" if sample_rate_hz < 1e6 else "%.1f")
        frequency_axis.setRange((center_hz - sample_rate_hz / 2) / 1e6, (center_hz + sample_rate_hz / 2) / 1e6)
        if not present:
            series.replace([])
            return
        spectrum = self._display_spectrum(iq)
        amplitude_dbfs = 20 * np.log10(np.maximum(np.abs(spectrum) / self._fft_scale, 1e-12))
        frequencies_mhz = (center_hz + np.fft.fftshift(np.fft.fftfreq(len(iq), d=1 / sample_rate_hz))) / 1e6
        series.replace([PyQt6.QtCore.QPointF(float(frequency), float(amplitude)) for frequency, amplitude in zip(frequencies_mhz, amplitude_dbfs)])

    def _refresh_spectrum_config(self):
        """Track RF center/sample rate without blocking the GUI thread."""
        now = time.monotonic()
        if now - self._spectrum_config_read_at < 1.0:
            return
        self._spectrum_config_read_at = now
        try:
            cfg = self.pool.select(boards=self.pool.hosts[:1], sensors=[0]).configuration()
            sample_rate_hz = float(cfg.get("sample_rate_hz", DECIM_TO_FS[1]))
            center_hz = float(cfg.get("frequency_hz", 2437e6))
            with self._sample_window_lock:
                self._spectrum_sample_rate_hz = sample_rate_hz
                self._spectrum_center_hz = center_hz
        except Exception as e:
            print(f"spectrum config refresh error: {e}", file=sys.stderr)

    def _on_iq_cluster(self, cluster):
        """Keep the newest snapshot for each pending display row."""
        now = time.monotonic()
        with self._pending_lock:
            received = self._pending_clusters.get(cluster.id, (now,))[0]
            self._pending_clusters[cluster.id] = received, cluster
            if len(self._pending_clusters) > 2048:
                del self._pending_clusters[next(iter(self._pending_clusters))]

    def _drain_sets(self):
        """Drain raw or accumulated clusters into 256-sample display sets.

        Each 256-sample section of an accumulated vector occupies one display
        slot, indexed by its source chunk start plus the section offset.
        """
        with self._pending_lock:
            cutoff = time.monotonic() - DISPLAY_SETTLE_SECONDS
            ready = []
            for key, (received, _) in self._pending_clusters.items():
                if received > cutoff:
                    break
                ready.append(key)
            clusters = [self._pending_clusters.pop(key) for key in ready]
        board = self.active_board
        if not clusters or board >= len(self.receiver.boards):
            return []
        revision = self.receiver.boards[board].revision
        positions = [revision.sensor_index_to_row_col(sensor_index) for sensor_index in range(SENSOR_COUNT)]
        sets = []
        for arrived, cluster in clusters:
            if isinstance(cluster, IQStreamCluster):
                present = cluster.completion[board]
                if not np.any(present) or (self.display_mode == "phase" and not cluster.synchronized):
                    continue
                generation = int(cluster.config_generation[board][present][0])
                epoch = ("stream", generation, cluster.center_freq_hz, cluster.sample_rate_hz, cluster.sync_info)
                # A delayed block can finish after blocks from the new tuning.
                if not self._stream_epochs or epoch != self._stream_epochs[-1]:
                    if epoch in self._stream_epochs:
                        continue
                    self._stream_epochs.append(epoch)
            elif isinstance(cluster, IQAccumCluster):
                # Sensors that did not report hold no generation. They must not look like a new configuration.
                generations = cluster.config_generation[board]
                epoch = ("accum", tuple(sorted(set(generations[generations != 0].tolist()))))
            else:
                present = cluster.completion
                epoch = ("raw", int(cluster.sync_info[present][0]) & 0xFFFF, int(cluster.sample_rate_hz[present][0]), bool(cluster.flags[present][0] & 256))
            reference = None
            if self.display_mode == "phase" and self.iqcontrol is not None and self.iqcontrol.apply_calibration:
                reference = self.receiver.reference_id(cluster)
                epoch += (reference, self.fft_size)
            if epoch != self._display_epoch:
                if arrived < self._display_epoch_time:
                    continue
                self._display_epoch = epoch
                self._display_capture = (cluster, board, positions) if reference is not None else None
                self.block_acc = {}
                self.block_time = {}
                self.last_display_block = -1
                sets.clear()
            self._display_epoch_time = arrived
            if isinstance(cluster, IQStreamCluster):
                self.display_chunk_samples = cluster.iq.shape[-1]
                with self._sample_window_lock:
                    self._spectrum_center_hz = cluster.center_freq_hz
                    self._spectrum_sample_rate_hz = cluster.sample_rate_hz
                per = {a: cluster.iq[board, r, c] for a, (r, c) in enumerate(positions) if present[r, c]}
                sets.append((cluster.first_sample // self.display_chunk_samples, per))
                continue
            self.display_chunk_samples = CHUNK_SAMPLES
            if isinstance(cluster, IQAccumCluster):
                completion = cluster.section_completion
                sections = cluster.iq_sections
                width = self.fft_size // CHUNK_SAMPLES
                for lane in range(cluster.vector_chunks - cluster.vector_chunks % width):
                    per = {antid: sections[board, row, col, lane] for antid, (row, col) in enumerate(positions) if completion[board, row, col, lane]}
                    if per:
                        # Reserve four slots per vector so an odd start cannot split it.
                        sets.append((cluster.source_chunk_start * 4 + lane, per))
            else:
                completion = cluster.completion
                iq = cluster.iq
                per = {antid: iq[board, row, col] for antid, (row, col) in enumerate(positions) if completion[board, row, col]}
                if per:
                    sets.append((cluster.chunk_index, per))
        sets.sort(key=lambda entry: entry[0])
        return sets

    def _render(self):
        # Include processing time in the 25-Hz frame budget. Sleeping a full
        # interval after rendering made the scroll speed depend on FFT/copy
        # cost. QML refreshes only when this worker publishes a complete frame.
        next_frame = time.monotonic()
        while self.render_running:
            time.sleep(max(0.0, next_frame - time.monotonic()))
            if not self.render_running:
                break
            next_frame = time.monotonic() + 1 / 25
            try:
                # Resize the FFT and reset pending rows on the render thread.
                limit = self.maximumFftSize
                self._set_fft_size(min(self._fft_choice or limit, limit))
                sets = self._drain_sets()
                if not sets and not self.block_acc:
                    continue
                if sets and not self._first_sets_logged:
                    self._first_sets_logged = True
                    self.logger.info("first synchronized IQ chunk sets received, display running")
                mode = self.display_mode
                if mode == "spectrum" and self._display_epoch[0] != "stream":
                    self._refresh_spectrum_config()
                # Every display mode assembles consecutive chunks into FFT
                # blocks, allowing partial clusters to arrive out of order.
                self._render_block_rows(sets, mode, self.display_chunk_samples)
            except Exception as e:
                print(f"render error: {e}", file=sys.stderr)

    def _render_block_rows(self, sets, mode, chunk_samples=CHUNK_SAMPLES):
        """Assemble consecutive chunks per sensor into one
        display unit, a waterfall row or one time-domain trace window (blocks
        aligned to the synchronized index grid, so rows and traces line up in
        time across sensors; a sensor that did not deliver a block gets a
        placeholder row).

        Clusters have already had a short settling window. A small additional
        window joins adjacent chunks crossing a render tick. Retire blocks in
        index order, once only; late data cannot create duplicate grey rows.
        """
        B = self.fft_size // chunk_samples
        trigger = self._display_config.get("trigger", {})
        if self._display_epoch and self._display_epoch[0] == "stream":
            # A continuous recording has one FFT window at every row index.
            schedule = (B, 0, B)
        elif trigger.get("mode") == "interval" and (not self._display_epoch or self._display_epoch[0] == "raw"):
            schedule = tuple(trigger[k] for k in ("interval_chunks", "offset_chunks", "burst_chunks"))
        else:
            schedule = None
        if schedule != self._display_schedule:
            self._display_schedule = schedule
            self.block_acc.clear()
            self.block_time.clear()
            self.last_display_block = -1
        now = time.monotonic()
        for idx, per in sets:
            position = interval_row(idx, schedule, B) if schedule else divmod(idx, B)
            if position is None:
                continue
            b, slot = position
            if b <= self.last_display_block:
                continue
            block = self.block_acc.setdefault(b, {})
            for antid, iq in per.items():
                block.setdefault(antid, {})[slot] = iq
            self.block_time.setdefault(b, now)
        ready = []
        for b in sorted(self.block_acc):
            if now - self.block_time[b] < DISPLAY_SETTLE_SECONDS:
                break
            ready.append(b)
        if ready and schedule and self.last_display_block >= 0:
            # Consecutive row IDs already exclude idle gaps between bursts.
            start = max(self.last_display_block + 1, ready[-1] - WATERFALL_HEIGHT + 1)
            for stale in ready:
                if stale >= start:
                    break
                self.block_acc.pop(stale, None)
                self.block_time.pop(stale, None)
            ready = range(start, ready[-1] + 1)
        if ready:
            self.last_display_block = ready[-1]
        # Older rows would scroll off the image in this same frame. Retire
        # them without allocating FFT/color buffers for an invisible backlog.
        for b in ready[:-WATERFALL_HEIGHT]:
            self.block_acc.pop(b, None)
            self.block_time.pop(b, None)
        ready = ready[-WATERFALL_HEIGHT:]
        if mode in ("time", "constellation", "spectrum"):
            self._render_sample_blocks(ready, B)
            return
        # Batch FFT/color conversion: hundreds of tiny NumPy calls per
        # frame otherwise contend with the acquisition thread at 80 MSa/s.
        windows, masks = [], []
        for b in ready:
            block = self.block_acc.pop(b, {})
            self.block_time.pop(b, None)
            present = [len(block.get(a, {})) == B for a in range(SENSOR_COUNT)]
            if self.complete_only and not all(present):
                continue
            window = np.zeros((SENSOR_COUNT, self.fft_size), dtype=np.complex64)
            for a in range(SENSOR_COUNT):
                if present[a]:
                    window[a] = np.concatenate([block[a][k] for k in range(B)])
            windows.append(window)
            masks.append(present)
        if windows:
            spectra = np.fft.fftshift(np.fft.fft(np.asarray(windows) * self._win, axis=-1), axes=-1)
            masks = np.asarray(masks)
            if mode == "phase":
                if self._display_capture is not None:
                    # One reference covers every window of this display epoch, so its first capture stands for all of them.
                    capture, board, positions = self._display_capture
                    grid = np.zeros((*capture.completion.shape, len(spectra), spectra.shape[-1]), spectra.dtype)
                    for a, pos in enumerate(positions):
                        grid[(board, *pos)] = spectra[:, a]
                    grid = self.receiver.apply_calibration(capture, spectrum=grid)
                    spectra = np.stack([grid[(board, *pos)] for pos in positions], axis=1)
                spectra *= np.conj(spectra[:, :1])
                pooled = pool_complex_to_width(spectra, self.display_width)
                pixels = (PHASE_MAPPER.cmap(PHASE_MAPPER.norm(np.angle(pooled))) * 255).astype(np.uint8)
                masks &= masks[:, :1].copy()
            else:
                db = 20 * np.log10(np.maximum(np.abs(spectra) / self._fft_scale, 1e-12))
                pixels = power_db_row(db, self.display_width, DB_MIN, DB_MAX)
            pixels[~masks] = self._placeholder_row()
            for a in range(SENSOR_COUNT):
                self.providers[a].add_rows(pixels[:, a])
                self.rows_rendered[a] += len(windows)
            self.waterfallFrameReady.emit()

    def _render_sample_blocks(self, ready, B):
        """Chart display at fft_size above one chunk: all sensors show the SAME
        newest ready block of fft_size samples (the multi-chunk analogue of
        _render_sample_windows, same complete_only semantics: with it,
        only blocks where ALL sensors delivered every chunk are shown; without
        it, the newest block with at least one full per-sensor trace is shown
        and missing sensors are drawn as an empty grid)."""
        chosen = None
        for b in reversed(ready):
            block = self.block_acc.get(b)
            if block is None:
                continue
            traces = {antid: np.concatenate([slots[k] for k in range(B)]) for antid, slots in block.items() if len(slots) == B}
            if len(traces) >= (SENSOR_COUNT if self.complete_only else 1):
                chosen = traces
                break
        for b in ready:
            self.block_acc.pop(b, None)
            self.block_time.pop(b, None)
        if chosen is None:
            return
        self._publish_sample_windows(chosen)
        for antid in range(SENSOR_COUNT):
            self.rows_rendered[antid] += 1

    # ---- application lifecycle ----

    def _update_display_config(self, config):
        self._display_config = {**self._display_config, **config}
        if "trigger" in config:
            # The panel only offers what fits into a recording
            sizes = {size: str(size) for size in (1024, 512, 256) if size <= self.maximumFftSize}
            self.change_setting("display.fft_size", options={0: "Automatic", **sizes})

    def _start_iq_gui(self):
        """After the framework pool is up: expose the pool's QML adapter,
        subscribe the display to delivered clusters, and synchronize/calibrate IQ."""
        hosts = ", ".join(b.host for b in self.receiver.boards)
        self.logger.info(f"IQ capture starting ({len(self.receiver.boards)} board(s): {hosts})")
        self.iqcontrol = self.create_iq_controller()
        self.iqcontrol.configChanged.connect(self._update_display_config)
        self.iqcontrol.set_apply_calibration(self.appconfig.get("display", "calibrated"))
        self.engine.rootContext().setContextProperty("iqcontrol", self.iqcontrol)
        # Observe each cluster from its first arrival; the display has its own
        # bounded settling window, independent of calibration/library consumers.
        # Draw Signal chunks as they arrive, including previews of incomplete events.
        self.receiver.measurements.subscribe(on_update=self._on_iq_cluster, accept_when=lambda m: m.trigger_mode != "signal")
        self.receiver.measurements["signal"].chunks.subscribe(on_update=self._on_iq_cluster)

        self.iqcontrol.sync_async()
        self.start_render()

    def onAboutToQuit(self):
        self.render_running = False
        super().onAboutToQuit()

    # ---- entry point ----

    def exec(self):
        self.initComplete.connect(self._start_iq_gui)
        self.initialize_pool(calibrate=False)
        # iqcontrol is created after pool init; QML needs the name defined from
        # the start (bindings re-evaluate when the real adapter replaces None)
        self.initialize_qml(pathlib.Path(__file__).resolve().parent / "Main.qml", context_props={"iqcontrol": None})
        return super().exec()


if __name__ == "__main__":
    app = EspargosSignalAnalyzer(sys.argv)
    sys.exit(app.exec())
