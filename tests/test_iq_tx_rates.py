"""Physical frequency, delay and calibration units at different replay rates."""

from dataclasses import replace
import numpy as np
import pytest

from espargos.hardware.control_legacy import LegacyControllerResources
from espargos.calibration import Sensor, SensorCorrection, Calibration, CalibrationGroup, CalibrationState
from espargos.iq.tx.waveforms import CW, LFM
from espargos.algorithms.beamforming import steering_vector
from espargos.steering import Beamspace, Weights
from espargos.iq.calibration.pilots import pilots
from espargos.iq.calibration.monitor_fit import _coherent_period, estimate
from test_tx_signals import transmitter


@pytest.mark.parametrize("rate", [80_000_000, 40_000_000, 32_000_000, 16_000_000])
def test_waveform_frequency_and_time_units(rate):
    z = CW(1.25e6).synthesize(1024, sample_rate_hz=rate)
    assert np.argmax(abs(np.fft.fft(z))) == round(1.25e6 * 1024 / rate)
    chirp = LFM(-5e6, 5e6, duration_s=1e-6, delay_s=0.5e-6)
    recipe = chirp.recipe(1024, sample_rate_hz=rate)
    assert recipe["chirp_samples"] == rate // 1_000_000
    assert recipe["offset_samples"] == rate // 2_000_000
    with pytest.raises(ValueError):
        CW(rate / 2 + 1).synthesize(sample_rate_hz=rate)
    direction = Beamspace.from_angles(30)
    phase = steering_vector(np.array([[0.06, 0]]), 2.437e9, direction.u, direction.v)[0]
    assert abs(phase - np.exp(-2j * np.pi * 2.437e9 * 0.03 / 299792458)) < 1e-12


def test_beam_compilation_uses_board_rate():
    tx = transmitter()
    tx.states[0]["sample_rate_hz"] = 40_000_000
    a = Sensor("board0", 2)
    tx.signals.add(waveform=LFM(-5e6, 5e6, duration_s=1e-6), sensors=[a], steering=Weights({a: 1}))
    plans = tx._apply_signals.call_args.args[0]
    recipe = plans[0][0][1][0][1]
    assert recipe["waveform"]["chirp_samples"] == 40
    assert set(recipe) == {"waveform", "real", "imag"}


def test_manual_delay_survives_weight_updates():
    tx = transmitter()
    a = Sensor("board0", 2)
    delays = {a: -1.5}
    beam = tx.signals.add(waveform=CW(), sensors=[a], delay_samples=delays)
    delays.clear()
    beam.steering = Weights({a: 1j})
    plans = tx._apply_signals.call_args.args[0]
    record = plans[0][0][1][0][1]
    assert record["delay_samples"] == [0, 0, -1.5, 0, 0, 0, 0, 0]
    with pytest.raises(ValueError):
        beam.delay_samples = {a: float("nan")}
    assert beam.delay_samples[a] == -1.5


@pytest.mark.parametrize("ratio", [1, 2, 2.5, 4, 5])
def test_oversampled_monitor_uses_main_band_without_aliasing(ratio):
    n = 256
    model = pilots(n)
    size = int(n * ratio)
    bins = np.arange(-n // 2, n // 2)
    spectrum = np.zeros(size, complex)
    for a, (_, reference, _) in enumerate(model):
        phase = a * 0.27 - 2 * np.pi * bins * (31.7 + a * 0.21) / n
        spectrum[bins % size] += 0.12 * reference[bins % n] * np.exp(1j * phase) * ratio
    # Deliberate replay images: naive decimation would fold these into pilots.
    if ratio > 1:
        spectrum[(bins + n) % size] += 0.15 * model[0][1][bins % n] * np.exp(1j * 0.7)
    samples = np.fft.ifft(spectrum)
    phase, delay = estimate(np.tile(samples, 3), model, ratio)
    np.testing.assert_allclose(phase, np.arange(8) * 0.27, atol=0.02)
    np.testing.assert_allclose(delay, np.arange(8) * 0.21, atol=0.01)


def test_coherent_pilot_average_preserves_relative_antenna_phase_and_delay():
    rng = np.random.default_rng(517)
    n, ratio = 256, 5
    models = pilots(n)
    spectrum = np.zeros(n * ratio, complex)
    delays = np.arange(8) * 0.1
    # Positive and negative pilots in slot two distinguish this offset from
    # the shorter alias obtained from adjacent eight-bin spacings alone.
    delays[2] = 19.72
    for a, (k, model, _) in enumerate(models):
        rotation = a * 0.2 - 2 * np.pi * k * (22 + delays[a]) / n
        spectrum[k % len(spectrum)] = 0.04 * ratio * model[k % n] * np.exp(1j * rotation)
    period = np.fft.ifft(spectrum)
    captures = []
    for _ in range(12):
        signal = np.roll(period, rng.integers(len(period))) * np.exp(1j * rng.uniform(-np.pi, np.pi))
        signal = np.tile(signal, 3)
        captures.append(signal + 4 * (rng.normal(size=signal.size) + 1j * rng.normal(size=signal.size)))
    captures[0][0] = 511
    phase, delay = estimate(_coherent_period(captures, models, ratio), models, ratio)
    np.testing.assert_allclose(phase, np.arange(8) * 0.2, atol=0.03)
    np.testing.assert_allclose(delay, delays, atol=0.03)


def test_half_rate_calibration_requires_measurement_after_restart():
    state = CalibrationState(Sensor("board", 0), "iq_tx", 2.437e9, 40e6, 1, 1000, (("samples", 1024),))
    cal = Calibration((CalibrationGroup((SensorCorrection(state, 0.4, 0),)),))
    # Even a whole-period restart cannot resolve the half-rate start ambiguity.
    moved = replace(state, epoch=26600)
    assert not cal.retime_to_sample_origins([moved]).groups
    assert cal.retime_to_sample_origins([state]).correction(state).phase_rad == 0.4


def test_tx_state_rejects_a_rate_change_in_progress():
    sensor = dict(antid=0, applied_mode="iq_tx", enabled=True, origin_ns=1000, frequency_hz=2.437e9, samples=1024, boot_id=1, sample_rate_hz=40e6, applied_sample_rate_hz=80e6)
    with pytest.raises(ValueError, match="still changing"):
        CalibrationState.from_tx_status("board", sensor)
    sensor["applied_sample_rate_hz"] = 40e6
    assert CalibrationState.from_tx_status("board", sensor).sample_rate_hz == 40e6


def test_rate_only_configuration_has_no_empty_transmitter_list(monkeypatch):
    from types import SimpleNamespace
    from espargos import get_mode
    from espargos.iq import mode as iq_mode

    writes = []
    monkeypatch.setattr(iq_mode, "_rpc", lambda *args: (writes.append(args), {"sample_rate_hz": 80_000_000, "sensors": [{"sample_rate_hz": 80_000_000}] * 8})[1])
    ctx = SimpleNamespace(board=SimpleNamespace(host="board", api_version=(5, 0)), sensors=list(range(8)), before=["iq_tx"] * 8, modes=["iq_tx"] * 8, shared={})
    update = get_mode("iq_tx").plan(ctx, {"sample_rate_hz": 40_000_000})
    update.before_modes()
    assert writes[-1][2] == {"sample_rate_hz": 40_000_000, "muted": True}
    assert len(update.invalidated) == 8
    same = get_mode("iq_tx").plan(ctx, {"sample_rate_hz": 80_000_000})
    assert not same.invalidated
    ctx.sensors = [0, 1]
    with pytest.raises(ValueError, match="every IQ TX"):
        get_mode("iq_tx").plan(ctx, {"sample_rate_hz": 40_000_000})
    ctx.modes = ["iq_tx"] * 2 + ["iq_rx"] * 6
    assert len(get_mode("iq_tx").plan(ctx, {"sample_rate_hz": 40_000_000}).invalidated) == 2
    with pytest.raises(ValueError, match="Unsupported"):
        get_mode("iq_tx").plan(ctx, {"sample_rate_hz": 20_000_000})


def test_explicit_rate_on_a_mixed_version_pool():
    from unittest.mock import Mock
    from espargos.board import EspargosAPIVersionError
    from espargos.iq.tx.transmitter import IQTransmitter

    tx = transmitter()
    new, early, stable = (Mock(api_version=v) for v in ((5, 0), (5, 0), (4, 4)))
    tx.boards = [new, early, stable]
    tx.states = [{"sample_rate_hz": 80_000_000, "sensors": [row] * 8} for row in ({"sample_rate_hz": 80_000_000}, {}, {})]
    tx._stream = None
    tx.read = Mock()
    tx._parallel = lambda fn, boards: [fn(i, b) for i, b in enumerate(tx.boards) if b in boards]
    for board in tx.boards:
        board.api = LegacyControllerResources(board.control, api_major=board.api_version[0])
        board.control.post_json.return_value = "ok"

    with pytest.raises(EspargosAPIVersionError):
        IQTransmitter.settings(tx, {"sample_rate_hz": 16_000_000})
    for board in tx.boards:
        board.control.post_json.assert_not_called()
    IQTransmitter.settings(tx, {"sample_rate_hz": 80_000_000})
    stable.control.post_json.assert_not_called()
    early.control.post_json.assert_not_called()
    new.control.post_json.assert_called_once_with("set_iq_tx", {"sample_rate_hz": 80_000_000})
    IQTransmitter.settings(tx, {"sample_rate_hz": 80_000_000, "muted": True})
    stable.control.post_json.assert_called_once_with("set_iq_tx", {"muted": True})


def test_streamed_playback_clock_and_steering_credit():
    import struct
    import zlib
    from types import SimpleNamespace
    from espargos.iq.tx.control import TXStatus

    class Board:
        def subscribe_sensor_messages(self, *args):
            return 1

        def unsubscribe_sensor_messages(self, subscription):
            pass

    board = Board()
    status = TXStatus([board])

    def publish(seq, fields, mode=None):
        frame = struct.pack("<4I", 0x32535453, 0, 19, seq)
        if mode is not None:
            fields = [(1, [mode]), *fields]
        for tag, words in fields:
            frame += struct.pack("<HH", tag, 4 * len(words)) + struct.pack(f"<{len(words)}I", *words)
        frame += struct.pack("<I", zlib.crc32(frame))
        status.receive_status(board, SimpleNamespace(payload=frame, sensor_index=0))

    publish(1, [(42, [1234, 20, 3, 239, 55])], mode=2)
    publish(2, [(40, [123, 1]), (41, [40_000_000, 77])])
    publish(3, [(37, [321, 0])])
    parsed = status.status[board][0]
    assert parsed["sample_rate_hz"] == 40_000_000
    assert parsed["origin_ns"] == 123 + (1 << 32)
    assert parsed["steer_received"] == 20 and parsed["steer_free"] == 239
    assert parsed["sample_position"] == 321
    publish(4, [], mode=1)
    publish(5, [(41, [40_000_000])], mode=2)
    assert "steer_received" not in status.status[board][0]
    status.close()


def test_half_rate_reciprocity_is_rejected_before_hardware_changes():
    from types import SimpleNamespace
    from espargos.iq.calibration import reciprocity

    calls = []
    board = SimpleNamespace(iq=SimpleNamespace(get_config=lambda: {}), sensor_modes=lambda: ("iq_tx",) * 8)
    pool = SimpleNamespace(_calibrating=False, boards=[board])
    scope = SimpleNamespace(pairs=[(0, 0), (0, 1)])

    def get_json(path):
        calls.append(path)
        return {"sensors": [{"sample_rate_hz": 40_000_000}] * 8}

    board.control = SimpleNamespace(get_json=get_json)
    board.api = LegacyControllerResources(board.control)
    with pytest.raises(ValueError, match="IQMonitor"):
        reciprocity.calibrate(pool, scope=scope)
    assert calls == ["get_iq_tx"]


def test_beamspace_coordinates_and_angles_steer_to_the_same_direction():
    for azimuth, elevation in [(0, 0), (50, -20), (-90, 0), (0, 90)]:
        az, el = np.deg2rad([azimuth, elevation])
        direction = Beamspace.from_coordinates(np.sin(az) * np.cos(el), np.sin(el))
        angles = Beamspace.from_angles(azimuth, elevation)
        np.testing.assert_allclose((direction.u, direction.v), (angles.u, angles.v), atol=1e-12)
    with pytest.raises(ValueError):
        Beamspace.from_coordinates(0.8, 0.8)


def test_beamspace_requires_an_explicit_coordinate_system():
    with pytest.raises(TypeError):
        Beamspace()
    with pytest.raises(TypeError):
        Beamspace(0, 0)
    with pytest.raises(ValueError):
        Beamspace.from_angles(azimuth_deg=91)
    with pytest.raises(ValueError):
        Beamspace.from_coordinates(float("nan"), 0)
    assert Beamspace.from_angles(27, 90) == Beamspace.from_coordinates(0, 1)
    assert Beamspace.from_angles(0, -90).v == -1
