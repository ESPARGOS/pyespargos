import numpy as np
import pytest

from espargos import BLEReference, Calibration, CalibrationError, CalibrationGroup, CalibrationState, Relation, Sensor, SensorCorrection, fit_phase_delay
from espargos.iq.calibration.delay import _group_probe_delay


def rx(index, **fields):
    return CalibrationState(Sensor("h", index), "iq_rx", 2.4e9, 80e6, boot_id=1, epoch=1, sample_origin_ns=0, **fields)


def tx(index):
    return CalibrationState(Sensor("h", index), "iq_tx", 2.4e9, 80e6, boot_id=1, epoch=1, settings=(("samples", 1024),))


def group(delays_ns):
    return CalibrationGroup(tuple(SensorCorrection(state, 0.0, -delay * 1e-9) for state, delay in delays_ns.items()))


def test_transmitters_known_through_delay_only_relations_have_no_transmit_calibration():
    calibration = Calibration(groups=(group({rx(0): 0, rx(1): 2}),), relations=(Relation.tx_rx(tx(3), rx(0), 950e-9), Relation.tx_rx(tx(4), rx(0), 951e-9)))
    assert sorted(calibration.provides([rx(0), rx(1), tx(3), tx(4)])) == ["F-delay", "FR"]
    assert sorted(calibration.provides([rx(0), tx(3)])) == ["F-delay", "FR"]
    with pytest.raises(CalibrationError, match="no transmit calibration"):
        calibration.require([tx(3), tx(4)], "FT")
    with pytest.raises(CalibrationError, match="no transmit calibration"):
        calibration.require([rx(0), tx(3)], "FT")


def test_phase_delay_fit_does_not_depend_on_the_order_of_the_frequencies():
    offsets = np.fft.fftfreq(64, 1 / 20e6)
    response = np.exp(1j * (0.3 - 2 * np.pi * offsets * 60e-9))
    phase, delay = fit_phase_delay(response, offsets)
    assert phase == pytest.approx(0.3)
    assert delay == pytest.approx(60e-9)


def test_states_with_numpy_numbers_can_be_saved(tmp_path):
    state = rx(0, valid_from_generation=np.int64(4))
    state = CalibrationState(state.sensor, state.mode, np.float64(2.4e9), np.int64(80000000), boot_id=1, epoch=1, sample_origin_ns=0)
    calibration = Calibration(groups=(group({state: 0, rx(1): 2}),))
    calibration.save(tmp_path / "calibration.json")
    assert Calibration.load(tmp_path / "calibration.json").groups == calibration.groups


def test_ble_reference_rejects_unusable_options_when_created():
    with pytest.raises(ValueError, match="samples"):
        BLEReference(samples=1)
    with pytest.raises(ValueError, match="reference_address"):
        BLEReference(reference_address="not an address")
    assert BLEReference(reference_address="AA:bb:cc:dd:ee:ff").samples == 8


def test_group_probe_delay_accepts_any_even_number_of_captures():
    period = 1024
    impulse = np.zeros(period, complex)
    impulse[100] = 1
    frequency = np.fft.fft(impulse)
    for captures in (8, 16):
        responses = [np.tile(frequency, captures)]
        assert _group_probe_delay(responses, period, period / 80e6) is not None
