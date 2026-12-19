"""BLE receiver settings of one board, as functions taking the board first. They need controller API 5 or later."""

CONFIG_KEYS = (
    "channel",
    "phy",
    "gain_mode",
    "rx_gain",
    "expert_gain_words",
    "rf_switch",
    "decimation",
)


def packet_settings(config):
    """Encode the receiver settings carried in a BLE packet header."""
    gain_mode = {"manual": 0, "auto": 1, "expert": 2}[config["gain_mode"]]
    common = config["channel"] | config["rx_gain"] << 16 | gain_mode << 24
    paths = config["rf_switch"]
    if isinstance(paths, list):
        return tuple(common | path << 8 for path in paths)
    return common | paths << 8


def get_config(board) -> dict:
    """Return live receiver settings, including their configuration generation."""
    return board.api.read_radio("ble/rx")


def set_config(board, config):
    """Update BLE receiver settings and return the resulting state.

    Use a single ``rf_switch`` value for all eight inputs or an antenna-ID
    mapping for individual inputs.
    The controller validates channel, PHY, gain and capture options.
    Sensors normally qualify candidates before sending their IQ. Set
    ``sensor_filter=False`` to receive all energy-triggered captures.
    """
    return board.api.write_radio("ble/rx", config)


def get_reference_status(board) -> dict:
    """Return the controller's BLE reference generator status."""
    return board.api.read("reference/ble")
