"""Demos that show up in the launcher: every demo directory with a demo.yml."""

from dataclasses import dataclass, field
import json
from pathlib import Path
import sys

import yaml

from espargos.hardware.uart import is_uart_host

DEMOS = Path(__file__).resolve().parents[1]
GROUPS = {
    "WiFi": "Listen to the WiFi devices around you",
    "WiFi I/Q": "Measure on raw packet waveforms, including 802.11b and multiple spatial streams",
    "Bluetooth": "Follow Bluetooth LE devices",
    "I/Q signals": "Work with the raw radio signal",
    "Radar": "Transmit and watch the echoes",
}


@dataclass(frozen=True)
class Demo:
    id: str  # directory below demos/, such as wifi/camera
    name: str
    description: str
    group: str
    order: int = 100
    transmits: bool = False
    camera: bool = False
    usb: bool = False  # sensors can compress WiFi channel estimates, but not raw I/Q samples
    max_boards: int | None = None
    separate_places: bool = False  # works with arrays that do not form one aperture
    separate_clocks: bool = False  # works with arrays that do not share a clock
    options: dict = field(default_factory=dict)  # settings to start with, by full name

    @property
    def directory(self):
        return DEMOS / self.id

    def obstacle(self, setup, boards):
        """Why the demo cannot run, or an empty string. ``boards`` maps hosts to what the search found, or None."""
        if setup is None:
            return "Choose an array first"
        found = [boards.get(host) for host in setup.hosts]
        if None in found:
            return "Not connected" if len(found) == 1 else f"{found.count(None)} of {len(found)} boards not connected"
        if any(board.problem for board in found):
            return "Firmware not supported"
        if not self.usb and any(is_uart_host(host) for host in setup.hosts):
            return "USB is too slow"
        if self.max_boards is not None and len(found) > self.max_boards:
            return "Only for a single array"
        if not self.separate_places and not setup.one_aperture:
            return "Only for one array or kit"
        if not self.separate_clocks and not setup.one_clock:
            return "Needs a shared clock"
        if self.transmits and any(board.transmit_authorized is False for board in found):
            return "Needs transmit authorization"
        return ""

    def hint(self, setup, boards):
        """What to do about the obstacle."""
        silent = [boards[host].name for host in setup.hosts if boards.get(host) and boards[host].transmit_authorized is False] if setup else []
        match self.obstacle(setup, boards):
            case "Needs transmit authorization":
                return (
                    f"This demo sends radio signals, and transmitting is switched off on {', '.join(silent)}.\n\n"
                    "You can enable transmit authorization in the settings of the web interface. Only do so if you are allowed to transmit in the 2.4 GHz band with this array."
                )
            case "USB is too slow":
                return (
                    "This demo needs raw I/Q samples from every antenna, which is more data than the USB connection can carry. "
                    "The WiFi demos do work over USB, because the sensors compress their measurements first.\n\n"
                    "Connect the array with a network cable to use this demo."
                )
            case "Firmware not supported":
                return "This version of pyespargos does not work with the firmware of the array. Open the web interface to update the firmware, or update pyespargos."
            case "Only for a single array":
                return "This demo does not work with several boards. Choose a single array."
            case "Only for one array or kit":
                return "This demo treats all antennas as one large array, so it has to know where each board sits. Choose one array, or build a kit from the boards."
            case "Needs a shared clock":
                return (
                    "This demo compares the arrays with each other, which only works if one clock drives all of them.\n\n"
                    "If they are connected with clock cables, set one as clock master and the others as clock slave in their web interfaces, and switch on “Shared clock”. Otherwise choose one array."
                )
            case "Choose an array first":
                return "Find an array first. The demos then run on it."
            case "":
                return ""
        if setup is not None and any(is_uart_host(host) for host in setup.hosts):
            return "Check the USB cable. The launcher connects by itself as soon as the array answers."
        return "Check the power and the network cable. The launcher connects by itself as soon as the array answers."

    def describe_command(self):
        """Prints all settings of the demo as JSON."""
        return sys.executable, [str(self.directory / "main.py"), "--describe-settings"]

    def command(self, layout_file, options, *, camera_available=True, from_launcher=False):
        """
        :param options: Settings by full name
        :param from_launcher: Let the exit button of the kiosk mode lead back to the launcher
        """
        arguments = [str(self.directory / "main.py"), "-c", str(layout_file)]
        if from_launcher:
            arguments.append("--from-launcher")
        if self.camera and not camera_available:
            arguments.append("--no-camera")
        for key, value in options.items():
            arguments += ["-o", f"{key}={json.dumps(value)}"]  # JSON is valid YAML
        return sys.executable, arguments


def load_demos(root=DEMOS):
    demos = []
    for manifest in root.glob("*/*/demo.yml"):
        fields = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        demo = Demo(id=manifest.parent.relative_to(root).as_posix(), **fields)
        if demo.group not in GROUPS:
            raise ValueError(f"{manifest}: group must be one of {', '.join(GROUPS)}")
        demos.append(demo)
    return sorted(demos, key=lambda demo: (list(GROUPS).index(demo.group), demo.order, demo.name))
