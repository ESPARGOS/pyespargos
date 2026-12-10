"""Delay estimation from frequency-domain channels."""

import numpy as np
import pytest

from espargos import DelayEstimate, DelayEstimator
from espargos.algorithms.delay_estimation import frequency_runs, path_powers, subband_covariance

FREQUENCIES = 2.437e9 + 312.5e3 * np.arange(-26, 27)
PATHS = np.array([30e-9, 55e-9])  # closer than the 60 ns resolution of this band


def channel(delays, looks=8, snr_db=30, seed=0, frequencies=FREQUENCIES, amplitudes=None):
    rng = np.random.default_rng(seed)
    gains = (rng.normal(size=(looks, len(delays))) + 1j * rng.normal(size=(looks, len(delays)))) / np.sqrt(2)
    if amplitudes is not None:
        gains = gains / np.abs(gains) * np.asarray(amplitudes)
    response = gains @ np.exp(-2j * np.pi * np.outer(delays, frequencies - frequencies[0]))
    noise = (rng.normal(size=response.shape) + 1j * rng.normal(size=response.shape)) / np.sqrt(2)
    return response + 10 ** (-snr_db / 20) * noise


@pytest.mark.parametrize("method", ["MUSIC", "Root-MUSIC"])
def test_resolves_paths_closer_than_the_bandwidth_allows(method):
    estimator = DelayEstimator(FREQUENCIES, method=method, resolution=2048, delay_range_s=(-100e-9, 300e-9))
    result = estimator.estimate(channel(PATHS, amplitudes=[1.0, 0.6]))
    np.testing.assert_allclose(result.delays, PATHS, atol=2e-9)
    np.testing.assert_allclose(result.strengths, [1.0, 0.36], rtol=0.15)
    bartlett = DelayEstimator(FREQUENCIES, method="Bartlett", resolution=2048, delay_range_s=(-100e-9, 300e-9))
    spectrum = bartlett.estimate(channel(PATHS, amplitudes=[1.0, 0.6])).spectrum
    peaks = np.count_nonzero((spectrum[1:-1] > spectrum[:-2]) & (spectrum[1:-1] > spectrum[2:]) & (spectrum[1:-1] > 0.3 * spectrum.max()))
    assert peaks == 1


def test_one_look_is_enough():
    estimator = DelayEstimator(FREQUENCIES, method="Root-MUSIC", source_count=2)
    result = estimator.estimate(channel(PATHS, looks=1)[0])
    np.testing.assert_allclose(np.sort(result.delays), PATHS, atol=5e-9)


def test_counts_the_paths():
    estimator = DelayEstimator(FREQUENCIES, method="Root-MUSIC")
    for delays in ([40e-9], [30e-9, 150e-9], [30e-9, 90e-9, 200e-9]):
        found = [len(estimator.estimate(channel(np.array(delays), seed=seed)).delays) for seed in range(10)]
        assert found.count(len(delays)) >= 9
    empty = estimator.estimate(np.zeros((4, len(FREQUENCIES))))
    assert isinstance(empty, DelayEstimate) and empty.spectrum is None and len(empty.delays) == 0


def test_spectra_peak_at_the_delay_and_keep_power_units():
    response = channel(np.array([80e-9]), snr_db=40, amplitudes=[2.0])
    for method in ("Bartlett", "MVDR"):
        estimator = DelayEstimator(FREQUENCIES, method=method, resolution=1000, delay_range_s=(0, 200e-9))
        spectrum = estimator.estimate(response).spectrum
        assert estimator.delay_axis[spectrum.argmax()] == pytest.approx(80e-9, abs=1e-9)
        assert spectrum.max() == pytest.approx(4.0, rel=0.1)
    music = DelayEstimator(FREQUENCIES, method="MUSIC", resolution=1000, delay_range_s=(0, 200e-9)).estimate(response)
    assert music.spectrum.max() == pytest.approx(1)


def test_taper_lowers_bartlett_sidelobes():
    response = channel(np.array([0.0]), looks=1, snr_db=80)

    def sidelobe_db(taper):
        estimator = DelayEstimator(FREQUENCIES, method="Bartlett", resolution=4096, taper=taper, sidelobe_db=40)
        spectrum = estimator.estimate(response).spectrum
        peak = spectrum.argmax()
        edge = peak + np.argmax(np.diff(spectrum[peak:]) > 0)
        return 10 * np.log10(spectrum[edge:].max() / spectrum.max())

    assert sidelobe_db(None) == pytest.approx(-13.3, abs=0.3)
    assert sidelobe_db("chebyshev") < -38
    with pytest.raises(ValueError, match="Bartlett"):
        DelayEstimator(FREQUENCIES, method="MUSIC", taper="hamming")


def test_gaps_in_the_frequency_axis_are_not_bridged():
    keep = np.r_[0:25, 28:53]
    spacing, runs = frequency_runs(FREQUENCIES[keep])
    assert spacing == pytest.approx(312.5e3) and [(r.start, r.stop) for r in runs] == [(0, 25), (25, 50)]
    estimator = DelayEstimator(FREQUENCIES[keep], method="Root-MUSIC", source_count=2)
    assert estimator.window == 15
    result = estimator.estimate(channel(PATHS)[:, keep])
    np.testing.assert_allclose(np.sort(result.delays), PATHS, atol=4e-9)
    covariance, count = subband_covariance(np.ones((3, 50)), runs, 15)
    assert count == 3 * 2 * 11 and covariance.shape == (15, 15)


def test_missing_values_are_skipped():
    response = channel(PATHS)
    response[2] = np.nan
    response[5, 10] = np.nan
    result = DelayEstimator(FREQUENCIES, method="Root-MUSIC", source_count=2).estimate(response)
    np.testing.assert_allclose(np.sort(result.delays), PATHS, atol=3e-9)
    assert len(DelayEstimator(FREQUENCIES).estimate(np.full((2, len(FREQUENCIES)), np.nan)).delays) == 0


def test_irregular_frequencies_use_the_looks_alone():
    rng = np.random.default_rng(3)
    tones = np.sort(2.402e9 + 2e6 * rng.choice(40, 12, replace=False))
    response = channel(np.array([40e-9]), looks=64, frequencies=tones)
    estimator = DelayEstimator(tones, method="MUSIC", source_count=1, resolution=400, delay_range_s=(0, 200e-9))
    assert estimator.window == 0
    assert estimator.estimate(response).delays[0] == pytest.approx(40e-9, abs=1e-9)
    with pytest.raises(ValueError, match="uniformly spaced"):
        DelayEstimator(tones, method="Root-MUSIC")


def test_any_spacing_and_default_range():
    frequencies = 78.125e3 * np.arange(-122, 123)
    estimator = DelayEstimator(frequencies, method="Root-MUSIC", window=64)
    result = estimator.estimate(channel(np.array([-120e-9, 400e-9]), frequencies=frequencies))
    np.testing.assert_allclose(np.sort(result.delays), [-120e-9, 400e-9], atol=2e-9)
    axis = DelayEstimator(frequencies, method="MVDR").delay_axis
    assert axis[0] == pytest.approx(-6.4e-6, rel=0.01) and axis[-1] == pytest.approx(6.4e-6, rel=0.01)


def test_arguments_are_validated():
    with pytest.raises(ValueError):
        DelayEstimator(FREQUENCIES, method="ESPRIT")
    with pytest.raises(ValueError):
        DelayEstimator(FREQUENCIES[::-1])
    with pytest.raises(ValueError, match="window"):
        DelayEstimator(FREQUENCIES, window=200)
    with pytest.raises(ValueError):
        DelayEstimator(FREQUENCIES, source_count=0)
    with pytest.raises(ValueError, match="one value per frequency"):
        DelayEstimator(FREQUENCIES).estimate(np.zeros((2, 10)))
    assert path_powers(np.ones((1, 5)), FREQUENCIES[:5], []).shape == (0,)
