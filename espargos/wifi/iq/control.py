"""WiFi IQ capture settings of one board, as functions taking the board first. They need controller API 5 or later."""


def get_config(board) -> dict:
    return board.api.read_radio("wifi_iq/rx")


def set_config(board, settings):
    return board.api.write_radio("wifi_iq/rx", settings)
