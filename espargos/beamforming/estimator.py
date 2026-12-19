"""Direction and polarization estimation, independent of rendering."""

from dataclasses import dataclass, field

import numpy as np
from .adaptive import _WindowCache, FeedScan
from .manifold import AngularCost, planar_scan
from .history import BeamformingHistory
from .measurements import SpatialMeasurement, _pairwise_covariance
from .feeds import reconstruct_feeds, polarized_covariance
from .sparse import fit_polarized_wave
from espargos.algorithms.beamforming import _steering_forms, grid_beamspace_coordinates, music_spectrum, mvdr_spectrum, root_music_2d, spatial_smoothing_2d, mdl_source_count
from espargos import constants
from espargos.polarization import inverse_jones_response, jones_response


def _validate_source_count(value):
    if value is not None and (isinstance(value, bool) or not isinstance(value, (int, np.integer)) or value < 1):
        raise ValueError("source_count must be a positive integer or None")
    return value


@dataclass(frozen=True)
class DirectionEstimate:
    """A grid spectrum or fitted paths in horizontal/vertical normalized beamspace coordinates.

    Path strengths retain the estimator's relative scale. Jones vectors, when
    available, follow the supplied steering grid. ``path_jones`` holds jointly
    fitted H/V polarization vectors for resolved MUSIC paths, with an arbitrary
    common phase per path. No display kernels are applied.
    """

    spectrum: np.ndarray | None = None
    directions: np.ndarray = field(default_factory=lambda: np.empty((0, 2)))
    strengths: np.ndarray = field(default_factory=lambda: np.empty(0))
    jones: np.ndarray | None = None
    path_jones: np.ndarray | None = None


def _fit_path_polarizations(field, directions, frequency, active=None):
    """Separate each resolved path's complex H/V amplitudes jointly.

    A Bartlett projection at one path also contains the other paths' sidelobes.
    Joint fitting allows different arbitrary Jones vectors for every path.
    """
    if not len(directions):
        return None
    rows, columns = np.indices(field.shape[:2])
    scale = 2 * np.pi * constants.ANTENNA_SEPARATION * frequency / constants.SPEED_OF_LIGHT
    manifold = np.exp(1j * scale * (columns.ravel()[:, None] * directions[:, 0] + rows.ravel()[:, None] * directions[:, 1]))
    samples = field.reshape(-1, 2)
    if active is not None:
        manifold, samples = manifold[active], samples[active]
    if len(samples) < len(directions) or np.linalg.cond(manifold) > 1e3:
        return None
    fields = np.linalg.lstsq(manifold, samples, rcond=None)[0]
    return fields / np.maximum(np.linalg.norm(fields, axis=-1, keepdims=True), 1e-30)


def spectrum_peaks(power, count):
    """Strongest distinct local maxima, excluding flat unresolved ridges."""
    power = np.asarray(power, dtype=float)
    if count <= 0 or power.size == 0:
        return np.empty((0, 2), dtype=int)
    padded = np.pad(power, 1, constant_values=-np.inf)
    maxima = (power > 0) & (power >= 0.1 * power.max())
    for i, j in np.ndindex(3, 3):
        maxima &= padded[i : i + power.shape[0], j : j + power.shape[1]] <= power * (1 + 1e-12)

    # A source halfway between pixels can make a two-by-two plateau. Keep
    # one representative, but skip extended ridges with no resolved angle.
    cells = set(map(tuple, np.argwhere(maxima)))
    peaks = []
    for pixel in sorted(cells, key=lambda p: power[p], reverse=True):
        if pixel not in cells:
            continue
        cells.remove(pixel)
        plateau = [pixel]
        for x, y in plateau:
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    neighbor = (x + dx, y + dy)
                    if neighbor in cells:
                        plateau.append(neighbor)
                        cells.remove(neighbor)
        if len(plateau) <= 4 and np.all(np.ptp(plateau, axis=0) <= 1):
            peaks.append(pixel)
            if len(peaks) >= count:
                break
    return np.asarray(peaks, dtype=int).reshape(-1, 2)


def _adaptive_result(scan, u=None, v=None, *, return_polarization=True):
    visible = u**2 + v**2 <= 1 + 1e-7 if u is not None else None
    spectrum, jones, cost = scan.finish(visible, return_polarization=return_polarization)
    if spectrum is None:
        return DirectionEstimate()
    if jones is not None:
        # The eigenvector's common phase is arbitrary. Give displays a stable
        # convention without changing the relative phase of its two components.
        largest = np.take_along_axis(jones, np.argmax(abs(jones), axis=-1)[..., None], axis=-1)
        jones *= np.exp(-1j * np.angle(largest))
    if u is None:
        return DirectionEstimate(spectrum=spectrum, jones=jones)
    # MUSIC has a pole at an exact on-grid arrival. Its spatial alias can
    # land between pixels and appear many dB weaker although the two fits
    # are identical. Compare the losses at the resolution of the grid.
    peaks = spectrum_peaks(np.where(visible, 1 / (1 + cost), 0), scan.rank + 1)
    if len(peaks) > scan.rank:
        rival = tuple(peaks[scan.rank])
        i, j = rival
        neighborhood = cost[max(i - 1, 0) : i + 2, max(j - 1, 0) : j + 2]
        best_possible = cost[rival] - 0.25 * (neighborhood.max() - cost[rival]) - 1e-10
        peaks = peaks[: scan.rank]
        peaks = peaks[cost[tuple(peaks.T)] < best_possible]
    if scan.rank == 1 and len(peaks) and cost[tuple(peaks[0])] > cost[visible].min() + 1e-10:
        # A stronger ridge was skipped because it has no unique bearing.
        peaks = peaks[:0]
    if not len(peaks):
        return DirectionEstimate(spectrum=spectrum, jones=jones)
    indices = tuple(peaks.T)
    directions = np.column_stack((u[indices], v[indices]))
    return DirectionEstimate(spectrum, directions, spectrum[indices], jones, jones[indices] if jones is not None else None)


class _PacketScan:
    """Scan successive packet windows on a fixed aperture and direction grid.

    Positions are horizontal and vertical coordinates in metres. Supply the
    forward H/V response of each feed in (frequency, antenna, R/L, H/V) order.
    Use one instance per processing worker. Calibration, geometry and method
    are fixed for its lifetime.
    """

    def __init__(self, positions, frequencies, response, u, v, *, method="MUSIC", source_count=None, spatial_smoothing=True):
        self._positions = np.array(positions, dtype=float, copy=True)
        frequencies, response, u, v = map(np.asarray, (frequencies, response, u, v))
        if self._positions.ndim != 2 or self._positions.shape[1] != 2 or not np.isfinite(self._positions).all():
            raise ValueError("Expected finite horizontal and vertical antenna positions in metres")
        if frequencies.ndim != 1 or not np.all(np.isfinite(frequencies) & (frequencies > 0)):
            raise ValueError("Expected one positive RF frequency per band")
        bands, n = len(frequencies), len(self._positions)
        if response.shape != (bands, n, 2, 2) or not np.isfinite(response).all():
            raise ValueError("Expected a finite two-by-two Jones response per frequency and antenna")
        if any(axis.ndim != 1 or not axis.size or not np.isfinite(axis).all() for axis in (u, v)):
            raise ValueError("Expected two finite beamspace axes")
        if method not in ("MUSIC", "MVDR"):
            raise ValueError("Choose MUSIC or MVDR for an adaptive feed scan")
        self._response = np.array(response, dtype=complex, copy=True)
        self._method = method
        self._source_count = _validate_source_count(source_count)
        self._spatial_smoothing = spatial_smoothing
        self._grid = np.meshgrid(u, v, indexing="ij")
        self._frequencies = tuple(frequencies)
        self._batch, self._projector = planar_scan(tuple(map(tuple, self._positions)), self._frequencies, tuple(u), tuple(v))
        self._previous = {}

    def estimate(self, samples, feeds, *, return_polarization=True):
        """Estimate directions for a complete window, including any revised packets.

        samples is (packet, frequency, antenna), feeds is (packet, antenna).
        Use NaN for missing measurements. The direction spectrum always accounts
        for the selected feeds. Set return_polarization=False to skip the Jones map.
        """
        cache = _WindowCache(self._previous)
        result = self._estimate(samples, feeds, return_polarization, cache)
        self._previous = cache.current
        return result

    def _estimate(self, samples, feeds, return_polarization, cache):
        samples, feeds = map(np.asarray, (samples, feeds))
        bands, n = self._response.shape[:2]
        if samples.ndim != 3 or samples.shape[1:] != (bands, n) or samples.dtype.kind not in "fciu":
            raise ValueError("Expected complex fields in packet, frequency, antenna order")
        if feeds.shape != (len(samples), n) or feeds.dtype.kind not in "ui":
            raise ValueError("Expected one integer feed per packet and antenna")
        if not samples.size:
            return DirectionEstimate()
        angular = AngularCost()
        for start in range(0, bands, self._batch):
            region = slice(start, start + self._batch)
            scan = FeedScan(self._response[region], self._positions, self._method, self._source_count, self._spatial_smoothing)
            scan.observe_snapshots(samples[:, region], feeds, cache, band_offset=start)
            angular.accumulate(scan, self._projector(self._frequencies[region]))
        return _adaptive_result(angular, *self._grid, return_polarization=return_polarization)


def beamform_snapshots(samples, feeds, positions, frequencies, response, u, v, *, method="MUSIC", source_count=None, spatial_smoothing=True, return_polarization=True):
    """Scan one packet window. For overlapping windows reuse a _PacketScan."""
    estimator = _PacketScan(positions, frequencies, response, u, v, method=method, source_count=source_count, spatial_smoothing=spatial_smoothing)
    return estimator._estimate(samples, feeds, return_polarization, None)


def _scan_grid(scan, steering, frequency, return_polarization, direction_grid):
    def project(kernel):
        return np.stack(list(_steering_forms(steering, kernel[0].transpose(2, 0, 1))), axis=-1)

    angular = AngularCost()
    angular.accumulate(scan, project)
    if direction_grid is None and steering.ndim == 4 and min(steering.shape[:2]) >= 2:
        direction_grid = grid_beamspace_coordinates(steering, frequency)
    return _adaptive_result(angular, *(direction_grid or ()), return_polarization=return_polarization)


def _adaptive_covariances(estimates, steering, band, frequency, orientations, method, source_count, spatial_smoothing, return_polarization, direction_grid):
    # Revisions and burst chunks have already been merged by the history.
    # Pool equal feed assignments before estimating their signal subspace.
    n = len(estimates[0].axes.antennas)
    response = jones_response(np.asarray(orientations).reshape(1, n), [frequency]).reshape(n, 2, 2)
    positions = np.indices(steering.shape[:2])[::-1].reshape(2, n).T if steering.ndim == 4 else None
    groups = {}
    for estimate in estimates:
        routes = np.asarray(estimate.feeds)
        support = estimate.pair_counts[band]
        key = tuple(np.where(support.diagonal() > 0, routes, 0))
        if key not in groups:
            groups[key] = (estimate.covariance_sums[band].astype(complex, copy=True), support.astype(float, copy=True))
        else:
            sums, counts = groups[key]
            sums += estimate.covariance_sums[band]
            counts += support
    scan = FeedScan(response[None], positions, method, source_count, spatial_smoothing)
    for routes, (sums, counts) in groups.items():
        routes = np.asarray(routes)
        antennas = np.flatnonzero(np.isin(routes, (2, 3)))
        if len(antennas) < 2:
            continue
        pairs = np.ix_(antennas, antennas)
        measured = counts[pairs]
        # An aggregate covariance may omit some baselines altogether. Each
        # measured pair still constrains the fit without filling those holes.
        subsets = (antennas,) if measured.min() > 0 else antennas[np.transpose(np.nonzero(np.triu(measured, 1)))]
        for subset in subsets:
            pairs = np.ix_(subset, subset)
            covariance = _pairwise_covariance(sums[pairs], counts[pairs])
            scan.observe(np.array([0]), subset, routes[subset] - 2, covariance[None], np.array([counts[pairs].max()]))
    return _scan_grid(scan, steering, frequency, return_polarization, direction_grid)


def beamform(measurement, steering, *, method="Bartlett", band=0, orientations=None, source_count=None, spatial_smoothing=True, count=None, return_polarization=True, direction_axes=None) -> DirectionEstimate:
    """Estimate directions from a calibrated field, covariance or measurement history.

    Supply steering vectors in (rows, columns, azimuths, elevations) order.
    For an irregular aperture pass (antenna, azimuths, elevations) for a grid
    spectrum. Supply direction_axes=(u, v) to label its pixels in normalized beamspace coordinates.
    Root-MUSIC uses the largest complete rectangle in a partial grid. An
    orientation per antenna enables H/V estimation for fields with known feeds.
    For MUSIC, source_count=None estimates the signal rank from the measurements.
    spatial_smoothing enables averaging translated subarrays where supported. On a history,
    count selects how many of the latest acquisitions to integrate. Set
    return_polarization=False for a bearing or power map without Jones vectors.
    """
    if method not in ("Bartlett", "MUSIC", "MVDR", "Root-MUSIC"):
        raise ValueError("Unknown beamforming method")
    _validate_source_count(source_count)
    if count is not None and not isinstance(measurement, BeamformingHistory):
        raise ValueError("A window size requires a measurement history")
    if isinstance(measurement, BeamformingHistory):
        measurements = measurement._for_beamforming(count, use_feeds=orientations is not None)
    elif isinstance(measurement, SpatialMeasurement):
        measurements = (measurement,)
    else:
        raise TypeError("Expected a SpatialMeasurement or BeamformingHistory")
    return _estimate_window(measurements, steering, method, band, orientations, source_count, spatial_smoothing, return_polarization, direction_axes)


def _estimate_window(measurements, steering, method, band, orientations, source_count, spatial_smoothing, return_polarization, direction_axes=None):
    if not measurements:
        return DirectionEstimate()
    axes = measurements[0].axes
    n = len(axes.antennas)
    if not 0 <= band < len(axes.frequencies_hz):
        raise ValueError("Band index outside the measurement")
    frequency = axes.frequencies_hz[band]
    steering = np.asarray(steering(frequency) if callable(steering) else steering)
    array_shape = steering.shape[:-2]
    if steering.ndim not in (3, 4) or np.prod(array_shape) != n:
        raise ValueError("Steering must match the measured antenna grid")
    direction_grid = None
    if direction_axes is not None:
        u, v = map(np.asarray, direction_axes)
        if u.shape != (steering.shape[-2],) or v.shape != (steering.shape[-1],):
            raise ValueError("Direction axes must match the steering grid")
        direction_grid = np.meshgrid(u, v, indexing="ij", copy=False)
    rectangular = len(array_shape) == 2
    polarized_fields = orientations is not None and all(m.channel_response is not None and m.feeds is not None for m in measurements)
    if not rectangular and (method == "Root-MUSIC" or (polarized_fields and method == "Bartlett")):
        raise ValueError("Root-MUSIC and grid polarization correction need a rectangular layout")
    if orientations is not None and method in ("MUSIC", "MVDR") and all(m.feeds is not None for m in measurements):
        return _adaptive_covariances(measurements, steering, band, frequency, orientations, method, source_count, spatial_smoothing, return_polarization, direction_grid)
    if polarized_fields:
        polarized = _polarized_beams(measurements, steering, band, frequency, orientations, method, source_count, spatial_smoothing, return_polarization)
        if polarized is not None:
            return polarized

    covariance, active = _observed_covariance(measurements, band, method, array_shape, orientations)
    return _covariance_beams(covariance, steering, measurements, band, frequency, method, source_count, spatial_smoothing, active=active, direction_grid=direction_grid)


def _observed_covariance(estimates, band, method, array_shape, orientations):
    """Select measured antenna pairs and retain their aperture indices."""
    estimate = SpatialMeasurement.combine(e.same_feed() for e in estimates)
    support = estimate.pair_counts[band]
    sums = estimate.covariance_sums[band]
    if method == "Root-MUSIC" and orientations is not None and all(e.feeds is not None for e in estimates):
        # Without a joint H/V field, a half turn reverses the voltage on
        # either feed. Quarter-turned panels measure different mixtures of
        # H/V, so their cross-panel baselines cannot enter a scalar fit.
        rotations = np.array([orientation.rotation_matrix() for orientation in np.ravel(orientations)]).reshape(len(sums), 4)
        relative = rotations @ rotations.T / 2
        support = np.where(relative != 0, support, 0)
        sums = sums * relative
    if not np.any(np.triu(support, k=1)):
        return None, None
    active = support.diagonal() > 0
    if method == "Root-MUSIC" and np.any(support == 0):
        # A pair that never heard the same packet supplies no covariance.
        # Other antennas can still form a fully measured rectangle.
        region = _filled_rectangle(active.reshape(array_shape), support)
        if region is None:
            return None, None
        mask = np.zeros(array_shape, dtype=bool)
        mask[region] = True
        active = mask.ravel()
    if not active.all():
        support = support[np.ix_(active, active)]
        sums = sums[np.ix_(active, active)]
    if method == "Bartlett" or np.any(support == 0):
        # Sum power from the observed apertures. This also supplies a
        # positive-semidefinite fallback for never-observed baselines.
        covariance = sums / support.max()
    else:
        # Missing packets can give antenna pairs different exposure.
        # Normalize measured pairs before estimating spatial modes.
        covariance = _pairwise_covariance(sums, support)
    return covariance, active if not active.all() else None


def _polarized_beams(measurements, steering, band, frequency, orientations, method, source_count, spatial_smoothing, return_polarization):
    """Use a paired H/V field when available, or fit the observed feeds directly."""
    array_shape, shape = steering.shape[:2], steering.shape[2:]
    n = np.prod(array_shape)
    feeds = reconstruct_feeds(measurements, band=band, partial=True)
    if feeds is None:
        if method != "Bartlett":
            return None
        response = jones_response(orientations, [frequency]).reshape(-1, 2, 2)
        visible = None
        if min(array_shape) >= 2:
            u, v = grid_beamspace_coordinates(steering, frequency)
            visible = u**2 + v**2 <= 1 + 1e-7
        # A late partial packet can arrive while a better-covered snapshot
        # is still in the window. Equal coverage favors the latest packet.
        field = max(measurements, key=lambda f: np.count_nonzero(np.isfinite(f.channel_response[band]) & np.isin(f.feeds, (2, 3))))
        fit = fit_polarized_wave(field, steering.reshape(n, *shape), response, band=band, visible=visible)
        if fit is not None and fit.peak is not None:
            if not return_polarization:
                return DirectionEstimate(spectrum=fit.power)
            norm = np.linalg.norm(fit.jones, axis=-1, keepdims=True)
            return DirectionEstimate(spectrum=fit.power, jones=fit.jones / np.maximum(norm, 1e-30))
        if fit is not None and len(measurements) == 1:
            return DirectionEstimate()  # A single observation admits multiple directions.
        return None

    inverse = inverse_jones_response(orientations, [frequency])[..., 0, :, :]
    field = np.einsum("rcpq,rcq->rcp", inverse, feeds.reshape(*array_shape, 2))
    paired = np.any(abs(feeds) > 0, axis=1)
    jones = None
    if method == "Bartlett" or return_polarization:
        beams = np.einsum("rcae,rcp->aep", steering.conj(), field) / np.count_nonzero(paired)
        if return_polarization:
            jones = beams / np.maximum(np.linalg.norm(beams, axis=-1, keepdims=True), 1e-30)
        if method == "Bartlett":
            power = np.sum(abs(beams) ** 2, axis=-1)
            if jones is not None:
                peak = beams[np.unravel_index(power.argmax(), power.shape)]
                jones *= np.exp(-1j * np.angle(peak[np.argmax(abs(peak))]))
            return DirectionEstimate(spectrum=power, jones=jones)
        gauge = np.take_along_axis(jones, np.argmax(abs(jones), axis=-1)[..., None], axis=-1)
        jones *= np.exp(-1j * np.angle(gauge))
    covariance = polarized_covariance(measurements, feeds, inverse, band=band)
    return _covariance_beams(covariance, steering, measurements, band, frequency, method, source_count, spatial_smoothing, active=paired if not paired.all() else None, field=field if return_polarization else None, jones=jones)


def _filled_rectangle(mask, support=None):
    """Largest contiguous rectangular subarray with baselines in both directions."""
    best = None
    best_score = (0, 0)
    indices = np.arange(mask.size).reshape(mask.shape)
    for top, left in zip(*np.nonzero(mask)):
        for bottom in range(top + 2, mask.shape[0] + 1):
            for right in range(left + 2, mask.shape[1] + 1):
                region = np.s_[top:bottom, left:right]
                if not mask[region].all():
                    break
                cells = indices[region].ravel()
                exposure = 1 if support is None else support[np.ix_(cells, cells)].min()
                if not exposure:
                    break
                score = (len(cells), exposure)
                if score > best_score:
                    best, best_score = region, score
    return best


def _covariance_beams(covariance, steering, estimates, band, frequency, method, source_count, spatial_smoothing, *, active=None, field=None, jones=None, direction_grid=None):
    """Estimate a spatial spectrum or fitted paths from a spatial covariance."""
    if covariance is None or not np.any(covariance):
        return DirectionEstimate()
    physical_grid = steering if steering.ndim == 4 and min(steering.shape[:2]) >= 2 else None
    if active is not None and method == "Root-MUSIC":
        # Root-MUSIC needs uniformly spaced rows and columns. A missing
        # edge antenna may still leave a complete smaller rectangle.
        mask = active.reshape(steering.shape[:2])
        region = _filled_rectangle(mask)
        if region is None:
            return DirectionEstimate()
        index = (np.cumsum(active) - 1).reshape(mask.shape)[region].ravel()
        covariance = covariance[np.ix_(index, index)]
        steering = steering[region]
        field = field[region] if field is not None else None
        active = None
    elif active is not None:
        steering = steering.reshape(-1, *steering.shape[-2:])[active]
    array_shape, shape = steering.shape[:-2], steering.shape[-2:]
    rectangular = len(array_shape) == 2
    n = np.prod(array_shape)
    if method == "MVDR":
        return DirectionEstimate(spectrum=mvdr_spectrum(covariance, steering), jones=jones)
    if method == "Bartlett":
        (projected,) = _steering_forms(steering, (covariance,))
        power = np.maximum(projected.real, 0) / n**2
        return DirectionEstimate(spectrum=power, jones=jones)
    snapshots = sum(float(e.pair_counts[band].max()) for e in estimates)
    rows, columns = array_shape if rectangular else (1, n)
    if rectangular and spatial_smoothing:
        covariance, rows, columns = spatial_smoothing_2d(covariance, rows, columns)
    if method == "MUSIC":
        grid = steering[:rows, :columns] if rectangular else steering
        # Match Root-MUSIC's useful mode range. Random-feed reconstruction
        # and calibration residue must not consume extra signal dimensions.
        count = mdl_source_count(np.linalg.eigvalsh(covariance), snapshots, dynamic_range_db=10) if source_count is None else min(source_count, len(covariance) - 1)
        if count == 0:
            return DirectionEstimate()
        power = music_spectrum(covariance, grid, source_count=count)
        directions = np.empty((0, 2))
        path_jones = None
        if direction_grid is None and physical_grid is not None:
            # Read normalized beamspace coordinates from the supplied steering
            # vectors, supporting either endpoint or pixel-center grids.
            direction_grid = grid_beamspace_coordinates(physical_grid, frequency)
        if direction_grid is not None:
            u, v = direction_grid
            power = np.where(u**2 + v**2 <= 1 + 1e-7, power, 0)
            peaks = spectrum_peaks(power, count)
            directions = np.column_stack((u[tuple(peaks.T)], v[tuple(peaks.T)]))
            if field is not None:
                path_jones = _fit_path_polarizations(field, directions, frequency, active)
        else:
            peaks = np.empty((0, 2), int)
        return DirectionEstimate(spectrum=power / max(float(power.max()), 1e-30), directions=directions, strengths=power[tuple(peaks.T)] if len(peaks) else np.empty(0), jones=jones, path_jones=path_jones)
    directions, powers, _ = root_music_2d(covariance, rows, columns, frequency_hz=frequency, snapshots=snapshots, source_count=source_count, dynamic_range_db=10)
    # Discard very weak fitted paths, rather than giving every polynomial
    # root a bright marker. A path is not necessarily the direct transmitter.
    keep = (powers > 0) & (powers >= np.max(powers, initial=0) * 0.1)
    directions, powers = directions[keep], powers[keep]
    return DirectionEstimate(directions=directions, strengths=powers, jones=jones, path_jones=_fit_path_polarizations(field, directions, frequency) if field is not None else None)
