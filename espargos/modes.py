"""The SDK's internal registry of sensor modes.

This module is not part of the supported API. A mode's name is the value passed to ``configure(mode=...)``, the name of its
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
    """What a mode's calibration planner works with.

    ``configs`` are the boards' role configurations read at the start of the
    call, ``roles`` maps every sensor of the pool to its mode, ``clock_group``
    is the group being calibrated and ``options`` holds the per-mode options
    passed to ``calibrate()``, completed with each mode's defaults.
    """

    pool: object
    configs: tuple
    roles: dict
    clock_group: object
    options: dict


@dataclass(frozen=True)
class Mode:
    """Everything the pool needs for one sensor mode.

    :param name: The mode name, a public Python identifier.
    :param receiver: ``factory(pool)`` returning the mode's receiver (a
        :class:`ClusterAssembler <espargos.delivery.assembler.ClusterAssembler>`).
        It becomes ``pool.<name>``. Omit for modes without received data.
    :param sensor_mode: The mode whose sensors feed the receiver (default: this
        mode). Set it for an additional receiver of another mode's data.
    :param configure: ``planner(context, settings)`` returning a
        :class:`ConfigurationUpdate <espargos.configuration.ConfigurationUpdate>`.
        It owns the mode's settings and must reject unknown names. It may read
        hardware but must not write it.
    :param configuration: ``reader(context)`` returning ``{sensor_index: settings}``
        as plain values that ``configure`` accepts back.
    :param plan_calibration: ``planner(context, sensors)``. It validates
        without changing hardware and returns a function that measures,
        publishes to ``pool.calibrations`` and returns a
        :class:`Calibration <espargos.calibration.Calibration>`.
    :param calibrates: Modes measured together by ``plan_calibration``
        (default: only this mode). IQ RX and IQ TX share one measurement.
    :param calibration_options: Default options per calibrated mode, such as
        ``{"wifi": {"duration": 2}}``. They define which options
        ``calibrate()`` accepts.
    :param check_calibration_options: ``check(options)`` raising ValueError for
        bad values before the pool touches any hardware.
    :param capabilities: Board capabilities this mode needs, as
        ``{name: BoardCapability subclass}``.
    """

    name: str
    receiver: Callable | None = None
    sensor_mode: str | None = None
    configure: Callable | None = None
    configuration: Callable | None = None
    plan_calibration: Callable | None = None
    calibrates: tuple = ()
    calibration_options: dict = field(default_factory=dict)
    check_calibration_options: Callable | None = None
    capabilities: dict = field(default_factory=dict)

    def __post_init__(self):
        if not isinstance(self.name, str) or not self.name.isidentifier() or self.name.startswith("_"):
            raise ValueError("A mode name must be a public Python identifier")
        for hook in ("receiver", "configure", "configuration", "plan_calibration", "check_calibration_options"):
            if getattr(self, hook) is not None and not callable(getattr(self, hook)):
                raise TypeError(f"Mode.{hook} must be callable")
        object.__setattr__(self, "sensor_mode", self.sensor_mode or self.name)
        object.__setattr__(self, "calibrates", tuple(self.calibrates) or ((self.name,) if self.plan_calibration else ()))

    def __hash__(self):
        return hash(self.name)


def register_mode(mode):
    """Register a sensor mode with its receiver, settings and calibration.

    The SDK registers its own modes on import. Registering the same mode again
    is allowed. A different mode under the same name is rejected. Registration
    never changes hardware.
    """
    if not isinstance(mode, Mode):
        raise TypeError("register_mode() takes a Mode")
    from .board import Board
    from .configuration import register_configuration

    with _LOCK:
        previous = _MODES.get(mode.name)
        if previous is not None and previous != mode:
            raise ValueError(f"Mode {mode.name!r} is already registered")
        for name, capability in mode.capabilities.items():
            Board.register_capability(name, capability)
        if mode.configure is not None:
            register_configuration(mode.name, mode.configure, mode.configuration)
        _MODES[mode.name] = mode
    return mode


def registered_modes():
    """Registered modes in registration order, which is also the order of calibration."""
    with _LOCK:
        return tuple(_MODES.values())


def get_mode(name):
    """The registered :class:`Mode` of this name."""
    with _LOCK:
        mode = _MODES.get(name)
    if mode is None:
        raise KeyError(f"Unknown sensor mode {name!r}")
    return mode
