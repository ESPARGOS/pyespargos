"""Calibration procedures for sensors in ``wifi`` mode."""

from espargos.calibration import CalibrationProcedure

__all__ = ["WiFiReference", "WiFiTxRxLink"]


class WiFiReference(CalibrationProcedure):
    """Calibrate WiFi sensors with packets from the reference radio of their clock group.

    The sensors receive reference packets over the reference path for
    ``duration`` seconds (default 1) and their phases and delays are
    estimated from the average. The result is receive calibration (FR).
    A shorter duration is faster and noisier.
    """

    modes = ("wifi",)

    def __init__(self, *, duration=1.0):
        self.duration = self._positive("duration", duration)

    def run(self, context, sensors):
        from .native.scoped_calibration import calibrate

        owner = context.pool
        receiver = owner.wifi
        selected = set(sensors)
        try:
            measured = calibrate(receiver, sensors=selected, duration=self.duration, run_in_thread=not receiver.processing, **owner.reference_cables)
        except Exception:
            owner._forget_calibration(selected, mode="wifi")
            raise
        return owner._publish_calibration(measured)


class WiFiTxRxLink(CalibrationProcedure):
    """Measure the delay from each WiFi sensor's transmitter to the other sensors' receivers over a known path.

    Each selected sensor sends scheduled packets in turn and the others time
    them. Removing the known path leaves the transmit delay of each sensor
    relative to the calibrated receivers (F-delay), which
    :meth:`apply_tx_timing <espargos.wifi.transceiver.WiFiTransceiver.apply_tx_timing>`
    uses. The sensors need receive calibration first, at least two must be
    selected, and transmission must be authorized. Schedules and feeds are
    restored afterwards.

    ``path`` is ``"reference"`` (default), ``"antenna_r"`` or ``"antenna_l"``.
    On the reference path the delays follow from board traces and the
    configured cables. For antenna paths give ``known_delays_s`` as
    ``{(tx_sensor, rx_sensor): seconds}``. ``method="per_tx"`` (default)
    keeps one delay per sensor, ``"group"`` one common delay.
    ``transmitters`` limits which of the selected sensors transmit (default:
    all of them). The others only receive. ``packets``
    (default 8) is the number of packets timed per sensor. Fewer are faster
    and noisier. ``timeout`` bounds the wait for them.
    """

    modes = ("wifi",)
    needs_reference = False
    extends = True

    def __init__(self, *, path="reference", known_delays_s=None, method="per_tx", transmitters=None, packets=8, timeout=5.0):
        self.path = self._choice("path", path, ("reference", "antenna_r", "antenna_l"))
        self.method = self._choice("method", method, ("per_tx", "group"))
        if self.path != "reference" and known_delays_s is None:
            raise ValueError("Antenna paths need known_delays_s for the TX/RX pairs")
        self.known_delays_s = None if known_delays_s is None else dict(known_delays_s)
        self.transmitters = None if transmitters is None else tuple(getattr(transmitters, "sensors", transmitters))
        self.packets = self._count("packets", packets, 2)
        self.timeout = self._positive("timeout", timeout)

    def check(self, context, sensors):
        from .tx.delay import check

        check(context.pool, sensors, self.path, self.known_delays_s, self.method, self.transmitters)
        boards = {a.host for a in sensors}
        for board in context.pool.boards:
            if board.host in boards and not board.transmit_authorized:
                raise ValueError(f"{board.host}: transmission is not authorized")

    def run(self, context, sensors):
        from .tx.delay import measure

        measured = measure(context.pool, sensors, self.path, self.known_delays_s, self.timeout, method=self.method, packets=self.packets, transmitters=self.transmitters)
        context.pool.calibrations.add_relations(measured.relations)
        return measured
