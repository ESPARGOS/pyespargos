"""Shared test setup.

The SDK reaches a board's settings through functions such as
``espargos.iq.control.get_config(board)``. Many tests use fake boards that
carry a fake of one such module as an attribute: ``board.iq``,
``board.wifi_rx``, ``board.wifi_tx``, ``board.ble`` or ``board.wifi_iq``. For
those boards the fixture below sends each control function to the fake of the
same name. Boards without such an attribute use the real function.
"""

import functools
import inspect

import pytest

from espargos.ble import control as ble_control
from espargos.iq import control as iq_control
from espargos.wifi.iq import control as wifi_iq_control
from espargos.wifi.native import control as wifi_control
from espargos.wifi.tx import control as wifi_tx_control

_FAKES = {"iq": iq_control, "wifi_rx": wifi_control, "wifi_tx": wifi_tx_control, "ble": ble_control, "wifi_iq": wifi_iq_control}


def _dispatching(function, attribute):
    @functools.wraps(function)
    def call(board, *args, **kwargs):
        try:
            fake = getattr(board, attribute, None)
        except Exception:
            fake = None
        handler = getattr(fake, function.__name__, None) if fake is not None else None
        if handler is None:
            return function(board, *args, **kwargs)
        return handler(*args, **kwargs)

    return call


@pytest.fixture(autouse=True)
def fake_board_controls(monkeypatch):
    for attribute, module in _FAKES.items():
        for name, function in list(vars(module).items()):
            if inspect.isfunction(function) and function.__module__ == module.__name__ and not name.startswith("_"):
                if next(iter(inspect.signature(function).parameters), None) == "board":
                    monkeypatch.setattr(module, name, _dispatching(function, attribute))


_ORIGINALS = {module: dict(vars(module)) for module in _FAKES.values()}


class bound_controls:
    """The real functions of a control module with their board argument filled in.

    A fake board that should run the real control code against its fake
    controller sets ``board.ble = bound_controls(ble_control, board)``.
    """

    def __init__(self, module, board):
        self._module, self._board = module, board

    def __getattr__(self, name):
        value = _ORIGINALS[self._module][name]
        if inspect.isfunction(value) and next(iter(inspect.signature(value).parameters), None) == "board":
            return functools.partial(value, self._board)
        return value


def make_mode(name, *, open=None, plan=None, sensor_mode=None):
    """A minimal sensor mode for tests: ``open(pool)`` builds its endpoint, ``plan(context, settings)`` its settings."""
    from espargos import Mode

    members = {"name": name, "sensor_mode": sensor_mode}
    if open is not None:
        members["open"] = lambda self, pool: open(pool)
    if plan is not None:
        members["plan"] = lambda self, context, settings: plan(context, settings)
    return type("TestMode", (Mode,), members)()
