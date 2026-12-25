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


def _unused(name, names):
    """The name, with a number if it is taken."""
    return next(candidate for candidate in (name, *(f"{name}-{number}" for number in range(2, len(names) + 3))) if candidate not in names)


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

    @classmethod
    def together(cls, setups, shared_clock=False):
        """Several setups at once, each in a place of its own. They also keep their own clocks, unless one clock drives all of them."""
        boards, groups, apertures, residual = {}, [], {}, {}
        for setup in setups:
            names = {}
            for board, entry in setup.layout["boards"].items():
                names[board] = _unused(board, boards)
                boards[names[board]] = entry
            for group in setup.layout.get("clock_groups", [{"boards": list(names)}]):
                groups.append(dict(group, boards=[names[board] for board in group["boards"]]))
                if "master" in group:
                    groups[-1]["master"] = names[group["master"]]
                if "reference_cables" in group:
                    groups[-1]["reference_cables"] = {names[board]: cable for board, cable in group["reference_cables"].items()}
            for name, panel in setup.layout.get("apertures", {}).items():
                apertures[_unused(name, apertures)] = dict(panel, boards={names[board]: spot for board, spot in panel["boards"].items()})
            residual.update({names[board]: entry for board, entry in setup.layout.get("installation_residual", {}).items()})
        if shared_clock:
            cables = {board: cable for group in groups for board, cable in group.get("reference_cables", {}).items()}
            groups = [{"boards": list(boards), **({"reference_cables": cables} if cables else {})}]  # the boards know which of them is the master
        layout = {"boards": boards, "clock_groups": groups, "apertures": apertures, "installation_residual": residual}
        return cls(" + ".join(setup.name for setup in setups), {key: value for key, value in layout.items() if value})

    @property
    def hosts(self):
        return [board["host"] for board in self.layout["boards"].values()]

    @property
    def one_aperture(self):
        """Whether the layout tells where all boards are in relation to each other."""
        panels = list(self.layout.get("apertures", {}).values())
        return len(self.hosts) == 1 if not panels else len(panels) == 1 and panels[0]["boards"].keys() == self.layout["boards"].keys()

    @property
    def one_clock(self):
        return len(self.layout.get("clock_groups", [None])) == 1

    def tiles(self):
        """Position of each board in antenna spacings, seen from the antenna side.

        Apertures and boards without a place are drawn apart from each other, in one or two columns.
        """
        parts = [panel["boards"] for panel in self.layout.get("apertures", {}).values()]
        placed = {name for part in parts for name in part}
        parts += [{name: {"top_left": [0, 0]}} for name in self.layout["boards"] if name not in placed]
        parts = [[self._tile(name, spot) for name, spot in part.items()] for part in parts]
        sizes = [(max(tile["x"] + tile["columns"] for tile in part), max(tile["y"] + tile["rows"] for tile in part)) for part in parts]
        per_line = 1 if len(parts) < 4 else 2
        lines = [range(start, min(start + per_line, len(parts))) for start in range(0, len(parts), per_line)]
        widths = [sum(sizes[i][0] for i in line) + len(line) - 1 for line in lines]
        top = 0
        for line, width in zip(lines, widths):
            left = (max(widths) - width) // 2
            for i in line:
                for tile in parts[i]:
                    tile.update(x=tile["x"] + left, y=tile["y"] + top)
                left += sizes[i][0] + 1
            top += max(sizes[i][1] for i in line) + 1
        return [tile for part in parts for tile in part]

    def _tile(self, name, spot):
        row, column = spot["top_left"]
        rotation = spot.get("rotation_deg", 0)
        columns, rows = (2, 4) if rotation % 180 else (4, 2)
        return {"board": name, "host": self.layout["boards"][name]["host"], "x": column, "y": row, "columns": columns, "rows": rows, "rotation": rotation}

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
