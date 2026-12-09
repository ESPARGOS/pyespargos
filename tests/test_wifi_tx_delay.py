import numpy as np
import pytest

from espargos.calibration import Sensor, Calibration, CalibrationGroup, CalibrationState, SensorCorrection
from espargos.iq.calibration.tx_rx_delay import TxRxDelayCalibration
from espargos.wifi.tx.delay import _circular_median, estimate_delay

OFFSETS = (np.arange(53) - 26) * 312500.0


def wifi_calibration(count=3):
    corrections = tuple(SensorCorrection(CalibrationState(Sensor("board", i), "wifi", 2457e6, 20e6, 1, 1), 0, 0) for i in range(count))
    return Calibration((CalibrationGroup(corrections),))


@pytest.mark.parametrize("delay", [0.0, 3e-9, 1078.4e-9, 2900e-9])
def test_delay_estimate_resolves_phase_wraps_between_subcarriers(delay):
    rng = np.random.default_rng(1)
    response = np.exp(-2j * np.pi * OFFSETS * delay + 0.7j) + 0.01 * (rng.normal(size=53) + 1j * rng.normal(size=53))
    period = 3.2e-6
    error = (estimate_delay(response, OFFSETS) - delay + period / 2) % period - period / 2
    assert abs(error) < 0.2e-9


def test_delay_estimate_ignores_missing_subcarriers():
    response = np.exp(-2j * np.pi * OFFSETS * 1080e-9)
    response[26] = np.nan
    assert estimate_delay(response, OFFSETS) == pytest.approx(1080e-9, abs=0.1e-9)


def test_circular_median_handles_values_around_the_period():
    period = 3.2e-6
    assert _circular_median([3.19e-6, 0.01e-6, 0.02e-6], period) == pytest.approx(0.01e-6, abs=1e-12)


def test_wifi_record_needs_only_the_receive_group():
    sensors = [Sensor("board", i) for i in range(3)]
    record = TxRxDelayCalibration(wifi_calibration(), {a: 1078e-9 for a in sensors[:2]})
    assert len(record.reference_ids) == 1
    assert record.correction(sensors[0], np.array([312500.0]))[0] == pytest.approx(np.exp(2j * np.pi * 312500 * 1078e-9))
    with pytest.raises(ValueError):
        TxRxDelayCalibration(wifi_calibration(), {Sensor("other", 0): 1e-9})
