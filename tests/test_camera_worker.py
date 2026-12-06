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
    args = (samples, np.ones((8, 1, 256), np.complex64), (np.hanning(256) / np.hanning(256).sum()).astype(np.float32), (2, 4), 299792458 / (2 * 0.06), 80e6, ("signal",), config["beamformer"], {**config["visualization"], "waterfall": True}, 1.0)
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


def test_burst_and_trigger_backlogs_include_quiet_rows_and_evict_whole_events():
    from unittest.mock import patch

    worker = CaptureProcessor()
    config = EspargosIQCamera.DEFAULT_CONFIG
    beamformer = {**config["beamformer"], "reject_dc": False}
    window = np.ones(16) / 16

    def process(key, event, amplitudes, count=2):
        samples = np.broadcast_to(np.asarray(amplitudes)[None, :, None], (8, len(amplitudes), 16))
        with patch("demos.iq.camera.worker.render_bands", return_value=(None, None)) as render:
            worker.process(samples, 1, window, (2, 4), 2.45e9, 16e6, ("rx",), beamformer, config["visualization"], 1.0, key, event, count)
        bands, matrices, segments = render.call_args.args[:3]
        matrix = next(m for (first, stop), m in zip(bands, matrices) if first <= 8 < stop)
        np.testing.assert_allclose(matrix, matrix[0, 0])
        return segments, matrix[0, 0].real

    assert process("interval", 0, [0.125]) == (1, 1 / 64)
    assert process("interval", 0, [1]) == (2, 1 + 1 / 64)
    assert process("interval", 32, [0.5]) == (3, 1.25 + 1 / 64)
    assert process("interval", 64, [0]) == (2, 0.25)
    assert process("interval", 96, [2], count=1) == (1, 4)
    assert process("interval", 128, [1], count=5) == (6, 6.25 + 1 / 64)
    # A late chunk contributes only when its burst belongs to the selected window.
    assert process("interval", 0, [8], count=2) == (2, 5)
    assert process("signal", 1, [1, 0.5, 0], count=1) == (3, 1.25)
    assert process("signal", 2, [0.25]) == (4, 1.3125)
    assert process("signal", None, [0, 1], count=1) == (2, 1)
    assert process("signal", 3, [0], count=3) == (5, 1.3125)  # Preview was never cached.
    for event in range(101):
        process("accumulate", event, [1 if event == 0 else 0], count=1)
    assert process("accumulate", 101, [0], count=100) == (100, 0)
    assert len(worker.backlog.events) == 100


def test_wideband_signal_keeps_directions_that_differ_across_frequency():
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
    # The emission meets this bandwidth requirement only as a whole.
    beamformer = {**config["beamformer"], "min_bandwidth_mhz": 10, "reject_dc": False}
    for event in range(2):
        result = processor.process(samples, 1, np.ones(256), (2, 4), center, 48e6, ("fixed",), beamformer, config["visualization"], event, event_id=event, event_count=2)
    image = result["image"]
    assert image is not None
    for u, v in directions:
        x, y = ((np.array([u, v]) + 1) * np.array(image.shape) / 2).astype(int)
        assert image[x, y] > 0.8 * image.max()


def test_stream_frames_keep_fft_rows_separate_across_gaps_and_epochs():
    from types import SimpleNamespace
    from demos.iq.camera.main import StreamFrames

    frames = StreamFrames()

    def add(i, epoch=1):
        block = SimpleNamespace(first_sample=i * 128, sample_rate_hz=16000, iq=np.full((1, 2, 4, 128), i))
        return frames.add(block, epoch)

    for i in (0, 3, 1):
        assert add(i) is None
    frame = add(4)  # The first frame lacked block 2.
    np.testing.assert_array_equal(frame.iq[0, 0, 0].reshape(-1, 128)[:, 0], [0, 1, 3])
    assert add(2) is None
    assert add(5) is None
    for i in (0, 1, 2):
        assert add(i, epoch=2) is None
    complete = add(3, epoch=2)
    assert complete.block.first_sample == 0
    np.testing.assert_array_equal(complete.iq[0, 0, 0].reshape(-1, 128)[:, 0], [0, 1, 2, 3])


def test_stream_resolves_weak_plane_wave_above_unequal_receiver_noise():
    from espargos.constants import ANTENNA_SEPARATION, SPEED_OF_LIGHT

    rng = np.random.default_rng(576)
    rows, cols = np.indices((2, 4))
    direction = (0.25, -0.375)
    steering = np.exp(1j * np.pi * (cols.ravel() * direction[0] + rows.ravel() * direction[1]))
    center = SPEED_OF_LIGHT / (2 * ANTENNA_SEPARATION)
    bins = 128
    config = EspargosIQCamera.DEFAULT_CONFIG
    window = np.hanning(bins).astype(np.float32)
    window /= window.sum()

    def noise(shape):
        return (rng.normal(size=shape) + 1j * rng.normal(size=shape)).astype(np.complex64)

    independent = noise((8, 384, bins)) * np.linspace(0.7, 1.3, 8)[:, None, None]
    shared = 0.23 * steering[:, None, None] * noise((384, bins))
    for method in ("MUSIC", "Bartlett"):
        beamformer = dict(config["beamformer"], type=method)
        processor = CaptureProcessor()

        def image(iq):
            return processor.process(iq, 1, window, (2, 4), center, 100000, ("stream",), beamformer, config["visualization"], 0)["image"]

        assert image(independent) is None
        overlay = image(independent + shared)
        assert overlay is not None
        peak = (np.array(np.unravel_index(overlay.argmax(), overlay.shape)) + 0.5) * 2 / overlay.shape - 1
        np.testing.assert_allclose(peak, direction, atol=0.06)
