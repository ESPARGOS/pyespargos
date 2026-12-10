"""Calibration procedure for sensors in ``ble`` mode."""

from espargos.calibration import CalibrationProcedure

__all__ = ["BLEReference"]


class BLEReference(CalibrationProcedure):
    """Calibrate Bluetooth LE sensors with advertisements from a reference transmitter.

    The sensors receive the reference over the reference path. The selected
    sensors of a clock group receive the same advertisements and form one
    group. The result is receive calibration (FR).

    ``samples`` (default 8) is the number of advertisements each sensor must
    measure. Fewer are faster and noisier. ``timeout`` bounds the wait in
    each clock group. ``reference_address`` names an external reference generator.
    Without it the reference controller of the clock group transmits.
    """

    modes = ("ble",)

    def __init__(self, *, samples=8, timeout=8.0, reference_address=None):
        self.samples = self._count("samples", samples)
        self.timeout = self._positive("timeout", timeout)
        self.reference_address = reference_address

    @property
    def needs_reference(self):
        # An external BLE reference generator needs no controller reference.
        return self.reference_address is None

    def run(self, context, sensors):
        return context.pool.ble._calibrate(sensors, samples=self.samples, timeout=self.timeout, reference_address=self.reference_address)
