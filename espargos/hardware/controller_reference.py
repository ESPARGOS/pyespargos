"""Controller radio selection during calibration."""

import logging

from espargos.ble import control as ble_control
from espargos.wifi.iq import control as wifi_iq_control
from espargos.wifi.native import control as wifi_control

_PACKET_CONTROLS = {"ble": ble_control, "wifi_iq": wifi_iq_control}


def select_reference_mode(restore, board, mode):
    previous = board.api.read("roles/controller")["mode"]
    if previous != mode:
        restore.callback(board.api.post, "roles/controller", {"mode": previous})
        board.api.post("roles/controller", {"mode": mode})


#: The reference policies of a controller, as its settings page names them.
POLICIES = ("Never", "When a sensor selects Ref", "Always", "Manual")
NEVER, WHEN_SELECTED, ALWAYS, MANUAL = range(4)
_WIFI_RATE = {"wifi": 16, "wifi_iq": 11}  # MCS 0 for CSI, 6 Mbit/s with a decodable header for WiFi IQ


_logger = logging.getLogger("pyespargos.reference")
_advised = set()


def _policy(board, mode, config):
    """The reference policy in ``config``. Advises once per board and mode against the policies that Manual replaces."""
    policy = config["calib-mode" if mode == "wifi" else "reference_mode"]
    if policy != MANUAL and (board.host, mode) not in _advised:
        _advised.add((board.host, mode))
        if tuple(board.api_version) >= (6, 3):
            _logger.warning(f'{board.host}: the reference policy "{POLICIES[policy]}" is deprecated. Select "Manual" in the reference generator settings of this board ({mode} mode).')
        else:
            _logger.warning(f'{board.host}: this controller firmware has no "Manual" reference policy, which calibration prefers. It uses "{POLICIES[policy]}" ({mode} mode). Update the firmware.')
    return policy


def reference_policy(board, mode):
    """The reference policy configured on ``board`` for a packet mode, one of the indices of :data:`POLICIES`."""
    config = wifi_control.get_config(board) if mode == "wifi" else _PACKET_CONTROLS[mode].get_config(board)
    return _policy(board, mode, config)


def _restore_packet_output(restore, board, saved):
    keys = ("channel", "secondary", "phy_rate", "power_dbm" if saved["profile"] == "ble" else "gain_qdb", "interval_ms", "transmitting")
    restore.callback(board.api.post, "reference/packets", {"profile": saved["profile"], **{key: saved[key] for key in keys if key in saved}})


def prepare_packet_reference(restore, board, mode, channel, secondary=0, *, receives=True):
    """Have the controller of ``board`` send reference packets for one measurement, and undo that on exit.

    The reference policy configured on the board decides how, and it is
    never changed. With "Manual" the generator is tuned and switched on
    here, and its settings are put back afterwards. With "Always" it only
    follows the channel. With "When a sensor selects Ref" it runs while one
    of the board's own sensors selects the reference input, so ``receives``
    says whether sensors of this board take part in the measurement.
    A policy that keeps the generator off raises ValueError.
    """

    def update(write, state, **settings):
        changed = {key: value for key, value in settings.items() if state[key] != value}
        if changed:
            restore.callback(write, {key: state[key] for key in changed})
            write(changed)

    config = wifi_control.get_config(board) if mode == "wifi" else _PACKET_CONTROLS[mode].get_config(board)
    policy = _policy(board, mode, config)
    if policy == NEVER:
        raise ValueError(f'{board.host}: the reference policy "Never" keeps the reference generator off. Select another policy in the reference generator settings of this board to calibrate in {mode} mode.')
    if policy == WHEN_SELECTED and mode == "wifi" and not receives:
        raise ValueError(
            f'{board.host} supplies the reference for the selected sensors, and its reference policy "When a sensor selects Ref" starts the generator for its own sensors only. '
            'Select "Always" or "Manual" in the reference generator settings of this board, or include its sensors in the calibration.'
        )

    if policy == MANUAL:
        saved = board.api.read("reference/packets")
        if saved["profile"] != "iq":
            _restore_packet_output(restore, board, saved)

    if board.api_version[0] >= 5:
        select_reference_mode(restore, board, mode)

    if policy == MANUAL:
        # IQ hides the packet generator. BLE and WiFi keep separate settings,
        # while WiFi and WiFi IQ share a generator. Restore the hidden settings
        # while that radio is still selected, before reverting the controller.
        if saved["profile"] == "iq" or (saved["profile"] == "ble") != (mode == "ble"):
            _restore_packet_output(restore, board, board.api.read("reference/packets"))
        output = {"profile": mode, "channel": channel, "transmitting": True}
        if mode != "ble":
            output.update(secondary=secondary, phy_rate=16 if secondary else _WIFI_RATE[mode])
        # The generator stops on its own when the controller leaves this mode.
        restore.callback(board.api.post, "reference/packets", {"profile": mode, "transmitting": False})
        board.api.post("reference/packets", output)
        return None if mode == "wifi" else config["reference_address"]

    if mode == "wifi":
        update(lambda changed: wifi_control.set_reference_config(board, changed), config, **{"channel-primary": channel, "channel-secondary": secondary})
    else:
        settings = {"channel": channel}
        if policy == WHEN_SELECTED:
            settings["rf_switch"] = 1  # Firmware gates the generator on the local REF route.
        if mode == "wifi_iq" and "secondary" in config:
            settings["secondary"] = secondary
        if mode == "ble":
            settings["phy"] = "LE1M"
        update(lambda changed: _PACKET_CONTROLS[mode].set_config(board, changed), config, **settings)
        return config["reference_address"]
