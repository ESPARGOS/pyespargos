"""Read board inventory, clock wiring and planar apertures from a layout."""

from pathlib import Path

import numpy as np
import yaml

from .array_geometry import AperturePose, ArrayGeometry
from .clock_group import ClockGroup


def _mapping(value, description):
    if not isinstance(value, dict) or any(not isinstance(key, str) or not key.strip() for key in value):
        raise ValueError(f"{description} must be a mapping with nonempty names")
    return value


class Layout:
    def __init__(self, config, hosts=None):
        data = yaml.safe_load(Path(config).read_text(encoding="utf-8-sig")) if isinstance(config, (str, Path)) else config
        _mapping(data, "Layout")
        if {"array", "combined-array", "reference_controller"} & data.keys():
            raise ValueError("Use boards, clock_groups and apertures to describe the layout")
        inventory = _mapping(data.get("boards"), "boards")
        if not inventory or any(not isinstance(b, dict) or b.keys() != {"host"} for b in inventory.values()):
            raise ValueError("Each board needs a host. Place boards under apertures and cables under clock_groups")
        self.names = list(inventory)
        addresses = [b["host"] for b in inventory.values()]
        self.hosts = list(hosts) if hosts is not None else addresses
        for items in (addresses, self.hosts):
            if len(items) != len(inventory) or any(not isinstance(x, str) or not x.strip() for x in items) or len(set(items)) != len(items):
                raise ValueError("Provide one distinct address per board in inventory order")
        indices = {name: i for i, name in enumerate(self.names)}
        groups = data.get("clock_groups", [{"boards": self.names}])
        if not isinstance(groups, list):
            raise ValueError("clock_groups must be a list")
        self.groups = []
        self.lengths = np.zeros(len(inventory))
        self.factors = np.ones(len(inventory))
        for group in groups:
            if not isinstance(group, dict) or group.keys() - {"boards", "master", "reference_cables"}:
                raise ValueError("Invalid clock group fields")
            members = group.get("boards")
            if not isinstance(members, list) or not members or any(not isinstance(n, str) or n not in indices for n in members):
                raise ValueError("Each clock group needs a list of board names from the inventory")
            master = group.get("master")
            if master is not None and master not in members:
                raise ValueError(f"Clock master {master!r} must name a board in its group")
            self.groups.append(ClockGroup([self.hosts[indices[n]] for n in members], master=self.hosts[indices[master]] if master is not None else None))
            for name, cable in _mapping(group.get("reference_cables", {}), "reference_cables").items():
                if name not in members or not isinstance(cable, dict) or cable.keys() - {"length_m", "velocity_factor"}:
                    raise ValueError(f"{name}: invalid reference cable for this clock group")
                length, factor = cable.get("length_m", 0), cable.get("velocity_factor", 1)
                if any(type(x) not in (int, float) or not np.isfinite(x) for x in (length, factor)) or length < 0 or not 0 < factor <= 1:
                    raise ValueError(f"{name}: invalid reference cable length or velocity factor")
                self.lengths[indices[name]], self.factors[indices[name]] = length, factor
        # Per-sensor delay and phase that the cabled reference cannot see (antenna feeds, mounting), measured over the air once.
        self.installation_residual = {}
        for name, entry in _mapping(data.get("installation_residual", {}), "installation_residual").items():
            if name not in indices or not isinstance(entry, dict) or entry.keys() != {"frequency_hz", "phase_rad", "delay_s"}:
                raise ValueError(f"{name}: an installation residual needs frequency_hz, phase_rad and delay_s for a board of the inventory")
            phases, delays, frequency = entry["phase_rad"], entry["delay_s"], entry["frequency_hz"]
            values = [frequency, *phases, *delays] if isinstance(phases, list) and isinstance(delays, list) else [float("nan")]
            if len(values) != 17 or len(phases) != 8 or any(type(x) not in (int, float) or not np.isfinite(x) for x in values) or frequency <= 0:
                raise ValueError(f"{name}: installation residual needs a frequency and eight finite phases and delays in sensor-index order")
            self.installation_residual[self.hosts[indices[name]]] = (float(frequency), tuple(map(float, phases)), tuple(map(float, delays)))
        self.apertures = {}
        placed = set()
        for name, panel in _mapping(data.get("apertures", {}), "apertures").items():
            if not isinstance(panel, dict) or panel.keys() - {"pose", "boards"}:
                raise ValueError(f"{name}: expected boards and optional pose")
            placements = _mapping(panel.get("boards"), "aperture boards")
            if not placements or placements.keys() - indices.keys() or placed.intersection(placements):
                raise ValueError(f"{name}: each placed board must belong to the pool and to only one aperture")
            placed.update(placements)
            pose = None
            if "pose" in panel:
                fields = _mapping(panel["pose"], "pose")
                if fields.keys() != {"position", "column_direction", "row_direction"}:
                    raise ValueError(f"{name}: pose needs position, column_direction and row_direction")
                pose = AperturePose(**fields)
            geometry = ArrayGeometry(self.hosts, {indices[n]: v for n, v in placements.items()}, pose)
            self.apertures[name] = (list(placements), geometry)
