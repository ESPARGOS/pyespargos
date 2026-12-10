"""Calibration procedures: the measurements that ``calibrate()`` runs.

A procedure is a value. Its constructor takes the options of the measurement
and validates them. ``selection.calibrate(procedure, ...)`` then runs it on
the selected sensors of the modes it names, in each clock group. What a
procedure measures is stored as calibration groups and relations, and the
pool's solver combines them with everything measured before.

Each mode package defines its procedures, for example
:class:`espargos.wifi.WiFiReference`. A new measurement is a new subclass.
"""

import math

__all__ = ["CalibrationProcedure"]


class CalibrationProcedure:
    """One measurement that can be run on selected sensors.

    Subclasses set :attr:`modes`, take their options as keyword arguments
    with defaults, and implement :meth:`run`. Options trade speed against
    accuracy where a measurement allows it. The defaults are tuned for normal
    use.
    """

    #: Names of the sensor modes this procedure measures. Selected sensors in other modes are left alone.
    modes = ()
    #: Whether the procedure needs the reference controller of the clock group.
    needs_reference = True
    #: Whether the procedure relates sensors that are already calibrated (such as a TX–RX link)
    #: instead of establishing their calibration. ``calibrate()`` without arguments leaves such
    #: a procedure out when its requirements are not met, and runs it after the others.
    extends = False

    #: Optional ``session(context, sensors)`` context manager that holds settings for a whole
    #: ``calibrate()`` call. Procedures that share one function are measured inside one
    #: session, entered before the first of them runs and left after the last.
    session = None

    def __repr__(self):
        options = ", ".join(f"{k}={v!r}" for k, v in vars(self).items() if not k.startswith("_"))
        return f"{type(self).__name__}({options})"

    def __eq__(self, other):
        return type(other) is type(self) and vars(other) == vars(self)

    def __hash__(self):
        return hash((type(self), tuple(sorted((k, repr(v)) for k, v in vars(self).items()))))

    def members(self, context, sensors):
        """The sensors among ``sensors`` that this procedure measures."""
        return tuple(a for a in sensors if context.roles[a] in self.modes)

    def check(self, context, sensors):
        """Raise ValueError when the procedure cannot run on ``sensors``. Must not change hardware."""

    def run(self, context, sensors):
        """Measure ``sensors``, publish to ``context.pool.calibrations`` and return what was measured as a :class:`Calibration`.

        Hardware settings changed for the measurement are restored, also on failure.
        """
        raise NotImplementedError

    # Helpers for option validation in constructors.

    @staticmethod
    def _positive(name, value):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"{name} must be positive and finite")
        return value

    @staticmethod
    def _count(name, value, minimum=1):
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            raise ValueError(f"{name} must be an integer of at least {minimum}")
        return value

    @staticmethod
    def _choice(name, value, choices):
        if value not in choices:
            raise ValueError(f"{name} must be one of {', '.join(map(str, choices))}")
        return value
