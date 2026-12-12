#!/usr/bin/env python
"""Display directions measured from WiFi packet IQ."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import numpy as np
from PyQt6 import QtCore
from espargos.wifi.iq import gain_normalized_csi
from demos.wifi.camera.backend import CSICamera, run_camera
from demos.wifi_iq.common.application import ESPARGOSWiFiIQApplication


class WiFiIQCamera(CSICamera, ESPARGOSWiFiIQApplication):
    qml_file = Path(__file__).with_name("Main.qml").resolve()
    level_fields = ("rx_gain",)
    power_unit = "dBFS"

    def _create_receiver(self, owner):
        receiver = super()._create_receiver(owner)
        self.controls.acquisitionChanged.connect(self._clear_measurements)
        return receiver

    def _polarization_channels(self):
        settings = self.controls.settings
        secondary = settings.get("secondary_channel", 0)
        return settings["channel"], 2 if secondary == -1 else secondary

    def normalize_channel(self, csi, levels):
        return gain_normalized_csi(csi, levels[0])

    def received_power(self, csi, levels):
        count = np.isfinite(csi).sum(axis=-1)
        power = np.nansum(np.abs(self.adc_normalized_channel(csi)) ** 2, axis=-1)
        if csi.shape[-1] == 35:
            power /= np.maximum(count, 1)
        power[count == 0] = np.nan
        return 10 * np.log10(np.maximum(power, 1e-20))

    @QtCore.pyqtSlot(str)
    def setMacFilter(self, mac):
        self.controls.setMacFilter(mac)

    @QtCore.pyqtSlot()
    def clearMacFilter(self):
        self.controls.setMacFilter("")


if __name__ == "__main__":
    sys.exit(run_camera(WiFiIQCamera, sys.argv))
