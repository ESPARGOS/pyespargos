"""QML-facing state and rendering policy for the IQ camera demo."""

from __future__ import annotations

import numpy as np
import PyQt6.QtCore
from demos.common.camera.overlay import CameraOverlayModel


class IQCameraOverlay(CameraOverlayModel):
    waterfallGenerationChanged = PyQt6.QtCore.pyqtSignal()
    waterfallVisibleChanged = PyQt6.QtCore.pyqtSignal()
    spectrumStatusChanged = PyQt6.QtCore.pyqtSignal()
    frequencySpanChanged = PyQt6.QtCore.pyqtSignal()
    captureStatusChanged = PyQt6.QtCore.pyqtSignal()

    resolution = (128, 64)
    edge_markers = True
    # Directions with less power, compared to the strongest one, stay dark
    dynamic_range_db = 12.0

    def __init__(self, appconfig, parent=None, update_signal=None):
        super().__init__(appconfig, parent, update_signal)
        self._waterfall_generation = 0
        self._spectrum_status = "Waiting for signals"
        self._capture_status = "Starting"
        self._frequency_low_mhz = 0.0
        self._frequency_high_mhz = 0.0
        self._row_us = 0.0
        signal = self.appconfig.updateAppState if update_signal is None else update_signal
        signal.connect(self._on_update_app_state)

    def publish_emission(self, power_dbfs, low_mhz, high_mhz, purity):
        """Describe the strongest emission since the last update (``low_mhz`` None: nothing detected)."""
        status = "No direction estimate"
        if low_mhz is not None:
            decimals = 3 if high_mhz - low_mhz < 0.1 else 1
            status = f"{low_mhz:.{decimals}f}–{high_mhz:.{decimals}f} MHz · {power_dbfs:.0f} dBFS · purity {purity:.2f}"
        if status != self._spectrum_status:
            self._spectrum_status = status
            self.spectrumStatusChanged.emit()

    def publish_spatial_spectrum(self, power, reference, opacity=1.0):
        """Show ``power`` on a dB scale whose top is ``reference``."""
        db = 10.0 * np.log10(np.maximum(np.asarray(power, dtype=np.float64) / max(reference, 1e-30), 1e-15))
        intensity = np.clip(db / self.dynamic_range_db + 1, 0.0, 1.0) ** 2
        image = np.zeros(4 * power.size, dtype=np.uint8)
        image[1::4] = np.asarray(np.swapaxes(intensity, 0, 1).ravel() * (255.0 * opacity), dtype=np.uint8)
        image[3::4] = 255
        self.publish_image("spatial", image.reshape(power.shape[1], power.shape[0], 4))

    def publish_waterfall(self, low_mhz, high_mhz, row_us):
        span_changed = (low_mhz, high_mhz, row_us) != (self._frequency_low_mhz, self._frequency_high_mhz, self._row_us)
        self._row_us = row_us
        self._frequency_low_mhz = float(low_mhz)
        self._frequency_high_mhz = float(high_mhz)
        if span_changed:
            self.frequencySpanChanged.emit()
        self._waterfall_generation += 1
        self.waterfallGenerationChanged.emit()

    def set_capture_status(self, status):
        status = str(status)
        if status != self._capture_status:
            self._capture_status = status
            self.captureStatusChanged.emit()

    @PyQt6.QtCore.pyqtSlot(dict)
    def _on_update_app_state(self, changes):
        if "waterfall" in changes.get("display", {}):
            self.waterfallVisibleChanged.emit()

    @PyQt6.QtCore.pyqtProperty(str, notify=frequencySpanChanged)
    def waterfallTimeDescription(self):
        return f"{self._row_us:.1f} µs/row · capture gaps omitted" if self._row_us else ""

    @PyQt6.QtCore.pyqtProperty(int, constant=True)
    def renderStyle(self):
        return 1

    @PyQt6.QtCore.pyqtProperty(int, notify=waterfallGenerationChanged)
    def waterfallGeneration(self):
        return self._waterfall_generation

    @PyQt6.QtCore.pyqtProperty(bool, notify=waterfallVisibleChanged)
    def waterfallVisible(self):
        return self.appconfig.get("display", "waterfall")

    @PyQt6.QtCore.pyqtProperty(str, notify=spectrumStatusChanged)
    def spectrumStatus(self):
        return self._spectrum_status

    @PyQt6.QtCore.pyqtProperty(str, notify=captureStatusChanged)
    def captureStatus(self):
        return self._capture_status

    @PyQt6.QtCore.pyqtProperty(float, notify=frequencySpanChanged)
    def frequencyLowMhz(self):
        return self._frequency_low_mhz

    @PyQt6.QtCore.pyqtProperty(float, notify=frequencySpanChanged)
    def frequencyHighMhz(self):
        return self._frequency_high_mhz
