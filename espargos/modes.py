"""Sensor modes: one registration per mode.

A mode's name is the value passed to ``configure(mode=...)``, the name of its
handle on the pool (``pool.wifi``, ``pool.iq_rx``, ...) and the key of its
options in ``calibrate(...)``. Registering a :class:`Mode` supplies everything
the pool needs to configure, receive and calibrate sensors in that mode, so the
pool itself names no mode.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from threading import RLock

__all__ = ["Mode", "CalibrationContext", "register_mode", "registered_modes", "get_mode"]

_MODES = {}
_LOCK = RLock()


@dataclass(frozen=True)
class CalibrationContext:
    """What a mode's calibration planner may read before any hardware is touched.

    ``configs`` are the boards' role configurations read at the start of the
    call, ``roles`` maps every sensor of the pool to its mode, and
    ``clock_group`` is the group being calibrated.
    """

    pool: object
    configs: tuple
    roles: dict
    clock_group: object


@dataclass(frozen=True)
class Mode:
    """Everything the pool needs for one sensor mode.

    :param name: The mode name, a public Python identifier.
    :param receiver: ``factory(pool)`` returning the mode's receiver (a
        :class:`ClusterAssembler <espargos.delivery.assembler.ClusterAssembler>`).
        It becomes ``pool.<name>``. Omit for modes without received data.
    :param configure: ``planner(context, settings)`` returning a
        :class:`ConfigurationUpdate <espargos.configuration.ConfigurationUpdate>`.
        It owns the mode's settings and must reject unknown keys. It may read
        hardware but must not write it.
    :param configuration: ``reader(context)`` returning the current settings of
        the selected sensors as plain values that ``configure`` accepts back.
    :param plan_calibration: ``planner(context, sensors, **options)``. It
        validates without changing hardware and returns a function that
        measures and returns a :class:`Calibration <espargos.calibration.Calibration>`.
    :param calibrates: Modes measured together by ``plan_calibration``
        (default: only this mode). IQ RX and IQ TX share one measurement.
    :param invalidate: ``invalidate(pool, sensors)``: forget receiver-side
        state after the sensors lost their clock or reference.
    :param capabilities: Board capabilities this mode needs, as
        ``{name: BoardCapability subclass}``. They are registered on
        :class:`Board <espargos.board.Board>`.
    """

    name: str
    receiver: Callable | None = None
    configure: Callable | None = None
    configuration: Callable | None = None
    plan_calibration: Callable | None = None
    calibrates: tuple = ()
    invalidate: Callable | None = None
    capabilities: dict = field(default_factory=dict)

    def __post_init__(self):
        if not isinstance(self.name, str) or not self.name.isidentifier() or self.name.startswith("_"):
            raise ValueError("A mode name must be a public Python identifier")
        for hook in ("receiver", "configure", "configuration", "plan_calibration", "invalidate"):
            if getattr(self, hook) is not None and not callable(getattr(self, hook)):
                raise TypeError(f"Mode.{hook} must be callable")
        object.__setattr__(self, "calibrates", tuple(self.calibrates) or (self.name,))


def register_mode(mode):
    """Register a sensor mode. Registering the same mode again is allowed; a different one under the same name is not.

    Registration never changes hardware.
    """
    if not isinstance(mode, Mode):
        raise TypeError("register_mode() takes a Mode")
    from .board import Board

    with _LOCK:
        previous = _MODES.get(mode.name)
        if previous is not None and previous != mode:
            raise ValueError(f"Mode {mode.name!r} is already registered")
        for name, capability in mode.capabilities.items():
            Board.register_capability(name, capability)
        _MODES[mode.name] = mode
    return mode


def registered_modes():
    """Registered modes in registration order, which is also the order of calibration."""
    with _LOCK:
        return tuple(_MODES.values())


def get_mode(name):
    with _LOCK:
        mode = _MODES.get(name)
    if mode is None:
        raise KeyError(f"Unknown sensor mode {name!r}")
    return mode
