import numpy as np
import pytest

from espargos.calibration import Sensor, Calibration, CalibrationError, CalibrationGroup, CalibrationState, SensorCorrection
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


def test_wifi_sensors_are_transmitter_and_receiver_of_one_relation():
    cal = wifi_calibration()
    states = [c.state for c in cal.groups[0].corrections]
    linked = cal.merge(Calibration(relations=cal.tx_rx_relations({state: 1078e-9 for state in states[:2]}, states, period_s=3.2e-6)))
    assert linked.tx_rx_offset(states[0], states[1:])[0] == pytest.approx(1078e-9)
    assert linked.provides(states[:2]) == {"FR", "F-delay"}
    # The third sensor never transmitted, so nothing is known about its transmit chain.
    with pytest.raises(CalibrationError):
        linked.tx_rx_offset(states[2], states[:2])
