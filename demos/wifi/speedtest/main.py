#!/usr/bin/env python

import pathlib
import sys

sys.path.append(str(pathlib.Path(__file__).absolute().parents[3]))

from demos.wifi.common.application import ESPARGOSWiFiApplication, MinAntennasMixin

import argparse
import time
import threading

import PyQt6.QtCore


class EspargosDemoSpeedtest(MinAntennasMixin, ESPARGOSWiFiApplication):
    throughputChanged = PyQt6.QtCore.pyqtSignal()

    DEFAULTS = {"packets": {"min_antennas": 1}}

    def __init__(self, argv):
        parser = argparse.ArgumentParser(
            description="ESPARGOS Demo: Measure CSI packet throughput",
            add_help=False,
        )
        parser.add_argument("--no-calib", default=False, help="Do not calibrate", action="store_true")
        super().__init__(
            argv,
            argparse_parent=parser,
        )

        self._throughput = 0.0
        self._packet_count = 0
        self._last_reset = time.time()
        self._lock = threading.Lock()
        self._callback_handle = None

        self.initialize_pool(calibrate=not self.args.no_calib)

        self.initialize_qml(
            pathlib.Path(__file__).resolve().parent / "Main.qml",
        )

    def _on_csi(self, clustered_csi):
        with self._lock:
            self._packet_count += 1

    @PyQt6.QtCore.pyqtSlot()
    def update(self):
        now = time.time()
        with self._lock:
            elapsed = now - self._last_reset
            if elapsed >= 1.0:
                self._throughput = self._packet_count / elapsed
                self._packet_count = 0
                self._last_reset = now
                self.throughputChanged.emit()

    @PyQt6.QtCore.pyqtProperty(float, constant=False, notify=throughputChanged)
    def throughput(self):
        return self._throughput

    def onInitComplete(self):
        self._callback_handle = self.receiver.measurements.subscribe(self._on_csi, accept_when=self._received_by_enough)
        self.pool.start_processing()

        self.poll_timer = PyQt6.QtCore.QTimer(self)
        self.poll_timer.timeout.connect(self.update)
        self.poll_timer.start(10)

    def initialize_pool(self, **kwargs):
        super().initialize_pool(**kwargs)
        self.initComplete.connect(self.onInitComplete)

    def onAboutToQuit(self):
        self.pool.stop_processing()
        if self._callback_handle is not None:
            self._callback_handle.close()
            self._callback_handle = None
        super().onAboutToQuit()


if __name__ == "__main__":
    app = EspargosDemoSpeedtest(sys.argv)
    sys.exit(app.exec())
