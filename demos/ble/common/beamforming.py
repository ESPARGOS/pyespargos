"""Camera presentation of library BLE direction estimates."""

from dataclasses import dataclass

import numpy as np
from espargos.algorithms.beamforming import beamspace_axis
from espargos.beamforming import DirectionEstimator, BeamformingHistory, DirectionEstimate, SpatialMeasurement, MeasurementAxes, spectrum_peaks


@dataclass(frozen=True)
class BeamformingConfig:
    method: str = "Bartlett"
    history_size: int = 16
    history_age: float = 0.25
    resolve_multiple_arrivals: bool = True

    def __post_init__(self):
        if self.method not in ("Bartlett", "MVDR", "MUSIC", "Root-MUSIC"):
            raise ValueError("Unknown beamforming method")
        if type(self.history_size) is not int or self.history_size < 1 or not np.isfinite(self.history_age) or self.history_age <= 0:
            raise ValueError("History size and age must be positive")


class AdvertiserBeamformer:
    """Collect calibrated packets per advertiser for the camera.

    Call from one processing worker. Supply a clock for offline replay using
    the same time base as observation timestamps.
    """

    def __init__(self, *, clock=None):
        self._clock = clock
        self._histories = {}
        self._config = None
        self._scan_key = None
        self._orientation_map = None

    def clear(self):
        self._histories.clear()

    def has_both_feeds(self, identity):
        """Check the valid antenna fields in this advertiser's estimation window."""
        history = self._histories.get(identity)
        if history is None:
            return False
        feeds = set()
        for field in history.measurements():
            valid = np.any(np.isfinite(field.channel_response) & (field.channel_response != 0), axis=0)
            feeds.update(field.feeds[valid])
            if 2 in feeds and 3 in feeds:
                return True
        return False

    def process(
        self,
        identity,
        vector,
        inputs,
        received,
        resolution,
        frequency,
        config: BeamformingConfig,
        *,
        amplitude=None,
        orientations=None,
        covariance=None,
        sample_counts=None,
        event_id=None,
        revision=0,
        phase_reference_id=None,
        return_polarization=True
    ) -> DirectionEstimate:
        vector, inputs = np.asarray(vector), np.asarray(inputs)
        if vector.ndim != 2 or inputs.shape != vector.shape:
            raise ValueError("Phase and RF input must use the same two-dimensional sensor layout")
        if amplitude is not None and np.shape(amplitude) != vector.shape:
            raise ValueError("Amplitude must match the sensor layout")
        settings = (frequency, vector.shape, phase_reference_id)
        if settings != self._config:
            self.clear()
            self._config = settings
        self._histories = {key: value for key, value in self._histories.items() if len(value)}
        if identity not in self._histories:
            self._histories[identity] = BeamformingHistory(size=config.history_size, max_age=config.history_age, clock=self._clock)
        backlog = self._histories[identity]
        if backlog.size != config.history_size:
            backlog.size = config.history_size
        if backlog.max_age != config.history_age:
            backlog.max_age = config.history_age
        field = vector if amplitude is None else vector * amplitude
        scale = np.sqrt(np.mean(abs(field[np.isfinite(field)]) ** 2)) if np.any(np.isfinite(field)) else 0
        field = field / max(float(scale), 1e-30)
        axes = MeasurementAxes(tuple(range(vector.size)), (frequency,), phase_reference_id)
        sums = counts = None
        if covariance is not None:
            counts = np.asarray(sample_counts)
            if counts.shape != (vector.size, vector.size) or np.shape(covariance) != counts.shape:
                raise ValueError("Covariance and counts must match the sensor layout")
            sums = covariance * counts / max(float(scale) ** 2, 1e-60)
            sums = sums[None]
        measurement = SpatialMeasurement(axes, sums, counts, channel_response=field.reshape(1, -1), feeds=inputs.ravel())
        event_id = object() if event_id is None else event_id
        if not backlog.put(event_id, measurement, acquired_at=received, revision=revision):
            return DirectionEstimate()
        multiple = config.method in ("MUSIC", "Root-MUSIC") and config.resolve_multiple_arrivals
        key = (vector.shape, tuple(resolution), config.method, multiple)
        if self._scan_key != key or self._orientation_map is not orientations:
            self._scan = DirectionEstimator(vector.shape, resolution=resolution, orientations=orientations, method=config.method, source_count=None if multiple else 1, spatial_smoothing=False)
            self._scan_key = key
            self._orientation_map = orientations
        # A phase-only packet lacks the amplitude ratios needed to fit H/V.
        measurement = backlog if amplitude is not None and orientations is not None else backlog.covariance(feeds="same")
        return self._scan.estimate(measurement, return_polarization=return_polarization) if measurement is not None else DirectionEstimate()


def processing_config(appconfig):
    beamformer, packets = appconfig.get("beamformer"), appconfig.get("packets")
    return BeamformingConfig(beamformer["method"], packets["backlog_size"], packets["max_age"], beamformer["resolve_multiple_arrivals"])


def measurement_opacity(age, max_age):
    """Keep fresh measurements steady, then fade only when updates stop.

    The short grace period absorbs packet/GUI scheduling jitter without averaging
    measurements or delaying replacement by a newer result.
    """
    grace = min(0.2, max_age / 2)
    return float(np.clip((max_age - age) / (max_age - grace), 0, 1))


def spectrum_intensity(power):
    """Normalize the power map before applying its age-dependent opacity."""
    intensity = np.maximum(power, 0) ** 3
    return intensity / max(float(np.max(intensity)), 1e-30)


def combine_board_spectra(records, now, max_age, *, bartlett=True):
    """Fuse one advertiser's board-local powers, then expose and locate it once."""
    power = np.zeros(records[0][1].shape)
    freshness = 0.0
    consensus = bartlett and len(records) > 1
    total_weight = 0.0
    for received, spectrum, _ in records:
        opacity = measurement_opacity(now - received, max_age)
        if consensus:
            # The direct path should be supported across the aperture. A
            # geometric mean limits the influence of a single board's sidelobes.
            peak = float(spectrum.max())
            if peak <= 0:
                continue
            power += opacity * np.log(np.maximum(spectrum / peak, 0.01))
            total_weight += opacity
        else:
            power += opacity * spectrum
        freshness = max(freshness, opacity)
    if not freshness:
        return np.zeros_like(power), []
    if consensus:
        power = np.exp(power / total_weight)
    if len(records) == 1 and (records[0][2] or not bartlett):
        # A subspace fit may deliberately leave an ambiguous bearing unmarked,
        # even if one of two spatial aliases falls closer to a grid point.
        directions = records[0][2]
    else:
        u, v = map(beamspace_axis, power.shape)
        physical = np.where(u[:, None] ** 2 + v**2 <= 1, power, -np.inf)
        count = max(1, max(len(paths) for _, _, paths in records))
        if count == 1:
            # Broadside can lie midway between adjacent pixels. A whole
            # ridge of tied peaks (one measured baseline) has no unique angle.
            a, e = np.where(np.isclose(physical, physical.max(), rtol=1e-8, atol=0))
            directions = [(u[a].mean(), v[e].mean())] if a.size and np.ptp(a) <= 1 and np.ptp(e) <= 1 else []
        else:
            directions = [(u[a], v[e]) for a, e in spectrum_peaks(physical, count)]
    return spectrum_intensity(power) * freshness, directions
