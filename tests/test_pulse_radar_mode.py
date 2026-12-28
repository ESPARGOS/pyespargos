"""Synthetic reference and link measurements, and radar record admission."""

from unittest.mock import Mock, patch

import numpy as np
import pytest

from espargos import Sensor, get_mode
from espargos.iq.pulse_radar import FREQ, NFFT, complete_windows, phase_delay, reciprocal_corrections
from espargos.iq.rx.packet import IQAccumPacket


def test_reciprocal_phase_and_delay():
    rng = np.random.default_rng(42)
    rx, tx = rng.uniform(-2.8, 2.8, (2, 8, 2))
    rx -= rx[0]
    tx -= tx[0]
    path = rng.normal(size=(8, 8, NFFT)) + 1j * rng.normal(size=(8, 8, NFFT))
    path += path.transpose(1, 0, 2)
    phase, delay = (tx[:, None] + rx[None]).transpose(2, 0, 1)
    links = path * np.exp(1j * (phase[..., None] - 2 * np.pi * FREQ * delay[..., None]))
    recovered = reciprocal_corrections(links, rx)
    np.testing.assert_allclose(np.exp(1j * recovered[:, 0]), np.exp(1j * tx[:, 0]), atol=1e-6)
    np.testing.assert_allclose(recovered[:, 1], tx[:, 1], atol=1e-6)
    with pytest.raises(ValueError):
        phase_delay(np.zeros(NFFT))


def test_require_matching_complete_windows():
    rows = []
    for a in range(8):
        p = Mock(
            spec=IQAccumPacket,
            is_partial=False,
            deadline_aborted=False,
            accumulated_chunks=300,
            nominal_chunks=300,
            source_chunk_start=1800,
            config_generation=5,
            coverage_hash=1,
        )
        p.decode_iq.return_value = np.full(256, a)
        rows.append((a, p))
    assert complete_windows(rows).shape == (1, 8, 256)
    assert not len(complete_windows(rows[:-1]))
    with patch.object(p, "accumulated_chunks", 298), patch.object(p, "nominal_chunks", 298):
        assert not len(complete_windows(rows))
    for key, value in (
        ("coverage_hash", 3),
        ("is_partial", True),
        ("deadline_aborted", True),
        ("config_generation", 4),
        ("accumulated_chunks", 296),
    ):
        with patch.object(p, key, value):
            assert not len(complete_windows(rows))


def test_subset_and_cleanup():
    mode = get_mode("pulse_radar")
    board = Mock(host="a", transmit_authorized=True)
    board.applied_sensor_modes.return_value = ("pulse_radar",) * 8
    pool = Mock(boards=[board])
    pool.mode_state.return_value = {}
    with patch("espargos.iq.mode._rpc", return_value={"muted": True}) as rpc:
        mode.start_transmission(pool, [Sensor("a", 3)], amplitude=0.25)
        changes = rpc.call_args.args[2]
        assert not changes["muted"]
        assert [c["amplitude"] for c in changes["transmitters"]] == [0, 0, 0, 0.25, 0, 0, 0, 0]
        rpc.return_value = {"muted": False}
        mode.start_transmission(pool, [Sensor("a", 5)], amplitude=0.1)
        assert rpc.call_args.args[2]["transmitters"] == [{"antid": 5, "amplitude": 0.1}]
        mode.close(pool)
        rpc.assert_called_with(board, "iq/tx", {"muted": True})
        board.transmit_authorized = False
        with pytest.raises(PermissionError):
            mode.start_transmission(pool, [Sensor("a", 3)], amplitude=1)


def test_period_change_uses_interval_and_mutes_first():
    mode = get_mode("pulse_radar")
    ctx = Mock(sensors=tuple(range(8)), before=("pulse_radar",) * 8)
    ctx.board.transmit_authorized = True
    with patch("espargos.iq.mode._rpc", return_value={"period_chunks": 2, "shape": "linear"}) as rpc, patch(
        "espargos.iq.mode.IQRxMode.plan"
    ) as rx, patch("espargos.iq.mode._set_iq_config") as settings:
        update = mode.plan(ctx, {"period_chunks": 6, "trigger": {"mode": "accumulate", "interval_chunks": 1800}})
        assert rpc.call_count == 1
        assert rx.call_args.args[1]["trigger"]["vector_period_chunks"] == 6
        update.before_modes()
        assert rpc.call_args_list[1].args[2] == {"muted": True}
        settings.assert_called_once_with(ctx.board, {"trigger": {"mode": "interval"}})
        with pytest.raises(ValueError):
            mode.plan(ctx, {"period_chunks": 6, "trigger": {"mode": "accumulate", "interval_chunks": 1792}})


@pytest.mark.parametrize("phase, delay", [(11, 0), (0, 0.26), (np.nan, 0)])
def test_bad_calibration_prevents_scan(phase, delay):
    from espargos.iq.pulse_radar import PulseScan

    pool = Mock(boards=[Mock()])
    scan = PulseScan(pool, 2442000000)
    scan.calibrated = True
    residual = np.zeros((8, 2))
    residual[4] = np.radians(phase), delay
    with (
        patch.object(scan, "_reference"),
        patch.object(scan, "_links"),
        patch("espargos.iq.pulse_radar._rpc"),
        patch("espargos.iq.pulse_radar.reciprocal_corrections", side_effect=[np.zeros_like(residual), residual]),
    ):
        with pytest.raises(RuntimeError, match="Unreliable"):
            scan.calibrate()
        with pytest.raises(RuntimeError, match="Calibrate"):
            scan.measure(0)
    pool.start_transmission.assert_not_called()


def test_reference_removes_board_trace_delays_in_sensor_order():
    from espargos.iq.pulse_radar import PulseScan, RATE
    from espargos.revisions import EspargosOne

    board = Mock(revision=EspargosOne())
    scan = PulseScan(Mock(boards=[board]), 2442000000)
    captures = []
    for i in range(8):
        delay = board.revision.calib_trace_delays[board.revision.sensor_index_to_row_col(i)]
        # A common broadband pulse with only the PCB propagation delay.
        t = np.arange(256) - 145 - RATE * delay
        pulse = np.sinc(0.8 * t) * np.exp(-2j * np.pi * scan.frequency * delay)
        captures.append({k: pulse for k in range(4)})
    with (
        patch.object(scan, "_interval", return_value=captures),
        patch("espargos.iq.pulse_radar.control.set_all_receivers"),
        patch("espargos.iq.pulse_radar.control.set_reference"),
    ):
        phase, delay = scan._reference(15).T
    np.testing.assert_allclose(np.exp(1j * phase), 1, atol=1e-4)
    np.testing.assert_allclose(delay, 0, atol=1e-4)


def test_link_filter_preserves_echo_delay():
    from espargos.iq.pulse_radar import PulseScan

    scan = PulseScan(Mock(boards=[Mock()]), 2442000000)
    chirp = np.zeros(256, complex)
    chirp[13:30] = np.exp(0.2j * np.arange(17) ** 2)
    pulse = chirp.copy()
    pulse[:4] = pulse[30:39] = 50
    captures = {k: (-1) ** k * pulse for k in range(8)}
    with patch.object(scan, "_interval", return_value=[captures] * 8):
        pilot = scan._links()[0, 1]
    np.testing.assert_allclose(np.fft.ifft(pilot)[:256], chirp, atol=1e-12)
    echo = np.roll(chirp, 120)
    for size in (256, NFFT):
        compressed = np.fft.ifft(np.fft.fft(echo, size) * pilot[:: NFFT // size].conj())
        assert np.argmax(abs(compressed)) == 120


def test_link_error_stops_transmission():
    from espargos.iq.pulse_radar import PulseScan

    pool = Mock(boards=[Mock()])
    scan = PulseScan(pool, 2442000000)
    with patch.object(scan, "_interval", side_effect=TimeoutError):
        with pytest.raises(TimeoutError):
            scan._links()
    pool.select.return_value.start_transmission.assert_called_once_with(amplitude=0.05)
    assert pool.stop_transmission.call_count == 2  # Before selecting a single sensor and on failure.


def test_early_moving_echo_and_static_suppression():
    from espargos.iq.pulse_radar import PulseScan

    pool = Mock(boards=[Mock()])
    scan = PulseScan(pool, 2442000000)
    scan.calibrated = True
    scan.positions = np.array([(x * 0.06, y * 0.06) for x in range(4) for y in range(2)])
    scan.matched = np.ones(NFFT)
    scan.correction = np.ones((8, NFFT))
    windows = np.zeros((2, 8, 256), complex)
    windows[:, :, 20] = np.array([1, -1])[:, None]
    windows[:, :, 75] = 5
    with (
        patch.object(scan, "_capture"),
        patch("espargos.iq.pulse_radar._rpc"),
        patch("espargos.iq.pulse_radar.complete_windows", side_effect=lambda _: windows.copy()),
    ):
        static = scan.measure(0)
        moving = scan.measure(0, blank_samples=0, remove_static=True)
        with pytest.raises(ValueError):
            scan.measure(0, blank_samples=256)
    assert np.all(static.argmax(axis=1) == 75)
    assert np.all(moving.argmax(axis=1) == 20)
    np.testing.assert_allclose(moving[:, 20], 8**2)
    np.testing.assert_allclose(moving[:, 75], 0, atol=1e-12)
    assert pool.stop_transmission.call_count == 2
