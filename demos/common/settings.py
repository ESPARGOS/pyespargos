"""The settings of a demo, described once for the demo, its panels and the launcher.

A demo lists its settings in groups::

    SETTINGS = {
        "display": Group(
            "Display",
            "What the plot shows",
            delay_max=Number(5, "Longest delay", range=(-9, 20), step=1, unit="samples"),
        ),
    }

They are then available in a YAML file (``display: {delay_max: 8}``), on the
command line (``-o display.delay_max=8``) and in the panels.
"""

import copy
from dataclasses import dataclass, field, fields
import difflib
import math
import re

import yaml

# How prominent a setting is: shown first, shown in its group, or only on request.
ESSENTIAL, NORMAL, EXPERT = "essential", "normal", "expert"

MAC_ADDRESS = r"(?i)([0-9a-f]{2}:){5}[0-9a-f]{2}"
ON_ARRAY = "As set on the array"


class SettingsError(ValueError):
    """A setting that does not exist, or a value that it cannot have."""


@dataclass
class Setting:
    """One value that the user can choose.

    The array stores a ``stored`` setting itself. Its value on the array
    applies unless the user chooses another one, which then replaces it.
    The default only is what a reset of the panel returns to.

    Another setting, ``limited_by``, can restrict the values: ``limits`` has
    the remaining options or the new range for each of its values.
    """

    default: object
    label: str
    help: str = ""
    level: str = field(default=NORMAL, kw_only=True)
    stored: bool = field(default=False, kw_only=True)
    none: str = field(default="", kw_only=True)  # what no value (null) means, if that is allowed
    when: dict = field(default_factory=dict, kw_only=True)  # only matters while other settings have one of these values
    control: str = field(default="", kw_only=True)  # special control in the panels
    limited_by: str = field(default="", kw_only=True)
    limits: dict = field(default_factory=dict, kw_only=True)
    at_start: bool = field(default=False, kw_only=True)  # only read when the demo starts, so its panels leave it out

    kind = ""

    @property
    def initial(self):
        return None if self.stored else self.default

    def check(self, value):
        """The value in its proper type."""
        if value is None and (self.stored or self.none):
            return None
        return self._check(value)

    def _check(self, value):
        raise NotImplementedError

    def text(self, value):
        """A value in words, as the panels show it."""
        return str(value) if value not in (None, "") else self.none or "none"

    def describe(self):
        details = {f.name: getattr(self, f.name) for f in fields(self)}
        limits = [{"value": value, "allowed": list(allowed)} for value, allowed in self.limits.items()]
        return {**details, "kind": self.kind, "none": ON_ARRAY if self.stored else self.none, "limits": limits}

    @property
    def summary(self):
        """The values that are allowed, in words."""
        return ""


@dataclass
class Switch(Setting):
    kind = "switch"

    def _check(self, value):
        if not isinstance(value, bool):
            raise SettingsError(f"must be true or false, not {value!r}")
        return value

    def text(self, value):
        return "on" if value else "off"

    summary = "true or false"


@dataclass
class Choice(Setting):
    """One of several values. ``options`` maps each value to its text."""

    options: dict = field(default_factory=dict, kw_only=True)

    kind = "choice"

    def __post_init__(self):
        if not isinstance(self.options, dict):
            self.options = {value: str(value) for value in self.options}

    def closest(self, value, other):
        """The allowed value that is closest to ``value`` while the setting ``limited_by`` is ``other``."""
        allowed = self.limits.get(other, self.options)
        if value is None or value in allowed:
            return value
        return min(allowed, key=lambda option: abs(option - value)) if isinstance(value, (int, float)) else next(iter(allowed))

    def _check(self, value):
        for option in self.options:
            if option == value and isinstance(option, bool) == isinstance(value, bool):
                return option
        raise SettingsError(f"must be {self.summary}, not {value!r}{suggest(value, self.options)}")

    def text(self, value):
        return str(self.options.get(value, value))

    @property
    def summary(self):
        values = [str(value) for value in self.options]
        if len(values) > 8 and all(isinstance(value, int) for value in self.options):
            return f"{min(self.options)} to {max(self.options)}"
        return ", ".join(values[:-1]) + (" or " if len(values) > 1 else "") + values[-1]

    def describe(self):
        return {**super().describe(), "options": [{"value": value, "text": text} for value, text in self.options.items()]}


@dataclass
class Number(Setting):
    """A number. A whole-numbered ``step`` allows only whole numbers.

    The panels show the value divided by ``scale``, for example Hz as MHz.
    """

    range: tuple = field(default=(-math.inf, math.inf), kw_only=True)
    step: float = field(default=0, kw_only=True)
    unit: str = field(default="", kw_only=True)
    scale: float = field(default=1, kw_only=True)
    below: str = field(default="", kw_only=True)  # another setting that has to stay larger
    texts: dict = field(default_factory=dict, kw_only=True)  # words for special values, such as {0: "Off"}

    kind = "number"

    def _check(self, value):
        if isinstance(value, str):
            try:
                value = float(value)  # YAML reads 2.4e9 as text
            except ValueError:
                raise SettingsError(f"must be a number, not {value!r}") from None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise SettingsError(f"must be a number, not {value!r}")
        if not self.range[0] <= value <= self.range[1]:
            raise SettingsError(f"must be {self.summary}, not {value:g}")
        if self.whole:
            if value != int(value):
                raise SettingsError(f"must be a whole number, not {value:g}")
            return int(value)
        return value

    def text(self, value):
        if value in self.texts:
            return self.texts[value]
        return super().text(value) if value is None else f"{value / self.scale:.10g} {self.unit}".strip()

    def closest(self, value, other):
        low, high = self.limits.get(other, self.range)
        return None if value is None else min(max(value, low), high)

    @property
    def whole(self):
        return self.step >= 1 and float(self.step).is_integer()

    @property
    def summary(self):
        # The value itself can have another unit than the one that the panels show
        unit = self.unit if self.scale == 1 else {"ms": "s", "µs": "s", "MHz": "Hz"}[self.unit]
        unit = unit and " " + unit
        low, high = (str(int(value)) if float(value).is_integer() else f"{value:g}" for value in self.range) if all(map(math.isfinite, self.range)) else ("", "")
        return f"{low} to {high}{unit}" if high else "a number"

    def describe(self):
        texts = [{"value": value, "text": text} for value, text in self.texts.items()]
        return {**super().describe(), "range": [value if math.isfinite(value) else None for value in self.range], "texts": texts, "whole": self.whole}


@dataclass
class Text(Setting):
    """Text that matches a regular expression. With ``several``, the value is a list of texts."""

    pattern: str = field(default="", kw_only=True)
    example: str = field(default="", kw_only=True)
    several: bool = field(default=False, kw_only=True)

    kind = "text"

    def _check(self, value):
        if self.several:
            if isinstance(value, str):
                value = [text.strip() for text in value.split(",") if text.strip()]
            if not isinstance(value, (list, tuple)):
                raise SettingsError(f"must be a list, not {value!r}")
            return [self._check_one(text) for text in value]
        return self._check_one(value)

    def _check_one(self, value):
        if not isinstance(value, str) or value and self.pattern and not re.fullmatch(self.pattern, value):
            raise SettingsError(f"must look like {self.example}, not {value!r}" if self.example else f"must be text, not {value!r}")
        return value

    @property
    def summary(self):
        return f"such as {self.example}" if self.example else "text"


@dataclass
class Sensors(Setting):
    """At least one of the eight sensors of a board, as a list of their numbers."""

    kind = "sensors"

    def _check(self, value):
        if isinstance(value, int) and not isinstance(value, bool):
            value = [value]
        if isinstance(value, str) and re.fullmatch(r"\s*[0-7](\s*,\s*[0-7])*\s*", value):
            value = [int(number) for number in value.split(",")]
        if not isinstance(value, (list, tuple)) or not value or any(isinstance(sensor, bool) or sensor not in range(8) for sensor in value):
            raise SettingsError(f"must be {self.summary}, not {value!r}")
        return sorted(set(value))

    def text(self, value):
        return ", ".join(map(str, value))

    summary = "a list of sensors from 0 to 7"


def mac_address(default, label, help="", **details):
    return Text(default, label, help, **{"pattern": MAC_ADDRESS, "example": "12:34:56:78:9a:bc", **details})


class Group:
    """Settings that belong together, by name. A group can contain further groups."""

    def __init__(self, title="", help="", /, **members):
        self.title, self.help, self.members = title, help, members

    def add(self, other):
        """Take over the settings of another group."""
        self.title, self.help = other.title or self.title, max(other.help, self.help, key=len) if other.title == self.title else other.help or self.help
        for name, member in other.members.items():
            if isinstance(member, Group):
                if not isinstance(self.members.get(name), Group):
                    self.members[name] = Group()
                self.members[name].add(member)
            else:
                self.members[name] = copy.copy(member)

    def set_defaults(self, defaults):
        for name, value in defaults.items():
            member = self.members[name]
            if isinstance(member, Group):
                member.set_defaults(value)
            else:
                member.default = member.check(value)


class Schema:
    """All settings of a demo. Setting names include their groups, such as ``receiver.channel``."""

    def __init__(self, root):
        self.root = root

    @classmethod
    def of(cls, application):
        """The SETTINGS of a class and of all classes it derives from.

        DEFAULTS, as a nested configuration, replaces the defaults of inherited settings.
        REMOVED_SETTINGS lists the full names of inherited settings that have no meaning for the class.
        """
        root = Group()
        bases = [vars(base) for base in reversed(application.__mro__)]
        for base in bases:
            root.add(Group(**base.get("SETTINGS", {})))
        for base in bases:
            root.set_defaults(base.get("DEFAULTS", {}))
            for name in base.get("REMOVED_SETTINGS", ()):
                group = root
                *path, last = name.split(".")
                for part in path:
                    group = group.members[part]
                del group.members[last]
        root.members["generic"] = root.members.pop("generic", Group())  # least interesting, so it comes last
        return cls(root)

    def groups(self):
        """Every group with its full name, in the order of declaration."""

        def walk(group, path):
            for name, member in group.members.items():
                if isinstance(member, Group):
                    yield ".".join((*path, name)), member
                    yield from walk(member, (*path, name))

        return walk(self.root, ())

    @property
    def settings(self):
        """Settings by full name."""
        return {f"{path}.{name}": member for path, group in self.groups() for name, member in group.members.items() if isinstance(member, Setting)}

    @property
    def receiver_settings(self):
        """Settings of the receiver group by the names that they have there."""
        return {name.removeprefix("receiver."): setting for name, setting in self.settings.items() if name.startswith("receiver.")}

    def defaults(self):
        """The configuration without any choice of the user."""
        config = nested({name: copy.deepcopy(setting.initial) for name, setting in self.settings.items()})
        return {name: config.get(name, {}) for name in self.root.members}

    def check(self, config):
        """The settings in a nested configuration as {full name: value}. Raises SettingsError on the first mistake."""
        settings = self.settings
        groups = {path for path, _ in self.groups()}
        chosen = {}

        def walk(value, path):
            if path in settings:
                try:
                    chosen[path] = settings[path].check(value)
                except SettingsError as error:
                    raise SettingsError(f"{path} {error}") from None
            elif path in groups:
                if value is not None and not isinstance(value, dict):
                    raise SettingsError(f"{path} is a group of settings: {', '.join(name for name in settings if name.startswith(path + '.'))}")
                for name, member in (value or {}).items():
                    walk(member, f"{path}.{name}")
            else:
                raise SettingsError(f"There is no setting {path}{self.suggest(path)}")

        for name, value in config.items():
            walk(value, str(name))
        return chosen

    def adapt(self, config, chosen):
        """Settings can limit others. Returns the changes that make the configuration valid, without those that the user has ``chosen``."""
        values = flatten(config)
        changes = {}
        for name, setting in self.settings.items():
            if setting.limited_by:
                other = values.get(setting.limited_by)
                closest = setting.closest(values[name], other)
                if closest != values[name]:
                    if name in chosen:
                        raise SettingsError(f"{name} cannot be {values[name]} while {setting.limited_by} is {other}. The closest value is {closest}")
                    changes[name] = closest
            other = getattr(setting, "below", "")
            if other and None not in (values.get(name), values.get(other)) and not values[name] < values[other]:
                raise SettingsError(f"{name} ({values[name]:g}) must be less than {other} ({values[other]:g})")
        return nested(changes)

    def suggest(self, path):
        """Settings can have moved between groups, so the last part of the name counts most."""
        names = list(self.settings)
        last = path.rpartition(".")[2]
        same = [name for name in names if name.rpartition(".")[2] == last]
        similar = same or difflib.get_close_matches(path, names, 1, 0.8)
        if not similar:
            lasts = {name.rpartition(".")[2]: name for name in names}
            similar = [lasts[match] for match in difflib.get_close_matches(last, lasts, 1, 0.6)]
        return f". Did you mean {' or '.join(similar)}?" if similar else ". Run the demo with --help to list all settings."

    def describe(self, running=False):
        """The groups as plain data for the panels and the launcher. A ``running`` demo leaves out what it only reads at the start."""
        above = {setting.below: name for name, setting in self.settings.items() if getattr(setting, "below", "")}
        described = []
        for path, group in self.groups():
            settings = [{"key": f"{path}.{name}", **member.describe()} for name, member in group.members.items() if isinstance(member, Setting) and not (running and member.at_start)]
            for setting in settings:
                setting["above"] = above.get(setting["key"], "")
                setting["when"] = [{"key": key, "values": list(values)} for key, values in setting["when"].items()]
            if settings:
                described.append({"key": path, "title": group.title, "help": group.help, "settings": settings})
        return described

    def help(self):
        """All settings for the --help output."""
        lines = []
        for path, group in self.groups():
            lines += ["", f"  {path}: {group.title}" + (f" - {group.help}" if group.help else "")]
            for name, setting in group.members.items():
                if not isinstance(setting, Setting):
                    continue
                default = ON_ARRAY.lower() if setting.stored else setting.none.lower() if setting.default is None else as_yaml(setting.default)
                lines.append(f"    {path}.{name}: {setting.label} ({setting.summary}, default: {default})")
        return "\n".join(lines)


def suggest(value, options):
    match = difflib.get_close_matches(str(value), [str(option) for option in options], 1)
    return f". Did you mean {match[0]}?" if match else ""


def flatten(config, prefix=""):
    """{"receiver": {"channel": 6}} as {"receiver.channel": 6}"""
    flat = {}
    for name, value in config.items():
        if isinstance(value, dict):
            flat.update(flatten(value, f"{prefix}{name}."))
        else:
            flat[prefix + name] = value
    return flat


def nested(flat):
    """{"receiver.channel": 6} as {"receiver": {"channel": 6}}"""
    config = {}
    for path, value in flat.items():
        *groups, name = path.split(".")
        group = config
        for part in groups:
            group = group.setdefault(part, {})
        group[name] = value
    return config


def as_yaml(value):
    """A single value on one line."""
    return yaml.safe_dump(value, default_flow_style=True, width=math.inf).removesuffix("\n").removesuffix("\n...")
