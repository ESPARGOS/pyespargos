"""Camera presentation of library BLE direction estimates."""

from dataclasses import dataclass

import numpy as np
from espargos.beamforming import Beamformer, BeamformingHistory, BeamformingResult, ComplexField, CovarianceEstimate, MeasurementAxes, spectrum_peaks
from espargos.polarization import polarization_ellipse


@dataclass(frozen=True)
class BeamformingConfig:
    method: str = "Bartlett"
    history_size: int = 16
    history_age: float = 0.25
    multipath: bool = True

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

    def process(
        self, identity, vector, inputs, received, resolution, frequency, config: BeamformingConfig, *, amplitude=None, orientations=None, covariance=None, sample_counts=None, event_id=None, revision=0, coherence=None, return_polarization=True
    ) -> BeamformingResult:
        vector, inputs = np.asarray(vector), np.asarray(inputs)
        if vector.ndim != 2 or inputs.shape != vector.shape:
            raise ValueError("Phase and RF input must use the same two-dimensional sensor layout")
        if amplitude is not None and np.shape(amplitude) != vector.shape:
            raise ValueError("Amplitude must match the sensor layout")
        settings = (frequency, vector.shape, coherence)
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
        axes = MeasurementAxes(tuple(range(vector.size)), (frequency,), coherence)
        observation = ComplexField(axes, field.reshape(1, -1), inputs.ravel())
        if covariance is None:
            estimate = None
        else:
            counts = np.asarray(sample_counts)
            if counts.shape != (vector.size, vector.size) or np.shape(covariance) != counts.shape:
                raise ValueError("Covariance and counts must match the sensor layout")
            sums = covariance * counts / max(float(scale) ** 2, 1e-60)
            estimate = CovarianceEstimate(axes, sums[None], counts, feeds=inputs.ravel())
        event_id = object() if event_id is None else event_id
        if not backlog.put(event_id, field=observation, covariance=estimate, acquired_at=received, revision=revision):
            return BeamformingResult()
        key = (vector.shape, tuple(resolution), config.method, config.multipath)
        if self._scan_key != key or self._orientation_map is not orientations:
            self._scan = Beamformer(vector.shape, resolution=resolution, orientations=orientations, method=config.method, multipath=config.multipath)
            self._scan_key = key
            self._orientation_map = orientations
        # A phase-only packet lacks the amplitude ratios needed to fit H/V.
        measurement = backlog if amplitude is not None and orientations is not None else backlog.covariance(feeds="same")
        return self._scan.estimate(measurement, return_polarization=return_polarization) if measurement is not None else BeamformingResult()


def processing_config(config):
    return BeamformingConfig(method=config["type"], history_size=int(config["backlog_size"]), history_age=float(config["backlog_age"]), multipath=bool(config.get("multipath", True)))


def render_spectrum(result, shape, width=0.025):
    """Draw fitted paths as finite-width blobs for the camera overlay."""
    if result.spectrum is not None:
        return result.spectrum
    u = (2 * np.arange(shape[0]) + 1) / shape[0] - 1
    v = (2 * np.arange(shape[1]) + 1) / shape[1] - 1
    power = np.zeros(shape)
    for (x, y), weight in zip(result.directions, result.strengths / max(np.max(result.strengths, initial=0), 1e-30)):
        power += weight * np.exp(-((u[:, None] - x) ** 2 + (v[None, :] - y) ** 2) / (2 * width**2))
    return power


def render_polarization(result, shape, width=0.025):
    """Show a resolved path's fitted polarization, not its Bartlett sidelobes."""
    if result.path_jones is None:
        return result.jones
    u = (2 * np.arange(shape[0]) + 1) / shape[0] - 1
    v = (2 * np.arange(shape[1]) + 1) / shape[1] - 1
    coherency = np.zeros((*shape, 2, 2), complex)
    for (x, y), strength, jones in zip(result.directions, result.strengths, result.path_jones):
        weight = strength * np.exp(-((u[:, None] - x) ** 2 + (v[None, :] - y) ** 2) / (2 * width**2))
        coherency += weight[..., None, None] * np.outer(jones, jones.conj())
    return polarization_ellipse(coherency)


def measurement_opacity(age, max_age):
    """Keep fresh measurements steady, then fade only when updates stop.

    The short grace period absorbs packet/GUI scheduling jitter without averaging
    measurements or delaying replacement by a newer result.
    """
    grace = min(0.2, max_age / 2)
    return float(np.clip((max_age - age) / (max_age - grace), 0, 1))


def spectrum_intensity(power):
    """WiFi-style automatic exposure before applying measurement freshness."""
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
        u, v = ((2 * np.arange(size) + 1) / size - 1 for size in power.shape)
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
