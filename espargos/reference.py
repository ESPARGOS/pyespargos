"""The reference radio of a clock group's controller.

The controller that distributes the clock also generates the cabled reference
signal the sensors are calibrated against: a tone, broadband noise, or packets
of one of the packet modes. ``calibrate()`` prepares and restores it on its
own. Use this object to drive it explicitly, for example to look at the tone.
"""

from espargos.wifi.native import control as wifi_control
from espargos.iq import control as iq_control
from espargos.ble import control as ble_control
from espargos.wifi.iq import control as wifi_iq_control

__all__ = ["Reference"]

_PACKET_MODES = ("wifi", "ble", "wifi_iq")
_PACKET_CONTROLS = {"ble": ble_control, "wifi_iq": wifi_iq_control}
_MANUAL = 3
_HIGHBAND_HZ = 2515e6


class Reference:
    """Reach it as ``pool.reference`` or, with several clock groups, ``selection.reference``."""

    def __init__(self, pool, clock_group):
        self._pool = pool
        self.clock_group = clock_group

    @property
    def board(self):
        """The controller board generating this clock group's reference.

        :rtype: espargos.board.Board
        """
        return self._pool.master_for(self.clock_group)

    def configure(self, signal=None, *, frequency_hz=None, backoff_db=None, mode=None, channel=None, secondary_channel=None, power=None, interval_s=None) -> "Reference":
        """Select what the controller sends on the reference path.

        ``signal`` is ``"tone"`` or ``"noise"`` at ``frequency_hz`` (attenuated
        by ``backoff_db``), ``"packets"`` of packet mode ``mode`` (``"wifi"``,
        ``"ble"`` or ``"wifi_iq"``) on ``channel``, or ``"off"``. ``power`` and
        ``interval_s`` apply to WiFi and WiFi IQ reference packets. ``None``
        leaves a setting unchanged. Sensor settings are not touched.

        The board's reference policy decides who switches the packets. With
        "Manual", ``"packets"`` switches them on and ``"off"`` switches
        everything off. With the other policies the controller decides:
        ``"packets"`` and ``"off"`` end a tone or noise and packets resume as
        the policy says. The policy itself is never changed.

        Tones above 2515 MHz use the controller's high-band oscillator range,
        where the frequency is approximate. :meth:`configuration` reports it.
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
                # A tone or noise cannot start while packets are switched on by hand.
                self._switch_packets(board, False)
                self._driven = board
                if signal == "tone" and frequency_hz > _HIGHBAND_HZ:
                    from .iq.calibration import tone

                    cap, expected_mhz, approximate = tone.highband_cap_for_freq(frequency_hz)
                    iq_control.set_reference(board, "cw", tone.HIGHBAND_TONE_CODE_HZ, backoff, {"cbw": tone.HIGHBAND_TONE_CBW, "cap": cap})
                    self._highband = dict(frequency_hz=expected_mhz * 1e6, approximate=bool(approximate))
                else:
                    iq_control.set_reference(board, "cw" if signal == "tone" else "iq", int(frequency_hz), backoff)
            elif signal in ("off", "packets"):
                iq_control.set_reference(board, "off")
                self._driven = None
            if mode is not None and board.api_version[0] >= 5:
                if board.api.read("roles/controller")["mode"] != mode:
                    board.api.post("roles/controller", {"mode": mode})
            packets = mode or self._packet_mode(board)
            if packets in _PACKET_MODES and self._manual(board, packets):
                if packets == "ble" and (secondary_channel is not None or power is not None or interval_s is not None):
                    raise ValueError("secondary_channel, power and interval_s apply to WiFi reference packets")
                output = {"channel": channel, "secondary": 2 if secondary_channel == -1 else secondary_channel, "gain_qdb": None if power is None else int(power)}
                output["interval_ms"] = None if interval_s is None else round(interval_s * 1e3)
                if signal in ("packets", "off"):
                    output["transmitting"] = signal == "packets"
                output = {key: value for key, value in output.items() if value is not None}
                if output:
                    board.api.post("reference/packets", {"profile": packets, **output})
                if "transmitting" in output:
                    self._packets = board if output["transmitting"] else None
            elif packets == "wifi":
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
                    wifi_control.set_reference_config(board, settings)
            else:
                if secondary_channel is not None or power is not None or interval_s is not None:
                    raise ValueError("secondary_channel, power and interval_s apply to WiFi reference packets")
                if channel is not None:
                    if packets not in _PACKET_CONTROLS:
                        raise ValueError("The controller is in no packet mode. Pass mode= to say which reference packets the channel is for")
                    _PACKET_CONTROLS[packets].set_config(board, {"channel": channel})
        return self

    _highband = None
    #: The board whose tone or noise this object switched on.
    _driven = None
    #: The board whose reference packets this object switched on under the manual policy.
    _packets = None

    @staticmethod
    def _manual(board, mode):
        """Whether the packets of ``mode`` are switched by hand on ``board``."""
        if tuple(board.api_version) < (6, 3):
            return False
        config = wifi_control.get_config(board) if mode == "wifi" else _PACKET_CONTROLS[mode].get_config(board)
        return config["calib-mode" if mode == "wifi" else "reference_mode"] == _MANUAL

    def _switch_packets(self, board, on):
        """Under the manual policy, switch the packets of the controller's current mode."""
        self._packets = None
        mode = self._packet_mode(board)
        if mode in _PACKET_MODES and self._manual(board, mode) and board.api.read("reference/packets").get("transmitting", False) != on:
            board.api.post("reference/packets", {"profile": mode, "transmitting": on})

    #: The running reference monitor and its board.
    _monitor = None

    def configure_monitor(self, config):
        """Configure the controller's reference monitor, which samples the transmitted signals on the reference path.

        Returns the running :class:`ReferenceMonitor <espargos.iq.calibration.reference_monitor.ReferenceMonitor>`.
        ``{"enabled": False}`` stops it and returns None.
        """
        from .iq.calibration.reference_monitor import ReferenceMonitor

        with self._pool._lock:
            board = self.board
            if self._monitor is not None and self._monitor[0] is not board:
                self._stop_monitor()
            if not config.get("enabled", True):
                board.api.post("iq/monitor", {"enabled": False})
                if self._monitor is not None:
                    self._monitor[1].close()
                    self._monitor = None
                return None
            monitor = self._monitor[1] if self._monitor is not None else ReferenceMonitor(board)
            try:
                board.api.post("iq/monitor", {**config, "enabled": True})
            except Exception:
                if self._monitor is None:
                    monitor.close()
                raise
            self._monitor = (board, monitor)
            return monitor

    def _stop_monitor(self):
        if self._monitor is not None:
            (board, monitor), self._monitor = self._monitor, None
            try:
                board.api.post("iq/monitor", {"enabled": False})
            finally:
                monitor.close()

    def _close(self):
        """End what this object started: the monitor, a tone or noise reference, and packets it switched on."""
        try:
            self._stop_monitor()
        finally:
            try:
                if self._driven is not None:
                    board, self._driven = self._driven, None
                    iq_control.set_reference(board)
            finally:
                if self._packets is not None:
                    self._switch_packets(self._packets, False)

    @staticmethod
    def _packet_mode(board):
        return board.api.read("roles/controller")["mode"] if board.api_version[0] >= 5 else "wifi"

    def configuration(self) -> dict:
        """The reference state under the names :meth:`configure` accepts, plus read-only details."""
        with self._pool._lock:
            board = self.board
            state = iq_control.get_reference(board) if board.api_version[0] >= 4 else {"mode": "off"}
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
            if mode in _PACKET_MODES and self._manual(board, mode):
                output = board.api.read("reference/packets")
                if result["signal"] == "packets" and not output["transmitting"]:
                    result["signal"] = "off"
                result["channel"] = output["channel"]
                if mode != "ble":
                    result.update(secondary_channel=-1 if output["secondary"] == 2 else output["secondary"], power=output["gain_qdb"], interval_s=output["interval_ms"] / 1e3)
            elif mode == "wifi":
                config = wifi_control.get_config(board)
                secondary = config["channel-secondary"]
                result.update(channel=config["channel-primary"], secondary_channel=-1 if secondary == 2 else secondary, power=config.get("calib-txpower"), interval_s=config.get("calib-interval", 0) / 1e3)
            elif mode in _PACKET_MODES:
                result["channel"] = _PACKET_CONTROLS[mode].get_config(board)["channel"]
            result["details"] = state
            return result
