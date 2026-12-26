"""Transmit beamformers and the array math they share with direction finding."""

import numpy as np
import pytest

from espargos.algorithms.beamforming import array_pattern, bartlett_fft_2d, chebyshev_window, mvdr_weights, steering_vector, steering_vectors_2d, taper_window
from espargos.beamforming import DirectionEstimator, SpatialMeasurement, MeasurementAxes
from espargos.constants import ANTENNA_SEPARATION
from espargos.steering import MVDR, Bartlett, Beamspace, Weights, check_steering

FREQUENCY = 2.45e9
POSITIONS = np.array([[c * ANTENNA_SEPARATION, r * ANTENNA_SEPARATION] for r in range(2) for c in range(8)])
TARGET = Beamspace.from_angles(azimuth_deg=20)
NULL = Beamspace.from_angles(azimuth_deg=-35)


def gain_db(weights, direction):
    return 10 * np.log10(array_pattern(weights, POSITIONS, FREQUENCY, direction.u, direction.v))


def test_bartlett_adds_up_in_phase_at_full_amplitude():
    weights = Bartlett(TARGET).weights(POSITIONS, FREQUENCY)
    np.testing.assert_allclose(abs(weights), 1)
    assert gain_db(weights, TARGET) == pytest.approx(0, abs=1e-9)


def test_mvdr_without_nulls_equals_bartlett():
    np.testing.assert_allclose(MVDR(TARGET).weights(POSITIONS, FREQUENCY), Bartlett(TARGET).weights(POSITIONS, FREQUENCY))
    np.testing.assert_allclose(MVDR(TARGET, nulls=[TARGET]).weights(POSITIONS, FREQUENCY), Bartlett(TARGET).weights(POSITIONS, FREQUENCY))


def test_mvdr_places_a_null_and_keeps_the_target():
    weights = MVDR(TARGET, nulls=[NULL]).weights(POSITIONS, FREQUENCY)
    assert abs(weights).max() == pytest.approx(1)
    assert gain_db(weights, NULL) < -50
    assert gain_db(weights, TARGET) > -1.5
    assert gain_db(Bartlett(TARGET).weights(POSITIONS, FREQUENCY), NULL) > -30


def test_mvdr_nulls_the_other_beams():
    weights = MVDR(TARGET, nulls="other_beams").weights(POSITIONS, FREQUENCY, other_targets=[NULL])
    assert gain_db(weights, NULL) < -50
    ignored = MVDR(TARGET, nulls=[]).weights(POSITIONS, FREQUENCY, other_targets=[NULL])
    np.testing.assert_allclose(ignored, Bartlett(TARGET).weights(POSITIONS, FREQUENCY))


def test_mvdr_suppresses_what_a_receive_covariance_heard():
    # A wave from NULL arrives with the conjugate of the transmit weights towards it.
    received = steering_vector(POSITIONS, FREQUENCY, NULL.u, NULL.v).conj()
    covariance = np.outer(received, received.conj()) + 1e-3 * np.eye(len(POSITIONS))
    weights = MVDR(TARGET, covariance=covariance).weights(POSITIONS, FREQUENCY)
    assert gain_db(weights, NULL) < -40
    assert gain_db(weights, TARGET) > -1.5
    with pytest.raises(ValueError, match="one row and column"):
        MVDR(TARGET, covariance=np.eye(3)).weights(POSITIONS, FREQUENCY)


def test_weaker_nulls_approach_bartlett():
    bartlett = Bartlett(TARGET).weights(POSITIONS, FREQUENCY)
    errors = [abs(MVDR(TARGET, nulls=[NULL], loading=loading).weights(POSITIONS, FREQUENCY) - bartlett).max() for loading in (0.01, 1, 100, 1e4)]
    assert errors == sorted(errors, reverse=True) and errors[-1] < 1e-2


@pytest.mark.filterwarnings("ignore:This window is not suitable for spectral analysis")  # below 45 dB
def test_chebyshev_window_matches_scipy():
    windows = pytest.importorskip("scipy.signal.windows")
    for count in (2, 3, 4, 5, 8, 9, 16):
        np.testing.assert_allclose(chebyshev_window(count, 30), windows.chebwin(count, 30), atol=1e-12)


def test_taper_lowers_the_sidelobes():
    row = POSITIONS[:8]
    u = np.linspace(-1, 1, 2001)
    plain = array_pattern(Bartlett(Beamspace.from_coordinates(0, 0)).weights(row, FREQUENCY), row, FREQUENCY, u, 0)
    tapered = array_pattern(Bartlett(Beamspace.from_coordinates(0, 0), taper="chebyshev", sidelobe_db=30).weights(row, FREQUENCY), row, FREQUENCY, u, 0)

    def sidelobe_db(pattern):
        centre = len(u) // 2
        edge = centre + np.argmax(np.diff(pattern[centre:]) > 0)
        return 10 * np.log10(pattern[edge:].max() / pattern.max())

    assert sidelobe_db(plain) == pytest.approx(-12.8, abs=0.3)
    assert sidelobe_db(tapered) == pytest.approx(-30, abs=0.3)


def test_taper_window_follows_the_grid():
    window = taper_window(POSITIONS, "hamming")
    np.testing.assert_allclose(window[:8], np.hamming(8) / np.hamming(8).max())
    np.testing.assert_allclose(window[8:], window[:8])
    np.testing.assert_allclose(taper_window(POSITIONS, None), 1)
    with pytest.raises(ValueError, match="regular grid"):
        taper_window(np.array([[0, 0], [1, 0], [2.5, 0]]), "hamming")
    with pytest.raises(ValueError):
        taper_window(POSITIONS, "kaiser")


def test_steering_arguments_are_validated():
    with pytest.raises(TypeError, match="Wrap it in a beamformer"):
        check_steering(TARGET)
    with pytest.raises(TypeError):
        Bartlett((0, 0))
    with pytest.raises(ValueError):
        Bartlett(TARGET, taper="kaiser")
    with pytest.raises(TypeError):
        MVDR(TARGET, nulls=[(0, 0)])
    with pytest.raises(ValueError):
        MVDR(TARGET, loading=0)
    check_steering(None)
    check_steering(Weights({}))
    check_steering(MVDR(TARGET))
    with pytest.raises(TypeError):
        check_steering(None, optional=False)


def test_mvdr_weights_have_unit_response():
    rng = np.random.default_rng(1)
    x = rng.normal(size=(6, 40)) + 1j * rng.normal(size=(6, 40))
    a = np.exp(1j * rng.uniform(0, 6, 6))
    w = mvdr_weights(x @ x.conj().T / 40, a)
    assert a.conj() @ w == pytest.approx(1)
    np.testing.assert_allclose(mvdr_weights(np.zeros((6, 6)), a), a / 6)


def _plane_wave(u, v, rows=2, columns=8):
    r, c = np.indices((rows, columns))
    k = 2 * np.pi * ANTENNA_SEPARATION * FREQUENCY / 299792458
    return np.exp(1j * k * (c * u + r * v)).ravel()


def test_receive_taper_lowers_sidelobes_of_the_bartlett_spectrum():
    x = _plane_wave(0.1, 0)
    measurement = SpatialMeasurement.from_samples(MeasurementAxes(range(16), [FREQUENCY], phase_reference_id=None), x.reshape(1, 16, 1))
    spectra = {}
    for taper in (None, "chebyshev"):
        estimator = DirectionEstimator((2, 8), method="Bartlett", resolution=(256, 4), taper=taper, sidelobe_db=30)
        cut = estimator.estimate(measurement, return_polarization=False).spectrum[:, 2]
        peak = cut.argmax()
        assert estimator.beamspace_axes[0][peak] == pytest.approx(0.1, abs=0.01)
        edge = peak + np.argmax(np.diff(cut[peak:]) > 0)
        spectra[taper] = cut.max(), 10 * np.log10(cut[edge:].max() / cut.max())
    assert spectra[None][1] > -14
    assert spectra["chebyshev"][1] < -27
    assert spectra["chebyshev"][0] == pytest.approx(spectra[None][0], rel=1e-3)
    with pytest.raises(ValueError, match="Bartlett"):
        DirectionEstimator((2, 8), method="MUSIC", taper="hamming")


def test_fft_bartlett_taper_matches_the_tapered_steering_grid():
    x = _plane_wave(-0.3, 0.2, 2, 4)
    covariance = np.outer(x, x.conj())
    grid = steering_vectors_2d(2, 4, 32, 16, frequency_hz=FREQUENCY, pixel_centers=True, taper="hamming").reshape(8, 32, 16)
    direct = abs(np.einsum("auv,a->uv", grid.conj(), x)) ** 2
    fft = bartlett_fft_2d(covariance, 2, 4, 32, 16, frequency_hz=FREQUENCY, taper="hamming")
    assert np.unravel_index(fft.argmax(), fft.shape) == np.unravel_index(direct.argmax(), direct.shape)
    assert fft.max() == pytest.approx(direct.max(), rel=0.05)


# Near-field targets and several apertures


def test_distant_point_matches_its_direction():
    from espargos.algorithms.beamforming import focus_vector

    u, v = 0.3, -0.2
    w = np.sqrt(1 - u**2 - v**2)
    far = focus_vector(POSITIONS, FREQUENCY, 1e6 * np.array([u, v, w]))
    np.testing.assert_allclose(far, steering_vector(POSITIONS, FREQUENCY, u, v), atol=1e-4)
    grid = focus_vector(POSITIONS, FREQUENCY, np.zeros((5, 4, 3)) + [0.0, 0.0, 1.0])
    assert grid.shape == (16, 5, 4)


def test_bartlett_focuses_on_a_point():
    from espargos.constants import SPEED_OF_LIGHT
    from espargos.steering import Point

    point = Point.in_aperture(0.1, 0.05, 0.4)
    weights = Bartlett(point).weights(POSITIONS, FREQUENCY)
    distance = np.linalg.norm(point.coordinates - np.column_stack((POSITIONS, np.zeros(16))), axis=1)
    arrival = weights * np.exp(-2j * np.pi * FREQUENCY * distance / SPEED_OF_LIGHT)
    np.testing.assert_allclose(arrival, arrival[0], atol=1e-9)
    far = Bartlett(Beamspace.from_coordinates(*(point.coordinates[:2] / np.linalg.norm(point.coordinates)))).weights(POSITIONS, FREQUENCY)
    misaligned = far * np.exp(-2j * np.pi * FREQUENCY * distance / SPEED_OF_LIGHT)
    assert abs(misaligned.sum()) < 0.97 * abs(arrival.sum())
    nulled = MVDR(point, nulls=[Point.in_aperture(-0.2, 0, 0.4), NULL]).weights(POSITIONS, FREQUENCY)
    other = np.linalg.norm(np.array([-0.2, 0, 0.4]) - np.column_stack((POSITIONS, np.zeros(16))), axis=1)
    assert abs((nulled * np.exp(-2j * np.pi * FREQUENCY * other / SPEED_OF_LIGHT)).sum()) < 1e-2
    with pytest.raises(ValueError, match="in front"):
        Point.in_aperture(0, 0, 0)
    with pytest.raises(TypeError):
        Point()
    with pytest.raises(TypeError, match="Wrap it in a beamformer"):
        check_steering(point)


def _layout(poses=True):
    from types import SimpleNamespace
    from espargos import Pool
    from espargos.iq.tx.transmitter import _sensor_layout

    apertures = {"a": {"boards": {"left": {"top_left": [0, 0]}}}, "b": {"boards": {"right": {"top_left": [0, 0]}}}}
    if poses:
        apertures["a"]["pose"] = {"position": [0, 0, 1], "column_direction": [1, 0, 0], "row_direction": [0, 0, -1]}
        apertures["b"]["pose"] = {"position": [2, 0.5, 1], "column_direction": [0, 1, 0], "row_direction": [0, 0, -1]}
    pool = Pool.from_config({"boards": {n: {"host": n} for n in ("left", "right")}, "clock_groups": [{"boards": ["left", "right"]}], "apertures": apertures})
    boards = [SimpleNamespace(host=h, revision=SimpleNamespace(sensor_index_to_row_col=lambda a: divmod(a, 4))) for h in pool.hosts]
    positions, ids, world = _sensor_layout(pool, boards)
    tx = SimpleNamespace(boards=boards, positions=positions, aperture_ids=ids, world_positions=world)
    return pool, SimpleNamespace(transmitter=tx)


def test_each_aperture_has_its_own_positions():
    from espargos.iq.tx.signals import TXSignals
    from espargos.steering import Point

    pool, signals = _layout()
    tx = signals.transmitter
    np.testing.assert_array_equal(tx.aperture_ids, [[0] * 8, [1] * 8])
    np.testing.assert_allclose(tx.positions[0], tx.positions[1])
    assert np.isfinite(tx.world_positions).all()
    left = TXSignals._array(signals, pool.apertures["a"].sensors)
    weights = Bartlett(TARGET).weights(left, FREQUENCY)
    np.testing.assert_allclose(weights, Bartlett(TARGET).weights(tx.positions[0], FREQUENCY))

    # The aperture frame and the world frame describe the same point.
    pose = pool.apertures["a"].geometry.pose
    centre = np.nanmean(pool.apertures["a"].geometry.world_positions().reshape(-1, 3), axis=0)
    local = Point.in_aperture(0.2, -0.1, 0.6)
    world = centre - local.x * pose.column_direction - local.y * pose.row_direction + local.z * pose.boresight
    a, b = Bartlett(local).weights(left, FREQUENCY), Bartlett(Point.in_world(*world)).weights(left, FREQUENCY)
    np.testing.assert_allclose(a * np.conj(b), (a * np.conj(b))[0], atol=1e-9)


def test_signal_across_apertures_needs_a_world_point():
    from espargos.constants import SPEED_OF_LIGHT
    from espargos.iq.tx.signals import TXSignals
    from espargos.steering import Point

    pool, signals = _layout()
    both = TXSignals._array(signals, pool.sensors)
    for steering in (Bartlett(TARGET), Bartlett(Point.in_aperture(0, 0, 1)), Bartlett(Point.in_world(1, 2, 1), taper="hamming")):
        with pytest.raises(ValueError, match="2 apertures"):
            steering.weights(both, FREQUENCY)
    point = Point.in_world(1.0, 2.0, 1.2)
    weights = Bartlett(point).weights(both, FREQUENCY)
    distance = np.linalg.norm(point.coordinates - signals.transmitter.world_positions.reshape(-1, 3), axis=1)
    arrival = weights * np.exp(-2j * np.pi * FREQUENCY * distance / SPEED_OF_LIGHT)
    np.testing.assert_allclose(arrival, arrival[0], atol=1e-9)

    pool, signals = _layout(poses=False)
    with pytest.raises(ValueError, match="requires a pose"):
        Bartlett(point).weights(TXSignals._array(signals, pool.sensors), FREQUENCY)
    one = TXSignals._array(signals, pool.apertures["b"].sensors)
    assert Bartlett(TARGET).weights(one, FREQUENCY).shape == (8,)
