"""Every registered mode offers the same developer-facing contract."""

import inspect

import pytest

import espargos
from espargos import Mode, register_mode, registered_modes, get_mode
from espargos.delivery.cluster import SensorCluster
from espargos.delivery.subscriptions import ClusterSource
from conftest import make_mode

BUILT_IN = ("iq_rx", "iq_tx", "wifi", "ble", "wifi_iq")
RECEIVING = ("iq_rx", "wifi", "ble", "wifi_iq")
ENDPOINTS = {"iq_rx": espargos.IQReceiver, "wifi": espargos.WiFiTransceiver, "ble": espargos.BLEReceiver, "wifi_iq": espargos.WiFiIQReceiver}
FREE_FUNCTIONS = {"iq_rx": "espargos.iq", "wifi": "espargos.wifi", "ble": "espargos.ble", "wifi_iq": "espargos.wifi.iq"}


def test_built_in_modes_are_registered_in_calibration_order():
    assert tuple(m.name for m in registered_modes() if m.name in BUILT_IN) == BUILT_IN


@pytest.mark.parametrize("name", BUILT_IN)
def test_mode_has_settings_in_both_directions(name):
    mode = type(get_mode(name))
    assert mode.plan is not Mode.plan and mode.read is not Mode.read


@pytest.mark.parametrize("name", BUILT_IN)
def test_every_built_in_mode_is_calibrated_by_the_default_procedures_of_one_mode(name):
    from unittest.mock import Mock
    from espargos import ClockGroup, Sensor
    from espargos.modes import CalibrationContext

    sensors = (Sensor("a", 0), Sensor("a", 1))
    board = Mock(host="a", transmit_authorized=name == "iq_tx")
    pool = Mock(boards=[board], hosts=("a",))
    context = CalibrationContext(pool, {a: name for a in sensors}, ClockGroup("a"))
    planners = []
    for mode in registered_modes():
        procedures = [p for p in mode.default_procedures(context, sensors) if not p.extends]
        if any(p.members(context, sensors) == sensors for p in procedures):
            planners.append(mode.name)
    assert len(planners) == 1


@pytest.mark.parametrize("name", RECEIVING)
def test_receiver_surface(name):
    receiver = ENDPOINTS[name]
    assert hasattr(espargos.Pool, name), "the handle is named after the mode"
    for method in ("apply_calibration", "reference_id"):
        parameters = inspect.signature(getattr(receiver, method)).parameters
        assert "calibration" in parameters, f"{name}.{method} accepts a calibration"
        assert "board_index" not in parameters
    assert not hasattr(receiver, "correction_for"), "applying a calibration is the SDK's job"
    for removed in ("calibrate", "is_calibrated", "has_calibration", "get_calibration_states", "cal_correction", "measure_reference", "apply_config", "get_config"):
        assert not hasattr(receiver, removed), f"{name}.{removed} moved to the selection or the store"
    public = [n for n, member in inspect.getmembers(receiver, inspect.isfunction) if not n.startswith("_")]
    assert not [n for n in public if n.startswith(("set_", "get_"))], "hardware settings go through configure()"


@pytest.mark.parametrize("name", RECEIVING)
def test_pool_free_calibration_function(name):
    import importlib

    function = importlib.import_module(FREE_FUNCTIONS[name]).apply_calibration
    assert list(inspect.signature(function).parameters)[:2] == ["capture", "calibration"]


def test_captures_share_identity_attributes():
    for attribute in ("sensors", "states", "calibration"):
        assert hasattr(SensorCluster, attribute)


def test_registration_is_idempotent_and_exclusive():
    mode = make_mode("test_contract_mode")
    assert register_mode(mode) is mode
    assert register_mode(mode) is mode
    with pytest.raises(ValueError, match="already registered"):
        register_mode(make_mode("test_contract_mode"))
    with pytest.raises(ValueError):
        make_mode("_private")
    with pytest.raises(TypeError):
        register_mode("wifi")


def test_calibrate_takes_procedures_whose_options_are_checked_on_construction():
    from clock_group_helpers import connected_pool
    from unittest.mock import Mock

    pool = connected_pool([Mock(host="a")])
    with pytest.raises(TypeError):
        pool.calibrate(duration=2)
    with pytest.raises(TypeError, match="takes CalibrationProcedure objects"):
        pool.calibrate({"duration": 2})
    with pytest.raises(TypeError):
        espargos.WiFiReference(seconds=2)
    with pytest.raises(ValueError, match="duration"):
        espargos.WiFiReference(duration=0)
    with pytest.raises(TypeError):
        espargos.IQMonitor(path="antenna_l")
    with pytest.raises(ValueError, match="path"):
        espargos.IQReciprocity(path="cable")
    with pytest.raises(ValueError, match="known_delays_s"):
        espargos.IQTxRxLink(path="antenna_r")


def test_default_calibration_leaves_out_transmitters_without_authorization():
    from unittest.mock import Mock
    from espargos import ClockGroup, Sensor
    from espargos.modes import CalibrationContext

    receiver, transmitter = Sensor("a", 0), Sensor("a", 1)
    pool = Mock(boards=[Mock(host="a", transmit_authorized=False)], hosts=("a",))
    context = CalibrationContext(pool, {receiver: "iq_rx", transmitter: "iq_tx"}, ClockGroup("a"))
    procedures = get_mode("iq_rx").default_procedures(context, (receiver, transmitter)) + get_mode("iq_tx").default_procedures(context, (receiver, transmitter))
    assert [type(p).__name__ for p in procedures] == ["IQReference"]
    assert set(context.unavailable) == {transmitter} and "not authorized on a" in context.unavailable[transmitter]
