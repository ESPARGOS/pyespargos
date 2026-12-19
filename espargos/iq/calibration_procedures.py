"""Calibration procedures for sensors in ``iq_rx`` and ``iq_tx`` mode."""

import logging
from contextlib import contextmanager

from espargos.calibration import CalibrationProcedure, Sensor
from .blanking import validate_durations

__all__ = ["IQBlanking", "IQReference", "IQMonitor", "IQReciprocity", "IQTxRxLink"]

_PATHS = ("reference", "antenna_r", "antenna_l")


@contextmanager
def _steady_capture(context, sensors):
    """Capture at fixed intervals for a whole calibration, then restore the trigger in use.

    A signal trigger fires on the calibration pilots. Each of those captures
    is many times longer than what a measurement asks for, and together they
    crowd the measurements out of the uplink.
    """
    from espargos.iq import control as iq_control
    from .calibration.reference import _map

    boards = [b for b in context.pool.boards if any(a.host == b.host for a in sensors)]
    configs = _map(iq_control.get_config, boards)
    changed = [(b, c["trigger"]) for b, c in zip(boards, configs) if "iq_rx" in b.sensor_modes() and c.get("trigger", {}).get("mode") == "signal"]
    try:
        _map(lambda pair: iq_control.set_config(pair[0], {"trigger": {"mode": "interval", "interval_chunks": 16384, "burst_chunks": 1}}), changed)
        yield
    finally:
        _map(lambda pair: iq_control.set_config(pair[0], {"trigger": pair[1]}), changed)


class IQReference(CalibrationProcedure):
    """Calibrate IQ receivers against the reference signal of their clock group.

    The receivers lock to a common grid and their phases and delays are
    measured on the reference path. The result is receive calibration (FR).
    """

    modes = ("iq_rx",)
    session = staticmethod(_steady_capture)

    def check(self, context, sensors):
        from .calibration.orchestration import plan

        plan(context, sensors)

    def run(self, context, sensors):
        from .calibration.orchestration import plan

        return plan(context, sensors)()


class _IQTransmit(CalibrationProcedure):
    """Receivers are measured on the reference, then the transmitters with ``_method``."""

    modes = ("iq_rx", "iq_tx")
    session = staticmethod(_steady_capture)
    _method = None

    def _options(self):
        return {}

    def check(self, context, sensors):
        from .calibration.orchestration import plan

        plan(context, sensors, self._method, getattr(self, "path", "reference"), **self._options())

    def run(self, context, sensors):
        from .calibration.orchestration import plan

        return plan(context, sensors, self._method, getattr(self, "path", "reference"), **self._options())()


class IQMonitor(_IQTransmit):
    """Calibrate IQ transmitters with the monitor receiver of the master controller.

    Each transmitter is measured over the reference path back to the
    controller, which needs a bidirectional path to it. Selected receivers
    are calibrated against the reference first. The result is transmit
    calibration (FT), and receive calibration (FR) for the receivers.

    ``timeout`` bounds each waveform upload and capture wait.
    """

    _method = "monitor"

    def __init__(self, *, timeout=10.0):
        self.timeout = self._positive("timeout", timeout)

    def _options(self):
        return {"timeout": self.timeout}


class IQReciprocity(_IQTransmit):
    """Calibrate IQ transmitters by exchanging pilots between the sensors in both directions.

    Two sensors act as hubs and exchange pilots with every other
    transmitter. Because each link is measured both ways, its unknown path
    cancels. Selected receivers are calibrated against the reference first.
    The result is transmit calibration (FT), and receive calibration (FR)
    for the receivers. Needs at least two selected transmitters.

    ``path`` is the path the pilots take: ``"reference"`` (default),
    ``"antenna_r"`` or ``"antenna_l"``. ``validate`` repeats the exchange
    with fresh captures and compares it with the fit, which catches
    transient errors and doubles the number of captures. ``captures``
    (default 8) is the number of captures averaged per pilot group. Fewer
    are faster and noisier. ``amplitude`` (0 to 1) sets the pilot level.
    By default it follows from where the transmitters are: lower when all
    are on one board, higher when the pilots cross between boards. Lower it
    when receivers clip, raise it when links are too weak to connect.
    With ``share_boards=True`` (default) the transmitters of the boards
    without a hub send their pilots in one capture, each on its own set of
    tones, as long as there are at most eight of them. This is faster. With
    ``False`` every board gets its own capture, which also measures the
    links between transmitters of different boards.
    ``timeout`` bounds each waveform upload and capture wait.
    """

    _method = "reciprocity"

    def __init__(self, *, path="reference", validate=True, captures=8, amplitude=None, share_boards=True, timeout=10.0):
        self.path = self._choice("path", path, _PATHS)
        self.validate = bool(validate)
        self.share_boards = bool(share_boards)
        self.captures = self._count("captures", captures, 2)
        if amplitude is not None and not 0 < self._positive("amplitude", amplitude) <= 1:
            raise ValueError("amplitude must be in (0, 1]")
        self.amplitude = amplitude
        self.timeout = self._positive("timeout", timeout)

    def _options(self):
        return {"timeout": self.timeout, "validate": self.validate, "captures": self.captures, "amplitude": self.amplitude, "share_boards": self.share_boards}


class IQTxRxLink(CalibrationProcedure):
    """Measure the delay from calibrated IQ transmitters to calibrated IQ receivers over a known path.

    The transmitters send calibration pilots in turn and the receivers time
    them. Removing the known path leaves the hardware delay of each
    transmitter relative to the receivers, which places range zero at the
    antennas (F-delay). Waveforms and settings are restored afterwards.

    Reception runs at 80 MSa/s for the measurement. Below 80 MSa/s, select
    all active receivers of each affected board.

    ``path`` is ``"reference"`` (default), ``"antenna_r"`` or ``"antenna_l"``.
    On the reference path the delays follow from board traces and the
    configured cables. For antenna paths give ``known_delays_s`` as
    ``{(tx_sensor, rx_sensor): seconds}``. ``method="per_tx"`` (default)
    measures every transmitter. ``"group"`` is faster: it assumes delay-aligned
    transmitters, stops as soon as three of them agree and gives all the same
    delay. ``simultaneous`` is the number of transmitters that share a
    capture, also across boards. With more than one, each sends its own comb of every
    eighth subcarrier, which is several times faster for many transmitters.
    A comb only resolves the delay within an eighth of the pilot period, so
    the first transmitter is measured alone on all tones and the others are
    placed relative to it. Each of them is measured on fewer tones. ``1``
    measures one transmitter at a time on all tones, which is
    also what the procedure falls back to when a shared capture fails.
    ``captures`` (even, default 16) is the number of captures averaged per
    measurement. Fewer are faster and noisier. ``timeout`` bounds each step.

    A replay occasionally starts one tick of the 80 MHz sample clock away
    from the origin its sensor reports, which leaves that transmitter 12.5 ns
    off the others. With ``repair=True`` (default) and ``method="per_tx"``,
    a transmitter whose delay differs from the largest agreeing group by
    whole ticks gets its transmit correction moved by that amount. This
    needs at least three transmitters, and is skipped when the delays
    disagree in any other way. ``result.diagnostics["repaired_s"]`` lists what
    was moved.
    """

    modes = ("iq_rx", "iq_tx")
    needs_reference = False
    extends = True
    session = staticmethod(_steady_capture)

    def __init__(self, *, path="reference", known_delays_s=None, method="per_tx", simultaneous=8, captures=16, repair=True, timeout=5.0):
        self.path = self._choice("path", path, _PATHS)
        self.method = self._choice("method", method, ("per_tx", "group"))
        if self.path != "reference" and known_delays_s is None:
            raise ValueError("Antenna paths need known_delays_s for the TX/RX pairs")
        self.known_delays_s = None if known_delays_s is None else dict(known_delays_s)
        self.repair = bool(repair)
        self.simultaneous = self._count("simultaneous", simultaneous)
        if self.simultaneous > 8:
            raise ValueError("At most eight transmitters share a capture")
        self.captures = self._count("captures", captures, 2)
        if self.captures % 2:
            raise ValueError("captures must be even")
        self.timeout = self._positive("timeout", timeout)

    def check(self, context, sensors):
        from .calibration.delay import check

        check(context.pool, sensors, self.path, self.known_delays_s, self.method)

    def run(self, context, sensors):
        from .calibration.delay import measure
        from .tx.control import _rpc

        pool = context.pool
        options = dict(method=self.method, captures=self.captures)
        # A shared capture that fails is usually a single disturbed capture, so it is tried twice.
        # Combs put less energy on each link. A weak path can need all tones of one transmitter at a time.
        attempts = [self.simultaneous] if self.simultaneous == 1 or self.method == "group" else [self.simultaneous, self.simultaneous, 1]
        # A failed attempt leaves the transmitters muted. A later one that succeeds must not take that for the original state.
        boards = pool.boards
        muted = [_rpc(b, "iq/tx")["muted"] for b in boards]
        for index, simultaneous in enumerate(attempts):
            try:
                measured = measure(pool, sensors, self.path, self.known_delays_s, self.timeout, simultaneous=simultaneous, **options)
                if index:
                    for b, state in zip(boards, muted):
                        _rpc(b, "iq/tx", {"muted": state})
                break
            except ValueError as error:
                if index == len(attempts) - 1:
                    raise
                logging.getLogger(__name__).info("TX–RX link measurement failed (%s). Trying again with %d per capture", error, attempts[index + 1])
        pool.calibrations.add_relations(measured.relations)
        if self.repair and self.method == "per_tx":
            from espargos.calibration import Calibration
            from .calibration.delay import repair_tick_slips, tick_slips

            slips = tick_slips(measured.diagnostics["delays_s"])
            if slips:
                logging.getLogger(__name__).info("Moving transmit corrections by whole clock ticks: %s", {f"{a.host}/{a.index}": round(v * 1e9, 1) for a, v in slips.items()})
                repair_tick_slips(pool, slips, self.timeout)
            measured = Calibration(relations=measured.relations, diagnostics={**measured.diagnostics, "repaired_s": slips})
        # Below 80 MSa/s the measurement receives at 80 MSa/s and then restores the rate, which restarts capture on another clock tick.
        if measured.diagnostics["rate_changed"]:
            pool._calibrate_sample_origins(self.timeout)
        return measured


class IQBlanking(CalibrationProcedure):
    """Measure RF switch timing on Ref with all selected sensors in IQ RX.

    Sensors listed in ``inverted`` swap the blank and active durations.
    """

    modes = ("iq_rx",)
    session = staticmethod(_steady_capture)

    def __init__(self, *, blank_ns, active_ns, inverted=()):
        validate_durations(blank_ns, active_ns)
        self.blank_ns = blank_ns
        self.active_ns = active_ns
        self.inverted = frozenset(inverted)
        if not all(isinstance(s, Sensor) for s in self.inverted):
            raise ValueError("inverted must contain Sensor objects")

    def _durations(self, sensor):
        if sensor in self.inverted:
            return self.active_ns, self.blank_ns
        return self.blank_ns, self.active_ns

    def check(self, context, sensors):
        for board in context.pool.boards:
            if any(s.host == board.host for s in sensors) and board.api_version < (6, 5):
                raise ValueError(f"{board.host}: RF blanking requires controller API 6.5 or later")

    def run(self, context, sensors):
        from .calibration.blanking import measure

        return measure(context.pool, sensors, self)
