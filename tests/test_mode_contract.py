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
def test_every_built_in_mode_is_calibrated_by_one_planner(name):
    planners = [m.name for m in registered_modes() if name in m.calibrates]
    assert len(planners) == 1
    assert name in get_mode(planners[0]).calibration_options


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


def test_calibrate_options_are_keyed_by_mode():
    from clock_group_helpers import connected_pool
    from unittest.mock import Mock

    pool = connected_pool([Mock(host="a")])
    with pytest.raises(TypeError, match="keyed by sensor mode"):
        pool.calibrate(duration=2)
    with pytest.raises(TypeError, match="Unknown wifi calibration option"):
        pool.calibrate(wifi={"seconds": 2})
    with pytest.raises(ValueError, match="duration"):
        pool.calibrate(wifi={"duration": 0})
    with pytest.raises(ValueError, match="Monitor calibration"):
        pool.calibrate(iq_tx={"method": "monitor", "path": "antenna_l"})
