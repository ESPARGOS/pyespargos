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
from .calibration import Antenna, Calibration, CalibrationError
from .iq.rx.stream import receive_sample_rate
from .iq.tx.transmitter import IQTransmitter
from .iq.tx.control import _rpc, _wait

__all__ = ["Pool", "AntennaSelection"]


class AntennaSelection:
    """A view of antennas owned by a Pool, with no connections of its own.

    ``antennas`` in select() means hardware IDs (0–7) on each selected board,
    or explicit Antenna identities. Nested selections can only narrow a view.
    """

    def __init__(self, pool, antennas):
        self._pool = pool
        self.antennas = tuple(antennas)

    def select(self, *, boards=None, antennas=None):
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
        requested = None if antennas is None else tuple(antennas)
        if requested is not None:
            if all(isinstance(a, Antenna) for a in requested):
                if any(a not in self.antennas or a.host not in hosts for a in requested):
                    raise ValueError("Requested antennas are outside this selection")
                match = lambda a: a in requested
            else:
                if any(type(a) is not int or not 0 <= a < 8 for a in requested):
                    raise ValueError("Use hardware antenna IDs 0–7 or Antenna identities")
                match = lambda a: a.antid in requested
        else:
            match = lambda a: True
        selected = tuple(a for a in self.antennas if a.host in hosts and match(a))
        if not selected:
            raise ValueError("Selection contains no antennas")
        return AntennaSelection(owner, selected)

    def configure(
        self,
        *,
        mode=None,
        capture_path=None,
        bluetooth_filter_mode=None,
        frequency_hz=None,
        sample_rate_hz=None,
        rx_gain=None,
        gain_mode=None,
        rf_gain=None,
        bandwidth_mhz=None,
        input=None,
        output=None,
        channel=None,
        secondary_channel=None,
        boot_sync=None,
    ):
        """Update only selected antennas. Mode changes do not calibrate or start TX.

        RX sample rate is shared by the IQ receivers on each board. Select a receive feed
        with input or a transmit feed with output. API 6 supports changing
        individual sensors. Older firmware supports board-wide receive feeds. For triggered IQ RX, capture_path selects the WiFi or Bluetooth
        receiver. On Bluetooth, bluetooth_filter_mode selects the centered or
        below-LO response and bandwidth_mhz sets the filter width. Streaming
        rates from 16 to 100 kSa/s use a fixed Bluetooth front end.
        TX sample rate is shared by all transmitters: select every IQ TX
        antenna on each affected board to change it.
        WiFi tuning uses channel/secondary_channel (or a channel-center frequency).
        WiFi gain controls remain available through board.wifi_rx.
        """
        from .configuration import configure

        return configure(
            self,
            mode=mode,
            capture_path=capture_path,
            bluetooth_filter_mode=bluetooth_filter_mode,
            frequency_hz=frequency_hz,
            sample_rate_hz=sample_rate_hz,
            rx_gain=rx_gain,
            gain_mode=gain_mode,
            rf_gain=rf_gain,
            bandwidth_mhz=bandwidth_mhz,
            input=input,
            output=output,
            channel=channel,
            secondary_channel=secondary_channel,
            boot_sync=boot_sync,
        )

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
            group = owner._selected_clock(self.antennas)
            owner.master_for(group)
            with owner._using_clock(group):
                return measure(owner, self.antennas, path, reference_delays_s, timeout, method=method)

    def start_transmission(self, *, amplitude=1.0):
        """Unmute selected IQ transmitters, scaling their prepared waveforms.

        Starting a subset of a globally muted board keeps other transmitters
        silent. This changes samples, not replay timing or calibration.
        """
        if not math.isfinite(amplitude) or amplitude < 0:
            raise ValueError("amplitude must be nonnegative and finite")
        owner = self._pool
        with owner._lock:
            owner.open()
            if owner._tx is not None and not owner._tx.closed:
                owner._tx.read()
                owner._tx.signals._check_beam_calibration(self.antennas)
            plans = []
            for board in owner.boards:
                ids = {a.antid for a in self.antennas if a.host == board.host}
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
            except Exception:
                for board, _, _ in plans:
                    try:
                        _rpc(board, "iq/tx", {"muted": True})
                    except Exception:
                        pass
                raise

    def stop_transmission(self):
        """Replace selected TX samples with silence without stopping replay."""
        owner = self._pool
        with owner._lock:
            owner.open()
            for board in owner.boards:
                changes = [{"antid": a.antid, "amplitude": 0} for a in self.antennas if a.host == board.host]
                if changes:
                    _rpc(board, "iq/tx", {"transmitters": changes})
                    _wait(board, lambda s, changes=changes: all(not s["sensors"][v["antid"]]["enabled"] or abs(s["sensors"][v["antid"]]["applied_amplitude"]) < 1e-6 for v in changes), 10)

    def calibrate(self, *, tx_method="reciprocity", path="reference", duration=2):
        """Measure selected antennas together within each declared clock group."""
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
            selected = {a.host for a in self.antennas}
            groups = [g for g in owner.clock_groups if selected.intersection(g.hosts)]
            for group in groups:
                owner.master_for(group)
            result = Calibration()
            for group in groups:
                selection = self.select(boards=group.hosts)
                try:
                    with owner._using_clock(group):
                        measured = selection._calibrate_group(tx_method, path, duration)
                except Exception as error:
                    error.add_note("Clock group: " + ", ".join(group.hosts))
                    raise
                result = result.merge(measured)
            return result

    def _calibrate_group(self, tx_method, path, duration):
        owner = self._pool
        configs = [b.iq.get_config() if b.api_version[0] >= 4 else {"modes": ["wifi"] * 8} for b in owner.boards]
        owner._refresh_receivers(configs)
        selected = set(self.antennas)
        roles = {Antenna(b.host, a): c["modes"][a] for b, c in zip(owner.boards, configs) for a in range(8)}
        wifi_selected = {a for a in selected if roles[a] == "wifi"}
        iq_selected = {a for a in selected if roles[a] in ("iq_rx", "iq_tx")}
        packets = []
        for bi, board in enumerate(owner.boards):
            for mode in ("ble", "wifi_iq"):
                members = [a for a in selected if a.host == board.host and roles[a] == mode]
                if members:
                    packets.append((mode, bi, members))
        unsupported = {roles[a] for a in selected} - {"wifi", "iq_rx", "iq_tx", "wifi_iq", "ble"}
        if unsupported:
            raise ValueError(f"No calibration for sensor modes {sorted(unsupported)}")
        # Validate every role before either IQ or WiFi acquisition starts.
        tx_states = [_rpc(b, "iq/tx") for b in owner.boards] if iq_selected else []
        keys = []
        iq_rates = set()
        for bi, (board, config) in enumerate(zip(owner.boards, configs)):
            if "iq_tx" in config["modes"] and any(a.host == board.host for a in iq_selected) and any(s.get("stream_session") or s.get("steer_active_beams") for s in tx_states[bi]["sensors"]):
                raise RuntimeError(f"{board.host}: close the TX stream writer and stop any steering sweep before calibrating")
            for a in range(8):
                antenna = Antenna(board.host, a)
                if antenna in iq_selected:
                    direction = "tx" if roles[antenna] == "iq_tx" else "rx"
                    frequency = tx_states[bi]["sensors"][a]["frequency_hz"] if direction == "tx" else config["receivers"][a]["rf_freq_hz"]
                    keys.append((antenna, direction, frequency))
                    if direction == "rx":
                        iq_rates.add(receive_sample_rate(config))
        if wifi_selected:
            from .wifi.native.scoped_calibration import states

            current = states(owner.wifi)
            keys.extend((a, "rx", current[a].frequency_hz) for a in wifi_selected)
        owner.calibrations._check_replacement(keys)
        result = Calibration()
        if iq_selected:
            from .iq.calibration.scope import CalibrationScope
            from .iq.calibration.orchestration import calibrate, snapshot

            tx_selected = [a for a in iq_selected if roles[a] == "iq_tx"]
            if tx_selected and tx_method == "reciprocity" and len(tx_selected) < 2:
                raise ValueError("Reciprocity calibration requires at least two selected IQ transmitters")
            centers = {frequency for antenna, _, frequency in keys if antenna in iq_selected}
            if len(centers) != 1 or len(iq_rates) > 1:
                raise ValueError("Selected IQ sensors require one frequency and RX sample rate")
            scope = CalibrationScope(owner.iq, iq_selected)
            scope.check_sync(configs)
            cables = owner.reference_cables
            try:
                if tx_selected:
                    measured = calibrate(owner.iq, method=tx_method, path=path, scope=scope, **cables)
                else:
                    owner.iq._sync(center_hz=next(iter(centers)), scope=scope, publish=False, **cables)
                    measured = snapshot(owner.iq, scope=scope)
            except Exception:
                owner._forget_calibration(iq_selected)
                raise
            owner._publish_calibration(measured)
            result = result.merge(measured)
            if owner._receivers.get("wifi") is not None:
                owner._receivers.get("wifi").invalidate_calibration(antennas=iq_selected)
        if wifi_selected:
            from .wifi.native.scoped_calibration import calibrate

            try:
                measured = calibrate(owner.wifi, antennas=wifi_selected, duration=duration, run_in_thread=not owner.wifi.processing, **owner.reference_cables)
            except Exception:
                owner._forget_calibration(wifi_selected)
                raise
            owner._publish_calibration(measured)
            result = result.merge(measured)
        for mode, bi, members in packets:
            receiver = owner.get_receiver(mode)
            receiver.calibrate(board_index=bi, antennas=[a.antid for a in members])
            reference = receiver._packet_reference(bi)
            if reference is None:
                raise CalibrationError(f"{owner.boards[bi].host}: {mode} settings changed while measuring the reference")
            result = result.merge(Calibration((reference,)))
        if owner._tx is not None and not owner._tx.closed:
            owner._tx.read()
        return result


class Aperture(AntennaSelection):
    """Antennas on one physical panel and their geometry in pool data."""

    def __init__(self, owner, names, geometry):
        super().__init__(owner, owner.select(boards=names).antennas)
        self.geometry = geometry


class Pool(AntennaSelection):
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
        self._wifi_tx_boards = set()
        self._reference_boards = set()
        self._closed = False
        self._lock = RLock()
        self._run_lock = Lock()
        self._processing_stop = Event()
        self._processing_stop.set()
        self._processing_thread = None
        self._calibration_lock = Lock()
        self._phase_delay_calibration = Calibration()
        super().__init__(self, [Antenna(h, a) for h in self.hosts for a in range(8)])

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
        antennas = self.select(boards=group.hosts).antennas
        self._forget_calibration(antennas)
        if (wifi := self._receivers.get("wifi")) is not None:
            wifi.invalidate_calibration(antennas=antennas)
        if (iq := self._receivers.get("iq")) is not None:
            iq._invalidate_rx_phases(antennas)
            iq.clear_chunks()
        for name in ("ble", "wifi_iq"):
            receiver = self._receivers.get(name)
            if receiver is not None:
                for i, board in enumerate(self.boards):
                    if board.host in group.hosts:
                        receiver.invalidate_calibration(board_index=i)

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
        return group if group is not None else self._selected_clock(self.antennas)

    def _selected_clock(self, antennas):
        groups = {self._clock_by_host[a.host] for a in antennas}
        if len(groups) != 1:
            raise ValueError("Select antennas in one clock group for this operation: " + str([g.hosts for g in groups]))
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
        with self._calibration_lock:
            self._phase_delay_calibration = self._phase_delay_calibration.merge(measured)

    def _forget_calibration(self, antennas, *, mode=None):
        with self._calibration_lock:
            self._phase_delay_calibration = self._phase_delay_calibration.without(antennas, mode=mode)

    @property
    def calibrations(self):
        """Snapshot the active phase/delay groups and board-local packet references."""
        packets = []
        for mode in ("ble", "wifi_iq"):
            receiver = self._receivers.get(mode)
            if receiver is not None:
                for bi in range(len(self.boards)):
                    reference = receiver._packet_reference(bi)
                    if reference is not None:
                        packets.append(reference)
        stored = self._phase_delay_calibration
        return Calibration((*stored.groups, *packets), stored.diagnostics) if packets else stored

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
                    expected[i, *board.revision.antenna_id_to_row_col(antenna)] = role == mode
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
    def iq(self):
        return self.get_receiver("iq")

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
    def tx(self):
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
