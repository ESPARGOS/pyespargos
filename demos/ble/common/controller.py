"""Reusable asynchronous BLE receiver controls for Qt demos.

Closing the controller leaves the array configured. No camera, advertiser
selection, beamforming or rendering dependencies are required.
"""

from concurrent.futures import ThreadPoolExecutor

import logging
from PyQt6 import QtCore
import espargos

from demos.common import shared_settings as shared
from demos.common.settings import ESSENTIAL, EXPERT, Choice, Group, mac_address


def channel_frequency_mhz(channel):
    if channel in (37, 38, 39):
        return {37: 2402, 38: 2426, 39: 2480}[channel]
    return 2404 + 2 * channel + (2 if channel >= 11 else 0)


RECEIVER_SETTINGS = Group(
    "Receiver",
    "What the array listens to",
    channel=Choice(
        37,
        "Channel",
        "Devices advertise on the channels 37, 38 and 39",
        options={channel: f"{channel} ({channel_frequency_mhz(channel)} MHz)" for channel in (37, 38, 39, *range(37))},
        level=ESSENTIAL,
    ),
    phy=Choice("LE1M", "Modulation", options={"LE1M": "LE 1M / Coded", "LE2M": "LE 2M"}),
    feed=shared.feed(),
    gain_mode=shared.gain_mode(),
    rx_gain=shared.rx_gain(40),
    decimation=Choice(0, "Sample rate", options={0: "Automatic", 8: "4 MSa/s", 4: "8 MSa/s", 2: "16 MSa/s"}, level=EXPERT),
    reference_address=mac_address(None, "Reference transmitter", "Address of the transmitter that is connected to the reference input", none="The array itself", level=EXPERT),
)


class BLEController(QtCore.QObject):
    stateChanged = QtCore.pyqtSignal()
    configChanged = QtCore.pyqtSignal(dict)
    connected = QtCore.pyqtSignal()
    operationStarted = QtCore.pyqtSignal()
    _finished = QtCore.pyqtSignal(object, str)

    def __init__(self, config=None, *, board_index=0, buffering=None, logger=None, parent=None):
        super().__init__(parent)
        self._config = {**{name: setting.default for name, setting in RECEIVER_SETTINGS.members.items()}, **(config or {})}
        self._pending = {}  # changes that wait for the current operation
        self.board_index = board_index
        self.buffering = buffering
        self.logger = logger or logging.getLogger("demo.BLEController")
        self.pool = self.receiver = None
        self._last_calibrated = False
        self._saved_buffer_policy = None
        self._started_processing = False
        self._closed = False
        self._ready = self._busy = self._calibrating = False
        self._status = "Not connected"
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ble-control")
        self._finished.connect(self._complete)
        self._calibration_timer = QtCore.QTimer(self, interval=250)
        self._calibration_timer.timeout.connect(self._refresh_calibration)
        self._calibration_timer.start()

    def _configure(self, config):
        """Only the address of the reference transmitter is not a setting of the boards."""
        self._selection().configure(**{name: value for name, value in config.items() if name != "reference_address"})

    def _board_indices(self):
        return range(len(self.pool.boards)) if self.board_index is None else (self.board_index,)

    def _selection(self, board_index=None):
        """The sensors of one board, or of every board this controller configures."""
        if board_index is None:
            board_index = self.board_index
        return self.pool if board_index is None else self.pool.select(boards=[self.pool.hosts[board_index]])

    def _calibrated(self):
        """Whether every controlled board holds a BLE reference measurement."""
        stored = self.pool.calibrations
        return all(stored.select(sensors=self._selection(i).sensors, mode="ble").groups for i in self._board_indices())

    def _submit(self, action, status, *, calibrating=False):
        if self._closed or self._busy:
            return
        self._busy, self._calibrating, self._status = True, calibrating, status
        self.operationStarted.emit()
        self.stateChanged.emit()

        def run():
            result, error = None, ""
            try:
                result = action()
            except (ConnectionError, TimeoutError) as exception:
                error = str(exception)
                self.logger.error("BLE receiver operation failed: %s", error, exc_info=self.logger.isEnabledFor(logging.DEBUG))
            except Exception as exception:
                self.logger.exception("BLE receiver operation failed")
                error = str(exception)
            if not self._closed:
                self._finished.emit(result, error)

        self._executor.submit(run)

    @QtCore.pyqtSlot(object, str)
    def _complete(self, config, error):
        if self._closed:
            return
        if config is not None:
            self._config = dict(config)
        # After an error, this takes back what the panel shows
        self.configChanged.emit({**self._config, **self._pending})
        connected = self.receiver is not None and not self._ready
        self._ready = self.receiver is not None
        self._busy = self._calibrating = False
        self._last_calibrated = self._ready and self._calibrated()
        if self._config["feed"] in ("isolated", "reference"):
            status = "RF input is isolated" if self._config["feed"] == "isolated" else "RF input uses the reference network"
        else:
            status = "Receiving" if not self.needsCalibration else "Reference calibration is needed"
        self._status = error or status
        self.stateChanged.emit()
        if connected:
            self.connected.emit()
        if self._ready and self._pending:
            pending, self._pending = self._pending, {}
            self.configureReceiver(pending)

    def start(self, pool_factory, *, calibrate=True):
        """Open a pool supplied by a factory on the control worker, then configure.

        Passing ``lambda: pool`` attaches an existing pool. This controller does
        not close the pool or stop processing that was already running.
        """
        if self.pool is not None or self._busy or self._closed:
            return

        calibrate = calibrate and self.calibrationSupported

        def connect():
            from demos.ble.common.application import ESPARGOSBluetoothApplication

            self.pool = pool_factory()
            self.pool.open()
            ESPARGOSBluetoothApplication.request_mode(self.pool, boards=[self.pool.boards[i] for i in self._board_indices()])
            self.receiver = self.pool.ble
            if self.buffering is not None:
                self._saved_buffer_policy = self.receiver.buffer_policy
                self.receiver.configure_buffering(self.buffering)
            self._configure(self._config)
            if not self.pool.processing:
                self.pool.start_processing()
                self._started_processing = True
            if calibrate:
                self._calibrate()
            return dict(self._config)

        self._submit(connect, "Connecting and calibrating" if calibrate else "Connecting", calibrating=calibrate)

    def _refresh_calibration(self):
        if self._busy or not self._ready:
            return
        calibrated = self._calibrated()
        if calibrated != self._last_calibrated:
            self._last_calibrated = calibrated
            if self._status in ("Receiving", "Reference calibration is needed"):
                self._status = "Receiving" if calibrated else "Reference calibration is needed"
            self.stateChanged.emit()

    @QtCore.pyqtSlot("QVariantMap")
    def configureReceiver(self, settings):
        """Change some of the RECEIVER_SETTINGS, as soon as no other operation is running."""
        if self._closed:
            return
        if not self._ready or self._busy:
            self._pending.update(settings)
            return
        config = {**self._config, **settings}
        if config["phy"] == "LE2M" and config["decimation"] == 8:
            config["decimation"] = 0

        def apply():
            self._configure(config)
            return config

        self._submit(apply, "Applying receiver settings")

    @QtCore.pyqtSlot()
    def calibrate(self):
        if self._ready and self.calibrationSupported:
            self._submit(self._calibrate, "Calibrating from reference packets", calibrating=True)

    def _calibrate(self):
        # One call covers the boards together: the boards of a clock group share a reference.
        self._selection().calibrate(espargos.BLEReference(reference_address=self._config.get("reference_address")))

    def report_error(self, message):
        if not self._closed and message != self._status:
            self._status = message
            self.stateChanged.emit()

    @QtCore.pyqtProperty("QVariantMap", notify=stateChanged)
    def receiverConfig(self):
        return dict(self._config)

    @QtCore.pyqtProperty(bool, notify=stateChanged)
    def calibrationSupported(self):
        return self._config["phy"] in ("LE1M", "LE2M")

    @QtCore.pyqtProperty(bool, notify=stateChanged)
    def needsCalibration(self):
        return not self._last_calibrated

    @QtCore.pyqtProperty(bool, notify=stateChanged)
    def calibrating(self):
        return self._calibrating

    @QtCore.pyqtProperty(bool, notify=stateChanged)
    def busy(self):
        return self._busy

    @QtCore.pyqtProperty(bool, notify=stateChanged)
    def ready(self):
        return self._ready

    @QtCore.pyqtProperty(str, notify=stateChanged)
    def status(self):
        return self._status

    def close(self):
        """Finish pending operations and release only the processing resources we own."""
        if self._closed:
            return
        self._closed = True
        self._calibration_timer.stop()
        self._executor.shutdown(wait=True, cancel_futures=True)
        self._ready = False
        try:
            if self._started_processing:
                self.pool.stop_processing()
        finally:
            if self._saved_buffer_policy is not None:
                self.receiver.configure_buffering(self._saved_buffer_policy)
