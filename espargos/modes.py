"""Sensor modes.

A sensor is in one mode at a time. Everything the SDK knows about a mode lives
in one :class:`Mode` subclass in that mode's package: its settings, its
calibration, what it transmits and the object it puts on the pool
(``pool.wifi``, ``pool.iq_rx``, ...). The pool itself names no mode. It asks
the modes of the selected sensors.

The mode's name is the value passed to ``configure(mode=...)``, the name of
its endpoint on the pool and the key of its options in ``calibrate(...)``.
"""

from dataclasses import dataclass
from threading import RLock

__all__ = ["Mode", "CalibrationContext", "register_mode", "registered_modes", "get_mode"]

_MODES = {}
_LOCK = RLock()


@dataclass(frozen=True)
class CalibrationContext:
    """What a mode's calibration planner works with.

    ``roles`` maps every sensor of the pool to its mode, ``clock_group`` is
    the group being calibrated and ``options`` holds the per-mode options
    passed to ``calibrate()``, completed with each mode's defaults.
    """

    pool: object
    roles: dict
    clock_group: object
    options: dict


class Mode:
    """One sensor mode. Subclass it, override what the mode supports and register an instance.

    A mode object holds no state. State that belongs to one pool is kept in
    ``pool.mode_state(mode)``.
    """

    #: The mode name, a public Python identifier.
    name = None
    #: The mode whose sensors feed the endpoint (default: this mode). Set it
    #: for an additional endpoint on another mode's data.
    sensor_mode = None
    #: Lowest controller API major version that supports this mode.
    min_api = 0
    #: Modes measured together by :meth:`plan_calibration`, such as IQ receive
    #: and IQ transmit (default: only this mode, if it plans a calibration).
    calibrates = ()
    #: Default calibration options per calibrated mode, such as
    #: ``{"wifi": {"duration": 2}}``. They define what ``calibrate()`` accepts.
    calibration_options = {}
    #: Settings whose entries are distinct per sensor by nature, as
    #: ``{setting: (entry, ...)}``. Reading them back yields ``{Sensor: value}``.
    per_sensor_settings = {}

    def __init__(self):
        if not isinstance(self.name, str) or not self.name.isidentifier() or self.name.startswith("_"):
            raise ValueError("A mode name must be a public Python identifier")
        self.sensor_mode = self.sensor_mode or self.name
        if not self.calibrates and type(self).plan_calibration is not Mode.plan_calibration:
            self.calibrates = (self.name,)
        self.calibrates = tuple(self.calibrates)

    def __repr__(self):
        return f"<Mode {self.name}>"

    # Endpoint

    def open(self, pool):
        """Create the object that becomes ``pool.<name>``, or return None for a mode without one.

        A receiving endpoint is a :class:`ClusterAssembler <espargos.delivery.assembler.ClusterAssembler>`.
        Creating it must not change hardware.
        """
        return None

    def close(self, pool):
        """Silence what this pool started in this mode. Called when the pool closes, before its endpoints close."""

    # Settings

    def plan(self, context, settings):
        """Validate ``settings`` for ``context.sensors`` and return a :class:`ConfigurationUpdate <espargos.configuration.ConfigurationUpdate>`.

        The mode owns its settings and must reject unknown names. It may read
        hardware but must not write it.
        """
        raise ValueError(f"Sensors cannot be configured in {self.name} mode")

    def read(self, context):
        """Return ``{sensor_index: settings}`` for ``context.sensors``, as plain values that :meth:`plan` accepts back."""
        raise ValueError(f"The settings of {self.name} mode cannot be read")

    def invalidated(self, pool, sensors):
        """Sensors whose pool calibration ends with a planned configuration, before anything is written."""

    def configure_failed(self, pool, board):
        """A configuration write failed on this board. Leave the mode's sensors on it in a safe state."""

    def keeps_calibration_from(self, mode_name):
        """Whether a sensor entering this mode from ``mode_name`` can keep its calibration."""
        return False

    def calibrate_sample_origins(self, pool, timeout):
        """Shift retained corrections to the clock ticks on which capture and replay start after a switch between modes that keep calibration."""

    def tracked_states(self, pool):
        """Current ``{Sensor: CalibrationState}`` of this mode's sensors without hardware access."""
        endpoint = pool.open_endpoint(self.name)
        tracked = getattr(endpoint, "_tracked_states", None)
        return tracked() if tracked is not None else {}

    # Calibration

    def check_calibration_options(self, options):
        """Raise ValueError for bad option values, before the pool touches any hardware."""

    def needs_reference(self, options):
        """Whether calibrating with these options needs the clock group's reference controller."""
        return True

    def plan_calibration(self, context, sensors):
        """Validate without changing hardware and return a function that measures.

        That function publishes to ``pool.calibrations`` and returns a
        :class:`Calibration <espargos.calibration.Calibration>`.
        """
        raise ValueError(f"No calibration for sensor mode {self.name}")

    def measure_tx_rx_delay(self, pool, sensors, **options):
        """Measure the hardware delay between transmitting and receiving sensors of this mode's calibration family."""
        raise ValueError(f"Sensors in {self.name} mode have no TX–RX delay measurement")

    # Transmission

    #: Whether sensors in this mode can transmit.
    transmits = False

    def start_transmission(self, pool, sensors, *, amplitude):
        """Start what is prepared on these sensors. ``amplitude`` scales waveforms and has no meaning for packets."""

    def stop_transmission(self, pool, sensors):
        """Stop the transmissions of these sensors."""


def register_mode(mode):
    """Register a sensor mode.

    The SDK registers its own modes on import, in the order in which they are
    calibrated. Registering the same mode object again is allowed. A different
    mode under the same name is rejected. Registration never changes hardware.
    """
    if not isinstance(mode, Mode):
        raise TypeError("register_mode() takes a Mode")
    with _LOCK:
        previous = _MODES.get(mode.name)
        if previous is not None and previous is not mode:
            raise ValueError(f"Mode {mode.name!r} is already registered")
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
