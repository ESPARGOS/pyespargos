"""Controller radio selection during calibration."""

from espargos.ble import control as ble_control
from espargos.wifi.iq import control as wifi_iq_control
from espargos.wifi.native import control as wifi_control

_PACKET_CONTROLS = {"ble": ble_control, "wifi_iq": wifi_iq_control}


def select_reference_mode(restore, board, mode):
    previous = board.api.read("roles/controller")["mode"]
    if previous != mode:
        restore.callback(board.api.post, "roles/controller", {"mode": previous})
        board.api.post("roles/controller", {"mode": mode})


def prepare_packet_reference(restore, board, mode, channel, secondary=0):
    """Tune the dedicated controller for this capture and restore it on exit."""

    def update(write, state, **settings):
        changed = {key: value for key, value in settings.items() if state[key] != value}
        if changed:
            restore.callback(write, {key: state[key] for key in changed})
            write(changed)

    config = wifi_control.get_config(board) if mode == "wifi" else _PACKET_CONTROLS[mode].get_config(board)
    policy = config["calib-mode" if mode == "wifi" else "reference_mode"]
    if policy == 0:
        raise ValueError(f"{board.host}: enable reference packet generation for {mode} calibration")

    if board.api_version[0] >= 5:
        select_reference_mode(restore, board, mode)

    if mode == "wifi":
        # A separate master cannot see the receiving boards' RF switches.
        update(lambda changed: wifi_control.set_reference_config(board, changed), config, **{"channel-primary": channel, "channel-secondary": secondary, "calib-mode": 2})
    else:
        settings = {"channel": channel}
        if policy == 1:
            settings["rf_switch"] = 1  # Firmware gates the generator on the local REF route.
        if mode == "ble":
            settings["phy"] = "LE1M"
        update(lambda changed: _PACKET_CONTROLS[mode].set_config(board, changed), config, **settings)
        return config["reference_address"]
