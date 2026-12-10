"""Calibration procedure for sensors in ``wifi_iq`` mode."""

from espargos.calibration import CalibrationProcedure

__all__ = ["WiFiIQReference"]


class WiFiIQReference(CalibrationProcedure):
    """Calibrate WiFi IQ sensors with packets from the reference radio of their clock group.

    The selected sensors of a clock group receive the same packets and form
    one group. The result is receive calibration (FR). ``timeout`` bounds the
    wait for reference packets in each clock group.
    """

    modes = ("wifi_iq",)

    def __init__(self, *, timeout=10.0):
        self.timeout = self._positive("timeout", timeout)

    def run(self, context, sensors):
        return context.pool.wifi_iq._calibrate(sensors, timeout=self.timeout)
