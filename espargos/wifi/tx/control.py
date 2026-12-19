"""Scheduled WiFi transmission settings of one board, as functions taking the board first."""


def set_config(board, config: dict) -> None:
    """Update the low-level per-sensor transmission schedule.

    Supported fields include ``active_by_antid``, ``start_by_antid``,
    ``period_by_antid``, ``mac_by_antid``, ``rfswitch_state``,
    ``tx_power``, ``tx_phymode``, and ``tx_rate``. Only provided fields are
    changed by the controller.
    """

    board.api.write_radio("wifi/tx", config)


def get_config(board) -> dict:
    """Return the low-level per-sensor transmission schedule."""

    return board.api.read_radio("wifi/tx")
