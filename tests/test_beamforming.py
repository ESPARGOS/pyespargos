"""Integration, identifiability and calibrated phase domains across receive modes."""

import numpy as np
import pytest

from espargos.algorithms.beamforming import resolved_signal_covariance, steering_vectors_2d
from espargos.beamforming import BeamformingHistory, SpatialMeasurement, MeasurementAxes, beamform, fit_polarized_wave
from espargos.polarization import antenna_response


def test_frequency_response_and_waveform_covariance_are_independent():
    response = np.array([[1j, np.nan]])
    measurement = SpatialMeasurement.from_frequency_response(response, frequencies_hz=[2.4e9], feeds=[2, 255])
    response[:] = 0
    np.testing.assert_array_equal(measurement.channel_response, [[1j, np.nan]])
    np.testing.assert_array_equal(measurement.pair_counts, [[[1, 0], [0, 0]]])
    assert measurement.covariance_sums is measurement.covariance_sums

    samples = np.eye(2)
    raw = SpatialMeasurement.from_iq(samples, frequency_hz=2.4e9)
    both = SpatialMeasurement.from_iq(samples, frequency_hz=2.4e9, channel_response=[[1j, 1j]])
    assert raw.channel_response is None
    np.testing.assert_array_equal(both.channel_response, [[1j, 1j]])
    np.testing.assert_array_equal(both.covariance_sums, raw.covariance_sums)
    np.testing.assert_array_equal(both.covariance_sums[0], np.eye(2))


def test_history_replaces_revisions_and_combines_unequal_waveform_overlaps():
    axes = MeasurementAxes(("a", "b", "c"), (2432e6,), "calibration 1")
    x = np.array([[[1j, 2, 3], [2, np.nan, 3j], [np.nan, 1, 2]]])
    partial = x.copy()
    partial[:, 2] = np.nan
    final = SpatialMeasurement.from_samples(axes, x)
    h = BeamformingHistory(size=2)
    assert h.put("packet", SpatialMeasurement.from_samples(axes, partial), acquired_at=0)
    assert h.put("packet", final, revision=1, acquired_at=0)
    assert not h.put("packet", final, acquired_at=0)
    assert h.add_chunk("burst", 17, final, acquired_at=2)
    assert h.add_chunk("burst", 19, final, acquired_at=2)
    assert not h.add_chunk("burst", 17, final, acquired_at=2)
    np.testing.assert_array_equal(h.covariance().sample_counts, 3 * final.sample_counts)
    np.testing.assert_allclose(h.covariance(1).covariance_sums, 2 * final.covariance_sums)
    assert not h.put("older", final, acquired_at=-1)
    assert len(h) == 2
    for other in (MeasurementAxes(("c", "a", "b"), (2432e6,), axes.phase_reference_id), MeasurementAxes(axes.antennas, (2412e6,), axes.phase_reference_id), MeasurementAxes(axes.antennas, axes.frequencies_hz, "another clock")):
        with pytest.raises(ValueError, match="phase domain"):
            h.put(3, SpatialMeasurement.from_samples(other, x))


def test_measured_crossfeed_pairs_survive_without_assuming_packet_phase():
    axes = MeasurementAxes((0, 1), (2402e6,), 1)
    h = BeamformingHistory()
    h.put(0, SpatialMeasurement(axes, channel_response=[[1j, 2]], feeds=[2, 3]))
    h.put(1, SpatialMeasurement(axes, channel_response=[[-3, 1j]], feeds=[3, 2]))
    with pytest.raises(ValueError, match="feed"):
        h.covariance()
    joint = h.covariance(feeds="separate")
    assert joint.axes.antennas == ((0, 2), (0, 3), (1, 2), (1, 3))
    assert joint.covariance()[0, 0, 3] == 2j
    assert joint.covariance()[0, 1, 2] == 3j
    assert np.isnan(joint.covariance()[0, 0, 2])
    assert np.isnan(joint.covariance()[0, 0, 1])


def test_switched_csi_uses_only_simultaneous_same_feed_pairs():
    axes = MeasurementAxes(range(4), (2402e6,), "test")
    rng = np.random.default_rng(42)
    x = rng.normal(size=(1, 4, 7, 5)) + 1j * rng.normal(size=(1, 4, 7, 5))
    routes = rng.integers(2, 4, (4, 7))
    x[:, 2, :3] = np.nan
    got = SpatialMeasurement.from_switched_samples(axes, x, routes[..., None])
    for i, j in np.ndindex(4, 4):
        selected = routes[i] == routes[j]
        cross = x[0, i, selected] * x[0, j, selected].conj()
        assert got.sample_counts[0, i, j] == np.isfinite(cross).sum()
        np.testing.assert_allclose(got.covariance_sums[0, i, j], np.nansum(cross), atol=1e-12)


def test_sparse_multiband_fit_preserves_frequency_phase_and_rejects_diagonal_ridge():
    frequencies = np.linspace(2402e6, 2418e6, 17)
    grid = steering_vectors_2d(2, 4, 53, 38, frequency_hz=np.mean(frequencies)).reshape(8, 53, 38)
    target = (31, 12)
    feed = np.array([2, 3, 2, 3, 3, 2, 3, 2])
    response = np.broadcast_to(antenna_response(frequencies)[:, None], (len(frequencies), 8, 2, 2))
    hv = np.exp(-2j * np.pi * (frequencies - frequencies[0]) * 50e-9)[:, None] * [0.8, 0.1 - 0.3j]
    observed = np.einsum("bnp,bp->bn", response[:, np.arange(8), feed - 2], hv) * grid[:, *target]
    observed[:, 0] = np.nan
    axes = MeasurementAxes(range(8), frequencies, 1)
    field = SpatialMeasurement(axes, channel_response=observed, feeds=feed)
    # This checkerboard has a second solution outside the visible disk.
    # Its maximum lands between pixels, even though the true source is on-grid.
    assert fit_polarized_wave(field, grid, response, band=None).peak is None
    u, v = np.ogrid[-1:1:53j, -1:1:38j]
    fit = fit_polarized_wave(field, grid, response, band=None, visible=u**2 + v**2 <= 1)
    assert fit.peak == target
    assert fit.residual < 1e-12
    np.testing.assert_allclose(fit.jones[target], hv, atol=1e-13)
    from espargos.array_geometry import AntennaOrientation

    orientations = np.full((2, 4), AntennaOrientation.N, dtype=object)
    history = BeamformingHistory(size=2)
    history.put(1, field)
    incomplete = observed.copy()
    incomplete[:, 3:] = np.nan
    history.put(2, SpatialMeasurement(axes, channel_response=incomplete, feeds=feed))
    result = beamform(history, grid.reshape(2, 4, 53, 38), orientations=orientations, band=8)
    assert result.jones is not None
    assert np.unravel_index(result.spectrum.argmax(), result.spectrum.shape) == target
    latest = beamform(history, grid.reshape(2, 4, 53, 38), orientations=orientations, band=8, count=1)
    assert latest.jones is None
    # Two R measurements along a diagonal and one L measurement supply a
    # single spatial baseline. An anisotropic grid can give that ridge a
    # numerically unique highest pixel, despite the missing second direction.
    x = np.full((len(frequencies), 8), np.nan, complex)
    for i in (1, 3, 6):
        x[:, i] = observed[:, i]
    feed = np.array([2, 2, 2, 3, 2, 2, 2, 2])
    ambiguous = fit_polarized_wave(SpatialMeasurement(axes, channel_response=x, feeds=feed), grid, response, band=None)
    assert ambiguous is not None and ambiguous.peak is None


def test_weak_signal_emerges_after_integrating_without_per_capture_detection():
    rng = np.random.default_rng(326)
    center = 2630e6
    g = steering_vectors_2d(2, 4, 61, 43, frequency_hz=center)
    target = (23, 24)
    wave = g[:, :, *target].ravel()
    axes = MeasurementAxes(range(8), (center,), "interval")
    h = BeamformingHistory(64)
    x = (rng.normal(size=(8, 8192)) + 1j * rng.normal(size=(8, 8192))) * np.linspace(0.7, 1.4, 8)[:, None]
    x += 10 ** (-16 / 20) * wave[:, None] * (rng.normal(size=8192) + 1j * rng.normal(size=8192))
    for k, chunk in enumerate(np.array_split(x, 64, axis=1)):
        estimate = SpatialMeasurement.from_samples(axes, chunk[None])
        h.put(k, estimate)
    integrated = h.covariance()
    np.testing.assert_allclose(integrated.covariance_sums[0], x @ x.conj().T)
    signal, rank = resolved_signal_covariance(integrated.covariance_sums[0], 8192, 1)
    assert rank == 1
    result = beamform(SpatialMeasurement.from_covariance_sums(axes, signal[None], 8192), g)
    peak = np.unravel_index(result.spectrum.argmax(), result.spectrum.shape)
    np.testing.assert_allclose(peak, target, atol=2)
    # Keep every sample's power but destroy the phase relationship between antennas.
    scrambled = x * np.exp(1j * rng.uniform(-np.pi, np.pi, x.shape))
    assert resolved_signal_covariance(scrambled @ scrambled.conj().T, 8192, 1) is None


def test_feed_reconstruction_preserves_amplitude_and_checks_phase_domain():
    from espargos.beamforming import reconstruct_feeds

    axes = MeasurementAxes(range(4), (2402e6,), "shared")
    rng = np.random.default_rng(216)
    field = rng.normal(size=(4, 2)) + 1j * rng.normal(size=(4, 2))
    fields = []
    for _ in range(32):
        feeds = rng.integers(2, 4, size=4)
        values = field[np.arange(4), feeds - 2] * np.exp(1j * rng.uniform(-np.pi, np.pi))
        fields.append(SpatialMeasurement(axes, channel_response=values[None], feeds=feeds))
    expected = field * np.exp(-1j * np.angle(field.flat[np.argmax(abs(field))]))
    np.testing.assert_allclose(reconstruct_feeds(fields), expected, atol=1e-4)
    other = MeasurementAxes(axes.antennas, axes.frequencies_hz, "independent")
    with pytest.raises(ValueError, match="phase domain"):
        reconstruct_feeds([*fields, SpatialMeasurement(other, channel_response=fields[0].channel_response, feeds=fields[0].feeds)])


def test_direction_grid_retains_edge_coordinates_above_half_wavelength_spacing():
    from espargos.algorithms.beamforming import grid_beamspace_coordinates

    frequency = 2630e6
    grid = steering_vectors_2d(2, 4, 51, 35, frequency_hz=frequency)
    u, v = grid_beamspace_coordinates(grid, frequency)
    np.testing.assert_allclose(u[:, 0], np.linspace(-1, 1, 51), atol=1e-14)
    np.testing.assert_allclose(v[0], np.linspace(-1, 1, 35), atol=1e-14)


def test_long_covariance_windows_track_revisions_expiration_and_large_power_changes():
    now = [0]
    axes = MeasurementAxes((0, 1), (2402e6,), "common clock")
    history = BeamformingHistory(64, max_age=54, clock=lambda: now[0])
    reference = {}

    def put(event, value, revision=0):
        samples = np.array([[[value], [1j * value]]])
        estimate = SpatialMeasurement.from_samples(axes, samples)
        assert history.put(event, estimate, acquired_at=event, revision=revision)
        reference[event] = estimate

    for event in range(90):
        now[0] = event
        put(event, 1e15 if event == 3 else 1)
        if event == 45:
            put(18, 3, revision=1)
        for size in (1, 32, 35, 54):
            ids = sorted((i for i in reference if i > event - 54), reverse=True)[:size]
            sums = sum(reference[i].covariance_sums for i in ids)
            np.testing.assert_allclose(history.covariance(size).covariance_sums, sums)
    history.size = 10
    now[0] = 90
    put(90, 2)
    assert len(history) == 10
    np.testing.assert_allclose(history.covariance().covariance_sums, sum(reference[i].covariance_sums for i in range(81, 91)))
    history.max_age = 4
    assert len(history) == 4
    now[0] = 150
    assert history.covariance() is None


def test_music_marks_broadside_on_an_even_grid_and_ignores_flat_ridges():
    from espargos.beamforming import spectrum_peaks

    axes = MeasurementAxes(range(8), (2402e6,), 0)
    grid = steering_vectors_2d(2, 4, 80, 40, frequency_hz=2402e6, pixel_centers=True)
    covariance = SpatialMeasurement.from_covariance_sums(axes, (np.ones((8, 8)) + 0.04 * np.eye(8))[None], 1000)
    result = beamform(covariance, grid, method="MUSIC")
    assert result.directions.shape == (1, 2)
    assert np.all(abs(result.directions[0]) <= 1 / np.array([80, 40]) + 1e-12)
    power = np.zeros((10, 10))
    power[2, :] = 1
    power[6, 4] = 0.7
    np.testing.assert_array_equal(spectrum_peaks(power, 2), [[6, 4]])
    assert spectrum_peaks(power, 0).shape == (0, 2)


def test_music_uses_sample_support_of_selected_band():
    from espargos.beamforming import estimator
    from unittest.mock import patch

    axes = MeasurementAxes(range(8), (2402e6, 2412e6), "shared")
    grid = steering_vectors_2d(2, 4, 17, 15, frequency_hz=2412e6)
    counts = np.array([4000, 7])[:, None, None]
    covariance = SpatialMeasurement.from_covariance_sums(axes, counts * (np.ones((8, 8)) + np.eye(8)), counts)
    with patch.object(estimator, "mdl_source_count", wraps=estimator.mdl_source_count) as mdl:
        beamform(covariance, grid, band=1, method="MUSIC")
    assert mdl.call_args.args[1] == 7


def test_music_uses_known_grid_coordinates_with_a_missing_antenna():
    frequency = 2432e6
    grid = steering_vectors_2d(2, 4, 33, 17, frequency_hz=frequency)
    target = (10, 9)
    samples = np.repeat(grid[:, :, *target].reshape(1, 8, 1), 32, axis=-1)
    samples[:, 3] = np.nan
    axes = MeasurementAxes(range(8), (frequency,), 0)
    estimate = SpatialMeasurement.from_samples(axes, samples)
    for method in ("MUSIC", "Root-MUSIC"):
        np.testing.assert_allclose(beamform(estimate, grid, method=method).directions, [[-0.375, 0.125]], atol=1e-6)
    samples[:, [2, 4, 5]] = np.nan  # No complete two-dimensional rectangle remains.
    assert not len(beamform(SpatialMeasurement.from_samples(axes, samples), grid, method="Root-MUSIC").directions)

    # Every antenna reports, but the left and right halves never hear a packet together.
    samples = np.repeat(grid[:, :, *target].reshape(1, 8, 1), 32, axis=-1)
    samples[:, [2, 3, 6, 7], :16] = np.nan
    samples[:, [0, 1, 4, 5], 16:] = np.nan
    result = beamform(SpatialMeasurement.from_samples(axes, samples), grid, method="Root-MUSIC")
    np.testing.assert_allclose(result.directions, [[-0.375, 0.125]], atol=1e-6)


def test_unpaired_antenna_can_link_packet_phases():
    from espargos.beamforming import reconstruct_feeds

    axes = MeasurementAxes(range(3), (2402e6,), 1)
    # Only the last antenna heard both packets on the same feed.
    first = SpatialMeasurement(axes, channel_response=[[1, 1, 1]], feeds=[2, 2, 2])
    second = SpatialMeasurement(axes, channel_response=[[-1, -1, 1j]], feeds=[3, 3, 2])
    field = reconstruct_feeds([first, second], partial=True)
    np.testing.assert_allclose(field[:2, 1] / field[:2, 0], 1j, atol=1e-6)
    np.testing.assert_array_equal(field[2], 0)


def test_packet_heard_only_on_single_feed_antennas_connects_two_polarizations():
    from espargos.beamforming import reconstruct_feeds
    from espargos.wifi.processing import estimate_channel_by_feed

    axes = MeasurementAxes(range(5), [2432e6], "same reference")
    # The middle packet links the two ends of the chain. The last packet
    # has its own phase reference and contributes no paired measurement.
    packets = np.array([[1, 2, 1, 0, 0], [0, 0, 1, 1, 0], [1j, 2j, 0, 1, 0], [0, 0, 0, 0, 1]], dtype=complex)
    packets *= np.exp(1j * np.array([0.9, -1.4, 2.8, 0.1]))[:, None]
    routes = np.array([[2, 2, 2, 2, 2], [2, 2, 2, 2, 2], [3, 3, 2, 2, 2], [2, 2, 2, 2, 2]])
    values = np.where(packets != 0, packets, np.nan)
    fields = [SpatialMeasurement(axes, channel_response=x[None], feeds=r) for x, r in zip(values, routes)]
    narrow = reconstruct_feeds(fields, partial=True)
    tones = np.array([1, 2j, -0.5])
    wide = estimate_channel_by_feed(values[..., None] * tones, routes)
    np.testing.assert_allclose(narrow[:2, 1] / narrow[:2, 0], 1j)
    np.testing.assert_allclose(wide[:2, :, 1] / wide[:2, :, 0], 1j)
    np.testing.assert_array_equal(narrow[2:], 0)
    np.testing.assert_array_equal(wide[2:], 0)


def test_opposite_packet_phases_preserve_the_wifi_field():
    from espargos.wifi.processing import coherent_average_csi

    field = np.array([[1 + 2j, 0], [-1j, 3j]])
    result = coherent_average_csi(np.stack([field, -field]))
    np.testing.assert_allclose(result, field, atol=1e-12)
    # Each packet may also have an independent arbitrary common phase.
    rotated = np.stack([field * 1j, -field])
    np.testing.assert_allclose(coherent_average_csi(rotated), 1j * field, atol=1e-12)


def test_off_grid_source_on_interleaved_columns_has_a_grating_lobe():
    from espargos.constants import ANTENNA_SEPARATION, SPEED_OF_LIGHT

    frequency = 2447e6
    scale = 2 * np.pi * ANTENNA_SEPARATION * frequency / SPEED_OF_LIGHT
    grid = steering_vectors_2d(2, 16, 33, 41, frequency_hz=frequency)[:, ::2].reshape(16, 33, 41)
    row, col = np.indices((2, 8))
    # Two distinct horizontal directions produce exactly the same measured
    # phases because all available columns are two antenna spacings apart.
    direction = (-0.475, 0.175)
    wave = np.exp(1j * scale * (2 * col * direction[0] + row * direction[1])).ravel()
    routes = np.array([3, 3, 3, 2, 2, 3, 2, 3, 2, 2, 3, 2, 2, 3, 2, 3])
    response = np.broadcast_to(antenna_response(np.array([frequency]))[0], (16, 2, 2))
    values = wave * (response[np.arange(16), routes - 2] @ [0.9 + 1.2j, -0.7 - 0.7j])
    field = SpatialMeasurement(MeasurementAxes(range(16), (frequency,), 0), channel_response=values[None], feeds=routes)
    u, v = np.ogrid[-1:1:33j, -1:1:41j]
    assert fit_polarized_wave(field, grid, response, visible=u**2 + v**2 <= 1).peak is None


@pytest.mark.parametrize("method", ["MUSIC", "MVDR"])
def test_switched_snapshot_and_history_fit_the_same_polarized_wave(method):
    from espargos.array_geometry import AntennaOrientation
    from espargos.beamforming import beamform_snapshots
    from espargos.constants import ANTENNA_SEPARATION
    from espargos.polarization import jones_response

    rng = np.random.default_rng(42)
    f = 2442e6
    axes = MeasurementAxes(range(8), [f], "calibration")
    orientations = np.full((2, 4), AntennaOrientation.N, dtype=object)
    orientations[1, 1] = AntennaOrientation.E
    response = jones_response(orientations, [f]).reshape(1, 8, 2, 2)
    positions = np.indices((2, 4))[::-1].reshape(2, 8).T * ANTENNA_SEPARATION
    u, v = np.linspace(-1, 1, 41), np.linspace(-1, 1, 27)
    grid = steering_vectors_2d(2, 4, len(u), len(v), frequency_hz=f)
    target = (25, 16)
    wave = grid[:, :, *target].ravel()
    jones = np.array([0.3 + 0.2j, 1])
    history = BeamformingHistory(30)
    feeds = rng.integers(2, 4, (30, 8))
    # Antenna zero never switches. Each packet also lacks one antenna.
    feeds[:, 0] = 2
    fields = []
    for i, route in enumerate(feeds):
        gain = rng.normal() + 1j * rng.normal()
        values = gain * wave * (response[0, np.arange(8), route - 2] @ jones)
        values[i % 8] = np.nan
        fields.append(values)
        history.put(i, SpatialMeasurement(axes, channel_response=values[None], feeds=route))
        if i not in (0, len(feeds) - 1):
            continue
        direct = beamform_snapshots(np.array(fields)[:, None], feeds[: i + 1], positions, [f], response, u, v, method=method)
        buffered = beamform(history, grid, method=method, orientations=orientations)
        assert np.unravel_index(direct.spectrum.argmax(), direct.spectrum.shape) == target
        np.testing.assert_allclose(direct.spectrum, buffered.spectrum, atol=1e-8)
        np.testing.assert_allclose(direct.jones[target] / direct.jones[target][1], jones, atol=1e-7)


@pytest.mark.parametrize("method", ["MUSIC", "MVDR"])
def test_uniform_feed_switches_measure_bearing_without_relative_polarization(method):
    from espargos.beamforming import beamform_snapshots
    from espargos.constants import ANTENNA_SEPARATION

    positions = np.indices((2, 4))[::-1].reshape(2, 8).T * ANTENNA_SEPARATION
    frequencies = np.array([2402e6, 2476e6])
    response = np.broadcast_to(antenna_response(frequencies)[:, None], (2, 8, 2, 2))
    u, v = np.linspace(-1, 1, 35), np.linspace(-1, 1, 29)
    target = (22, 16)
    wave = np.stack([steering_vectors_2d(2, 4, len(u), len(v), frequency_hz=f)[:, :, *target].ravel() for f in frequencies])
    feeds = np.repeat([[2], [3], [2], [3]], 8, axis=1)
    samples = np.array([wave * (response[:, np.arange(8), route - 2] @ [1, 0.2j]) * 1j**i for i, route in enumerate(feeds)])
    result = beamform_snapshots(samples, feeds, positions, frequencies, response, u, v, method=method)
    assert np.unravel_index(result.spectrum.argmax(), result.spectrum.shape) == target
    assert result.jones is None
    # A two-element mixed-feed snapshot is exactly fitted at every angle.
    feeds = np.array([[2, 3]])
    result = beamform_snapshots(samples[:1, :1, :2], feeds, positions[:2], frequencies[:1], response[:1, :2], u, v, method=method)
    assert result.spectrum is None


def test_mixed_feed_spatial_alias_is_resolved_by_a_second_switch_pattern():
    from espargos.beamforming import beamform_snapshots
    from espargos.constants import ANTENNA_SEPARATION

    f = 2410e6
    positions = np.indices((2, 4))[::-1].reshape(2, 8).T * ANTENNA_SEPARATION
    u, v = ((2 * np.arange(n) + 1) / n - 1 for n in (64, 32))
    response = np.broadcast_to(antenna_response([f])[:, None], (1, 8, 2, 2))
    grid = steering_vectors_2d(2, 4, len(u), len(v), frequency_hz=f, pixel_centers=True)
    wave = grid[:, :, 49, 24].ravel()
    feeds = np.array([[2, 3, 2, 3, 3, 2, 3, 2], [2, 3, 2, 2, 3, 2, 3, 2]])
    fields = np.stack([wave * (response[:, np.arange(8), route - 2] @ [0.7, 1j]) for route in feeds])
    for method in ("MUSIC", "MVDR"):
        first = beamform_snapshots(fields[:1], feeds[:1], positions, [f], response, u, v, method=method)
        # A checkerboard has a second bearing inside the disk, between grid cells.
        assert first.spectrum is not None and not len(first.directions)
        both = beamform_snapshots(fields, feeds, positions, [f], response, u, v, method=method)
        np.testing.assert_allclose(both.directions, [[u[49], v[24]]])


@pytest.mark.parametrize("method", ["MUSIC", "MVDR"])
def test_switched_coherent_paths_with_different_missing_antennas_per_band(method):
    from espargos.beamforming import beamform_snapshots
    from espargos.beamforming.estimator import _PacketScan
    from espargos.constants import ANTENNA_SEPARATION, SPEED_OF_LIGHT

    rng = np.random.default_rng(42)
    frequencies = np.array([2422e6, 2427e6, 2436e6])
    positions = np.indices((2, 4))[::-1].reshape(2, 8).T * ANTENNA_SEPARATION
    u, v = np.linspace(-0.9, 0.9, 45), np.linspace(-0.8, 0.8, 33)
    truth = np.array([[u[8], v[11]], [u[32], v[19]]])
    response = np.broadcast_to(antenna_response(frequencies)[:, None], (3, 8, 2, 2))
    feeds = rng.integers(2, 4, (96, 8))
    samples = np.zeros((len(feeds), len(frequencies), 8), complex)
    for direction, polarization in zip(truth, ([0.2j, 1], [0.6, 0.6j])):
        wave = np.exp(2j * np.pi * frequencies[:, None] * (positions @ direction) / SPEED_OF_LIGHT)
        samples += np.stack([wave * (response[:, np.arange(8), route - 2] @ polarization) for route in feeds])
    # The two paths add coherently. Across packets the source phase is arbitrary.
    samples *= np.exp(2j * np.pi * rng.random((len(feeds), len(frequencies), 1)))
    scan = _PacketScan(positions, frequencies, response, u, v, method=method)
    scan.estimate(samples, feeds)
    samples[:, np.arange(3), [0, 3, 7]] = np.nan
    result = scan.estimate(samples, feeds, return_polarization=False)
    assert result.jones is None
    np.testing.assert_allclose(result.directions, truth)
    # A late report revises an existing packet without changing the array's
    # shape or identity. A reused scan must agree with a fresh fit.
    samples[0, 0, 0] = 2j
    feeds[1, 0] = 1
    fresh = beamform_snapshots(samples, feeds, positions, frequencies, response, u, v, method=method)
    revised = scan.estimate(samples, feeds, return_polarization=False)
    np.testing.assert_allclose(revised.spectrum, fresh.spectrum, atol=1e-10)
    np.testing.assert_array_equal(revised.directions, fresh.directions)


def test_aperture_scan_tracks_the_selected_band_and_window():
    from espargos.beamforming import DirectionEstimator

    frequency = 2630e6
    scan = DirectionEstimator((2, 4), method="Bartlett", resolution=(31, 23))
    history = BeamformingHistory()
    assert scan.estimate(history).spectrum is None
    for i, target in enumerate(((8, 10), (21, 12))):
        grid = steering_vectors_2d(2, 4, 31, 23, frequency_hz=frequency, pixel_centers=True)
        iq = grid[:, :, *target].reshape(8, 1)
        estimate = SpatialMeasurement.from_iq(iq, frequency_hz=frequency, phase_reference_id=1)
        history.put(i, estimate)
        result = scan.estimate(history, count=1)
        assert np.unravel_index(result.spectrum.argmax(), result.spectrum.shape) == target
        np.testing.assert_allclose(result.spectrum, scan.estimate(estimate).spectrum)
    frequencies = [frequency, 2402e6]
    values = np.stack([steering_vectors_2d(2, 4, 31, 23, frequency_hz=f, pixel_centers=True)[:, :, *target].ravel() for f in frequencies])
    field = SpatialMeasurement(MeasurementAxes(range(8), frequencies, 1), channel_response=values)
    for band in (1, 0):
        spectrum = scan.estimate(field, band=band).spectrum
        assert spectrum[target] == pytest.approx(1)
        assert np.unravel_index(spectrum.argmax(), spectrum.shape) == target


def test_packet_scan_reuses_rotated_aperture_across_revisions_and_retuning():
    from espargos.array_geometry import ArrayGeometry
    from espargos.beamforming import DirectionEstimator
    from espargos.polarization import jones_response

    geometry = ArrayGeometry(["a", "b"], {0: {"top_left": [0, 0]}, 1: {"top_left": [0, 5], "rotation_deg": 90}})
    occupied = geometry.occupancy_mask
    scan = DirectionEstimator(geometry, resolution=(31, 23), source_count=1, spatial_smoothing=False)
    feeds = np.random.default_rng(42).integers(2, 4, occupied.sum())
    for frequency, target in ((2412e6, (10, 9)), (2412e6, (19, 13)), (2482e6, (17, 7))):
        grid = steering_vectors_2d(*occupied.shape, 31, 23, frequency_hz=frequency, pixel_centers=True)
        response = jones_response(geometry.orientations, [frequency])[occupied][:, 0]
        field = grid[:, :, *target][occupied] * (response[np.arange(len(feeds)), feeds - 2] @ [1, 0.4j])
        field[0] = np.nan
        # The second subcarrier lies beyond the measured antenna response.
        csi = np.stack((field, np.zeros_like(field)))
        result = scan.estimate_packets(csi, feeds=feeds, frequencies_hz=[frequency, 2490e6])
        assert np.unravel_index(result.spectrum.argmax(), result.spectrum.shape) == target
        window = scan.estimate_packets(csi[None], feeds=feeds[None], frequencies_hz=[frequency, 2490e6])
        np.testing.assert_allclose(window.spectrum, result.spectrum)
        measurement = SpatialMeasurement(MeasurementAxes(range(occupied.sum()), [frequency], 1), channel_response=field[None], feeds=feeds)
        np.testing.assert_array_equal(scan.estimate(measurement).directions, result.directions)
        u, v = scan.beamspace_axes
        np.testing.assert_allclose(result.directions, [[u[target[0]], v[target[1]]]])


def test_root_music_packet_window_resolves_two_arrivals_and_handles_missing_baselines():
    from espargos.beamforming import DirectionEstimator
    from espargos.constants import ANTENNA_SEPARATION, SPEED_OF_LIGHT

    rng = np.random.default_rng(2026)
    frequencies = np.linspace(2422e6, 2442e6, 53)
    rows, cols = np.indices((2, 4))
    directions = np.array([[-0.31, 0.22], [0.42, -0.29]])
    offsets = cols.ravel()[:, None] * directions[:, 0] + rows.ravel()[:, None] * directions[:, 1]
    manifold = np.exp(2j * np.pi * frequencies[:, None, None] * ANTENNA_SEPARATION / SPEED_OF_LIGHT * offsets)
    sources = rng.normal(size=(8, 53, 2)) + 1j * rng.normal(size=(8, 53, 2))
    samples = np.einsum("fak,pfk->pfa", manifold, sources)
    samples += 0.04 * (rng.normal(size=samples.shape) + 1j * rng.normal(size=samples.shape))
    samples[:, 26] = 0  # Unused center subcarrier
    feeds = np.full((8, 8), 2)
    estimator = DirectionEstimator((2, 4), method="Root-MUSIC")
    for result in (estimator.estimate_packets(samples, frequencies_hz=frequencies, feeds=feeds), estimator.estimate_packets(samples[0], frequencies_hz=frequencies, feeds=feeds[0])):
        assert result.spectrum is None
        np.testing.assert_allclose(result.directions[np.argsort(result.directions[:, 0])], directions, atol=0.035)
    samples[:, :, 4:] = np.nan  # Only one row remains.
    assert not len(estimator.estimate_packets(samples, frequencies_hz=frequencies, feeds=feeds).directions)


def test_root_music_uses_measured_orientation_on_opposite_panels():
    from espargos import DirectionEstimator
    from espargos.array_geometry import ArrayGeometry

    layout = ArrayGeometry(["a", "b"], {0: {"top_left": [1, 1]}, 1: {"top_left": [3, 1], "rotation_deg": 180}})
    scan = DirectionEstimator(layout, method="Root-MUSIC", source_count=1, spatial_smoothing=False)
    grid = steering_vectors_2d(4, 4, 31, 23, frequency_hz=2432e6, pixel_centers=True)
    wave = grid[:, :, 17, 8].copy()
    wave[2:] *= -1
    feeds = np.full((1, 16), 2)
    result = scan.estimate_packets(wave.reshape(1, 1, 16), feeds=feeds, frequencies_hz=[2432e6])
    # The simulation and display grids differ. The roots are continuous.
    np.testing.assert_allclose(result.directions, [[35 / 31 - 1, 17 / 23 - 1]], atol=1e-5)
    layout = ArrayGeometry(["a", "b"], {0: {"top_left": [0, 0]}, 1: {"top_left": [3, 0]}})
    with pytest.raises(ValueError, match="filled rectangle"):
        DirectionEstimator(layout, method="Root-MUSIC")


@pytest.mark.parametrize("spatial_smoothing", [True, False])
@pytest.mark.parametrize("source_count", [None, 1, 2])
def test_music_source_count_is_independent_of_spatial_smoothing(source_count, spatial_smoothing):
    from espargos import DirectionEstimate, DirectionEstimator

    frequency = 2.44e9
    steering = steering_vectors_2d(2, 4, 33, 25, frequency_hz=frequency, pixel_centers=True)
    arrivals = steering[:, :, [10, 23], [12, 12]].reshape(8, 2)
    rng = np.random.default_rng(42)
    signals = rng.normal(size=(2, 128)) + 1j * rng.normal(size=(2, 128))
    measurement = SpatialMeasurement.from_iq(arrivals @ signals, frequency_hz=frequency)
    estimator = DirectionEstimator((2, 4), resolution=(33, 25), source_count=source_count, spatial_smoothing=spatial_smoothing)
    result = estimator.estimate(measurement)
    assert isinstance(result, DirectionEstimate)
    assert len(result.directions) == (source_count or 2)


def test_averages_with_a_reference_packet_stay_comparable():
    """Two receivers without a common clock see every packet with unrelated phases. Averaged around the same packet, their relative phase is that of this packet."""
    from espargos.wifi.processing import coherent_average_csi

    rng = np.random.default_rng(4)
    fields = [rng.normal(size=(2, 5)) + 1j * rng.normal(size=(2, 5)) for _ in range(2)]
    phases = rng.uniform(-np.pi, np.pi, (2, 12))
    packets = [np.exp(1j * phase)[:, None, None] * field + 0.01 * (rng.normal(size=(12, 2, 5)) + 1j * rng.normal(size=(12, 2, 5))) for field, phase in zip(fields, phases)]
    for reference in (0, 7, -1):
        averages = [coherent_average_csi(group, reference=reference) for group in packets]
        for average, field, phase in zip(averages, fields, phases):
            np.testing.assert_allclose(average, np.exp(1j * phase[reference]) * field, atol=0.02)
    with pytest.raises(ValueError, match="no data"):
        coherent_average_csi(np.stack([fields[0], 0 * fields[0]]), reference=1)


def test_removed_timing_can_be_restored():
    from espargos.wifi.processing import apply_phase_slope, remove_mean_sto

    rng = np.random.default_rng(5)
    flat = np.exp(1j * rng.uniform(-np.pi, np.pi, (3, 4, 1))) * np.ones((3, 4, 53))
    original = flat.copy()
    apply_phase_slope(original, [0.2, -0.1, 0.05])
    shifted = original.copy()
    slopes = remove_mean_sto(shifted)
    np.testing.assert_allclose(slopes, [0.2, -0.1, 0.05], atol=1e-12)
    np.testing.assert_allclose(shifted, flat, atol=1e-12)
    apply_phase_slope(shifted, slopes)
    np.testing.assert_allclose(shifted, original, atol=1e-12)
