"""Find ESPARGOS controllers on the local network and on USB."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import http.client
import ipaddress
import json
import os
import re
import socket
import threading

from .board import Board, EspargosAPIVersionError, EspargosHTTPStatusError, EspargosUnexpectedResponseError
from .hardware import uart
from .wifi.native import control as wifi_control

#: Address of a controller with factory settings.
FACTORY_ADDRESS = "192.168.1.2"

_MAX_ADDRESSES = 1024
_CLOCK_ROLES = {0: "internal", 1: "master", 2: "slave"}
_ERRORS = (OSError, http.client.HTTPException, KeyError, ValueError, EspargosHTTPStatusError, EspargosUnexpectedResponseError)


@dataclass(frozen=True)
class Firmware:
    """Installed firmware. Each build is a pair of version and build date."""

    controller: tuple[str, str]
    sensors: tuple[tuple[str, str], ...]  #: Of the sensors that have reported
    channel: str | None = "stable"  #: Where updates come from on espargos.net, None for another server
    takes_uploads: bool = False  #: Whether the controller has ``api/v6/updates``


@dataclass(frozen=True)
class DiscoveredBoard:
    """A controller that answered. ``problem`` tells why this library cannot use it."""

    host: str
    name: str
    clock_role: str | None = None  #: "internal", "master" or "slave", None if unknown
    transmit_authorized: bool | None = None
    problem: str = ""
    client: str = ""  #: Address that currently receives the measurements, "USB" for a serial connection
    address: str = ""  #: Network address that the controller reports, also over USB
    firmware: Firmware | None = None


def _answers(host, timeout):
    """Cheap check whether an ESPARGOS controller listens at a network address."""
    connection = http.client.HTTPConnection(host, timeout=timeout)
    try:
        connection.request("GET", "/api_info")
        response = connection.getresponse()
        info = json.loads(response.read(4096)) if response.status == 200 else None
        return isinstance(info, dict) and info.get("device") == "espargos"
    except (OSError, http.client.HTTPException, ValueError):
        return False
    finally:
        connection.close()


def _read_firmware(board):
    current = board.api_version[0] >= 6
    try:
        installed = json.loads(board.control.fetch("api/v6/device/firmware" if current else "fw_version"))
        controller, *sensors = ((build["version"], build["build_date"]) for build in [installed["controller"], *installed["sensors"]])
    except _ERRORS + (TypeError,):
        return None
    channel = "stable"
    try:
        updates = json.loads(board.control.fetch("api/v6/config/updates" if current else "get_webupdate_conf"))
        own_server = updates["server"] != "espargos.net" or updates.get("token_set") or not re.fullmatch("[a-z0-9-]+", updates["channel"])
        channel = None if own_server else updates["channel"]
    except _ERRORS + (TypeError,):
        pass
    return Firmware(controller, tuple(sensors), channel, takes_uploads=board.api_version >= (6, 1))


def probe(host, *, timeout=1.0) -> DiscoveredBoard | None:
    """Describe the controller at an address, or return None if there is none.

    This only reads settings. Sensors and radio settings are left alone.
    """
    if not uart.is_uart_host(host) and not _answers(host, timeout):
        return None
    try:
        board = Board(host)
    except EspargosAPIVersionError as error:
        return DiscoveredBoard(host, host, problem=str(error))
    except _ERRORS:
        return None
    try:
        role = authorized = None
        try:
            role = _CLOCK_ROLES.get(wifi_control.get_config(board)["calib-source"])
        except _ERRORS:
            pass
        try:
            authorized = bool(board.transmit_authorized)
        except _ERRORS:
            pass
        client = ""
        try:
            stream = board.api.read("stream/status")
            client = "USB" if stream["transport"] == "uart" else stream["address"].removeprefix("::ffff:").removeprefix("::FFFF:")
        except _ERRORS:
            pass
        address = board.ip_info.get("ip", "")
        return DiscoveredBoard(host, board.name, role, authorized, client=client, address="" if address == "0.0.0.0" else address, firmware=_read_firmware(board))
    finally:
        board.close()


def local_networks() -> list[ipaddress.IPv4Network]:
    """The /24 around this computer's address on its default route."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe_socket:
        try:
            probe_socket.connect((FACTORY_ADDRESS, 9))  # selects a route, sends nothing
            address = ipaddress.IPv4Address(probe_socket.getsockname()[0])
        except OSError:
            return []
    return [ipaddress.IPv4Network(f"{address}/24", strict=False)] if address.is_private and not address.is_loopback else []


def usb_hosts() -> list[str]:
    """Addresses of USB serial ports with an adapter that ESPARGOS uses. Other devices use the same adapters."""
    return ["uart:" + port.device for port in uart.serial.tools.list_ports.comports() if (port.vid, port.pid) in uart.USB_UART_BAUDRATES]


def usb_connected(host) -> bool:
    """Whether the serial port of a ``uart:`` address still exists. Does not open it."""
    device = uart.parse_uart_host(host)[0]
    return os.path.exists(device) or any(port.device == device for port in uart.serial.tools.list_ports.comports())


def parse_targets(text) -> tuple[list[str], list[ipaddress.IPv4Network]]:
    """Split a list such as ``192.168.0.0/24, espargos.local`` into hosts and networks for :func:`discover`.

    ``192.168.0.20/24`` means the whole network of that address.
    """
    hosts, networks = [], []
    for part in filter(None, re.split(r"[,;\s]+", text)):
        if "/" in part and not uart.is_uart_host(part):
            try:
                networks.append(ipaddress.IPv4Network(part, strict=False))
            except ValueError:
                raise ValueError(f"{part} is not a network. Write it like 192.168.0.0/24.") from None
        elif re.fullmatch(r"[\d.]+", part):
            try:
                hosts.append(str(ipaddress.IPv4Address(part)))
            except ValueError:
                raise ValueError(f"{part} is not a complete address. Write it like 192.168.0.10, or 192.168.0.0/24 for a network.") from None
        else:
            hosts.append(part)
    _check_size(networks)
    return hosts, networks


def _check_size(networks):
    if sum(n.num_addresses for n in networks) > _MAX_ADDRESSES:
        raise ValueError(f"This is too much to search. At most {_MAX_ADDRESSES} addresses are possible, such as one /22 network.")


def discover(hosts=(), *, networks=None, timeout=1.0, on_found=None, on_progress=None, cancelled=None) -> list[DiscoveredBoard]:
    """Look for controllers and return them in the order of their addresses.

    The given hosts, the factory address and every address of the networks are
    asked. ``networks`` defaults to :func:`local_networks`. ``on_found`` is
    called from a worker thread for each controller as soon as it answers, and
    ``on_progress(done, total)`` after each address.
    The search stops early once ``cancelled()`` returns True.
    """
    networks = [ipaddress.IPv4Network(n) for n in (local_networks() if networks is None else networks)]
    _check_size(networks)
    addresses = list(dict.fromkeys([*hosts, FACTORY_ADDRESS, *(str(a) for n in networks for a in n.hosts())]))

    done, lock = 0, threading.Lock()

    def ask(host):
        nonlocal done
        if cancelled is not None and cancelled():
            return None
        found = probe(host, timeout=timeout)
        if found is not None and on_found is not None:
            on_found(found)
        if on_progress is not None:
            with lock:
                done += 1
                on_progress(done, len(addresses))
        return found

    with ThreadPoolExecutor(max_workers=64, thread_name_prefix="espargos-discovery") as workers:
        return [board for board in workers.map(ask, addresses) if board is not None]
