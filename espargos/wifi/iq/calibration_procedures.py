"""Calibration procedure for sensors in ``wifi_iq`` mode."""

from espargos.calibration import CalibrationProcedure

__all__ = ["WiFiIQReference"]


class WiFiIQReference(CalibrationProcedure):
    """Calibrate WiFi IQ sensors with packets from the reference radio of their clock group.

    The result is receive calibration (FR) per board. ``timeout`` bounds the
    wait for reference packets on each board.
    """

    modes = ("wifi_iq",)

    def __init__(self, *, timeout=10.0):
        self.timeout = self._positive("timeout", timeout)

    def run(self, context, sensors):
        return context.pool.wifi_iq._calibrate(sensors, timeout=self.timeout)
