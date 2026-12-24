"""Setups: one board or several boards that work together, described by an array layout."""

from dataclasses import dataclass, field
from pathlib import Path

import yaml

from demos.common.settings import flatten, nested
from espargos.layout import Layout

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


def _load(path):
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a YAML mapping")
    return data


def _only_layout(data):
    return {key: data[key] for key in ("boards", "clock_groups", "apertures", "installation_residual") if key in data}


@dataclass
class Setup:
    name: str
    layout: dict

    def __post_init__(self):
        Layout(self.layout)  # raises ValueError for a layout that no demo could load

    @classmethod
    def single(cls, host, name=None):
        return cls(name or host, {"boards": {"array": {"host": host}}, "apertures": {"panel": {"boards": {"array": {"top_left": [0, 0]}}}}})

    @property
    def hosts(self):
        return [board["host"] for board in self.layout["boards"].values()]

    def tiles(self):
        """Position of each board in antenna spacings, seen from the antenna side. Unplaced boards go below."""
        tiles, bottom = [], 0
        placed = {name: spot for panel in self.layout.get("apertures", {}).values() for name, spot in panel["boards"].items()}
        for name, spot in placed.items():
            row, column = spot["top_left"]
            columns, rows = (2, 4) if spot.get("rotation_deg", 0) % 180 else (4, 2)
            tiles.append({"board": name, "host": self.layout["boards"][name]["host"], "x": column, "y": row, "columns": columns, "rows": rows, "rotation": spot.get("rotation_deg", 0)})
            bottom = max(bottom, row + rows)
        for name in self.layout["boards"].keys() - placed.keys():
            tiles.append({"board": name, "host": self.layout["boards"][name]["host"], "x": 0, "y": bottom, "columns": 4, "rows": 2, "rotation": 0})
            bottom += 2
        return tiles

    def clock_problem(self, roles):
        """Explain why the clock roles read from the boards, by host, do not fit this setup."""
        for group in Layout(self.layout).groups:
            known = [roles.get(host) for host in group.hosts]
            if len(known) == 1 or None in known:
                continue
            masters = [host for host, role in zip(group.hosts, known) if role == "master"]
            if len(masters) != 1:
                return "No board is set as clock master" if not masters else "Several boards are set as clock master"
            if group.master_host not in (None, masters[0]):
                return f"The clock master is {masters[0]}, not {group.master_host} as in the layout"
            if known.count("slave") != len(known) - 1:
                return "Every board except the clock master must be set as slave"
        return ""


@dataclass
class LauncherFile:
    """What to show, read from a launcher file or a plain array layout."""

    setups: list[Setup] = field(default_factory=list)
    kiosk: bool = False
    options: dict = field(default_factory=dict)  # demo directory -> {full name of the setting: value}

    @classmethod
    def load(cls, path):
        path = Path(path)
        data = _load(path)
        if "boards" in data:
            name = path.stem.replace("-", " ").replace("_", " ")
            return cls([Setup(name[:1].upper() + name[1:], _only_layout(data))])
        if unknown := data.keys() - {"setups", "kiosk", "options"}:
            raise ValueError(f"{path}: unknown entries: {', '.join(sorted(map(str, unknown)))}")
        setups = [cls._setup(entry, path.parent) for entry in data.get("setups") or []]
        options = data.get("options") or {}
        if not isinstance(options, dict) or any(not isinstance(value, dict) for value in options.values()):
            raise ValueError(f"{path}: options must map a demo to its settings")
        return cls(setups, bool(data.get("kiosk", False)), {demo: flatten(settings) for demo, settings in options.items()})

    @staticmethod
    def _setup(entry, directory):
        if not isinstance(entry, dict) or not entry.get("name") or ("host" in entry) == ("layout" in entry) or entry.keys() - {"name", "host", "layout"}:
            raise ValueError("Each setup needs a name and either a host or a layout")
        if "host" in entry:
            return Setup.single(entry["host"], entry["name"])
        layout = entry["layout"]
        return Setup(entry["name"], _only_layout(_load(directory / layout) if isinstance(layout, str) else layout))


def kit_presets():
    """The kits in the config directory, as (name, layout)."""
    presets = []
    for path in sorted(CONFIG_DIR.glob("*.yml")):
        layout = _only_layout(_load(path))
        if len(layout.get("boards", {})) < 2:
            continue
        tiles = Setup(path.stem, layout).tiles()
        size = f"{max(t['x'] + t['columns'] for t in tiles)} × {max(t['y'] + t['rows'] for t in tiles)}"
        presets.append((f"{size} kit", tiles[0]["columns"] == 4, layout))
    sizes = [name for name, _, _ in presets]
    return [(name + (", boards horizontal" if horizontal and sizes.count(name) > 1 else ""), layout) for name, horizontal, layout in presets]


def assemble_kit(name, preset, hosts):
    """A kit preset with real board addresses, given as {board name: host}."""
    if missing := preset["boards"].keys() - hosts.keys():
        raise ValueError(f"{len(missing)} boards have no place yet")
    layout = dict(preset, boards={board: {"host": hosts[board]} for board in preset["boards"]})
    # The boards know which of them is the clock master.
    layout["clock_groups"] = [{key: value for key, value in group.items() if key != "master"} for group in preset.get("clock_groups", [])]
    return Setup(name, layout)


def _dump(data):
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, default_flow_style=None)


def as_launcher_yaml(setup, options):
    """A launcher file with one setup and the settings of the demos, given by full name."""
    options = {demo: nested(settings) for demo, settings in options.items() if settings}
    return _dump({"setups": [{"name": setup.name, "layout": setup.layout}], **({"options": options} if options else {})})


def as_demo_yaml(demo, setup, options):
    """A configuration file that starts a demo without the launcher."""
    return f"# {demo.name}. Start with: python demos/{demo.id}/main.py -c THIS_FILE.yml\n" + _dump({**(setup.layout if setup else {}), **nested(options)})
