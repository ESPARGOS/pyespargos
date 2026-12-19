"""Steering targets and transmit beamformers.

The array math is shared with direction finding and lives in :mod:`espargos.algorithms.beamforming`.
"""

from dataclasses import dataclass
import math
from types import MappingProxyType
import numpy as np
from .algorithms.beamforming import TAPERS, focus_vector, mvdr_weights, steering_vector, taper_window
from .calibration import Sensor
from .iq.tx.waveforms import _finite

__all__ = ["Beamspace", "Point", "SensorArray", "Beamformer", "Bartlett", "MVDR", "Weights"]


@dataclass(frozen=True, init=False)
class Beamspace:
    """A direction in normalized horizontal (u) and vertical (v) beamspace."""

    u: float
    v: float

    def __init__(self):
        raise TypeError("Use Beamspace.from_angles() or Beamspace.from_coordinates()")

    @classmethod
    def from_angles(cls, azimuth_deg=0, elevation_deg=0) -> "Beamspace":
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
    def from_coordinates(cls, u, v) -> "Beamspace":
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


@dataclass(frozen=True, init=False)
class Point:
    """A location in metres that a beam focuses on, for targets close to the array.

    ``frame`` is ``"aperture"`` or ``"world"``. Aperture coordinates have
    their origin at the centre of the aperture grid: x horizontal and y
    vertical as in :class:`Beamspace`, z the distance in front of the array.
    World coordinates are those of the aperture poses in the layout file.
    """

    x: float
    y: float
    z: float
    frame: str

    def __init__(self):
        raise TypeError("Use Point.in_aperture() or Point.in_world()")

    @classmethod
    def _create(cls, x, y, z, frame):
        point = object.__new__(cls)
        for name, value in (("x", x), ("y", y), ("z", z)):
            object.__setattr__(point, name, _finite(value, name))
        object.__setattr__(point, "frame", frame)
        return point

    @classmethod
    def in_aperture(cls, x, y, z) -> "Point":
        """A point relative to the centre of the aperture, ``z`` metres in front of it."""
        point = cls._create(x, y, z, "aperture")
        if point.z <= 0:
            raise ValueError("z must be positive, the point lies in front of the array")
        return point

    @classmethod
    def in_world(cls, x, y, z) -> "Point":
        """A point in the world coordinates of the layout file."""
        return cls._create(x, y, z, "world")

    @property
    def coordinates(self) -> np.ndarray:
        return np.array([self.x, self.y, self.z])


class SensorArray:
    """Where the sensors of one signal are. Beamformers turn targets into phases with it.

    ``positions`` are the horizontal and vertical sensor positions in the
    aperture, shape (sensors, 2), or None if the sensors do not lie in one
    aperture. ``world_positions`` has shape (sensors, 3), or is None without
    aperture poses. The transmitter creates this object. A plain positions
    array can be passed to a beamformer in its place.
    """

    def __init__(self, positions=None, world_positions=None, *, apertures=1):
        self.positions = None if positions is None else np.asarray(positions, dtype=float)
        self.world_positions = None if world_positions is None else np.asarray(world_positions, dtype=float)
        self.apertures = apertures
        for name, value, width in (("positions", self.positions, 2), ("world_positions", self.world_positions, 3)):
            if value is not None and (value.ndim != 2 or value.shape[1] != width or not np.isfinite(value).all()):
                raise ValueError(f"{name} must hold {width} finite coordinates per sensor")

    @classmethod
    def of(cls, value) -> "SensorArray":
        return value if isinstance(value, cls) else cls(value)

    def _in_aperture(self, what):
        if self.positions is not None:
            return self.positions
        if self.apertures > 1:
            raise ValueError(f"{what} is relative to one aperture, but the sensors of this signal lie in {self.apertures} apertures. Use one signal per aperture or a Point.in_world() target")
        raise ValueError("Beam steering requires sensor positions. Load an array layout with Pool.from_config()")

    def vector(self, target, frequency_hz):
        """Unit-magnitude weights per sensor that add up in phase at ``target``."""
        if isinstance(target, Beamspace):
            return steering_vector(self._in_aperture("A Beamspace direction"), frequency_hz, target.u, target.v)
        if not isinstance(target, Point):
            raise TypeError("A steering target must be a Beamspace direction or a Point")
        if target.frame == "aperture":
            return focus_vector(self._in_aperture("A Point.in_aperture() target"), frequency_hz, target.coordinates)
        if self.world_positions is None:
            raise ValueError("A Point.in_world() target requires a pose in the layout file for every aperture of the signal")
        return focus_vector(self.world_positions, frequency_hz, target.coordinates)

    def window(self, taper, sidelobe_db):
        """Taper amplitude per sensor, see :func:`~espargos.algorithms.beamforming.taper_window`."""
        if taper is None:
            return 1.0
        return taper_window(self._in_aperture("A taper"), taper, sidelobe_db)


def _target(value, name="target"):
    if not isinstance(value, (Beamspace, Point)):
        raise TypeError(f"{name} must be a Beamspace direction or a Point")
    return value


def _peak_normalized(weights):
    peak = np.max(np.abs(weights))
    if not np.isfinite(peak) or peak <= 0:
        raise ValueError("Beamformer produced no usable weights")
    return weights / peak


class Beamformer:
    """A rule that turns a target into transmit weights for a set of sensors.

    The target is a :class:`Beamspace` direction for a distant receiver or a
    :class:`Point` to focus on. Subclasses compute the weights of all sensors
    of a signal together. The result is scaled so that the strongest sensor
    has magnitude one. The signal's ``amplitude`` scales it further.
    """

    target: object

    def weights(self, sensors, frequency_hz, *, other_targets=()):
        """Complex weights in sensor order.

        ``sensors`` is a :class:`SensorArray`, or the horizontal and vertical
        sensor positions in metres with shape (sensors, 2). ``other_targets``
        are the targets of the other beams on the same sensors.
        """
        raise NotImplementedError


@dataclass(frozen=True)
class Bartlett(Beamformer):
    """The conventional beamformer. All sensors add up in phase at ``target``.

    ``taper`` lowers the sidelobes at the cost of a wider beam and less
    radiated power: ``"chebyshev"`` holds them ``sidelobe_db`` below the
    main lobe, ``"hamming"`` uses a Hamming window. Tapers need sensors on
    a regular grid in one aperture.
    """

    target: object
    taper: str | None = None
    sidelobe_db: float = 30.0

    def __post_init__(self):
        _target(self.target)
        if self.taper is not None and self.taper not in TAPERS:
            raise ValueError("taper must be None, chebyshev or hamming")
        if not math.isfinite(self.sidelobe_db) or self.sidelobe_db <= 0:
            raise ValueError("sidelobe_db must be positive")

    def weights(self, sensors, frequency_hz, *, other_targets=()):
        array = SensorArray.of(sensors)
        return _peak_normalized(array.vector(self.target, frequency_hz) * array.window(self.taper, self.sidelobe_db))


@dataclass(frozen=True)
class MVDR(Beamformer):
    """Full gain towards ``target`` and as little power as possible elsewhere it matters.

    ``nulls`` lists directions or points to suppress, or is ``"other_beams"``
    to suppress the targets of the other beams on the same sensors.
    ``covariance`` is a receive covariance matrix of the same sensors, in
    the order of the signal's sensors. Whatever was strong on reception is
    suppressed on transmission. ``loading`` limits how much gain is given up
    for the nulls. Without nulls and covariance the result equals
    :class:`Bartlett`.
    """

    target: object
    nulls: object = ()
    covariance: object = None
    loading: float = 0.01

    def __post_init__(self):
        _target(self.target)
        if self.nulls != "other_beams":
            nulls = tuple(self.nulls)
            for null in nulls:
                _target(null, 'nulls must be "other_beams" or a list whose entries each')
            object.__setattr__(self, "nulls", nulls)
        if not math.isfinite(self.loading) or self.loading <= 0:
            raise ValueError("loading must be positive")
        if self.covariance is not None:
            covariance = np.array(self.covariance, dtype=complex)
            if covariance.ndim != 2 or covariance.shape[0] != covariance.shape[1] or not np.isfinite(covariance).all():
                raise ValueError("covariance must be a finite square matrix")
            covariance.setflags(write=False)
            object.__setattr__(self, "covariance", covariance)

    def __eq__(self, other):
        return self is other

    __hash__ = object.__hash__

    def weights(self, sensors, frequency_hz, *, other_targets=()):
        array = SensorArray.of(sensors)
        target = array.vector(self.target, frequency_hz)
        count = len(target)
        interference = np.zeros((count, count), complex)
        nulls = tuple(other_targets) if self.nulls == "other_beams" else self.nulls
        nulls = [n for n in nulls if n != self.target]
        if nulls:
            vectors = np.stack([array.vector(n, frequency_hz) for n in nulls], axis=1)
            interference += vectors @ vectors.conj().T / len(nulls)
        if self.covariance is not None:
            if self.covariance.shape != (count, count):
                raise ValueError(f"covariance must have one row and column for each of the {count} sensors of the signal")
            scale = np.real(np.trace(self.covariance)) / count
            if scale > 0:
                # Transmit weights are the conjugate of receive responses.
                interference += self.covariance.conj() / scale
        return _peak_normalized(mvdr_weights(interference, target, self.loading))


@dataclass(frozen=True)
class Weights:
    """Per-sensor complex weights.

    Unspecified sensors use unit weight.
    """

    values: object

    def __post_init__(self):
        object.__setattr__(self, "values", MappingProxyType(dict(self.values)))
        for a, value in self.values.items():
            if not isinstance(a, Sensor) or not np.isfinite(complex(value)):
                raise ValueError("Weights must map Sensor objects to finite complex values")


def check_steering(steering, *, optional=True):
    """Reject anything that is not a beamformer or explicit weights."""
    if steering is None and optional:
        return
    if isinstance(steering, (Beamspace, Point)):
        raise TypeError(f"{type(steering).__name__} is a target. Wrap it in a beamformer, for example Bartlett(target)")
    if not isinstance(steering, (Beamformer, Weights)):
        raise TypeError("steering must be a beamformer such as Bartlett or MVDR, Weights, or None" if optional else "steering must be a beamformer such as Bartlett or MVDR, or Weights")


def sensor_weights(steering, sensors, array, frequency_hz, other_targets=()):
    """Resolve the weights of one signal for all its sensors: ``{Sensor: complex}``."""
    sensors = list(sensors)
    if isinstance(steering, Beamformer):
        return dict(zip(sensors, steering.weights(array if array is not None else SensorArray(), frequency_hz, other_targets=other_targets)))
    if isinstance(steering, Weights):
        return {a: complex(steering.values.get(a, 1)) for a in sensors}
    return {a: 1 for a in sensors}
