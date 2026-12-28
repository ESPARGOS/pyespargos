"""A collection of ESPARGOS boards, shared connections and sensor selections."""

from __future__ import annotations

from contextvars import ContextVar
from contextlib import ExitStack, contextmanager
import logging
from collections.abc import Mapping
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
from .delivery.board_clocks import BoardClocks
from .calibration import Sensor, Calibration, CalibrationError, CalibrationProcedure, CalibrationStore
from .modes import CalibrationContext, Mode, get_mode, registered_modes
from espargos.wifi.native import control as wifi_control

__all__ = ["Pool", "SensorSelection"]


class SensorSelection:
    """A view of sensors owned by a Pool, with no connections of its own.

    :meth:`select` narrows a view and ``|`` combines two views of one pool.
    """

    def __init__(self, pool, sensors):
        self._pool = pool
        self.sensors = tuple(sensors)

    def select(self, *, boards=None, sensors=None) -> SensorSelection:
        """Narrow this selection to some of its boards or sensors.

        ``boards`` is one board or a list of boards, each given as its name
        from the configuration file, its address or its
        :class:`Board <espargos.board.Board>` object. ``sensors`` takes one of
        three forms:

        * Hardware indices 0–7, which apply to every selected board:
          ``select(boards="ba1", sensors=[0, 2, 5])``.
        * A mapping from board to indices, for different sensors on
          different boards: ``select(sensors={"ba1": [0], "ba2": [5]})``.
        * :class:`Sensor <espargos.calibration.Sensor>` identities.

        Selections of the same pool combine with ``|``. A selection can only
        narrow the one it is called on, and an empty result raises ValueError.
        """
        owner = self._pool
        names = dict(zip(owner.names, owner.hosts))

        def host_of(name):
            if isinstance(name, board_module.Board):
                name = name.host
            host = names.get(name, name)
            if host not in owner.hosts:
                raise ValueError(f"Unknown board {name!r}")
            return host

        def indices_of(values):
            values = tuple(values)
            if any(isinstance(a, bool) or not isinstance(a, (int, np.integer)) or not 0 <= a < 8 for a in values):
                raise ValueError("Use hardware sensor IDs 0–7 or Sensor identities")
            return values

        if isinstance(boards, (str, board_module.Board)):
            boards = [boards]
        hosts = set(owner.hosts) if boards is None else {host_of(name) for name in boards}
        if isinstance(sensors, Mapping):
            if boards is not None:
                raise ValueError("A mapping of sensors names its boards. Do not pass boards as well")
            requested = {Sensor(host_of(name), int(a)) for name, ids in sensors.items() for a in indices_of([ids] if isinstance(ids, (int, np.integer)) else ids)}
            if any(a not in self.sensors for a in requested):
                raise ValueError("Requested sensors are outside this selection")
            match = lambda a: a in requested
        elif sensors is not None:
            requested = tuple(sensors)
            if requested and all(isinstance(a, Sensor) for a in requested):
                requested = {Sensor(names.get(a.host, a.host), a.index) for a in requested}
                if any(a not in self.sensors or a.host not in hosts for a in requested):
                    raise ValueError("Requested sensors are outside this selection")
                match = lambda a: a in requested
            else:
                requested = indices_of(requested)
                match = lambda a: a.index in requested
        else:
            match = lambda a: True
        selected = tuple(a for a in self.sensors if a.host in hosts and match(a))
        if not selected:
            raise ValueError("Selection contains no sensors")
        return SensorSelection(owner, selected)

    def __or__(self, other):
        """The sensors of either selection, in the pool's sensor order."""
        if not isinstance(other, SensorSelection):
            return NotImplemented
        if other._pool is not self._pool:
            raise ValueError("Selections of different pools cannot be combined")
        chosen = set(self.sensors) | set(other.sensors)
        return SensorSelection(self._pool, tuple(a for a in self._pool.sensors if a in chosen))

    def configure(self, mode=None, **settings) -> SensorSelection:
        """Change the mode and settings of the selected sensors in one validated transaction.

        ``mode`` switches the selected sensors to that mode. ``settings`` belong
        to a mode: a call can only change settings of the mode the sensors are
        in, or of the mode it switches them to. Any other name raises
        ``ValueError``. Common names are ``frequency_hz``, ``channel``,
        ``sample_rate_hz``, ``rx_gain``, ``gain_mode``, ``bandwidth_hz`` and
        ``feed`` (``"antenna_r"``, ``"antenna_l"``, ``"reference"``,
        ``"isolated"``, for receivers also ``"random"``). ``None`` leaves a
        setting unchanged except for ``blanking=None``, which disables RF blanking. See :doc:`/modes` for the settings of each mode.

        Everything is validated on every board before the first write.
        Calibration that the change invalidates is forgotten. Calibration that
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

    def configuration(self, *, per_sensor=False) -> dict:
        """Read the settings of the selected sensors, as accepted by :meth:`configure`.

        Returns one mapping including ``mode`` when the selected sensors agree,
        and raises :class:`ValueError` naming the differing settings otherwise.
        With ``per_sensor=True`` returns ``{Sensor: settings}``. Values are
        plain and JSON-serializable.
        """
        from .configuration import configuration

        return configuration(self, per_sensor=per_sensor)

    def _by_mode(self):
        """The selected sensors by the mode they are in, as ``{Mode: [Sensor, ...]}`` in registration order."""
        owner = self._pool
        names = {}
        for board in owner.boards:
            ids = [a for a in self.sensors if a.host == board.host]
            if ids:
                table = board.sensor_modes()
                for a in ids:
                    names.setdefault(table[a.index], []).append(a)
        unknown = [name for name in names if name not in {m.name for m in registered_modes()}]
        if unknown:
            raise ValueError(f"Unknown sensor mode {unknown[0]!r}")
        return {mode: names[mode.name] for mode in registered_modes() if mode.name in names}

    def start_transmission(self, *, amplitude=1.0) -> None:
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
            selected = self._by_mode()
            for mode, sensors in selected.items():
                if not mode.transmits:
                    raise ValueError(f"{sensors[0].host} sensor {sensors[0].index} is in {mode.name} mode, which does not transmit")
            started = []
            try:
                for mode, sensors in selected.items():
                    mode.start_transmission(owner, sensors, amplitude=amplitude)
                    started.append((mode, sensors))
            except Exception:
                for mode, sensors in started:
                    try:
                        mode.stop_transmission(owner, sensors)
                    except Exception:
                        pass
                raise

    def stop_transmission(self) -> None:
        """Stop the transmissions of the selected sensors. IQ replay continues with silence and WiFi schedules pause."""
        owner = self._pool
        with owner._lock:
            owner.open()
            for mode, sensors in self._by_mode().items():
                if mode.transmits:
                    mode.stop_transmission(owner, sensors)

    def calibrate(self, *procedures) -> Calibration:
        """Run calibration procedures on the selected sensors, within each clock group.

        Without arguments, every selected sensor gets the most complete
        calibration its setup allows, with default options: receivers are
        calibrated among themselves, transmitters among themselves, and where
        calibrated transmitters and receivers share a clock group the delay
        between them is measured too. That last step only involves sensors
        that transmit: IQ sensors in ``iq_tx`` mode and WiFi sensors whose
        schedule is running. It is left out where it cannot run.

        Pass :class:`CalibrationProcedure <espargos.calibration.CalibrationProcedure>`
        objects to choose the measurements and their options yourself::

            pool.calibrate(espargos.wifi.WiFiReference(duration=1))

        Each procedure measures the selected sensors of its modes, in the
        order given. A procedure that matches no selected sensor raises
        ValueError.

        What was measured is stored in :attr:`Pool.calibrations` and
        returned. :meth:`require_calibration` tells whether a calibration
        level has been reached. Validation errors are raised before any
        hardware changes. When a measurement fails after others succeeded,
        :class:`CalibrationError` carries what was measured in ``partial``
        and the sensors without a new calibration in ``failed``. Their
        previous corrections are gone.
        """
        for procedure in procedures:
            if not isinstance(procedure, CalibrationProcedure):
                raise TypeError(f"calibrate() takes CalibrationProcedure objects, got {procedure!r}")
        owner = self._pool
        with owner._lock:
            owner.open()
            owner._read_clocks()
            selected = {a.host for a in self.sensors}
            groups = [g for g in owner.clock_groups if selected.intersection(g.hosts)]
            tables = [b.sensor_modes() for b in owner.boards]
            roles = {Sensor(b.host, a): table[a] for b, table in zip(owner.boards, tables) for a in range(8)}
            # Every clock group is planned and checked before the first one is measured.
            plans = []
            for group in groups:
                context = CalibrationContext(owner, roles, group)
                sensors = tuple(a for a in self.sensors if a.host in group.hosts)
                if procedures:
                    steps = [(procedure, procedure.members(context, sensors), False) for procedure in procedures]
                else:
                    chosen = [procedure for mode in registered_modes() for procedure in mode.default_procedures(context, sensors)]
                    # Procedures that relate calibrated sensors run after the ones that calibrate them.
                    chosen = [p for p in chosen if not p.extends] + [p for p in chosen if p.extends]
                    steps = [(procedure, procedure.members(context, sensors), procedure.extends) for procedure in chosen]
                    covered = {a for procedure, members, _ in steps if not procedure.extends for a in members}
                    unsupported = sorted({roles[a] for a in sensors if a not in covered and a not in context.unavailable})
                    if unsupported:
                        raise ValueError(f"No calibration for sensor modes {unsupported}")
                    for reason in dict.fromkeys(context.unavailable.values()):
                        left_out = [a for a in sensors if context.unavailable.get(a) == reason and a not in covered]
                        if not left_out:
                            continue
                        names = ", ".join(f"{a.host}/{a.index}" for a in left_out)
                        if not covered:
                            raise ValueError(f"Cannot calibrate {names}: {reason}")
                        logging.getLogger("pyespargos.pool").warning("Not calibrating %s: %s", names, reason)
                plans.append((group, context, [step for step in steps if step[1]]))
            for procedure in procedures:
                if not any(step[0] is procedure for _, _, steps in plans for step in steps):
                    raise ValueError(f"{procedure!r} measures sensors in {' or '.join(procedure.modes)} mode, and none is selected")
            for group, context, steps in plans:
                if any(procedure.needs_reference for procedure, _, _ in steps):
                    owner.master_for(group)
            owner._refresh_endpoints(tables)
            for group, context, steps in plans:
                measured = set()
                for procedure, members, optional in steps:
                    # A step that relates calibrated sensors is checked once the steps before it have calibrated them.
                    # Without arguments, it is then left out when the setup does not allow it.
                    if not optional and not (procedure.extends and measured.intersection(members)):
                        with owner._using_clock(group):
                            procedure.check(context, members)
                    if not procedure.extends:
                        measured.update(members)
            result = Calibration()
            owner._calibrating += 1
            try:
                for group, context, steps in plans:
                    progress = []
                    try:
                        with owner._using_clock(group), ExitStack() as sessions:
                            # Procedures that share a session keep its settings for all of their steps.
                            shared = {}
                            for procedure, members, _ in steps:
                                if procedure.session is not None:
                                    known = shared.setdefault(procedure.session, [])
                                    known.extend([a for a in members if a not in known])
                            for session, members in shared.items():
                                sessions.enter_context(session(context, tuple(members)))
                            try:
                                for procedure, members, optional in steps:
                                    if procedure.extends:
                                        try:
                                            procedure.check(context, members)
                                        except ValueError as reason:
                                            if not optional:
                                                raise
                                            logging.getLogger("pyespargos.pool").info("Leaving out %r: %s", procedure, reason)
                                            continue
                                    progress.append(procedure.run(context, members))
                            finally:
                                # A measurement switches sensor modes, also when it fails.
                                owner._refresh_endpoints()
                    except Exception as error:
                        error.add_note("Clock group: " + ", ".join(group.hosts))
                        for measured in progress:
                            result = result.merge(measured)
                        if isinstance(error, CalibrationError) and error.partial is not None:
                            raise
                        done = {sensor for g in result.groups for sensor in g.sensors}
                        done.update(b.sensor for b in result.blanking)
                        if not done:
                            raise
                        failed = tuple(a for a in self.sensors if a not in done)
                        message = f"Calibration failed for {len(failed)} of {len(self.sensors)} sensors: {error}" if failed else f"Calibration is incomplete: {error}"
                        raise CalibrationError(message, partial=result, failed=failed) from error
                    for measured in progress:
                        result = result.merge(measured)
            finally:
                owner._calibrating -= 1
            return result

    def calibration_provides(self) -> frozenset[str]:
        """The calibration levels reached for the selected sensors right now, as a frozenset.

        ``"FR"``: the receivers share a phase and delay reference. ``"FT"``:
        the transmitters do. ``"R"``: the transmit-to-receive relation of the
        sensors is known relative to each other. ``"F-delay"``: the delay
        from every transmitter to every receiver is known. ``"F"``: FR, FT
        and the delay and phase from every transmitter to every receiver.
        See :doc:`/calibration-methods`. No hardware is accessed.
        """
        return self._pool.calibrations.provides(self)

    def require_calibration(self, levels) -> None:
        """Raise :class:`CalibrationError` unless the selected sensors reach ``levels`` right now.

        ``levels`` joins level names with ``+``, for example ``"FR"`` or
        ``"FR+FT+F-delay"``. The error names what is missing. A level that
        cannot apply to the selected sensors, such as ``"FT"`` for sensors
        that only receive, raises ValueError. The selection need not be one
        that was calibrated together: measurements of different selections
        combine when they share sensors. No hardware is accessed.
        """
        self._pool.calibrations.require(self, levels)


class Aperture(SensorSelection):
    """Sensors on one physical panel and their geometry in pool data."""

    def __init__(self, owner, names, geometry):
        super().__init__(owner, owner.select(boards=names).sensors)
        self.geometry = geometry


class Pool(SensorSelection):
    """An ESPARGOS system with one owner for all board connections.

    Construction and from_config() perform no hardware I/O. Use as a context
    manager or call open()/close(). Selection views never close the owner.
    Each sensor mode has an endpoint on the pool under the mode's name:
    ``pool.wifi``, ``pool.wifi_iq``, ``pool.ble``, ``pool.iq_rx`` and
    ``pool.iq_tx``. Creating one changes no hardware. Operations are blocking.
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
        #: Per-board ``(frequency_hz, phases_rad, delays_s)`` from the layout, added to measured receive corrections.
        self.installation_residual = {}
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
        self._endpoints = {}
        # Offsets between the boards' timestamp counters, shared by the packet receivers.
        self._board_clocks = BoardClocks()
        self._mode_state = {}
        self._references = {}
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
    def from_config(cls, config, *, hosts=None) -> Pool:
        """Read an array layout from a YAML file or an equivalent dict.

        Optional host overrides follow the named board order in the file.
        Optional clock_groups refer to the measurement boards by layout name.
        Demo-specific YAML sections are ignored. This does not change sensor modes or enable transmission.
        """
        layout = Layout(config, hosts)
        pool = cls.__new__(cls)
        pool._initialize(layout.hosts, layout.names, layout.groups)
        pool.reference_cables = dict(cable_lengths=layout.lengths, cable_velocity_factors=layout.factors)
        pool.installation_residual = dict(layout.installation_residual)
        pool.apertures = {name: Aperture(pool, members, geometry) for name, (members, geometry) in layout.apertures.items()}
        return pool

    @property
    def geometry(self) -> ArrayGeometry:
        """Geometry of the sole aperture, or board-local geometry for a standalone board."""
        if len(self.apertures) > 1:
            raise ValueError("Select a named aperture from pool.apertures for grid operations")
        return next(iter(self.apertures.values())).geometry if self.apertures else self._default_geometry

    @property
    def indexing_matrix(self) -> np.ndarray | None:
        return self.geometry.indices

    @property
    def occupancy_mask(self) -> np.ndarray | None:
        """Occupied sensor positions in the layout, or None without a layout."""
        return self.geometry.occupancy_mask

    @property
    def antenna_orientations(self) -> np.ndarray | None:
        return self.geometry.orientations

    def open(self, *, transports=None) -> Pool:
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
            except BaseException as error:
                if not isinstance(error, Exception):
                    # Interrupted while connecting: release the boards that already run.
                    try:
                        self.close()
                    finally:
                        raise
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
                sources[host] = wifi_control.get_config(board)["calib-source"]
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
        for group, previous in changed:
            if group in self._references:
                # The monitor ran on the previous clock source, which may no longer answer.
                try:
                    self._references[group]._stop_monitor()
                except Exception as error:
                    logging.getLogger(__name__).warning("Could not stop the reference monitor on %s: %s", previous.host, error)

    def _invalidate_clock(self, group):
        sensors = self.select(boards=group.hosts).sensors
        self._forget_calibration(sensors)
        for receiver in tuple(self._endpoints.values()):
            invalidate = getattr(receiver, "_invalidate", None)
            if invalidate is not None:
                invalidate(sensors)

    def master_for(self, group) -> Board:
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

    def reconnect(self) -> None:
        """Restart shared streams after a device reboot or connection failure."""
        with self._lock:
            self.open()
            for board in self.boards:
                board.stop()
                board.start(transports=self._transports)
            self._read_clocks()

    def reboot(self) -> None:
        """Reboot every board. Call reconnect() once the devices are reachable."""
        with self._lock:
            self.open()
            for group in self.clock_groups:
                self._invalidate_clock(group)
            for board in self.boards:
                board.reboot()

    def _publish_calibration(self, measured):
        return self._calibrations.publish(measured)

    def _refer_to_antennas(self, measured):
        """Add the layout's installation residual to freshly measured receive corrections."""
        from dataclasses import replace

        if not self.installation_residual:
            return measured
        groups = []
        for group in getattr(measured, "groups", (measured,)):
            if group.direction == "rx" and not group.details.get("installation_residual"):
                corrections = []
                for c in group.corrections:
                    entry = self.installation_residual.get(c.state.sensor.host)
                    if entry is not None:
                        frequency, phases, delays = entry
                        phase, delay = phases[c.state.sensor.index], delays[c.state.sensor.index]
                        # The residual's phase is given at its own frequency. Refer it to this correction's.
                        c = replace(c, phase_rad=c.phase_rad + phase - 2 * math.pi * (c.state.frequency_hz - frequency) * delay, delay_s=c.delay_s + delay)
                    corrections.append(c)
                group = replace(group, corrections=tuple(corrections), details={**group.details, "installation_residual": True})
            groups.append(group)
        if isinstance(measured, Calibration):
            return replace(measured, groups=tuple(groups))
        return groups[0]

    def _forget_calibration(self, sensors, *, mode=None):
        self._calibrations.forget(tuple(sensors), mode=mode)

    @property
    def _phase_delay_calibration(self):
        return self._calibrations.snapshot

    @_phase_delay_calibration.setter
    def _phase_delay_calibration(self, calibration):
        self._calibrations._replace(calibration)

    @property
    def calibrations(self) -> CalibrationStore:
        """The pool's :class:`CalibrationStore <espargos.calibration.CalibrationStore>`, which holds the active calibration groups of every mode."""
        return self._calibrations

    @property
    def calibrating(self) -> bool:
        """Whether a calibration measurement is in progress on this pool."""
        return self._calibrating > 0

    def _tracked_states(self):
        """Current state of each sensor as last observed by its mode, without hardware I/O."""
        states = {}
        roles = getattr(self, "_sensor_roles", {})
        for mode in registered_modes():
            for sensor, state in mode.tracked_states(self).items():
                # A sensor that left a mode can keep its calibration for a later return. It does not describe the sensor now.
                if roles.get(sensor, state.mode) == state.mode:
                    states[sensor] = state
        return states

    def mode_state(self, mode) -> dict:
        """A dict in which a :class:`Mode <espargos.modes.Mode>` keeps what it needs to remember about this pool."""
        return self._mode_state.setdefault(mode.name, {})

    def _refresh_endpoints(self, tables=None):
        """Tell every open endpoint which sensors are in its mode. Called outside the callback thread."""
        endpoints = [(name, e) for name, e in self._endpoints.items() if getattr(e, "closed", False) is not True]
        if tables is None:
            tables = [b.sensor_modes() for b in self.boards]
        # Remembered so that calibration queries know each sensor's mode without hardware access.
        self._sensor_roles = {Sensor(b.host, a): mode for b, table in zip(self.boards, tables) for a, mode in enumerate(table)}
        for name, endpoint in endpoints:
            endpoint._sensor_modes_read(get_mode(name).sensor_mode, tables)

    def __getattr__(self, name):
        # A registered mode's endpoint is reachable under the mode's name.
        if not name.startswith("_"):
            try:
                get_mode(name)
            except KeyError:
                pass
            else:
                return self.get_endpoint(name)
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")

    def open_endpoint(self, name):
        """The endpoint of mode ``name`` if it has been used already, otherwise ``None``. Creates nothing."""
        return self._endpoints.get(name)

    def get_endpoint(self, name):
        """The object through which sensors in mode ``name`` are used, such as ``pool.wifi``.

        Getting it changes neither sensor modes nor radio settings. It is
        created on first use and lives until the pool closes.
        """
        # An existing endpoint needs no lock. A measurement callback can then
        # reach it while another thread holds the pool in calibrate().
        endpoint = self._endpoints.get(name)
        if endpoint is not None and self._opened and not self._closed and getattr(endpoint, "closed", False) is not True:
            return endpoint
        with self._lock:
            try:
                mode = get_mode(name)
            except KeyError:
                raise KeyError(f"Unknown sensor mode {name!r}") from None
            self.open()
            endpoint = self._endpoints.get(name)
            # An endpoint that its user closed, such as the transmitter, is opened again.
            if endpoint is None or getattr(endpoint, "closed", False) is True:
                for board in self.boards:
                    if board.api_version[0] < mode.min_api:
                        raise board_module.EspargosAPIVersionError(f"{board.host}: {name} mode requires controller API {mode.min_api} or later and matching sensor firmware")
                endpoint = mode.open(self)
                if endpoint is None:
                    raise KeyError(f"Sensor mode {name!r} has no endpoint")
                self._endpoints[name] = endpoint
                try:
                    self._refresh_endpoints()
                except Exception:
                    self._endpoints.pop(name)
                    endpoint._close()
                    raise
            return endpoint

    # The built-in modes are spelled out for editors and documentation. Other modes are reached by __getattr__.
    @property
    def wifi(self):
        """The :class:`WiFiTransceiver <espargos.wifi.transceiver.WiFiTransceiver>` of sensors in ``wifi`` mode."""
        return self.get_endpoint("wifi")

    @property
    def wifi_iq(self):
        """The :class:`WiFiIQReceiver <espargos.wifi.iq.receiver.WiFiIQReceiver>` of sensors in ``wifi_iq`` mode."""
        return self.get_endpoint("wifi_iq")

    @property
    def ble(self):
        """The :class:`BLEReceiver <espargos.ble.receiver.BLEReceiver>` of sensors in ``ble`` mode."""
        return self.get_endpoint("ble")

    @property
    def iq_rx(self):
        """The :class:`IQReceiver <espargos.iq.rx.receiver.IQReceiver>` of sensors in ``iq_rx`` mode."""
        return self.get_endpoint("iq_rx")

    @property
    def iq_tx(self):
        """The :class:`IQTransmitter <espargos.iq.tx.transmitter.IQTransmitter>` of sensors in ``iq_tx`` mode. Creating it leaves transmission muted."""
        return self.get_endpoint("iq_tx")

    @property
    def pulse_radar(self):
        """IQ receiver for the alternating transmit and receive pulse schedule."""
        return self.get_endpoint("pulse_radar")

    def _calibrate_sample_origins(self, timeout=5.0):
        """Move retained corrections to the clock ticks on which capture and replay now start.

        IQ sensors keep their calibration when they switch between receiving
        and transmitting at the same frequency, but capture or replay then
        starts on another tick of the sample clock. Each mode reads the new
        sample origins and shifts its stored delays by whole clock ticks.
        Nothing is measured on the radio chain. ``configure()`` calls this
        after such a switch.
        """
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be positive and finite")
        with self._lock:
            self.open()
            done = set()
            for mode in registered_modes():
                # Modes that share one implementation, such as IQ receive and transmit, are handled once.
                function = type(mode).calibrate_sample_origins
                if function not in done:
                    done.add(function)
                    mode.calibrate_sample_origins(self, timeout)
            return self.calibrations

    @property
    def processing(self) -> bool:
        """Whether the shared background processing worker is running."""
        return not self._processing_stop.is_set()

    def start_processing(self) -> None:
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

    def stop_processing(self) -> None:
        """Stop callback processing without closing board connections."""
        with self._lock:
            self._processing_stop.set()
            thread = self._processing_thread
        if thread is not None and thread is not current_thread():
            thread.join()

    def _processing_loop(self):
        logger = logging.getLogger("pyespargos.pool")
        reported, suppressed = -math.inf, 0
        try:
            while not self._processing_stop.is_set():
                try:
                    count = self._process()
                except Exception:
                    # An error in a subscriber's callback must not end delivery for everyone else.
                    count = 1
                    if time.monotonic() - reported >= 5:
                        logger.exception("A measurement callback raised%s. Processing continues", f" ({suppressed} more errors since the last report)" if suppressed else "")
                        reported, suppressed = time.monotonic(), 0
                    else:
                        suppressed += 1
                if not count:
                    self._processing_stop.wait(0.005)
        finally:
            self._processing_stop.set()

    def _process(self):
        count = 0
        failure = None
        for endpoint in tuple(self._endpoints.values()):
            if self._closed:
                break
            try:
                count += endpoint._run(timeout=0)
            except Exception as error:
                # A failing receiver must not starve the others on every turn.
                if failure is None:
                    failure = error
        if failure is not None:
            raise failure
        return count

    def run(self, timeout=0.005) -> int:
        """Process all instantiated receivers once, for programs without a worker.

        Do not call this while background processing is active. A timeout
        bounds the wait for data, not the time spent executing callbacks.
        If a callback raises, other subscriptions and receivers still get
        their turn before the first error is raised here.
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

    def close(self) -> None:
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

        for reference in self._references.values():
            attempt(reference._close)
        # A pool only silences what it started itself.
        for mode in registered_modes():
            attempt(lambda mode=mode: mode.close(self))
        for endpoint in tuple(self._endpoints.values()):
            attempt(endpoint._close)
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
