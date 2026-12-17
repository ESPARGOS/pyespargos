"""Plan mode-specific settings before applying any writes across a selection.

``selection.configure(mode=None, **settings)`` is the one place hardware
settings are written, and ``selection.configuration()`` reads them back under
the same names. Each mode owns its settings: its planner rejects names it does
not know, its reader returns plain values the planner accepts again.

Settings shared by several modes keep one name: ``frequency_hz``, ``channel``,
``sample_rate_hz``, ``rx_gain``, ``gain_mode``, ``bandwidth_hz`` and ``feed``
(the RF path of a sensor, for receiving and transmitting alike).

The settings of a mode are planned and read by its :class:`Mode <espargos.modes.Mode>`.
Planning may read hardware but must not write it. It returns a prepared update.
This module applies the updates and the mode changes, handles failure cleanup
and notifies the pool's endpoints. It names no mode.
"""

from dataclasses import dataclass, field
from collections.abc import Callable
import sys
import math

from .board import EspargosAPIVersionError
from .trigger import trigger_setup
from .calibration import Sensor
from .modes import get_mode, registered_modes

__all__ = ["ConfigurationContext", "ConfigurationUpdate", "configure", "configuration", "setting_differences", "FEEDS"]

#: RF paths of a sensor by the name used in ``feed=``, with their switch positions.
FEEDS = {"isolated": 0, "reference": 1, "antenna_r": 2, "antenna_l": 3, "random": 4}
_FEED_NAMES = {v: k for k, v in FEEDS.items()}


@dataclass(frozen=True)
class ConfigurationContext:
    """What a mode plans or reads settings with on one board.

    ``sensors`` are the indices of the selected sensors in this mode,
    ``before`` and ``modes`` are the board's eight sensor modes before and
    after the call.
    """

    pool: object
    board: object
    board_index: int
    sensors: tuple
    before: tuple
    modes: tuple
    #: Scratch space shared by the modes planned on one board in one call, for state that several of them read.
    shared: dict = field(default_factory=dict, compare=False)


@dataclass
class ConfigurationUpdate:
    """A validated update. Actions run before/after the board's sensor modes are written.

    invalidated lists the sensors whose pool calibration ends with the update.
    Calibration kept by an endpoint is handled by the action or the endpoint's
    modes_changed hook.
    """

    before_modes: Callable | None = None
    after_modes: Callable | None = None
    invalidated: set = field(default_factory=set)
    # Modes using the board trigger opt in when starting a shared capture.
    trigger_endpoint: str | None = None
    rearm: Callable | None = None


def check_names(options, allowed, mode=None):
    """Reject settings that a mode does not know."""
    unsupported = options.keys() - set(allowed)
    if unsupported:
        raise ValueError(f"Unsupported {mode or 'sensor mode'} settings: {', '.join(sorted(unsupported))}. Accepted: {', '.join(sorted(allowed))}")


def feed_of(paths, sensor_index):
    """The feed name of one sensor from a common switch position or one per sensor."""
    return _FEED_NAMES[int(paths[sensor_index] if isinstance(paths, (list, tuple, dict)) else paths)]


def identities(ctx):
    return {Sensor(ctx.board.host, a) for a in ctx.sensors}


def require_all_sensors(ctx, mode):
    """Reject a board-wide setting unless every sensor of the board in this mode is selected."""
    if any(role == mode and a not in ctx.sensors for a, role in enumerate(ctx.modes)):
        raise ValueError(f"These receiver settings are board-wide. Select every {mode} sensor on the board")


def selected_paths(ctx, feed):
    """The switch position for the selected sensors: one value for a whole board, otherwise per sensor."""
    path = FEEDS[feed]
    if len(ctx.sensors) == 8:
        return path
    if not ctx.board.api.per_sensor_paths:
        raise ValueError("This controller requires a board-wide RF path")
    return {a: path for a in ctx.sensors}


def per_sensor_value(value, sensor_index):
    if isinstance(value, dict):
        return value[sensor_index]
    if isinstance(value, (list, tuple)) and len(value) == 8:
        return value[sensor_index]
    return value


def _mode(name):
    try:
        return get_mode(name)
    except KeyError:
        raise ValueError(f"Unknown sensor mode {name!r}") from None


def configuration(selection, *, per_sensor=False):
    """Read the settings of the selected sensors under the names configure() accepts."""
    owner = selection._pool
    rows = {}
    with owner._lock:
        owner.open()
        for bi, board in enumerate(owner.boards):
            ids = tuple(a.index for a in selection.sensors if a.host == board.host)
            if not ids:
                continue
            modes = tuple(board.sensor_modes())
            shared = {}
            for role in dict.fromkeys(modes[a] for a in ids):
                ctx = ConfigurationContext(owner, board, bi, tuple(a for a in ids if modes[a] == role), modes, modes, shared)
                for a, row in _mode(role).read(ctx).items():
                    rows[Sensor(board.host, a)] = {"mode": role, **row}
    rows = {sensor: rows[sensor] for sensor in selection.sensors}
    if per_sensor:
        return rows
    values = list(rows.values())
    modes = sorted({v["mode"] for v in values})
    if len(modes) > 1:
        raise ValueError(f"Selected sensors are in different modes ({', '.join(modes)}). Select sensors in one mode or pass per_sensor=True")
    distinct_settings = {setting: names for m in registered_modes() for setting, names in m.per_sensor_settings.items()}
    for setting, names in distinct_settings.items():
        # These are distinct per sensor by nature. Return them as {Sensor: value}, which configure() accepts back.
        if all(isinstance(v.get(setting), dict) for v in values):
            for name in names:
                entries = {sensor: row[setting].get(name) for sensor, row in rows.items()}
                if len(set(entries.values())) > 1:
                    values = [{**v, setting: {**v[setting], name: entries}} for v in values]
    differing = sorted(k for k in set().union(*values) if any(k not in v or v[k] != values[0].get(k) for v in values))
    if differing:
        distinct = {f"{setting}.{name}" for setting, names in distinct_settings.items() for name in names}
        details = "; ".join(f"{name}: {where}" for name, where in setting_differences(rows, differing).items() if name not in distinct)
        raise ValueError(f"Selected sensors differ in {details}. Select sensors with common settings or pass per_sensor=True")
    return dict(values[0])


_UNSET = object()


def _flatten(value, prefix, out):
    if isinstance(value, dict) and value and not any(isinstance(k, Sensor) for k in value):
        for key, item in value.items():
            _flatten(item, f"{prefix}.{key}", out)
    else:
        out[prefix] = value
    return out


def _sensor_names(sensors, everyone):
    """Name whole boards by their address and parts of a board by address and sensor IDs."""
    names = []
    for host in dict.fromkeys(s.host for s in sensors):
        ids = sorted(s.index for s in sensors if s.host == host)
        whole = ids == sorted(s.index for s in everyone if s.host == host)
        names.append(host if whole else f"{host} sensor{'s' if len(ids) > 1 else ''} {', '.join(map(str, ids))}")
    return ", ".join(names)


def setting_differences(rows, settings=None):
    """Describe the settings that differ in a per-sensor configuration.

    ``rows`` is the result of ``configuration(per_sensor=True)``. The result
    maps each differing setting to a text that lists its values and where
    they apply, such as ``{"channel": "5 on 192.168.1.2, 10 on 192.168.1.3"}``.
    Entries of nested settings are named with dots, as in
    ``"gain.rx_gain_value"``. A setting with more than four values is
    summarized by their number. ``settings`` limits the comparison to the given
    top-level settings.
    """
    flat = {sensor: {} for sensor in rows}
    for sensor, row in rows.items():
        for key, value in row.items():
            if settings is None or key in settings:
                _flatten(value, key, flat[sensor])
    out = {}
    for name in sorted(set().union(*flat.values())) if flat else ():
        groups = []
        for sensor, entries in flat.items():
            value = entries.get(name, _UNSET)
            for known, members in groups:
                if known is value or (known is not _UNSET and value is not _UNSET and known == value):
                    members.append(sensor)
                    break
            else:
                groups.append((value, [sensor]))
        if len(groups) > 4:
            out[name] = f"{len(groups)} different values"
        elif len(groups) > 1:
            out[name] = ", ".join(f"{'not set' if value is _UNSET else repr(value)} on {_sensor_names(members, rows)}" for value, members in groups)
    return out


def configure(selection, mode=None, **options):
    options = {k: v for k, v in options.items() if v is not None}
    if "frequency_hz" in options and (not math.isfinite(options["frequency_hz"]) or options["frequency_hz"] <= 0):
        raise ValueError("frequency_hz must be positive and finite")
    for old in ("input", "output"):
        if old in options:
            raise ValueError(f"Use feed= instead of {old}= to select the RF path")
    if "schedule" in options:
        raise ValueError("Use tx_schedule= instead of schedule= for scheduled WiFi transmission")
    if "feed" in options and options["feed"] not in FEEDS:
        raise ValueError(f"feed must be one of {tuple(FEEDS)}")
    source = options.pop("trigger_source", None)
    if source is not None and source not in ("auto", "network", "legacy"):
        raise ValueError("trigger_source must be auto, network or legacy")
    target = _mode(mode) if mode is not None else None
    owner = selection._pool
    with owner._lock:
        owner.open()
        plans, invalidated, retained = [], set(), False
        for bi, board in enumerate(owner.boards):
            ids = tuple(a.index for a in selection.sensors if a.host == board.host)
            if not ids:
                continue
            if target is not None and board.api_version[0] < target.min_api:
                raise EspargosAPIVersionError(f"{board.host}: {mode} mode requires controller API {target.min_api} or later and matching sensor firmware")
            before = tuple(board.sensor_modes())
            modes = tuple(mode if mode is not None and a in ids else before[a] for a in range(8))
            updates = []
            shared = {}
            for role in dict.fromkeys(modes[a] for a in ids):
                ctx = ConfigurationContext(owner, board, bi, tuple(a for a in ids if modes[a] == role), before, modes, shared)
                update = _mode(role).plan(ctx, dict(options))
                if not isinstance(update, ConfigurationUpdate):
                    raise TypeError("Mode.plan() must return a ConfigurationUpdate")
                invalidated.update(update.invalidated)
                updates.append(update)
            for a in ids:
                if before[a] != modes[a]:
                    if target.keeps_calibration_from(before[a]):
                        retained = True
                    else:
                        invalidated.add(Sensor(board.host, a))
            plans.append((bi, board, ids, before, modes, updates))
        # No writes occur until every board and mode has validated.
        owner._forget_calibration(invalidated)
        if invalidated:
            for known in registered_modes():
                known.invalidated(owner, invalidated)
        try:
            with trigger_setup(owner, plans, source):
                for bi, board, ids, _, modes, updates in plans:
                    for update in updates:
                        if update.before_modes:
                            update.before_modes()
                    if mode is not None:
                        board.set_sensor_modes({a: mode for a in ids})
                    for update in updates:
                        if update.after_modes:
                            update.after_modes()
        except Exception:
            owner._forget_calibration(selection.sensors)
            for _, board, *_ in plans:
                for known in registered_modes():
                    try:
                        known.configure_failed(owner, board)
                    except Exception:
                        pass
            raise
        finally:
            # Every endpoint must learn the new roles, also when one of them fails or a write above already did.
            failures = []
            for bi, board, _, before, modes, _ in plans:
                if before != modes:
                    for endpoint in tuple(owner._endpoints.values()):
                        try:
                            endpoint.modes_changed(bi, before, modes)
                        except Exception as error:
                            failures.append(error)
            owner._refresh_endpoints()
            if failures and sys.exc_info()[1] is None:
                raise failures[0]
        if retained:
            owner._calibrate_sample_origins()
    return selection
