"""The reference radio of a clock group's controller.

The controller that distributes the clock also generates the cabled reference
signal the sensors are calibrated against: a tone, broadband noise, or packets
of one of the packet modes. ``calibrate()`` prepares and restores it on its
own. Use this object to drive it explicitly, for example to look at the tone.
"""

__all__ = ["Reference"]

_PACKET_MODES = ("wifi", "ble", "wifi_iq")
_HIGHBAND_HZ = 2515e6


class Reference:
    """Reach it as ``pool.reference`` or, with several clock groups, ``selection.reference``."""

    def __init__(self, pool, clock_group):
        self._pool = pool
        self.clock_group = clock_group

    @property
    def board(self):
        """The controller board generating this clock group's reference."""
        return self._pool.master_for(self.clock_group)

    def configure(self, signal=None, *, frequency_hz=None, backoff_db=None, mode=None, channel=None, secondary_channel=None, power=None, interval_s=None):
        """Select what the controller sends on the reference path.

        ``signal`` is ``"tone"`` or ``"noise"`` at ``frequency_hz`` (attenuated
        by ``backoff_db``), ``"packets"`` of packet mode ``mode`` (``"wifi"``,
        ``"ble"`` or ``"wifi_iq"``) on ``channel``, or ``"off"``, which ends a
        tone or noise and lets reference packets resume. ``power`` and
        ``interval_s`` apply to WiFi reference packets. ``None`` leaves a
        setting unchanged. Sensor settings are not touched.

        Tones above 2515 MHz use the controller's high-band oscillator range,
        where the frequency is approximate; :meth:`configuration` reports it.
        """
        if signal not in (None, "tone", "noise", "packets", "off"):
            raise ValueError('signal must be "tone", "noise", "packets" or "off"')
        if mode is not None and mode not in _PACKET_MODES:
            raise ValueError(f"Reference packets exist for {', '.join(_PACKET_MODES)}")
        if signal in ("tone", "noise") and frequency_hz is None:
            raise ValueError("A tone or noise reference needs frequency_hz")
        if signal in (None, "off", "packets") and (frequency_hz is not None or backoff_db is not None):
            raise ValueError("frequency_hz and backoff_db belong to a tone or noise reference")
        with self._pool._lock:
            board = self.board
            self._highband = None
            if signal in ("tone", "noise"):
                backoff = 30 if backoff_db is None else round(backoff_db * 4)
                self._pool._reference_boards.add(board)
                if signal == "tone" and frequency_hz > _HIGHBAND_HZ:
                    from .iq.calibration import tone

                    cap, expected_mhz, approximate = tone.highband_cap_for_freq(frequency_hz)
                    board.iq.set_reference("cw", tone.HIGHBAND_TONE_CODE_HZ, backoff, {"cbw": tone.HIGHBAND_TONE_CBW, "cap": cap})
                    self._highband = dict(frequency_hz=expected_mhz * 1e6, approximate=bool(approximate))
                else:
                    board.iq.set_reference("cw" if signal == "tone" else "iq", int(frequency_hz), backoff)
            elif signal in ("off", "packets"):
                board.iq.set_reference("off")
                self._pool._reference_boards.discard(board)
            if mode is not None and board.api_version[0] >= 5:
                if board._resources.read("roles/controller")["mode"] != mode:
                    board._resources.post("roles/controller", {"mode": mode})
            packets = mode or self._packet_mode(board)
            if packets == "wifi":
                settings = {}
                if channel is not None:
                    settings["channel-primary"] = channel
                if secondary_channel is not None:
                    settings["channel-secondary"] = 2 if secondary_channel == -1 else secondary_channel
                if power is not None:
                    settings["calib-txpower"] = int(power)
                if interval_s is not None:
                    settings["calib-interval"] = round(interval_s * 1e3)
                if settings:
                    board.wifi_rx.set_reference_config(settings)
            else:
                if secondary_channel is not None or power is not None or interval_s is not None:
                    raise ValueError("secondary_channel, power and interval_s apply to WiFi reference packets")
                if channel is not None:
                    getattr(board, packets).set_config({"channel": channel})
        return self

    _highband = None

    @staticmethod
    def _packet_mode(board):
        return board._resources.read("roles/controller")["mode"] if board.api_version[0] >= 5 else "wifi"

    def configuration(self):
        """The reference state under the names :meth:`configure` accepts, plus read-only details."""
        with self._pool._lock:
            board = self.board
            state = board.iq.get_reference() if board.api_version[0] >= 4 else {"mode": "off"}
            mode = self._packet_mode(board)
            result = {"mode": mode if mode in _PACKET_MODES else None}
            if state.get("mode", "off") != "off":
                result["signal"] = "tone" if state["mode"] == "cw" else "noise"
                result["frequency_hz"] = state["freq_khz"] * 1e3
                result["backoff_db"] = state["backoff_qdb"] / 4
                if self._highband and result["signal"] == "tone":
                    result.update(self._highband)
            else:
                result["signal"] = "packets"
            if mode == "wifi":
                config = board.wifi_rx.get_config()
                secondary = config["channel-secondary"]
                result.update(channel=config["channel-primary"], secondary_channel=-1 if secondary == 2 else secondary, power=config.get("calib-txpower"), interval_s=config.get("calib-interval", 0) / 1e3)
            elif mode in _PACKET_MODES:
                result["channel"] = getattr(board, mode).get_config()["channel"]
            result["details"] = state
            return result
