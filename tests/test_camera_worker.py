"""The spawned worker accepts plain captures and returns only display data."""

from concurrent.futures import ProcessPoolExecutor
import multiprocessing
import numpy as np
from demos.iq.camera.worker import CaptureProcessor, process_capture
from demos.iq.camera.main import EspargosIQCamera
from demos.iq.camera.processing import peak_directions


def test_spawned_processor_matches_local_processor():
    rng = np.random.default_rng(37)
    r, c = np.indices((2, 4))
    wave = np.exp(1j * np.pi * (c.ravel() * 0.25 - r.ravel() * 0.15))
    tone = 20 * np.exp(2j * np.pi * 32 * np.arange(8 * 256) / 256)
    samples = (rng.normal(size=(8, 8 * 256)) + 1j * rng.normal(size=(8, 8 * 256)) + wave[:, None] * tone).astype(np.complex64).reshape(8, 8, 256)
    config = EspargosIQCamera.DEFAULT_CONFIG
    args = (samples, np.ones((8, 1, 256), np.complex64), (np.hanning(256) / np.hanning(256).sum()).astype(np.float32), (2, 4), 299792458 / (2 * 0.06), 80e6, ("test",), config["beamformer"], {**config["visualization"], "waterfall": True}, 1.0)
    expected = CaptureProcessor().process(*args)
    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as pool:
        actual = pool.submit(process_capture, *args).result(timeout=20)
        # A second request uses the same processor, with its noise history.
        again = pool.submit(process_capture, *args).result(timeout=20)
    for key in ["rows", "image", "noise"]:
        np.testing.assert_allclose(actual[key], expected[key])
    assert again["rows"].shape == (8, 256, 4)
    assert actual["strongest"] is not None
    np.testing.assert_allclose(peak_directions(actual["image"], actual["image"].max() * 0.5)[0], (0.25, -0.15), atol=0.02)


def test_burst_and_trigger_backlogs_combine_only_matching_bands():
    from unittest.mock import Mock, patch
    from demos.iq.camera.processing import locate

    worker = CaptureProcessor()
    worker.noise_key = ("rx",)
    worker.noise = Mock(power=np.ones(256), needs_update=lambda now: False)
    config = EspargosIQCamera.DEFAULT_CONFIG
    beamformer = {**config["beamformer"], "reject_dc": False, "type": "Bartlett"}
    visualization = {**config["visualization"], "waterfall": True}

    def process(key, event, bins, count=2):
        tone = 10 * np.exp(2j * np.pi * np.array(bins)[:, None] * np.arange(256) / 256)
        samples = np.broadcast_to(tone, (8, *tone.shape)).astype(np.complex64)
        with patch("demos.iq.camera.worker.locate", wraps=locate) as solve:
            result = worker.process(samples, 1, np.ones(256) / 256, (2, 4), 2.45e9, 80e6, ("rx",), beamformer, visualization, 1.0, key, event, count)
            assert result["rows"].shape == (len(bins), 256, 4)
            return sorted(call.kwargs["snapshots"] for call in solve.call_args_list)

    assert process("interval", 0, [8]) == []
    assert process("interval", 0, [8]) == [2]  # Two chunks of one burst.
    assert process("interval", 32, [8]) == [3]
    assert process("interval", 64, [8]) == [2]  # Both chunks of burst zero expire.
    assert process("signal", 1, [8, 8, 8]) == [3]
    assert process("signal", 2, [40, 40]) == [2, 3]
    assert process("signal", 3, [40, 40, 40]) == [5]
    assert process("signal", None, [8, 8], count=1) == [2]


def test_wideband_signal_keeps_directions_that_differ_across_frequency():
    from unittest.mock import Mock
    from espargos.constants import ANTENNA_SEPARATION, SPEED_OF_LIGHT

    config = EspargosIQCamera.DEFAULT_CONFIG
    # Four equal-power, orthogonal spatial channels. Combining them before
    # direction finding caps the strongest mode at 25%, below the 30% cutoff.
    directions = [(-0.5, 0), (0.5, 0), (0, -0.5), (0, 0.5)]
    rows, cols = np.indices((2, 4))
    center = SPEED_OF_LIGHT / (2 * ANTENNA_SEPARATION)
    spectra = np.zeros((8, 256), dtype=np.complex64)
    for i, (u, v) in enumerate(directions):
        steering = np.exp(1j * np.pi * (cols.ravel() * u + rows.ravel() * v))
        spectra[:, 64 + 16 * i : 80 + 16 * i] = 10 * steering[:, None]
    samples = np.fft.ifft(np.fft.ifftshift(spectra, axes=-1), axis=-1)[:, None, :]
    processor = CaptureProcessor()
    processor.noise_key = ("fixed",)
    processor.noise = Mock(power=np.ones(256), needs_update=lambda now: False)
    # The emission meets this bandwidth requirement only as a whole.
    beamformer = {**config["beamformer"], "min_bandwidth_mhz": 10, "reject_dc": False}
    for event in range(2):
        result = processor.process(samples, 1, np.ones(256), (2, 4), center, 48e6, ("fixed",), beamformer, config["visualization"], event, event_id=event, event_count=2)
    image = result["image"]
    assert image is not None
    for u, v in directions:
        x, y = ((np.array([u, v]) + 1) * np.array(image.shape) / 2).astype(int)
        assert image[x, y] > 0.8 * image.max()
