"""WiFi IQ capture settings of one board, as functions taking the board first. They need controller API 5 or later."""

# Keep the original API field names on the wire for older controllers.
_WIRE = {"shared_trigger": "boot_sync", "trigger_mask": "boot_trigger_mask"}


def _public(config):
    if config is None:
        return None
    result = dict(config)
    for name, old in _WIRE.items():
        if old in result:
            result[name] = result.pop(old)
    return result


def get_config(board):
    return _public(board.api.read_radio("wifi_iq/rx"))


def set_config(board, settings):
    changes = {_WIRE.get(k, k): v for k, v in settings.items()}
    return _public(board.api.write_radio("wifi_iq/rx", changes))
