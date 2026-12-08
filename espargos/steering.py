"""Spatial weights and geometric beam steering."""

from dataclasses import dataclass
import math
from types import MappingProxyType
import numpy as np
from .calibration import Antenna
from .constants import SPEED_OF_LIGHT
from .iq.tx.waveforms import _finite

__all__ = ["Beamspace", "Weights"]


@dataclass(frozen=True, init=False)
class Beamspace:
    """A steering direction in normalized horizontal (u) and vertical (v) beamspace."""

    u: float
    v: float

    def __init__(self):
        raise TypeError("Use Beamspace.from_angles() or Beamspace.from_coordinates()")

    @classmethod
    def from_angles(cls, azimuth_deg=0, elevation_deg=0):
        """Construct a direction from azimuth and elevation in degrees, with zero at boresight."""
        az = _finite(azimuth_deg, "azimuth_deg")
        el = _finite(elevation_deg, "elevation_deg")
        if abs(az) > 90 or abs(el) > 90:
            raise ValueError("Beamspace angles must lie within ±90 degrees")
        if abs(el) == 90:
            return cls.from_coordinates(0, math.copysign(1, el))
        az, el = math.radians(az), math.radians(el)
        return cls.from_coordinates(math.sin(az) * math.cos(el), math.sin(el))

    @classmethod
    def from_coordinates(cls, u, v):
        """Construct a front-facing direction from normalized horizontal and vertical beamspace coordinates."""
        u, v = _finite(u, "u"), _finite(v, "v")
        radius = math.hypot(u, v)
        if radius > 1 + 4 * math.ulp(1.0):
            raise ValueError("Beamspace coordinates must lie in the unit disk")
        if radius > 1:
            u, v = u / radius, v / radius
        direction = object.__new__(cls)
        object.__setattr__(direction, "u", u)
        object.__setattr__(direction, "v", v)
        return direction

    def weight_at(self, position, frequency_hz):
        """Return the unit-magnitude complex transmit weight for one antenna.

        Project its horizontal and vertical position (metres) onto this
        direction. At the carrier frequency, the projected distance sets
        the phase relative to an antenna at the aperture origin.
        """
        if position is None or not np.isfinite(position).all():
            raise ValueError("Beamspace steering requires antenna geometry; use Pool.from_config()")
        delay = (position[0] * self.u + position[1] * self.v) / SPEED_OF_LIGHT
        return np.exp(-2j * np.pi * frequency_hz * delay)


@dataclass(frozen=True)
class Weights:
    """Per-antenna complex weights.

    Unspecified antennas use unit weight.
    """

    values: object

    def __post_init__(self):
        object.__setattr__(self, "values", MappingProxyType(dict(self.values)))
        for a, value in self.values.items():
            if not isinstance(a, Antenna) or not np.isfinite(complex(value)):
                raise ValueError("Weights must map Antenna objects to finite complex values")


def antenna_weight(steering, antenna, position, frequency_hz):
    """Resolve one contribution on the calibrated sample grid."""
    if isinstance(steering, Beamspace):
        return steering.weight_at(position, frequency_hz)
    if isinstance(steering, Weights):
        return steering.values.get(antenna, 1)
    return 1
