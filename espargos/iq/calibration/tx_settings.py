"""Board settings shared by monitor and reciprocity TX calibration."""

from espargos.iq.tx.control import _rpc
from .reference import _map
from espargos.iq import control as iq_control
from .scope import request_modes


def snapshot(boards):
    rx = _map(lambda board: iq_control.get_config(board), boards)
    tx = _map(lambda board: _rpc(board, "iq/tx"), boards)
    roles = _map(lambda board: board.sensor_modes(), boards)
    return rx, tx, roles


def prepare_board(board, modes, sensors, saved, bandwidth_mhz, *, silence=(), **settings):
    _rpc(board, "iq/monitor", {"enabled": False})
    transmitters = [{"antid": a, "rf_gain": {"a": 0, "b": 0}, "bandwidth_mhz": bandwidth_mhz} for a in sensors]
    for transmitter in transmitters:
        if saved["sensors"][transmitter["antid"]].get("blanking"):
            transmitter["blanking"] = None
    transmitters.extend({"antid": a, "amplitude": 0} for a in silence)
    if transmitters:
        settings["transmitters"] = transmitters
    # Mute first, so a sensor that becomes a transmitter stays silent.
    _rpc(board, "iq/tx", {"muted": True, **settings})
    request_modes(board, modes)


def restore_tx(board, saved, *, calibration=None):
    keys = ("antid", "frequency_hz", "rf_gain", "bandwidth_mhz", "output", "amplitude")
    if "blanking" in saved["sensors"][0]:
        keys += ("blanking",)
    settings = {
        "muted": True,
        "steering": saved["steering"],
        "transmitters": [{k: sensor[k] for k in keys} for sensor in saved["sensors"]],
    }
    if calibration is not None:
        settings["calibration"] = calibration
    _rpc(board, "iq/tx", settings)


def restore_monitor(board, saved):
    keys = ("enabled", "gain_mode", "frequency_hz", "sample_rate_hz", "gain", "bandwidth_mhz", "samples", "interval_us", "offset_us")
    _rpc(board, "iq/monitor", {k: saved[k] for k in keys})
