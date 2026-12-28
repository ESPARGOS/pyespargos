"""The ``iq_rx`` and ``iq_tx`` sensor modes: raw sample capture and waveform transmission.

The two modes share the IQ calibration: one measurement covers the receiving
and the transmitting sensors, and a sensor that switches between them at the
same frequency keeps its calibration.
"""

from espargos.board import EspargosAPIVersionError, EspargosHTTPStatusError
from espargos.calibration import Sensor
from espargos.configuration import ConfigurationUpdate, check_names, feed_of, identities, require_all_sensors, selected_paths
from espargos.hardware.control_legacy import check_iq_rx_settings, iq_tx_settings
from espargos.modes import Mode

from .blanking import TICK_NS, validate_durations
from .rx.packet import DECIM_TO_FS
from .rx.stream import IQ_RX_STREAM_RATES, receive_sample_rate
from .tx.control import _rpc, _wait
from espargos.iq import control as iq_control

__all__ = ["IQRxMode", "IQTxMode", "PulseRadarMode"]

_IQ_MODES = ("iq_rx", "iq_tx")
_IQ_RX_SAMPLING = ("adc_source_sel", "bw_mhz", "second_chan", "loopback", "tx_tone_enable", "tx_tone0_step", "loopback_tx_gain", "loopback_rx_gain", "loopback_bb_gain")
_IQ_RX_NATIVE = ("dc_tracking", *_IQ_RX_SAMPLING)


def _blanking(ctx, schedule, index):
    if ctx.board.api_version < (6, 5):
        raise EspargosAPIVersionError("RF blanking requires controller API 6.5 or later")
    if isinstance(schedule, dict):
        schedule = schedule.get(Sensor(ctx.board.host, index), schedule)
    if schedule is None:
        return None
    if not isinstance(schedule, dict):
        raise ValueError("Expected a blanking schedule or None")
    check_names(schedule, ("blank_ns", "active_ns", "offset_ns"), "blanking")
    period = validate_durations(schedule.get("blank_ns"), schedule.get("active_ns"))
    offset = schedule.get("offset_ns", 0)
    if type(offset) is not int or offset % TICK_NS or not 0 <= offset < period:
        raise ValueError(f"Blanking offset must lie within one period in multiples of {TICK_NS} ns")
    return dict(schedule, offset_ns=offset)


def _iq_config(ctx):
    """The board's IQ receive settings, read once per call for the IQ planners."""
    if "iq" not in ctx.shared:
        ctx.shared["iq"] = iq_control.get_config(ctx.board)
    return ctx.shared["iq"]


def _set_iq_config(board, settings):
    try:
        iq_control.set_config(board, settings)
    except EspargosHTTPStatusError as error:
        # Older controllers do not know the checksum setting and always protect the samples.
        trigger = settings.get("trigger", {})
        if trigger.get("checksum") is not False or error.status != 400 or "unknown field for trigger mode" not in (error.body or ""):
            raise
        iq_control.set_config(board, settings | {"trigger": {k: v for k, v in trigger.items() if k != "checksum"}})


class _IQMode(Mode):
    min_api = 4

    def keeps_calibration_from(self, mode_name):
        return mode_name in _IQ_MODES

    def calibrate_sample_origins(self, pool, timeout):
        """Read fresh sample origins after same-frequency switches between receive and transmit."""
        from .calibration.sample_origins import calibrate_sample_origins

        if not pool.calibrations.snapshot.groups:
            return
        pool._read_clocks()
        if not pool.calibrations.snapshot.groups:
            return
        for group in pool.calibrations.groups:
            if group.clock_group is not None:
                pool.master_for(group.clock_group)
        calibrate_sample_origins(pool, timeout)


class IQRxMode(_IQMode):
    name = "iq_rx"

    def open(self, pool):
        from .rx.receiver import IQReceiver

        return IQReceiver(pool)

    def invalidated(self, pool, sensors):
        receiver = pool.open_endpoint(self.name)
        if receiver is not None:
            receiver._invalidate_rx_phases(sensors)

    def tracked_states(self, pool):
        # IQ corrections are forgotten by the pool as soon as a setting or relock ends their validity,
        # so a stored IQ state is the sensor's current one.
        return {c.state.sensor: c.state for g in pool.calibrations.snapshot.groups if g.mode in _IQ_MODES for c in g.corrections}

    def default_procedures(self, context, sensors):
        from .calibration_procedures import IQMonitor, IQReciprocity, IQReference, IQTxRxLink

        receivers = [a for a in sensors if context.roles[a] == "iq_rx"]
        transmitters = [a for a in sensors if context.roles[a] == "iq_tx"]
        # Transmit calibration sends pilots, which needs transmit authorization on every board involved.
        refused = [board.host for board in context.pool.boards if any(a.host == board.host for a in transmitters) and not board.transmit_authorized]
        if refused:
            reason = f"transmission is not authorized on {', '.join(refused)}"
            context.unavailable.update({a: reason for a in transmitters})
            transmitters = []
        if not transmitters:
            return (IQReference(),) if receivers else ()
        # The monitor needs a path back to the master controller: one board that is its own master has it.
        # A splitter can distribute the reference to several boards without a return path.
        pool, group = context.pool, context.clock_group
        alone = len(pool.hosts) == 1 and group.master_host in (None, pool.hosts[0])
        procedures = [IQMonitor() if alone else IQReciprocity()]
        if receivers:
            procedures.append(IQTxRxLink())
        return tuple(procedures)

    def plan(self, ctx, options):
        check_names(options, ("frequency_hz", "sample_rate_hz", "rx_gain", "gain_mode", "feed", "blanking", "capture_path", "bandwidth_hz", "bluetooth_filter_mode", "trigger", "expert_gain_words", *_IQ_RX_NATIVE), "iq_rx")
        options = dict(options)
        if "bandwidth_hz" in options:
            options["bandwidth_mhz"] = options.pop("bandwidth_hz") / 1e6
        native = {k: options.pop(k) for k in _IQ_RX_NATIVE if k in options}
        trigger = options.pop("trigger", None)
        shared = {"sample_rate_hz", "capture_path", "bandwidth_mhz", "bluetooth_filter_mode"}
        if options.keys() & shared or native or trigger is not None:
            require_all_sensors(ctx, "iq_rx")
        settings, receivers, invalidated = {}, {}, set()
        receiver = {}
        if "frequency_hz" in options:
            receiver["rf_freq_hz"] = options["frequency_hz"]
        if "rx_gain" in options:
            receiver.update(rx_gain=options["rx_gain"], gain_mode=options.get("gain_mode", "manual"))
        elif "gain_mode" in options:
            receiver["gain_mode"] = options["gain_mode"]
        if "expert_gain_words" in options:
            receiver["expert_gain_words"] = list(options["expert_gain_words"])
        if receiver:
            receivers = {a: dict(antid=a, **receiver) for a in ctx.sensors}
        tx = _rpc(ctx.board, "iq/tx") if any(ctx.before[a] == "iq_tx" for a in ctx.sensors) else None
        for a in ctx.sensors:
            if "blanking" in options:
                receivers.setdefault(a, {"antid": a})["blanking"] = _blanking(ctx, options["blanking"], a)
            old = tx["sensors"][a]["frequency_hz"] if ctx.before[a] == "iq_tx" else _iq_config(ctx)["receivers"][a]["rf_freq_hz"]
            if ctx.before[a] == "iq_tx" and "frequency_hz" not in options:
                receivers.setdefault(a, {"antid": a})["rf_freq_hz"] = old
            if "frequency_hz" in options and options["frequency_hz"] != old:
                invalidated.add(Sensor(ctx.board.host, a))
        if receivers:
            settings["receivers"] = list(receivers.values())
        path = options.get("capture_path", _iq_config(ctx).get("capture_path", "wifi"))
        bluetooth_rates = (32e6, 16e6, 8e6, 4e6, 3.2e6, 1.6e6)
        rate = options.get("sample_rate_hz")
        if rate in IQ_RX_STREAM_RATES and "capture_path" not in options:
            path = "bluetooth"
        if "capture_path" not in options and rate not in IQ_RX_STREAM_RATES and rate is not None:
            candidates = [p for p, rates in (("wifi", DECIM_TO_FS.values()), ("bluetooth", bluetooth_rates)) if rate in rates]
            if len(candidates) == 1 and path != candidates[0]:
                path = settings["capture_path"] = candidates[0]
                invalidated.update(identities(ctx))
        if path not in ("wifi", "bluetooth"):
            raise ValueError("capture_path must be wifi or bluetooth")
        if options.keys() & {"capture_path", "bandwidth_mhz"}:
            if options.get("sample_rate_hz") in IQ_RX_STREAM_RATES and (options.get("capture_path", "bluetooth") != "bluetooth" or options.get("bandwidth_mhz", 1.2) != 1.2):
                raise ValueError("Continuous downsampling requires Bluetooth with the 1.2 MHz filter")
            if _iq_config(ctx).get("trigger", {}).get("mode") == "downsample" and (path != "bluetooth" or options.get("bandwidth_mhz", 1.2) != 1.2):
                settings["trigger"] = {"mode": "interval"}
                if receive_sample_rate(_iq_config(ctx) | settings) != receive_sample_rate(_iq_config(ctx)):
                    invalidated.update(identities(ctx))
        if "capture_path" in options:
            settings["capture_path"] = path
            if path != _iq_config(ctx).get("capture_path", "wifi"):
                invalidated.update(identities(ctx))
        if "bluetooth_filter_mode" in options:
            mode = options["bluetooth_filter_mode"]
            if mode not in ("centered", "low_if"):
                raise ValueError("bluetooth_filter_mode must be centered or low_if")
            settings["bluetooth_filter_mode"] = mode
            if path == "bluetooth" and mode != _iq_config(ctx).get("bluetooth_filter_mode", "centered"):
                invalidated.update(identities(ctx))
        if "bandwidth_mhz" in options:
            bw = options["bandwidth_mhz"]
            if path == "bluetooth":
                if not 1.2 <= bw <= 8.3:
                    raise ValueError("Bluetooth filter bandwidth must be 1.2 to 8.3 MHz")
                settings["bluetooth_filter_khz"] = round(bw * 1000)
            else:
                if bw != 0 and (bw != int(bw) or not 13 <= bw <= 54):
                    raise ValueError("WiFi filter bandwidth must be 0 or 13 to 54 MHz")
                settings["filter_bw_mhz"] = int(bw)
        if "sample_rate_hz" in options:
            rates = {v: k for k, v in DECIM_TO_FS.items()}
            rate = options["sample_rate_hz"]
            if rate in IQ_RX_STREAM_RATES:
                settings.update(capture_path="bluetooth", bluetooth_sample_rate_hz=1600000, bluetooth_filter_khz=1200)
                settings["trigger"] = {"mode": "downsample", "sample_rate_hz": int(rate)}
            elif path == "bluetooth" and rate in bluetooth_rates:
                settings["bluetooth_sample_rate_hz"] = int(rate)
                if _iq_config(ctx).get("trigger", {}).get("mode") == "downsample":
                    settings["trigger"] = {"mode": "interval"}
            elif path == "wifi" and rate in rates:
                settings["adc_decimation"] = rates[rate]
                if _iq_config(ctx).get("trigger", {}).get("mode") == "downsample":
                    settings["trigger"] = {"mode": "interval"}
            else:
                raise ValueError(f"Unsupported {path} IQ receive sample rate {rate}")
            if rate != receive_sample_rate(_iq_config(ctx)):
                invalidated.update(identities(ctx))
        if "feed" in options:
            if options["feed"] == "random":
                raise ValueError("Random switching is available for packet receivers")
            settings["rf_switch"] = selected_paths(ctx, options["feed"])
        if trigger is not None:
            if not isinstance(trigger, dict):
                raise ValueError("trigger must be a mapping")
            # Sampling settings imply a trigger only where they must: continuous downsampling needs its own
            # trigger, and leaving it needs another one. An explicit trigger that agrees with that is used as given.
            implied = settings.get("trigger", {}).get("mode")
            if implied is not None and (implied == "downsample") != (trigger.get("mode") == "downsample"):
                raise ValueError("Continuous downsampling uses the downsample trigger, and other sampling settings cannot use it" if implied == "downsample" else "The downsample trigger requires a continuous downsampling sample rate")
            if implied == "downsample" and trigger != settings["trigger"]:
                raise ValueError("The downsample trigger's sample rate is set by sample_rate_hz")
            settings["trigger"] = dict(trigger)
            # Older controllers reject unknown fields. The default timing
            # needs no write unless a previous selection has to be cleared.
            previous = _iq_config(ctx).get("trigger", {})
            if trigger.get("mode") in ("accumulate", "batched_accumulate"):
                for key, default in dict(vector_period_chunks=0, vector_offset_chunks=0, alternate=False, checksum=True).items():
                    if trigger.get(key) == default and key not in previous:
                        settings["trigger"].pop(key)
            if receive_sample_rate(_iq_config(ctx) | settings) != receive_sample_rate(_iq_config(ctx)):
                invalidated.update(identities(ctx))
        # Changing how samples are taken moves the sample epoch. Gain and feed do not.
        if any(_iq_config(ctx).get(k) != v for k, v in native.items() if k in _IQ_RX_SAMPLING):
            invalidated.update(identities(ctx))
        settings.update(native)
        check_iq_rx_settings(ctx.board.api_version[0], settings)
        # The receivers are tuned before the sensors enter the mode.
        return ConfigurationUpdate(before_modes=(lambda: _set_iq_config(ctx.board, settings)) if settings else None, invalidated=invalidated)

    def read(self, ctx):
        config = _iq_config(ctx)
        path = config.get("capture_path", "wifi")
        common = dict(sample_rate_hz=receive_sample_rate(config), capture_path=path)
        if "bluetooth_filter_mode" in config:
            common["bluetooth_filter_mode"] = config["bluetooth_filter_mode"]
        width = config.get("bluetooth_filter_khz", 1200) * 1e3 if path == "bluetooth" else config.get("filter_bw_mhz", 0) * 1e6
        common["bandwidth_hz"] = float(width)
        if "trigger" in config:
            common["trigger"] = dict(config["trigger"])
        common.update({k: config[k] for k in _IQ_RX_NATIVE if k in config})
        result = {}
        for a in ctx.sensors:
            row = next(r for r in config["receivers"] if r["antid"] == a)
            result[a] = dict(common, frequency_hz=row["rf_freq_hz"], rx_gain=row["rx_gain"], gain_mode=row["gain_mode"], feed=feed_of(config["rf_switch"], a))
            if "blanking" in row:
                result[a]["blanking"] = row["blanking"]
            if "expert_gain_words" in row:
                result[a]["expert_gain_words"] = list(row["expert_gain_words"])
        return result


class IQTxMode(_IQMode):
    name = "iq_tx"
    transmits = True

    def open(self, pool):
        from .tx.transmitter import IQTransmitter

        return IQTransmitter(pool)

    def close(self, pool):
        # An open transmitter mutes its boards when it closes. Without one, mute what this pool started.
        transmitter = pool.open_endpoint(self.name)
        if transmitter is None or transmitter.closed is True:
            # A board that does not answer must not keep the others transmitting.
            errors = []
            for board in pool.mode_state(self).get("transmitting", ()):
                try:
                    _rpc(board, "iq/tx", {"muted": True})
                except Exception as error:
                    errors.append(error)
            if errors:
                raise errors[0]

    def configure_failed(self, pool, board):
        if board.api_version[0] >= self.min_api:
            _rpc(board, "iq/tx", {"muted": True})

    def tracked_states(self, pool):
        return {}

    def start_transmission(self, pool, sensors, *, amplitude):
        """Replay the prepared waveforms of these sensors, scaled by ``amplitude``."""
        transmitter = pool.open_endpoint(self.name)
        if transmitter is not None and transmitter.closed is not True:
            transmitter.read()
            transmitter.signals._check_beam_calibration(sensors)
        plans = []
        for board in pool.boards:
            ids = {a.index for a in sensors if a.host == board.host}
            if not ids:
                continue
            state = _rpc(board, "iq/tx")
            if any(state["sensors"][a]["applied_mode"] != "iq_tx" or not state["sensors"][a]["samples"] for a in ids):
                raise ValueError("Prepare a waveform and select IQ TX before starting transmission")
            if not board.transmit_authorized:
                raise PermissionError(f"{board.host}: transmission is not authorized")
            changes = [{"antid": a, "amplitude": amplitude if a in ids else 0} for a in range(8) if a in ids or state["muted"]]
            expected = {v["antid"]: v["amplitude"] for v in changes if state["sensors"][v["antid"]]["applied_mode"] == "iq_tx"}
            plans.append((board, changes, expected))
        try:
            for board, changes, expected in plans:
                pool.mode_state(self).setdefault("transmitting", set()).add(board)
                _rpc(board, "iq/tx", {"transmitters": changes, "muted": False})

                def applied(state):
                    return all(state["sensors"][a].get("applied_mode") == "iq_tx" and abs(state["sensors"][a]["applied_amplitude"] - level) < 1e-6 for a, level in expected.items())

                _wait(board, applied, 10)
        except Exception:
            self.abort_transmission(pool, sensors)
            raise

    def abort_transmission(self, pool, sensors):
        for board in pool.boards:
            if any(a.host == board.host for a in sensors):
                try:
                    _rpc(board, "iq/tx", {"muted": True})
                except Exception:
                    pass

    def stop_transmission(self, pool, sensors):
        """Replay continues with silence."""
        errors = []
        for board in pool.boards:
            changes = [{"antid": a.index, "amplitude": 0} for a in sensors if a.host == board.host]
            if changes:
                # A board that does not answer must not keep the others transmitting.
                try:
                    _rpc(board, "iq/tx", {"transmitters": changes})
                    _wait(board, lambda s, changes=changes: all(not s["sensors"][v["antid"]]["enabled"] or abs(s["sensors"][v["antid"]]["applied_amplitude"]) < 1e-6 for v in changes), 10)
                except Exception as error:
                    errors.append(error)
        if errors:
            raise errors[0]

    def plan(self, ctx, options):
        check_names(options, ("frequency_hz", "sample_rate_hz", "rf_gain", "bandwidth_hz", "feed", "blanking"), "iq_tx")
        if options.get("feed") == "random":
            raise ValueError("Random RF input is a receiver setting")
        options = dict(options)
        if "bandwidth_hz" in options:
            options["bandwidth_mhz"] = round(options.pop("bandwidth_hz") / 1e6)
        if "feed" in options:
            options["output"] = options.pop("feed")
        transmitters, invalidated = [], set()
        common = {}
        tx = _rpc(ctx.board, "iq/tx") if options.keys() & {"frequency_hz", "sample_rate_hz"} else None
        options = iq_tx_settings(ctx.board.api_version, tx, options)
        if "sample_rate_hz" in options:
            if any(mode == "iq_tx" and a not in ctx.sensors for a, mode in enumerate(ctx.modes)):
                raise ValueError("Transmit sample rate is board-wide; select every IQ TX sensor on the board")
            if options["sample_rate_hz"] not in (80000000, 40000000, 32000000, 16000000):
                raise ValueError("Unsupported transmit sample rate")
            common = {"sample_rate_hz": options["sample_rate_hz"]}
            if options["sample_rate_hz"] != tx.get("sample_rate_hz", 80000000):
                common["muted"] = True
                invalidated.update(identities(ctx))
        for a in ctx.sensors:
            settings = {k: v for k, v in options.items() if k != "sample_rate_hz"}
            if "blanking" in settings:
                settings["blanking"] = _blanking(ctx, settings["blanking"], a)
            if ctx.before[a] != "iq_tx":
                settings["amplitude"] = 0
                if ctx.before[a] == "iq_rx" and "frequency_hz" not in options:
                    settings["frequency_hz"] = _iq_config(ctx)["receivers"][a]["rf_freq_hz"]
            if "frequency_hz" in options:
                old = tx["sensors"][a]["frequency_hz"] if ctx.before[a] == "iq_tx" else _iq_config(ctx)["receivers"][a]["rf_freq_hz"]
                if old != options["frequency_hz"]:
                    invalidated.add(Sensor(ctx.board.host, a))
            if settings:
                transmitters.append(dict(antid=a, **settings))
        payload = {**common, **({"transmitters": transmitters} if transmitters else {})}
        return ConfigurationUpdate(
            before_modes=(lambda: _rpc(ctx.board, "iq/tx", payload)) if payload else None,
            invalidated=invalidated,
        )

    def read(self, ctx):
        state = _rpc(ctx.board, "iq/tx")
        result = {}
        for a in ctx.sensors:
            row = state["sensors"][a]
            result[a] = dict(frequency_hz=row["frequency_hz"], sample_rate_hz=row.get("sample_rate_hz", 80000000), rf_gain=row["rf_gain"], bandwidth_hz=row["bandwidth_mhz"] * 1e6, feed=row["output"])
            if "blanking" in row:
                result[a]["blanking"] = row["blanking"]
        return result


class PulseRadarMode(Mode):
    """One board-wide chirp schedule. IQ RX supplies the synchronized sample grid."""

    name = "pulse_radar"
    min_api = 6
    transmits = True
    waveform = ("start_hz", "stop_hz", "chirp_samples", "shape", "period_chunks", "schedule_offset_ns")

    def open(self, pool):
        from .rx.receiver import IQReceiver

        return IQReceiver(pool)

    def plan(self, ctx, options):
        if len(ctx.sensors) != 8:
            raise ValueError("Configure all eight pulse radar sensors together")
        current = _rpc(ctx.board, "iq/pulse-radar")
        waveform = {key: options.pop(key) for key in self.waveform if key in options}
        pulse = current | waveform
        period = pulse["period_chunks"]
        if type(period) is not int or not 2 <= period <= 32:
            raise ValueError("period_chunks must be an integer from 2 to 32")
        for name, lo, hi in (("start_hz", -40000000, 40000000), ("stop_hz", -40000000, 40000000), ("chirp_samples", 4, 1024)):
            if name in waveform and (type(waveform[name]) is not int or not lo <= waveform[name] <= hi):
                raise ValueError(f"{name} must be an integer from {lo} to {hi}")
        if "schedule_offset_ns" in waveform:
            offsets = waveform["schedule_offset_ns"]
            if not isinstance(offsets, (tuple, list)) or len(offsets) != 8 or any(type(n) is not int or n % 25 or not 0 <= n < 65535 * 25 for n in offsets):
                raise ValueError("Provide eight nonnegative schedule offsets in 25 ns steps below 1638375 ns")
        if pulse["shape"] not in ("linear", "nonlinear"):
            raise ValueError("Unknown pulse shape")
        if options.get("gain_mode", "manual") not in ("manual", "expert"):
            raise ValueError("Pulse radar requires fixed gain")
        if options.get("capture_path", "wifi") != "wifi" or options.get("sample_rate_hz", 40e6) not in (10e6, 20e6, 40e6, 80e6):
            raise ValueError("Pulse radar requires WiFi capture at 10, 20, 40 or 80 MSa/s")
        if "trigger" in options:
            trigger = dict(options["trigger"])
            mode = trigger.get("mode")
            if mode in ("accumulate", "batched_accumulate"):
                size, length = ("vector_chunks", "interval_chunks") if mode == "accumulate" else ("profile_length_chunks", "profile_period_chunks")
                if trigger.get(size, 1) != 1 or trigger.get(length, 0) % (2 * period):
                    raise ValueError("Use one chunk per vector and whole pulse pairs per window")
                if trigger.get("offset_chunks", 0) % (2 * period):
                    raise ValueError("The accumulation offset must start on a positive pulse")
                trigger.update({size: 1}, vector_period_chunks=period, vector_offset_chunks=0, alternate=True)
            elif mode != "interval":
                raise ValueError("Pulse radar requires interval or accumulation capture")
            options["trigger"] = trigger
        rx = IQRxMode().plan(ctx, options)

        def prepare():
            if ctx.board.transmit_authorized:
                _rpc(ctx.board, "iq/tx", {"muted": True})
            # A different period may divide neither the previous window nor
            # its replacement. Bridge the two schedules in interval mode.
            if self.name in ctx.before and period != current["period_chunks"] and "trigger" in options:
                _set_iq_config(ctx.board, {"trigger": {"mode": "interval"}})
            if waveform:
                _rpc(ctx.board, "iq/pulse-radar", waveform)
            if rx.before_modes:
                rx.before_modes()

        return ConfigurationUpdate(before_modes=prepare, invalidated=rx.invalidated)

    def read(self, ctx):
        rows = IQRxMode().read(ctx)
        waveform = _rpc(ctx.board, "iq/pulse-radar")
        for row in rows.values():
            row.update({key: waveform[key] for key in self.waveform})
        return rows

    def start_transmission(self, pool, sensors, *, amplitude):
        if not 0 <= amplitude <= 1:
            raise ValueError("Pulse amplitude must be between 0 and 1")
        plans = []
        for board in pool.boards:
            ids = {s.index for s in sensors if s.host == board.host}
            if not ids:
                continue
            if not board.transmit_authorized:
                raise PermissionError(f"{board.host}: transmission is not authorized")
            if set(board.applied_sensor_modes()) != {self.name}:
                raise ValueError("Pulse radar requires all sensors in pulse_radar mode")
            muted = _rpc(board, "iq/tx")["muted"]
            changes = [{"antid": i, "amplitude": amplitude if i in ids else 0} for i in range(8) if muted or i in ids]
            plans.append((board, changes))
        try:
            for board, changes in plans:
                pool.mode_state(self).setdefault("transmitting", set()).add(board)
                _rpc(board, "iq/tx", {"transmitters": changes, "muted": False})
        except Exception:
            self.close(pool)
            raise

    def stop_transmission(self, pool, sensors):
        errors = []
        for board in pool.boards:
            ids = [s.index for s in sensors if s.host == board.host]
            if not ids:
                continue
            try:
                if len(ids) == 8:
                    _rpc(board, "iq/tx", {"muted": True})
                    pool.mode_state(self).get("transmitting", set()).discard(board)
                else:
                    _rpc(board, "iq/tx", {"transmitters": [{"antid": i, "amplitude": 0} for i in ids]})
            except Exception as error:
                errors.append(error)
        if errors:
            raise errors[0]

    def close(self, pool):
        errors = []
        for board in pool.mode_state(self).get("transmitting", ()):
            try:
                _rpc(board, "iq/tx", {"muted": True})
            except Exception as error:
                errors.append(error)
        if errors:
            raise errors[0]
