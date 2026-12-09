"""A collection of ESPARGOS boards, shared connections and antenna selections."""

from __future__ import annotations

from contextvars import ContextVar
from contextlib import contextmanager
import logging
from threading import RLock, Lock, Event, Thread, current_thread
import time
import math
import socket
import numpy as np
from .layout import Layout

from .array_geometry import ArrayGeometry
from .board import Board
from . import board as board_module
from .clock_group import ClockGroup
from .calibration import Sensor, Calibration, CalibrationError, CalibrationStore
from .iq.rx.stream import receive_sample_rate
from .iq.tx.transmitter import IQTransmitter
from .iq.tx.control import _rpc, _wait

__all__ = ["Pool", "SensorSelection"]


class SensorSelection:
    """A view of sensors owned by a Pool, with no connections of its own.

    ``sensors`` in select() means hardware IDs (0–7) on each selected board,
    or explicit Sensor identities. Nested selections can only narrow a view.
    """

    def __init__(self, pool, sensors):
        self._pool = pool
        self.sensors = tuple(sensors)

    def select(self, *, boards=None, sensors=None):
        owner = self._pool
        names = dict(zip(owner.names, owner.hosts))
        if isinstance(boards, (str, board_module.Board)):
            boards = [boards]
        hosts = set(owner.hosts)
        if boards is not None:
            hosts = set()
            for name in boards:
                if isinstance(name, board_module.Board):
                    name = name.host
                host = names.get(name, name)
                if host not in owner.hosts:
                    raise ValueError(f"Unknown board {name!r}")
                hosts.add(host)
        requested = None if sensors is None else tuple(sensors)
        if requested is not None:
            if all(isinstance(a, Sensor) for a in requested):
                if any(a not in self.sensors or a.host not in hosts for a in requested):
                    raise ValueError("Requested sensors are outside this selection")
                match = lambda a: a in requested
            else:
                if any(type(a) is not int or not 0 <= a < 8 for a in requested):
                    raise ValueError("Use hardware antenna IDs 0–7 or Sensor identities")
                match = lambda a: a.index in requested
        else:
            match = lambda a: True
        selected = tuple(a for a in self.sensors if a.host in hosts and match(a))
        if not selected:
            raise ValueError("Selection contains no antennas")
        return SensorSelection(owner, selected)

    def configure(self, mode=None, **settings):
        """Change the mode and settings of the selected sensors in one validated transaction.

        ``mode`` switches the selected sensors to that mode. ``settings`` belong
        to the mode the sensors are in (or switch to); the mode rejects names
        it does not know. Common names are ``frequency_hz``, ``channel``,
        ``sample_rate_hz``, ``rx_gain``, ``gain_mode``, ``bandwidth_hz`` and
        ``feed`` (``"antenna_r"``, ``"antenna_l"``, ``"reference"``,
        ``"isolated"``, for receivers also ``"random"``). ``None`` leaves a
        setting unchanged. See :doc:`modes` for the settings of each mode.

        Everything is validated on every board before the first write.
        Calibration that the change invalidates is forgotten; calibration that
        survives it is kept. Returns the selection.
        """
        from .configuration import configure

        return configure(self, mode, **settings)

    @property
    def reference(self):
        """The :class:`Reference <espargos.reference.Reference>` radio of the selected sensors' clock group."""
        from .reference import Reference

        owner = self._pool
        group = owner._selected_clock(self.sensors)
        if group not in owner._references:
            owner._references[group] = Reference(owner, group)
        return owner._references[group]

    def configuration(self, *, per_sensor=False):
        """Read the settings of the selected sensors, as accepted by :meth:`configure`.

        Returns one mapping including ``mode`` when the selected sensors agree,
        and raises :class:`ValueError` naming the differing settings otherwise.
        With ``per_sensor=True`` returns ``{Sensor: settings}``. Values are
        plain and JSON-serializable.
        """
        from .configuration import configuration

        return configuration(self, per_sensor=per_sensor)

    def calibrate_tx_rx_delay(self, *, path="reference", reference_delays_s=None, timeout=5.0, method="per_tx"):
        """Measure each IQ transmitter's delay relative to calibrated receivers.

        Temporarily receive calibration probes at 80 MSa/s, then restore the RX
        rate and application waveforms without changing the TX replay length.
        Below 80 MSa/s, select all active RX sensors on each affected board.
        Reference-path delays come from board traces and configured cable lengths.
        For antenna paths, supply {(tx_antenna, rx_antenna): delay_seconds}.
        At least one calibrated IQ receiver and transmitter must be running.
        The default "per_tx" measures each transmitter. Use "group" to infer
        one common delay for internally delay-aligned TX and RX groups.
        Group probing stops when independent transmitters agree and can use
        a sparse mapping of known propagation paths.
        """
        from .iq.calibration.delay import measure

        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be positive and finite")
        owner = self._pool
        with owner._lock:
            owner.open()
            group = owner._selected_clock(self.sensors)
            owner.master_for(group)
            with owner._using_clock(group):
                return measure(owner, self.sensors, path, reference_delays_s, timeout, method=method)

    def _transmitters(self):
        """Selected sensors by transmitting mode: ``{"iq_tx": [...], "wifi": [...]}``."""
        owner = self._pool
        roles = {"iq_tx": [], "wifi": []}
        for board in owner.boards:
            ids = [a.index for a in self.sensors if a.host == board.host]
            if not ids:
                continue
            modes = board.iq.get_config()["modes"] if board.api_version[0] >= 4 else ["wifi"] * 8
            for a in ids:
                if modes[a] not in roles:
                    raise ValueError(f"{board.host} sensor {a} is in {modes[a]} mode, which does not transmit")
                roles[modes[a]].append(Sensor(board.host, a))
        return roles

    def _set_wifi_transmission(self, sensors, active):
        owner = self._pool
        for board in owner.boards:
            ids = {a.index for a in sensors if a.host == board.host}
            if not ids:
                continue
            current = board.wifi_tx.get_config()
            if active:
                if not _rpc(board, "config/transmit-authorization")["authorized"]:
                    raise PermissionError(f"{board.host}: transmission is not authorized")
                if any(current["period_by_antid"][a] <= 0 for a in ids):
                    raise ValueError("Prepare a WiFi schedule with configure(schedule={...}) before starting transmission")
                owner._wifi_tx_boards.add(board)
            board.wifi_tx.set_config({"active_by_antid": [active if a in ids else bool(v) for a, v in enumerate(current["active_by_antid"])]})

    def start_transmission(self, *, amplitude=1.0):
        """Start transmitting what is prepared on the selected sensors.

        IQ transmitters replay their prepared waveform, scaled by
        ``amplitude``. WiFi sensors send their configured schedule. Other
        sensors keep their state: starting a subset of a muted board leaves
        the remaining transmitters silent. This changes neither replay timing
        nor calibration.
        """
        if not math.isfinite(amplitude) or amplitude < 0:
            raise ValueError("amplitude must be nonnegative and finite")
        owner = self._pool
        with owner._lock:
            owner.open()
            roles = self._transmitters()
            iq = roles["iq_tx"]
            if owner._tx is not None and not owner._tx.closed and iq:
                owner._tx.read()
                owner._tx.signals._check_beam_calibration(iq)
            plans = []
            for board in owner.boards:
                ids = {a.index for a in iq if a.host == board.host}
                if not ids:
                    continue
                state = _rpc(board, "iq/tx")
                if any(state["sensors"][a]["applied_mode"] != "iq_tx" or not state["sensors"][a]["samples"] for a in ids):
                    raise ValueError("Prepare a waveform and select IQ TX before starting transmission")
                if not _rpc(board, "config/transmit-authorization")["authorized"]:
                    raise PermissionError(f"{board.host}: transmission is not authorized")
                changes = [{"antid": a, "amplitude": amplitude if a in ids else 0} for a in range(8) if a in ids or state["muted"]]
                expected = {v["antid"]: v["amplitude"] for v in changes if state["sensors"][v["antid"]]["applied_mode"] == "iq_tx"}
                plans.append((board, changes, expected))
            try:
                for board, changes, expected in plans:
                    owner._iq_tx_boards.add(board)
                    _rpc(board, "iq/tx", {"transmitters": changes, "muted": False})

                    def applied(state):
                        return all(state["sensors"][a].get("applied_mode") == "iq_tx" and abs(state["sensors"][a]["applied_amplitude"] - level) < 1e-6 for a, level in expected.items())

                    _wait(board, applied, 10)
                if roles["wifi"]:
                    self._set_wifi_transmission(roles["wifi"], True)
            except Exception:
                for board, _, _ in plans:
                    try:
                        _rpc(board, "iq/tx", {"muted": True})
                    except Exception:
                        pass
                raise

    def stop_transmission(self):
        """Stop the selected sensors' transmissions: IQ replay continues with silence, WiFi schedules pause."""
        owner = self._pool
        with owner._lock:
            owner.open()
            modes = [b.iq.get_config()["modes"] if b.api_version[0] >= 4 else ["wifi"] * 8 for b in owner.boards]
            for board, roles in zip(owner.boards, modes):
                changes = [{"antid": a.index, "amplitude": 0} for a in self.sensors if a.host == board.host and roles[a.index] == "iq_tx"]
                if changes:
                    _rpc(board, "iq/tx", {"transmitters": changes})
                    _wait(board, lambda s, changes=changes: all(not s["sensors"][v["antid"]]["enabled"] or abs(s["sensors"][v["antid"]]["applied_amplitude"]) < 1e-6 for v in changes), 10)
            wifi = [a for a in self.sensors if modes[owner.hosts.index(a.host)][a.index] == "wifi"]
            if wifi:
                self._set_wifi_transmission(wifi, False)

    _CALIBRATION_OPTIONS = {
        "wifi": {"duration": 2},
        "iq_rx": {},
        "iq_tx": {"method": "reciprocity", "path": "reference"},
        "ble": {"samples": 8, "timeout": 8.0, "reference_address": None},
        "wifi_iq": {"timeout": 10},
    }

    def calibrate(self, **options):
        """Measure selected sensors together within each declared clock group.

        Every selected sensor is calibrated in the mode it is in. Options are
        given per mode, keyed by the mode name::

            pool.calibrate(iq_tx={"method": "monitor"}, wifi={"duration": 4})

        ``wifi``: ``duration``. ``iq_tx``: ``method`` ("reciprocity" or
        "monitor") and ``path`` ("reference", "antenna_l", "antenna_r").
        ``ble``: ``samples``, ``timeout``, ``reference_address``.
        ``wifi_iq``: ``timeout``.

        The result is published to :attr:`Pool.calibrations` and returned.
        Validation errors are raised before any hardware changes. When a
        measurement fails after others succeeded, :class:`CalibrationError`
        carries what was measured in ``partial`` and the sensors without a
        new calibration in ``failed``. Their previous corrections are gone.
        """
        settings = {mode: dict(defaults) for mode, defaults in self._CALIBRATION_OPTIONS.items()}
        for mode, values in options.items():
            if mode not in settings:
                raise TypeError(f"calibrate() options are keyed by sensor mode ({', '.join(settings)}), got {mode!r}")
            unknown = set(values) - set(settings[mode])
            if unknown:
                raise TypeError(f"Unknown {mode} calibration option(s): {', '.join(sorted(unknown))}")
            settings[mode].update(values)
        duration, tx_method, path = settings["wifi"]["duration"], settings["iq_tx"]["method"], settings["iq_tx"]["path"]
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError("duration must be positive and finite")
        if tx_method not in ("monitor", "reciprocity") or path not in ("reference", "antenna_l", "antenna_r"):
            raise ValueError("Unknown TX calibration method or signal path")
        if tx_method == "monitor" and path != "reference":
            raise ValueError("Monitor calibration requires the reference path")
        owner = self._pool
        with owner._lock:
            owner.open()
            owner._read_clocks()
            selected = {a.host for a in self.sensors}
            groups = [g for g in owner.clock_groups if selected.intersection(g.hosts)]
            for group in groups:
                try:
                    owner.master_for(group)
                except ValueError:
                    # An external BLE reference generator needs no controller reference. Other modes do.
                    if settings["ble"]["reference_address"] is None:
                        raise
            result = Calibration()
            owner._calibrating += 1
            try:
                for group in groups:
                    selection = self.select(boards=group.hosts)
                    progress = []
                    try:
                        with owner._using_clock(group):
                            selection._calibrate_group(settings, progress)
                    except Exception as error:
                        error.add_note("Clock group: " + ", ".join(group.hosts))
                        for measured in progress:
                            result = result.merge(measured)
                        if not result.groups or isinstance(error, CalibrationError) and error.partial is not None:
                            raise
                        done = {c.state.sensor for g in result.groups for c in g.corrections}
                        failed = tuple(a for a in self.sensors if a not in done)
                        raise CalibrationError(f"Calibration failed for {len(failed)} of {len(self.sensors)} sensors: {error}", partial=result, failed=failed) from error
                    for measured in progress:
                        result = result.merge(measured)
            finally:
                owner._calibrating -= 1
            return result

    def _calibrate_group(self, settings, progress):
        owner = self._pool
        tx_method, path = settings["iq_tx"]["method"], settings["iq_tx"]["path"]
        configs = [b.iq.get_config() if b.api_version[0] >= 4 else {"modes": ["wifi"] * 8} for b in owner.boards]
        owner._refresh_receivers(configs)
        selected = set(self.sensors)
        roles = {Sensor(b.host, a): c["modes"][a] for b, c in zip(owner.boards, configs) for a in range(8)}
        wifi_selected = {a for a in selected if roles[a] == "wifi"}
        iq_selected = {a for a in selected if roles[a] in ("iq_rx", "iq_tx")}
        packets = [(mode, members) for mode in ("ble", "wifi_iq") if (members := sorted((a for a in selected if roles[a] == mode), key=self.sensors.index))]
        group = owner._selected_clock(self.sensors)
        if group in owner._clock_errors and any(roles[a] != "ble" for a in selected):
            raise ValueError(owner._clock_errors[group])
        unsupported = {roles[a] for a in selected} - set(self._CALIBRATION_OPTIONS)
        if unsupported:
            raise ValueError(f"No calibration for sensor modes {sorted(unsupported)}")
        # Validate every role before any acquisition starts.
        tx_states = [_rpc(b, "iq/tx") for b in owner.boards] if iq_selected else []
        keys = []
        iq_rates = set()
        for bi, (board, config) in enumerate(zip(owner.boards, configs)):
            if "iq_tx" in config["modes"] and any(a.host == board.host for a in iq_selected) and any(s.get("stream_session") or s.get("steer_active_beams") for s in tx_states[bi]["sensors"]):
                raise RuntimeError(f"{board.host}: close the TX stream writer and stop any steering sweep before calibrating")
            for a in range(8):
                sensor = Sensor(board.host, a)
                if sensor in iq_selected:
                    direction = "tx" if roles[sensor] == "iq_tx" else "rx"
                    frequency = tx_states[bi]["sensors"][a]["frequency_hz"] if direction == "tx" else config["receivers"][a]["rf_freq_hz"]
                    keys.append((sensor, direction, frequency))
                    if direction == "rx":
                        iq_rates.add(receive_sample_rate(config))
        # An IQ measurement re-locks its sensors, so it cannot extend a group it only partly covers.
        owner.calibrations.snapshot._check_replacement(keys)
        if iq_selected:
            from .iq.calibration.scope import CalibrationScope
            from .iq.calibration.orchestration import calibrate, snapshot

            tx_selected = [a for a in iq_selected if roles[a] == "iq_tx"]
            if tx_selected and tx_method == "reciprocity" and len(tx_selected) < 2:
                raise ValueError("Reciprocity calibration requires at least two selected IQ transmitters")
            centers = {frequency for _, _, frequency in keys}
            if len(centers) != 1 or len(iq_rates) > 1:
                raise ValueError("Selected IQ sensors require one frequency and RX sample rate")
            scope = CalibrationScope(owner.iq_rx, iq_selected)
            scope.check_sync(configs)
            cables = owner.reference_cables
            try:
                if tx_selected:
                    measured = calibrate(owner.iq_rx, method=tx_method, path=path, scope=scope, **cables)
                else:
                    owner.iq_rx._sync(center_hz=next(iter(centers)), scope=scope, publish=False, **cables)
                    measured = snapshot(owner.iq_rx, scope=scope)
            except Exception:
                owner._forget_calibration(iq_selected)
                raise
            owner._publish_calibration(measured)
            progress.append(measured)
            if owner._receivers.get("wifi") is not None:
                owner._receivers.get("wifi").invalidate_calibration(sensors=iq_selected)
        if wifi_selected:
            from .wifi.native.scoped_calibration import calibrate

            try:
                measured = calibrate(owner.wifi, sensors=wifi_selected, duration=settings["wifi"]["duration"], run_in_thread=not owner.wifi.processing, **owner.reference_cables)
            except Exception:
                owner._forget_calibration(wifi_selected, mode="wifi")
                raise
            owner._publish_calibration(measured)
            progress.append(measured)
        for mode, members in packets:
            progress.append(owner.get_receiver(mode)._calibrate(members, **settings[mode]))
        if owner._tx is not None and not owner._tx.closed:
            owner._tx.read()


class Aperture(SensorSelection):
    """Antennas on one physical panel and their geometry in pool data."""

    def __init__(self, owner, names, geometry):
        super().__init__(owner, owner.select(boards=names).sensors)
        self.geometry = geometry


class Pool(SensorSelection):
    """An ESPARGOS system with one owner for all board connections.

    Construction and from_config() perform no hardware I/O. Use as a context
    manager or call open()/close(). Selection views never close the owner.
    ``iq`` exposes IQ reception and ``wifi`` combines WiFi reception and transmission. ``tx`` exposes the existing
    waveform/beam controls over those same boards. Creating a TX controller
    leaves transmission muted. Operations are blocking.
    """

    def __init__(self, boards=None, *, clock_groups=None):
        """Pass boards on one clock or declare multiple independent clock groups."""
        if (boards is None) == (clock_groups is None):
            raise ValueError("Pass either boards or clock_groups")
        groups = (ClockGroup(boards),) if boards is not None else tuple(clock_groups)
        if not groups or not all(isinstance(g, ClockGroup) for g in groups):
            raise ValueError("clock_groups must contain ClockGroup objects")
        hosts = [h for g in groups for h in g.hosts]
        self._initialize(hosts, hosts, groups)

    def _initialize(self, hosts, names, groups):
        self.hosts, self.names = list(hosts), list(names)
        self.apertures = {}
        self._default_geometry = ArrayGeometry(hosts)
        self.reference_cables = dict(cable_lengths=None, cable_velocity_factors=None)
        self.clock_groups = tuple(groups)
        self._clock_by_host = {}
        self._provided = {}
        self._masters = {}
        self._clock_errors = {}
        self._active_clock = ContextVar("calibration_clock", default=None)
        for group in self.clock_groups:
            for host in group.hosts:
                if host in self._clock_by_host:
                    raise ValueError(f"{host} belongs to multiple clock groups")
                self._clock_by_host[host] = group
            for board in (*group.boards, group.master):
                if isinstance(board, board_module.Board):
                    self._provided[board.host] = board
        if sorted(h for g in groups for h in g.hosts) != sorted(self.hosts):
            raise ValueError("Clock groups must cover every measurement board exactly once")
        self.boards = []
        self._opened = False
        self._receivers = {}
        self._tx = None
        self._monitors = {}
        self._iq_tx_boards = set()
        self._references = {}
        self._wifi_tx_boards = set()
        self._reference_boards = set()
        self._closed = False
        self._lock = RLock()
        self._run_lock = Lock()
        self._processing_stop = Event()
        self._processing_stop.set()
        self._processing_thread = None
        self._calibrations = CalibrationStore(self)
        self._calibrating = 0
        super().__init__(self, [Sensor(h, a) for h in self.hosts for a in range(8)])

    @classmethod
    def from_config(cls, config, *, hosts=None):
        """Read an array layout from a YAML file or an equivalent dict.

        Optional host overrides follow the named board order in the file.
        Optional clock_groups refer to the measurement boards by layout name.
        Demo-specific YAML sections are ignored. No modes or TX are enabled.
        """
        layout = Layout(config, hosts)
        pool = cls.__new__(cls)
        pool._initialize(layout.hosts, layout.names, layout.groups)
        pool.reference_cables = dict(cable_lengths=layout.lengths, cable_velocity_factors=layout.factors)
        pool.apertures = {name: Aperture(pool, members, geometry) for name, (members, geometry) in layout.apertures.items()}
        return pool

    @property
    def geometry(self):
        """Geometry of the sole aperture, or board-local geometry for a standalone board."""
        if len(self.apertures) > 1:
            raise ValueError("Select a named aperture from pool.apertures for grid operations")
        return next(iter(self.apertures.values())).geometry if self.apertures else self._default_geometry

    @property
    def indexing_matrix(self):
        return self.geometry.indices

    @property
    def occupancy_mask(self):
        """Occupied antenna positions in the layout, or None without a layout."""
        return self.geometry.occupancy_mask

    @property
    def antenna_orientations(self):
        return self.geometry.orientations

    def open(self, *, transports=None):
        with self._lock:
            if self._closed:
                raise RuntimeError("Pool is closed; create a new Pool to reconnect")
            if self._opened:
                return self
            try:
                for name, host in zip(self.names, self.hosts):
                    target = f"board {host}" if name == host else f"board {name} ({host})"
                    operation = "connect to"
                    board = self._provided.get(host)
                    if board is None:
                        board = Board(host)
                    self.boards.append(board)
                    operation = "start the sensor stream on"
                    board.start(transports=transports)
                self._read_clocks()
                self._transports = transports
                self._opened = True
            except Exception as error:
                try:
                    self.close()
                except Exception as cleanup:
                    error.add_note(str(cleanup))
                if isinstance(error, (OSError, board_module.EspargosStreamConnectionError)):
                    reason = str(error) or type(error).__name__
                    if isinstance(error, socket.gaierror):
                        reason = f"hostname lookup failed: {reason}"
                    message = f"Could not {operation} {target}: {reason}"
                    if isinstance(error, TimeoutError):
                        raise TimeoutError(message) from error
                    raise ConnectionError(message) from error
                raise
            return self

    def _read_clocks(self):
        sources = {}
        boards = {b.host: b for b in self.boards}
        for host, board in boards.items():
            try:
                sources[host] = board.wifi_rx.get_config()["calib-source"]
            except (KeyError, OSError, board_module.EspargosHTTPStatusError, board_module.EspargosUnexpectedResponseError) as error:
                logging.getLogger(__name__).debug("Cannot read clock source on %s: %s", host, error)
                sources[host] = None
        masters, errors = {}, {}
        for group in self.clock_groups:
            try:
                masters[group] = boards[group._resolve_master(sources)]
            except ValueError as error:
                errors[group] = str(error)
                logging.getLogger(__name__).warning("%s", error)
        changed = [(group, board) for group, board in self._masters.items() if masters.get(group) is not board]
        self._clock_errors, self._masters = errors, masters
        for group, previous in changed:
            self._invalidate_clock(group)
            if previous in self._monitors:
                monitor = self._monitors.pop(previous)
                try:
                    _rpc(previous, "iq/monitor", {"enabled": False})
                finally:
                    monitor.close()

    def _invalidate_clock(self, group):
        sensors = self.select(boards=group.hosts).sensors
        self._forget_calibration(sensors)
        for receiver in tuple(self._receivers.values()):
            invalidate = getattr(receiver, "_invalidate", None)
            if invalidate is not None:
                invalidate(sensors)

    def master_for(self, group):
        """Return the validated clock source of a group in this pool."""
        if self._closed or not self._opened:
            self.open()
        if group in self._clock_errors:
            raise ValueError(self._clock_errors[group])
        if group not in self._masters:
            raise ValueError("Clock group is outside this pool")
        return self._masters[group]

    @contextmanager
    def _using_clock(self, group):
        """Route calibration commands to this group's master for the duration of a measurement."""
        token = self._active_clock.set(group)
        try:
            yield
        finally:
            self._active_clock.reset(token)

    def _operation_clock(self):
        group = self._active_clock.get()
        return group if group is not None else self._selected_clock(self.sensors)

    def _selected_clock(self, sensors):
        groups = {self._clock_by_host[a.host] for a in sensors}
        if len(groups) != 1:
            raise ValueError("Select sensors in one clock group for this operation: " + str([g.hosts for g in groups]))
        return groups.pop()

    def reconnect(self):
        """Restart shared streams after a device reboot or connection failure."""
        with self._lock:
            self.open()
            for board in self.boards:
                board.stop()
                board.start(transports=self._transports)
            self._read_clocks()

    def reboot(self):
        """Reboot every board. Call reconnect() once the devices are reachable."""
        with self._lock:
            self.open()
            for group in self.clock_groups:
                self._invalidate_clock(group)
            for board in self.boards:
                board.reboot()

    def _publish_calibration(self, measured):
        self._calibrations.publish(measured)

    def _forget_calibration(self, sensors, *, mode=None):
        self._calibrations.forget(tuple(sensors), mode=mode)

    @property
    def _phase_delay_calibration(self):
        return self._calibrations.snapshot

    @_phase_delay_calibration.setter
    def _phase_delay_calibration(self, calibration):
        self._calibrations._replace(calibration)

    @property
    def calibrations(self):
        """The pool's :class:`CalibrationStore <espargos.calibration.CalibrationStore>`: the active calibration groups of every mode."""
        return self._calibrations

    @property
    def calibrating(self):
        """Whether a calibration measurement is in progress on this pool."""
        return self._calibrating > 0

    def _tracked_states(self):
        """Current state of each sensor as last observed by its receiver, without hardware I/O."""
        states = {}
        for receiver in tuple(self._receivers.values()):
            tracked = getattr(receiver, "_tracked_states", None)
            if tracked is not None:
                states.update(tracked())
        return states

    def _refresh_receivers(self, configs=None):
        """Snapshot operating roles outside the callback thread."""
        if not self._receivers:
            return
        if configs is None:
            configs = [b.iq.get_config() if b.api_version[0] >= 4 else {"modes": ["wifi"] * 8} for b in self.boards]
        for name, receiver in tuple(self._receivers.items()):
            mode = self._receiver_factories[name][1]
            if mode is None:
                continue
            expected = np.zeros((len(self.boards), 2, 4), dtype=bool)
            for i, (board, config) in enumerate(zip(self.boards, configs)):
                for antenna, role in enumerate(config["modes"]):
                    expected[i, *board.revision.sensor_index_to_row_col(antenna)] = role == mode
            receiver._expected = expected

    _receiver_factories = {}
    _receiver_factories_lock = RLock()

    @staticmethod
    def register_configuration(mode, planner):
        """Register a read-only planner returning a prepared ConfigurationUpdate."""
        from .configuration import register_configuration

        register_configuration(mode, planner)

    @classmethod
    def register_receiver(cls, name, factory, *, sensor_mode=None):
        """Register a lazy pool-owned receiver, like Board.register_capability.

        The factory takes this Pool and returns a ClusterAssembler. The pool
        owns processing and subscription cleanup. Registration never changes
        hardware. sensor_mode optionally supplies the active-antenna mask.
        """
        if not isinstance(name, str) or not name.isidentifier() or name.startswith("_"):
            raise ValueError("Receiver name must be a public Python identifier")
        if not callable(factory):
            raise TypeError("Receiver factory must be callable")
        with cls._receiver_factories_lock:
            previous = cls._receiver_factories.get(name)
            entry = factory, sensor_mode
            if previous is not None and previous != entry:
                raise ValueError(f"Receiver {name!r} is already registered")
            cls._receiver_factories[name] = entry

    def get_receiver(self, name):
        """Get a receiver without changing sensor modes or radio configuration."""
        with self._lock:
            with self._receiver_factories_lock:
                entry = self._receiver_factories.get(name)
            if entry is None:
                raise KeyError(f"Unknown receiver {name!r}")
            self.open()
            if name not in self._receivers:
                receiver = entry[0](self)
                self._receivers[name] = receiver
                try:
                    self._refresh_receivers()
                except Exception:
                    self._receivers.pop(name)
                    receiver._close()
                    raise
            return self._receivers[name]

    @property
    def iq_rx(self):
        return self.get_receiver("iq_rx")

    @property
    def wifi(self):
        return self.get_receiver("wifi")

    @property
    def wifi_iq(self):
        return self.get_receiver("wifi_iq")

    @property
    def ble(self):
        return self.get_receiver("ble")

    @property
    def iq_tx(self):
        with self._lock:
            self.open()
            if self._tx is None or self._tx.closed:
                self._tx = IQTransmitter(self)
            return self._tx

    def refresh_calibration(self, timeout=5.0):
        """Retain IQ calibration after same-frequency RX/TX mode switches.

        Read fresh sample origins and apply the corresponding TX correction.
        RX capture briefly uses interval mode, then restores its trigger.
        Configure radios through this pool while using retained calibration.
        Changes from another client or direct board calls require recalibration.
        """
        from .iq.calibration.refresh import refresh

        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be positive and finite")
        with self._lock:
            self.open()
            if not self._phase_delay_calibration.groups:
                return self.calibrations
            self._read_clocks()
            if not self._phase_delay_calibration.groups:
                return self.calibrations
            for group in self.calibrations.groups:
                if group.clock_group is not None:
                    self.master_for(group.clock_group)
            return refresh(self, timeout)

    def _open_monitor(self, board):
        from .iq.calibration.reference_monitor import ReferenceMonitor

        return ReferenceMonitor(board)

    def configure_monitor(self, config, *, clock_group=None):
        """Configure a master’s reference monitor. Specify its clock group in a multi-clock pool."""

        with self._lock:
            self.open()
            group = clock_group or self._operation_clock()
            board = self.master_for(group)
            current = self._monitors.get(board)
            if not config.get("enabled", True):
                _rpc(board, "iq/monitor", {"enabled": False})
                if current is not None:
                    current.close()
                    del self._monitors[board]
                return None
            monitor = current or self._open_monitor(board)
            try:
                _rpc(board, "iq/monitor", {**config, "enabled": True})
            except Exception:
                if current is None:
                    monitor.close()
                raise
            self._monitors[board] = monitor
            return monitor

    @property
    def processing(self):
        """Whether the shared background processing worker is running."""
        return not self._processing_stop.is_set()

    def start_processing(self):
        """Process all instantiated receivers in one background thread.

        Receivers created later participate automatically. Callbacks should
        return promptly, since a slow callback delays the other receive paths.
        """
        with self._lock:
            self.open()
            if self.processing:
                return
            if self._processing_thread is not None and self._processing_thread.is_alive():
                raise RuntimeError("Processing is still stopping")
            if self._run_lock.locked():
                raise RuntimeError("Pool.run() is already active")
            self._processing_stop.clear()
            self._processing_thread = Thread(target=self._processing_loop, name="espargos-processing", daemon=True)
            self._processing_thread.start()

    def stop_processing(self):
        """Stop callback processing without closing board connections."""
        with self._lock:
            self._processing_stop.set()
            thread = self._processing_thread
        if thread is not None and thread is not current_thread():
            thread.join()

    def _processing_loop(self):
        try:
            while not self._processing_stop.is_set():
                if not self._process():
                    self._processing_stop.wait(0.005)
        finally:
            self._processing_stop.set()

    def _process(self):
        count = 0
        for receiver in tuple(self._receivers.values()):
            if self._closed:
                break
            if receiver is not None:
                count += receiver._run(timeout=0)
        return count

    def run(self, timeout=0.005):
        """Process all instantiated receivers once, for programs without a worker.

        Do not call this while background processing is active. A timeout
        bounds the wait for data, not the time spent executing callbacks.
        """
        if timeout < 0:
            raise ValueError("timeout must be non-negative")
        with self._lock:
            self.open()
            if self.processing:
                raise RuntimeError("Stop background processing before calling Pool.run()")
            if not self._run_lock.acquire(blocking=False):
                raise RuntimeError("Pool.run() must not be called concurrently or reentrantly")
        try:
            deadline = time.monotonic() + timeout
            while True:
                count = self._process()
                remaining = deadline - time.monotonic()
                if count or remaining <= 0 or self._closed:
                    return count
                time.sleep(min(0.005, remaining))
        finally:
            self._run_lock.release()

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self.stop_processing()
        errors = []

        def attempt(fn):
            try:
                fn()
            except Exception as e:
                errors.append(e)

        for board, monitor in self._monitors.items():
            attempt(lambda b=board: _rpc(b, "iq/monitor", {"enabled": False}))
            attempt(monitor.close)
        self._monitors.clear()
        if self._tx is not None and not self._tx.closed:
            attempt(self._tx.close)
        else:
            for b in self._iq_tx_boards:
                attempt(lambda b=b: _rpc(b, "iq/tx", {"muted": True}))
        # Receive-only pools must not change unrelated transmitters or REF sources.
        for b in self._wifi_tx_boards:
            attempt(lambda b=b: b.wifi_tx.set_config({"active_by_antid": [False] * 8}))
        for b in self._reference_boards:
            attempt(b.iq.set_reference)
        for pool in tuple(self._receivers.values()):
            if pool is not None:
                attempt(pool._close)
        for b in self.boards:
            attempt(b.close)
        for b in self._provided.values():
            if b not in self.boards:
                attempt(b.close)
        if errors:
            raise ExceptionGroup("Pool shutdown failed", errors)

    def __enter__(self):
        return self.open()

    def __exit__(self, exc_type, exc, traceback):
        try:
            self.close()
        except Exception as cleanup:
            if exc is None:
                raise
            exc.add_note(str(cleanup))
