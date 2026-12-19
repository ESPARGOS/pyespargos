"""RF switch delays are independent of coherent calibration groups."""

from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from espargos import BlankingCalibration, Calibration, CalibrationError, CalibrationStore, IQBlanking, Sensor
from espargos.iq.calibration.blanking import _edges, _estimate

SENSOR = Sensor("panel", 2)
TIMING = BlankingCalibration(SENSOR, 40e6, 1000, 2200, 175e-9, 325e-9)


def test_timing_store(tmp_path):
    store = CalibrationStore()
    other = replace(TIMING, sensor=Sensor("panel", 3))
    store.publish(Calibration(blanking=(TIMING, other)))
    short = replace(TIMING, blank_ns=500)
    store.publish(Calibration(blanking=(short,)))
    assert store.blanking_timing(SENSOR) == short
    assert store.blanking_timing(SENSOR, blank_ns=1000) == TIMING
    with pytest.raises(KeyError):
        store.blanking_timing(SENSOR, sample_rate_hz=80e6)
    newer = replace(TIMING, isolate_delay_s=200e-9)
    store.publish(Calibration(blanking=(newer,)))
    assert store.select(sensors=[SENSOR], direction="tx").blanking == (short, newer)
    path = tmp_path / "timing.json"
    store.save(path)
    assert Calibration.load(path).blanking == (other, short, newer)
    assert store.snapshot.without([SENSOR], keep_blanking=True).blanking == store.blanking
    store.forget([SENSOR])
    assert store.blanking == (other,)
    store.forget()
    assert not store.blanking


def test_separate_delays_and_wrap():
    assert TIMING.schedule() == dict(offset_ns=3025, blank_ns=800, active_ns=2400)
    assert TIMING.schedule(antenna=False)["blank_ns"] == 850
    assert TIMING.schedule(blank_ns=1200, active_ns=2000, offset_ns=200) == dict(offset_ns=25, blank_ns=1000, active_ns=2200)
    with pytest.raises(ValueError, match="panel/2: Cannot schedule 100 ns blank"):
        TIMING.schedule(blank_ns=100)


@pytest.mark.parametrize("blank", [12, 64, 116])
def test_power_edges(blank):
    power = np.full(128, 1000.0)
    power[np.arange(7, blank + 14) % len(power)] = 10
    assert _edges(power, blank) == pytest.approx((6.5, 13.5))


@pytest.mark.parametrize("blank", [44, 468])
def test_edges_straddling_sample_zero(blank):
    power = np.full(512, 1000.0)
    power[np.arange(-2, blank + 6) % len(power)] = 10
    isolate, activate = _edges(power, blank)
    assert (isolate, activate) == pytest.approx((-2.5, 5.5))
    timing = BlankingCalibration(SENSOR, 40e6, blank * 25, (512 - blank) * 25, isolate / 40e6, activate / 40e6)
    assert timing.schedule(offset_ns=10)["blank_ns"] == (blank - 8) * 25 - 50


def test_reject_inconsistent_power_edges():
    power = np.full(512, 1000.0)
    power[10:120] = 10
    with pytest.raises(CalibrationError, match="inconsistent"):
        _edges(power, 44)


def test_switch_timing_rejects_bad_bursts_without_losing_sample_alignment():
    # The 160-sample switch period starts at a different phase in each chunk.
    frames = []
    for k in range(12):
        t = 256 * k + np.arange(256)
        x = 40 * ((t - 5) % 160 >= 64) * np.exp(2j * np.pi * t / 16 + 1j * k)
        if k in (0, 7):
            x += 150 * np.exp(2j * np.pi * t / 9)
        if k == 3:
            x[0] = 511
        frames.append([SimpleNamespace(source_chunk_index=k, decode_iq=lambda x=x: x)])
    assert _estimate(frames, 40e6, 160, 64) == pytest.approx((4.5, 4.5), abs=0.1)
    with pytest.raises(CalibrationError, match="clipped"):
        _estimate([frames[3]] * 8 + frames[8:], 40e6, 160, 64)


def test_no_contrast():
    with pytest.raises(CalibrationError):
        _edges(np.ones(256) * 200, 64)
    with pytest.raises(ValueError):
        IQBlanking(blank_ns=401, active_ns=800)


def test_complementary_schedules():
    procedure = IQBlanking(blank_ns=1100, active_ns=11700, inverted=[SENSOR])
    assert procedure._durations(SENSOR) == (11700, 1100)
    assert procedure._durations(Sensor("panel", 3)) == (1100, 11700)


def test_second_clock_failure_reports_first_group_timings(monkeypatch):
    from unittest.mock import Mock
    from clock_group_helpers import connected_pool
    from espargos import ClockGroup

    boards = [Mock(host=name, api_version=(6, 5)) for name in ("panel", "other")]
    for board in boards:
        board.sensor_modes.return_value = ("iq_rx",) * 8
        board.wifi_rx.get_config.return_value = {"calib-source": 0}
    pool = connected_pool(boards, [ClockGroup(b.host) for b in boards])
    monkeypatch.setattr(pool, "_refresh_endpoints", Mock())
    procedure = IQBlanking(blank_ns=1000, active_ns=2200)
    procedure.session = None
    procedure.run = Mock(side_effect=[Calibration(blanking=(TIMING,)), CalibrationError("Missing tone")])
    other = Sensor("other", 2)
    with pytest.raises(CalibrationError) as caught:
        pool.select(sensors=[SENSOR, other]).calibrate(procedure)
    assert caught.value.partial.blanking == (TIMING,)
    assert caught.value.failed == (other,)


def test_mixed_sample_rates_fail_before_switch_measurement(monkeypatch):
    from unittest.mock import Mock
    from espargos.iq.calibration import blanking

    boards = [Mock(host=name) for name in ("panel", "other")]
    for board in boards:
        board.revision.sensor_index_to_row_col.side_effect = lambda a: divmod(a, 4)
        board.sensor_modes.return_value = ("iq_rx",) * 8
    owner = SimpleNamespace(iq_rx=SimpleNamespace(boards=boards))
    configs = {"panel": {"adc_decimation": 1}, "other": {"adc_decimation": 2}}
    monkeypatch.setattr(blanking.control, "get_config", lambda b: configs[b.host])
    session = Mock()
    monkeypatch.setattr(blanking, "reference_session", session)
    with pytest.raises(ValueError, match="same RX sample rate"):
        blanking.measure(owner, None, IQBlanking(blank_ns=1000, active_ns=2200))
    session.assert_not_called()


def test_restore_signal_trigger_when_interval_setup_fails(monkeypatch):
    from unittest.mock import Mock
    from espargos.iq import control
    from espargos.iq.calibration_procedures import _steady_capture

    board = Mock(host=SENSOR.host)
    board.sensor_modes.return_value = ("iq_rx",) * 8
    context = SimpleNamespace(pool=SimpleNamespace(boards=[board]))
    saved = {"trigger": {"mode": "signal", "threshold": 37}}
    monkeypatch.setattr(control, "get_config", lambda b: saved)
    write = Mock(side_effect=[TimeoutError(), None])
    monkeypatch.setattr(control, "set_config", write)
    with pytest.raises(TimeoutError):
        with _steady_capture(context, [SENSOR]):
            pytest.fail("Calibration started after a failed trigger change")
    write.assert_called_with(board, saved)
