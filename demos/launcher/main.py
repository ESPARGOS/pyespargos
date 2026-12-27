#!/usr/bin/env python
"""Launcher: find ESPARGOS arrays and start demos on them."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import threading
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

try:
    from PyQt6 import QtCore, QtGui, QtMultimedia, QtNetwork, QtQml, QtWidgets
except ImportError as error:
    sys.exit(f"The launcher and the demos need the additional packages of pyespargos[demos]. {error}")
import yaml

from demos.common.camera.video import device_name, format_name
from demos.launcher import firmware
from demos.launcher.catalog import GROUPS, load_demos
from demos.launcher.demo_settings import DemoSettings
from demos.launcher.setups import LauncherFile, Setup, as_demo_yaml, assemble_kit, kit_presets
from espargos import __version__, discovery
from espargos.board import Board
from espargos.hardware.uart import is_uart_host, parse_uart_host

POLL_INTERVAL_MS = 5000
STOP_TIMEOUT_MS = 8000  # a demo that needs longer is killed
ANSI_COLORS = re.compile(r"\x1b\[[0-9;]*m")


def local_networks():
    """The networks this computer is part of, without VPNs. Of large ones, only the /24 around the own address."""
    Flag = QtNetwork.QNetworkInterface.InterfaceFlag
    Type = QtNetwork.QNetworkInterface.InterfaceType
    networks = []
    for interface in QtNetwork.QNetworkInterface.allInterfaces():
        if not interface.flags() & Flag.IsRunning or interface.flags() & (Flag.IsLoopBack | Flag.IsPointToPoint) or interface.type() not in (Type.Ethernet, Type.Wifi):
            continue
        for entry in interface.addressEntries():
            if entry.ip().protocol() == QtNetwork.QAbstractSocket.NetworkLayerProtocol.IPv4Protocol and not entry.ip().isLinkLocal():
                networks.append(ipaddress.IPv4Network(f"{entry.ip().toString()}/{max(24, entry.prefixLength())}", strict=False))
    return list(dict.fromkeys(networks))[:4] or discovery.local_networks()


def describe_client(address):
    own = {entry.toString() for entry in QtNetwork.QNetworkInterface.allAddresses()}
    return "another program on this computer" if address in own else address


def count_arrays(count):
    return "1 array" if count == 1 else f"{count or 'no'} arrays"


# Published together with the packages, see .github/workflows/test.yml
NEWEST_VERSION = "https://espargos.net/pyespargos/launcher.json"
DOWNLOAD_PAGE = "https://github.com/ESPARGOS/pyespargos#installation"


class Launcher(QtCore.QObject):
    changed = QtCore.pyqtSignal()
    updateChanged = QtCore.pyqtSignal()
    installingChanged = QtCore.pyqtSignal()
    scanChanged = QtCore.pyqtSignal()
    settingsChanged = QtCore.pyqtSignal()
    camerasChanged = QtCore.pyqtSignal()
    failed = QtCore.pyqtSignal(str, str, str)  # title, message, log
    _boardFound = QtCore.pyqtSignal(object)
    _searchProgress = QtCore.pyqtSignal(int, int)
    _searchDone = QtCore.pyqtSignal(object, str)  # addresses that were asked, error
    _polled = QtCore.pyqtSignal(object)
    _installProgress = QtCore.pyqtSignal(str, float)
    _installDone = QtCore.pyqtSignal(str, str)  # title and message if it failed

    def __init__(self, content, *, kiosk=False, parent=None):
        super().__init__(parent)
        self._setups = list(content.setups)
        self._scanned = set()  # addresses of the setups that are there because a scan found them
        self._kiosk = kiosk or content.kiosk
        self._demos = load_demos()
        if unknown := content.options.keys() - {demo.id for demo in self._demos}:
            raise ValueError(f"Options for unknown demos: {', '.join(sorted(unknown))}")
        # A demo inherits the kiosk mode, and its exit button leads straight back here
        inherited = {"generic.kiosk_mode": True, "generic.kiosk_mode_allow_shutdown": False} if self._kiosk else {}
        self._settings = {demo.id: DemoSettings(demo, {**inherited, **content.options.get(demo.id, {})}, self) for demo in self._demos}
        for settings in self._settings.values():
            settings.changed.connect(self.settingsChanged)
        self._media = QtMultimedia.QMediaDevices(self)
        self._media.videoInputsChanged.connect(self.camerasChanged)
        self._presets = kit_presets()
        self._selected = [0] if self._setups else []  # several setups are used side by side
        self._shared_clock = None  # what was chosen for several setups, None to go by the clock roles of the boards
        self._together = None
        self._boards = {}  # host -> DiscoveredBoard, or None if it did not answer
        self._found = {}
        self._searching = False
        self._scan_target = ""  # what is or was searched, in words
        self._scan_text, self._scan_failed, self._scan_progress = "", False, 0.0
        self._answered = set()
        self._switch_to = ""
        self._polling = False
        self._closing = threading.Event()
        self._cancelled = threading.Event()
        self._process = None
        self._group = None
        self._running = None
        self._stopped = False
        self._output = b""
        self._update = {"state": ""}  # then "checking", and "current", "available" or "unknown"
        self._published = {}  # channel -> builds, None while asking, or an error text
        self._installing = {}  # what the running firmware update does
        self._network = QtNetwork.QNetworkAccessManager(self)
        self._files = tempfile.TemporaryDirectory(prefix="espargos-launcher-")
        self._workers = ThreadPoolExecutor(max_workers=8, thread_name_prefix="launcher")
        self._boardFound.connect(self._on_board_found)
        self._searchProgress.connect(self._on_search_progress)
        self._searchDone.connect(self._on_search_done)
        self._polled.connect(self._on_polled)
        self._installProgress.connect(self._set_installing)
        self._installDone.connect(self._on_installed)
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(POLL_INTERVAL_MS)
        self._timer.timeout.connect(self.poll)
        self._timer.start()
        self.poll()

    # State shown by the window

    @property
    def _busy(self):
        return self._process is not None or bool(self._installing)

    @property
    def temporary_directory(self):
        return self._files.name

    @property
    def setup(self):
        """What the demos get: the selected setup, or the selected ones together."""
        chosen = [self._setups[index] for index in self._selected]
        if len(chosen) < 2:
            return chosen[0] if chosen else None
        key = chosen, self.sharedClock
        if self._together is None or self._together[0] != key:
            self._together = key, Setup.together(*key)
        return self._together[1]

    @QtCore.pyqtProperty(bool, constant=True)
    def kiosk(self):
        return self._kiosk

    @QtCore.pyqtProperty(list, notify=changed)
    def setupNames(self):
        names = [setup.name for setup in self._setups]
        return [f"{name} ({setup.hosts[0]})" if names.count(name) > 1 and len(setup.hosts) == 1 else name for name, setup in zip(names, self._setups)]

    @QtCore.pyqtProperty(list, notify=changed)
    def selected(self):
        return self._selected

    @QtCore.pyqtProperty(list, notify=changed)
    def selectedHosts(self):
        """The arrays that are selected by themselves, not as a part of a kit."""
        return [setup.hosts[0] for setup in (self._setups[index] for index in self._selected) if len(setup.hosts) == 1]

    @QtCore.pyqtProperty(str, notify=changed)
    def title(self):
        names = self.setupNames
        return " + ".join(names[index] for index in self._selected)

    @QtCore.pyqtProperty(bool, notify=changed)
    def sharedClock(self):
        """Whether one clock drives all selected setups."""
        if self._shared_clock is not None:
            return self._shared_clock
        boards = [self._boards.get(host) for index in self._selected for host in self._setups[index].hosts]
        roles = [board.clock_role if board else None for board in boards]
        return roles.count("master") == 1 and roles.count("slave") == len(roles) - 1

    @sharedClock.setter
    def sharedClock(self, shared):
        self._shared_clock = shared
        self.changed.emit()

    @QtCore.pyqtProperty(list, notify=changed)
    def tiles(self):
        if self.setup is None:
            return []
        boards = [(tile, self._boards.get(tile["host"])) for tile in self.setup.tiles()]
        return [dict(tile, online=board is not None, name=board.name if board else "") for tile, board in boards]

    @QtCore.pyqtProperty(bool, notify=changed)
    def online(self):
        return self.setup is not None and all(self._boards.get(host) for host in self.setup.hosts)

    @QtCore.pyqtProperty(str, notify=changed)
    def status(self):
        if self.setup is None:
            if self._found and not self._searching:
                return f"Found {count_arrays(len(self._found))}. Choose one or several."
            return self._scan_text or "No array yet"
        hosts = self.setup.hosts
        if any(host not in self._boards for host in hosts):
            return "Connecting …"
        found = [self._boards[host] for host in hosts]
        if missing := [host for host, board in zip(hosts, found) if board is None]:
            return "Waiting for " + ", ".join(missing)
        if problems := [board.problem for board in found if board.problem]:
            return problems[0]
        if problem := self.setup.clock_problem({board.host: board.clock_role for board in found}):
            return problem
        if self.usedBy:
            return f"In use by {self.usedBy}"
        return "Ready, connected over USB" if any(map(is_uart_host, hosts)) else "Ready"

    @QtCore.pyqtProperty(str, notify=changed)
    def usedBy(self):
        """Who else receives data from the array. Starting a demo would interrupt them."""
        if self.setup is None or self._process is not None:
            return ""
        found = [self._boards.get(host) for host in self.setup.hosts]
        return ", ".join(dict.fromkeys(describe_client(board.client) for board in found if board and board.client))

    @QtCore.pyqtProperty(str, notify=changed)
    def networkAddress(self):
        """Where an array connected over USB could be found on the network."""
        board = self._boards.get(self.setup.hosts[0]) if self.setup and len(self.setup.hosts) == 1 else None
        return board.address if board and is_uart_host(board.host) else ""

    @QtCore.pyqtProperty(list, constant=True)
    def groups(self):
        """The demos to show. What changes about them is in ``obstacles``."""

        def describe(demo):
            icon = QtCore.QUrl.fromLocalFile(str(demo.directory / "icon.svg")).toString()
            return {"id": demo.id, "name": demo.name, "description": demo.description, "icon": icon}

        groups = [{"name": name, "subtitle": subtitle, "demos": [describe(demo) for demo in self._demos if demo.group == name]} for name, subtitle in GROUPS.items()]
        return [group for group in groups if group["demos"]]

    @QtCore.pyqtProperty("QVariantMap", notify=changed)
    def obstacles(self):
        """Why demos cannot run, by demo ID."""
        return {demo.id: {"text": demo.obstacle(self.setup, self._boards), "hint": demo.hint(self.setup, self._boards)} for demo in self._demos}

    @QtCore.pyqtProperty(list, notify=changed)
    def webInterfaces(self):
        """Boards of the setup that answer on the network."""
        found = [self._boards.get(host) for host in self.setup.hosts] if self.setup else []
        return [{"host": board.host, "name": board.name} for board in found if board and not is_uart_host(board.host)]

    @QtCore.pyqtProperty(bool, notify=changed)
    def searching(self):
        return self._searching

    @QtCore.pyqtProperty("QVariantMap", notify=scanChanged)
    def scan(self):
        """What the search does or did, in words, and how far it got."""
        return {"text": self._scan_text, "failed": self._scan_failed, "progress": self._scan_progress}

    @QtCore.pyqtProperty(list, notify=changed)
    def found(self):
        return [
            {"host": board.host, "usb": is_uart_host(board.host), "name": board.name, "role": board.clock_role or "", "problem": board.problem, "usedBy": describe_client(board.client) if board.client else ""}
            for board in sorted(self._found.values(), key=lambda board: (board.name, board.host))
        ]

    @QtCore.pyqtProperty(list, constant=True)
    def kits(self):
        return [{"name": name, "tiles": Setup(name, layout).tiles()} for name, layout in self._presets]

    @QtCore.pyqtProperty("QVariantMap", notify=changed)
    def running(self):
        """Name and icon of the demo that has the array, or nothing."""
        return {"name": self._running.name, "icon": QtCore.QUrl.fromLocalFile(str(self._running.directory / "icon.svg")).toString()} if self._running else {}

    @QtCore.pyqtProperty(bool, notify=changed)
    def stopping(self):
        return self._running is not None and self._stopped

    # Setups

    @QtCore.pyqtSlot(int)
    def select(self, index):
        """Use only this setup."""
        if 0 <= index < len(self._setups):
            self._choose([index])

    @QtCore.pyqtSlot(int)
    def toggle(self, index):
        """Use this setup together with the others, or no longer."""
        if index in self._selected:
            if len(self._selected) > 1:
                self._choose([other for other in self._selected if other != index])
        elif 0 <= index < len(self._setups):
            hosts = set(self._setups[index].hosts)  # a board can also belong to a kit
            self._choose(sorted([index, *(other for other in self._selected if hosts.isdisjoint(self._setups[other].hosts))]))

    def _choose(self, indices):
        if indices != self._selected:
            self._selected, self._shared_clock = indices, None
            self.changed.emit()
            self.poll()

    def _add(self, setup):
        for index, known in enumerate(self._setups):
            if known.layout == setup.layout:
                return self.select(index)
        self._setups.append(setup)
        self.select(len(self._setups) - 1)

    @QtCore.pyqtSlot(str)
    def useBoard(self, host):
        self.select(self._index_of(host))

    @QtCore.pyqtSlot(str)
    def toggleBoard(self, host):
        self.toggle(self._index_of(host))

    def _index_of(self, host):
        self._list_board(self._found[host])
        return next(index for index, setup in enumerate(self._setups) if setup.hosts == [host])

    def _list_board(self, board):
        setup = Setup.single(board.host, board.name + (" (USB)" if is_uart_host(board.host) else ""))
        for index, known in enumerate(self._setups):
            if known.hosts == [board.host]:
                if board.host in self._scanned:
                    self._setups[index] = setup  # it may have a new name
                return
        self._setups.append(setup)
        self._scanned.add(board.host)

    def _list_found(self):
        """Show what the last scan found: new arrays, new names, and without the arrays that are gone."""
        current = [self._setups[index].hosts for index in self._selected]
        gone = {host for host in self._scanned - self._found.keys() if not ([host] in current and self._boards.get(host))}
        self._scanned -= gone
        self._setups = [setup for setup in self._setups if len(setup.hosts) > 1 or setup.hosts[0] not in gone]
        in_kits = {host for setup in self._setups if len(setup.hosts) > 1 for host in setup.hosts}
        for board in sorted(self._found.values(), key=lambda board: (board.name, board.host)):
            if board.host not in in_kits:
                self._list_board(board)
        listed = [setup.hosts for setup in self._setups]
        self._selected = sorted(listed.index(hosts) for hosts in current if hosts in listed)
        if len(self._selected) != len(current):
            self._shared_clock = None

    @QtCore.pyqtSlot(int, "QVariantMap", result=bool)
    def createKit(self, preset, hosts):
        name, layout = self._presets[preset]
        try:
            setup = assemble_kit(name, layout, {board: host for board, host in hosts.items() if host})
        except ValueError as error:
            self.failed.emit("The kit is not complete", str(error), "")
            return False
        self._add(setup)
        return True

    # Settings of the demos

    @QtCore.pyqtProperty(list, notify=settingsChanged)
    def customized(self):
        """Demos that start with other settings than usual."""
        return [demo_id for demo_id, settings in self._settings.items() if settings.changes]

    @QtCore.pyqtSlot(str, result=QtCore.QObject)
    def settingsOf(self, demo_id):
        settings = self._settings[demo_id]
        settings.load()
        return settings

    @QtCore.pyqtSlot()
    def forgetVisitor(self):
        """In kiosk mode, everybody starts with the settings from the launcher file."""
        if self._kiosk:
            for settings in self._settings.values():
                if settings.changes:
                    settings.reset()

    @QtCore.pyqtSlot(str)
    def copyDemo(self, demo_id):
        settings = self._settings[demo_id]
        QtGui.QGuiApplication.clipboard().setText(as_demo_yaml(settings.demo, self.setup, settings.options))

    @QtCore.pyqtProperty(list, notify=camerasChanged)
    def cameras(self):
        return [{"value": device_name(device), "text": device.description()} for device in QtMultimedia.QMediaDevices.videoInputs()]

    @QtCore.pyqtSlot(str, result=list)
    def cameraFormats(self, name):
        devices = QtMultimedia.QMediaDevices.videoInputs()
        device = next((device for device in devices if name and name in device_name(device)), QtMultimedia.QMediaDevices.defaultVideoInput())
        return [{"value": text, "text": text} for text in dict.fromkeys(format_name(entry) for entry in device.videoFormats())]

    # Boards. All network access happens on worker threads.

    @QtCore.pyqtSlot()
    def poll(self):
        # A running demo or update has the array to itself.
        if self._polling or self._busy or self.setup is None or self._closing.is_set():
            return
        self._polling = True
        hosts, known = self.setup.hosts, dict(self._boards)

        def probe(host):
            # Do not open a serial port again and again
            if is_uart_host(host) and known.get(host):
                return known[host] if discovery.usb_connected(host) else None
            return discovery.probe(host)

        def ask():
            try:
                with ThreadPoolExecutor(max_workers=8) as workers:
                    result = dict(zip(hosts, workers.map(probe, hosts)))
            except Exception:
                result = dict.fromkeys(hosts)
            if not self._closing.is_set():
                self._polled.emit(result)

        self._workers.submit(ask)

    def _on_polled(self, boards):
        self._polling = False
        if self._installing:
            return
        changed = any(host not in self._boards or self._boards[host] != board for host, board in boards.items())
        self._boards.update(boards)
        self._ask_for_firmware()
        if changed:
            self.changed.emit()
        if self.setup and any(host not in self._boards for host in self.setup.hosts):
            self.poll()

    @QtCore.pyqtSlot(result=str)
    def localNetworks(self):
        return ", ".join(map(str, local_networks()))

    @QtCore.pyqtSlot()
    @QtCore.pyqtSlot(str)
    def search(self, where=""):
        """Ask every address of the given networks, or of the networks of this computer."""
        if self._searching or self._busy:
            return
        try:
            hosts, networks = discovery.parse_targets(where.strip() or self.localNetworks())
        except ValueError as error:
            return self._set_scan(str(error), failed=True)
        targets = [*hosts, *map(str, networks)]
        if discovery.FACTORY_ADDRESS not in hosts and not any(ipaddress.ip_address(discovery.FACTORY_ADDRESS) in network for network in networks):
            targets.append(f"the factory address {discovery.FACTORY_ADDRESS}")
        known = [host for setup in self._setups for host in setup.hosts if not is_uart_host(host)]

        def work(cancelled):
            asked = {*hosts, *known, discovery.FACTORY_ADDRESS, *(str(address) for network in networks for address in network.hosts())}
            discovery.discover([*hosts, *known], networks=networks, on_found=self._report, on_progress=self._report_progress, cancelled=cancelled)
            return asked

        self._search(" and ".join([", ".join(targets[:-1]), targets[-1]] if len(targets) > 1 else targets), work)

    @QtCore.pyqtSlot()
    def searchUsb(self):
        if self._searching or self._busy:
            return
        hosts = discovery.usb_hosts()
        devices = [parse_uart_host(host)[0] for host in hosts]
        if not hosts:
            return self._set_scan("No USB serial port of an array on this computer. Is the USB cable connected?", failed=True)
        if locked := [device for device in devices if os.path.exists(device) and not os.access(device, os.R_OK | os.W_OK)]:
            return self._set_scan(f"You are not allowed to open {', '.join(locked)}. On Linux, add your user to the group that owns it, then log in again.", failed=True)

        def work(cancelled):
            for index, host in enumerate(hosts):
                if not cancelled() and (board := discovery.probe(host)):
                    self._report(board)
                self._report_progress(index + 1, len(hosts))
            return set(hosts)

        self._search(", ".join(devices), work)

    @QtCore.pyqtSlot()
    def switchToNetwork(self):
        """Use the array over the network instead of USB, if it answers there."""
        if self.networkAddress and not self._searching:
            self._switch_to = self.networkAddress
            self.search(self._switch_to)

    @QtCore.pyqtSlot()
    def stopSearch(self):
        self._cancelled.set()

    def _set_scan(self, text, *, failed=False, progress=0.0):
        self._scan_text, self._scan_failed, self._scan_progress = text, failed, progress
        self.scanChanged.emit()
        self.changed.emit()

    def _search(self, target, work):
        self._searching = True
        self._answered = set()
        self._cancelled.clear()
        self._scan_target = target
        self._set_scan(f"Scanning {target} …")

        def run():
            asked, message = set(), ""
            try:
                asked = work(lambda: self._closing.is_set() or self._cancelled.is_set())
            except Exception as error:
                message = str(error) or type(error).__name__
            if not self._closing.is_set():
                self._searchDone.emit(asked, message)

        self._workers.submit(run)

    def _report(self, board):
        if not self._closing.is_set():
            self._boardFound.emit(board)

    def _report_progress(self, done, total):
        if not self._closing.is_set():
            self._searchProgress.emit(done, total)

    def _on_search_progress(self, done, total):
        self._scan_progress = done / total
        self.scanChanged.emit()

    def _on_board_found(self, board):
        self._answered.add(board.host)
        self._found[board.host] = board
        self._boards[board.host] = board
        self._ask_for_firmware()
        self.changed.emit()

    def _on_search_done(self, asked, message):
        self._searching = False
        count = len(self._answered)
        if message:
            self._set_scan(f"The scan failed: {message}", failed=True)
        elif self._cancelled.is_set():
            self._list_found()
            self._set_scan(f"Scan stopped, {count_arrays(count)} so far.")
        else:
            # Forget arrays that did not answer again
            self._found = {host: board for host, board in self._found.items() if (discovery.usb_connected(host) if is_uart_host(host) else host not in asked) or host in self._answered}
            self._list_found()
            self._set_scan(f"Found {count_arrays(count)}{' over USB' if any(map(is_uart_host, asked)) else ''}." if count else f"No array answered on {self._scan_target}.", progress=1.0)
        wanted, self._switch_to = self._switch_to, ""
        if wanted in self._answered:
            self.useBoard(wanted)
        elif wanted:
            self.failed.emit("The array is not on the network", f"It does not answer at {wanted}. Is a network cable connected, and is this computer in the same network?", "")
        elif self.setup is None and len(self._found) == 1:
            self.useBoard(next(iter(self._found)))

    @QtCore.pyqtSlot(str)
    def blink(self, host):
        """Let the lights of one array blink."""
        if self._busy:
            return

        def ask():
            try:
                board = Board(host)
                try:
                    if board.api_version[0] >= 6:
                        board.control.fetch("api/v6/device/identify", "")
                    else:
                        board.control.fetch("identify")
                finally:
                    board.close()
            except Exception as error:
                if not self._closing.is_set():
                    self.failed.emit(f"{host} does not blink", str(error) or type(error).__name__, "")

        self._workers.submit(ask)

    @QtCore.pyqtSlot(str)
    def openWebInterface(self, host):
        QtGui.QDesktopServices.openUrl(QtCore.QUrl("http://" + host))

    # Updates of the launcher, which it only points out

    def _set_update(self, state, version=""):
        self._update = {"state": state, "version": version}
        self.updateChanged.emit()

    @QtCore.pyqtSlot()
    def check_for_update(self, url=NEWEST_VERSION):
        if self._update["state"] == "checking":
            return
        self._set_update("checking")
        request = QtNetwork.QNetworkRequest(QtCore.QUrl(url))
        request.setTransferTimeout(10_000)
        reply = self._network.get(request)
        reply.finished.connect(lambda: self._on_newest_version(reply))

    def _on_newest_version(self, reply):
        def numbers(version):
            return [int(number) for number in version.split(".")]

        reply.deleteLater()
        if reply.error() != QtNetwork.QNetworkReply.NetworkError.NoError:
            return self._set_update("unknown")  # often, there is no internet access
        try:
            newest = json.loads(bytes(reply.readAll()))["version"]
            self._set_update("available" if numbers(newest) > numbers(__version__) else "current", newest)
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            self._set_update("unknown")
            logging.getLogger(__name__).warning("Could not read the newest version: %r", error)

    @QtCore.pyqtProperty("QVariantMap", notify=updateChanged)
    def update(self):
        return self._update

    @QtCore.pyqtProperty(str, constant=True)
    def version(self):
        return __version__

    @QtCore.pyqtSlot()
    def openDownloadPage(self):
        QtGui.QDesktopServices.openUrl(QtCore.QUrl(DOWNLOAD_PAGE))

    # Firmware of the arrays

    def _download(self, url, done, progress=None):
        """Call ``done`` with the content, or None if that failed."""
        request = QtNetwork.QNetworkRequest(QtCore.QUrl(url))
        request.setTransferTimeout(10_000)
        reply = self._network.get(request)
        if progress is not None:
            reply.downloadProgress.connect(lambda received, total: progress(received / total if total > 0 else 0.0))

        def finished():
            reply.deleteLater()
            done(bytes(reply.readAll()) if reply.error() == QtNetwork.QNetworkReply.NetworkError.NoError else None)

        reply.finished.connect(finished)

    def _download_all(self, urls, done, progress=lambda fraction: None):
        """Call ``done`` with a dictionary of all contents, by the keys of ``urls``."""
        contents, fractions = {}, dict.fromkeys(urls, 0.0)

        def take(key, content):
            contents[key] = content
            if len(contents) == len(urls):
                done(contents)

        def count(key, fraction):
            fractions[key] = fraction
            progress(sum(fractions.values()) / len(fractions))

        for key, url in urls.items():
            self._download(url, lambda content, key=key: take(key, content), lambda fraction, key=key: count(key, fraction))

    def _ask_for_firmware(self):
        """Find out what is published for the arrays that are here."""
        for channel in {board.firmware.channel for board in self._boards.values() if board and board.firmware} - {None, *self._published}:
            self._published[channel] = None

            def done(answers, channel=channel):
                try:
                    if None in answers.values():
                        raise ValueError("no answer")  # often, there is no internet access
                    self._published[channel] = firmware.read_published(**answers)
                except ValueError as error:
                    self._published[channel] = str(error)
                self.changed.emit()

            names = {"controller": "controller", "sensors": "sensor"}
            self._download_all({part: f"{firmware.SERVER}/{channel}/espargos-{name}-artifact.json" for part, name in names.items()}, done)

    @QtCore.pyqtSlot()
    def checkFirmware(self):
        self._published = {channel: published for channel, published in self._published.items() if published is None}
        self._ask_for_firmware()
        self.changed.emit()
        self.poll()

    def _firmware_updates(self, board):
        """The state of the firmware, a text about it, and the parts to install. An array with the published firmware can get all of it again."""
        if board is None:
            return "unknown", "Does not answer", []
        if board.firmware is None:
            return "unknown", board.problem or "Does not report its firmware", []
        if board.firmware.channel is None:
            return "unknown", "Set to its own update server. The update page can ask it", []
        published = self._published.get(board.firmware.channel)
        if published is None:
            return "checking", "Asking espargos.net …", []
        if isinstance(published, str):
            return "unknown", "Could not ask espargos.net for new firmware", []
        if (count := len(board.firmware.sensors)) != firmware.SENSOR_COUNT:
            return "unknown", f"Only {count} of {firmware.SENSOR_COUNT} sensors have reported their firmware", []
        try:
            parts = firmware.find_updates(board.firmware, published)
        except ValueError:
            return "unknown", "Reports a build date that cannot be read", []
        state, text = "available", "New: "
        if not parts:
            parts = firmware.find_differences(board.firmware, published)
            state, text = "newer", "Newer than on espargos.net: "
        if not parts:
            return "current", "Up to date", list(firmware.IMAGES)
        builds = []
        for part, installed in (("controller", [board.firmware.controller]), ("sensors", board.firmware.sensors)):
            if part in parts:
                version, date = published[part]
                builds.append(f"{part} {version} {'rebuilt on' if {build[0] for build in installed} == {version} else 'from'} {date[:10]}")
        return state, text + ", ".join(builds), parts

    @QtCore.pyqtProperty("QVariantMap", notify=changed)
    def firmware(self):
        """What is installed on each board of the setup, how that compares to what is published, and whether there is anything to install."""
        boards, obstacle = [], ""
        hosts = self.setup.hosts if self.setup else []
        updates = {host: self._firmware_updates(self._boards[host]) if host in self._boards else ("checking", "Connecting …", []) for host in hosts}
        states = [state for state, _, _ in updates.values()]
        overall = next((state for state in ("available", "checking", "unknown", "newer", "current") if state in states), "")
        for host, (state, text, parts) in updates.items():
            board = self._boards.get(host)
            name = board.name if board else host
            installed = ""
            if board and board.firmware:
                sensors = " and ".join(sorted({f"{version} from {date[:10]}" for version, date in board.firmware.sensors})) or "unknown"
                installed = "Controller {} from {:.10}, sensors {}".format(*board.firmware.controller, sensors)
            install = state == overall and bool(parts)
            if install and is_uart_host(host):
                obstacle = f"{name} is connected over USB. Updates need a network connection."
            elif install and not board.firmware.takes_uploads:
                obstacle = f"The firmware of {name} is too old to be updated from here. Please use its update page."
            page = "" if board is None or is_uart_host(host) else host
            channel = board.firmware.channel or "" if board and board.firmware else ""
            boards.append({"host": host, "name": name, "state": state, "text": text, "installed": installed, "channel": channel, "page": page, "install": install})
        installable = any(board["install"] for board in boards)
        if installable and self.usedBy and not obstacle:
            obstacle = f"In use by {self.usedBy}. An update would interrupt that."
        return {"state": overall, "boards": boards, "installable": installable, "obstacle": obstacle}

    @QtCore.pyqtProperty("QVariantMap", notify=installingChanged)
    def installing(self):
        """Text and progress of the running update, or nothing."""
        return self._installing

    def _set_installing(self, text, progress):
        self._installing = {"text": text, "progress": progress}
        self.installingChanged.emit()

    @QtCore.pyqtSlot(str)
    def openUpdatePage(self, host):
        QtGui.QDesktopServices.openUrl(QtCore.QUrl(f"http://{host}/#update"))

    @QtCore.pyqtSlot()
    def updateFirmware(self):
        """Install the published firmware on the boards of the setup, one after the other.

        First, this updates all boards with an older one. If there are none, it replaces newer ones, and otherwise installs the same again.

        In a kit, the clock of a board can come from another one, which must not restart meanwhile.
        """
        state = self.firmware
        if self._busy or not state["installable"] or state["obstacle"]:
            return
        self.stopSearch()
        jobs = []
        for host in (entry["host"] for entry in state["boards"] if entry["install"]):
            board = self._boards[host]
            jobs.append((host, board.name, board.firmware.channel, self._firmware_updates(board)[2]))
        published = dict(self._published)
        urls = {(channel, part): f"{firmware.SERVER}/{channel}/{firmware.IMAGES[part].file}" for _, _, channel, parts in jobs for part in parts}
        steps = 1 + sum(len(parts) for *_, parts in jobs)

        def install(images):
            name, done = "", 1
            try:
                for (channel, part), data in images.items():
                    if data is None:
                        raise ConnectionError("Could not download the new firmware from espargos.net.")
                    firmware.check_image(part, data, published[channel])
                for host, name, channel, parts in jobs:

                    def progress(part, text, fraction):
                        self._installProgress.emit(f"{name}: {text} …", (done + parts.index(part) + fraction) / steps)

                    firmware.install(host, parts, {part: images[channel, part] for part in parts}, published[channel], progress=progress, cancelled=self._closing.is_set)
                    done += len(parts)
                self._installDone.emit("", "")
            except Exception as error:
                if not self._closing.is_set():
                    self._installDone.emit(f"The update of {name} failed" if name else "Nothing was updated", str(error) or type(error).__name__)

        self._set_installing("Downloading the new firmware …", 0.0)
        self.changed.emit()
        self._download_all(urls, lambda images: self._workers.submit(install, images), lambda fraction: self._set_installing("Downloading the new firmware …", fraction / steps))

    def _on_installed(self, title, message):
        self._installing = {}
        for host in self.setup.hosts:
            self._boards.pop(host, None)  # it has restarted
        self.installingChanged.emit()
        self.changed.emit()
        self.poll()
        if title:
            self.failed.emit(title, message, "")

    # Demos

    @QtCore.pyqtSlot(str)
    def launch(self, demo_id):
        demo = next(demo for demo in self._demos if demo.id == demo_id)
        if self._busy or demo.obstacle(self.setup, self._boards):
            return
        self.stopSearch()  # leave the array to the demo
        layout = Path(self._files.name) / "setup.yml"
        layout.write_text(yaml.safe_dump(self.setup.layout, sort_keys=False), encoding="utf-8")
        program, arguments = demo.command(
            layout,
            self._settings[demo.id].options,
            camera_available=not demo.camera or bool(QtMultimedia.QMediaDevices.videoInputs()),
        )
        self._output, self._stopped = b"", False
        self._process = process = QtCore.QProcess(self)
        process.setProcessChannelMode(QtCore.QProcess.ProcessChannelMode.MergedChannels)
        environment = QtCore.QProcessEnvironment.systemEnvironment()
        environment.insert("PYTHONIOENCODING", "utf-8")  # as _on_finished reads it, Windows has another default
        if sys.platform != "win32":
            process.setUnixProcessParameters(QtCore.QProcess.UnixProcessFlag.CreateNewSession)  # see _end_helpers
            process.started.connect(lambda: setattr(self, "_group", process.processId()))
        elif program == sys.executable != sys._base_executable:
            # The python.exe of a virtual environment only starts the real interpreter, so
            # stop() would not reach the demo. Start that one directly, like multiprocessing.
            program = sys._base_executable
            environment.insert("__PYVENV_LAUNCHER__", sys.executable)
        process.setProcessEnvironment(environment)
        process.readyRead.connect(self._read_output)
        process.finished.connect(self._on_finished)
        process.errorOccurred.connect(self._on_process_error)
        self._running = demo
        self.changed.emit()
        process.start(program, arguments)

    def _read_output(self):
        data = bytes(self._process.readAll())
        sys.stderr.buffer.write(data)
        sys.stderr.flush()
        self._output = (self._output + data)[-20000:]

    def _on_process_error(self, error):
        if error == QtCore.QProcess.ProcessError.FailedToStart:
            self._on_finished(-1, QtCore.QProcess.ExitStatus.CrashExit)

    def _end_helpers(self):
        """Some demos calculate in processes of their own, which stay behind when the demo crashes or is killed."""
        group, self._group = self._group, None
        if group:
            try:
                os.killpg(group, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

    def _silence(self, hosts):
        """An array keeps transmitting when a demo crashes or is killed."""
        for host in hosts:
            try:
                board = Board(host)
                try:
                    board.api.post("iq/tx", {"muted": True})
                finally:
                    board.close()
            except Exception as error:
                if not self._closing.is_set():
                    self.failed.emit(f"{host} may still be transmitting", str(error) or type(error).__name__, "")

    def _on_finished(self, code, status):
        demo, process = self._running, self._process
        clean = code == 0 and status == QtCore.QProcess.ExitStatus.NormalExit
        self._read_output()
        self._end_helpers()
        if demo.transmits and not clean:
            self._workers.submit(self._silence, self.setup.hosts)
        self._process, self._running = None, None
        process.deleteLater()
        # Until the array noticed that the demo is gone, it would seem to be in use
        self._boards = {host: board and replace(board, client="") for host, board in self._boards.items()}
        self.changed.emit()
        QtCore.QTimer.singleShot(1000, self.poll)
        if not self._stopped and not clean:
            lines = [line for line in ANSI_COLORS.sub("", self._output.decode("utf-8", "replace")).splitlines() if line.strip()]
            if code == 2 and lines and (refused := re.fullmatch(r"\S+: error: (.*)", lines[-1])):
                return self.failed.emit(f"{demo.name} cannot start with these settings", refused[1], "")
            self.failed.emit(f"{demo.name} stopped unexpectedly", lines[-1] if lines else process.errorString(), "\n".join(lines[-30:-1]))

    @QtCore.pyqtSlot()
    def stop(self):
        """Ask the demo to close, so that it can leave the array in a clean state."""
        if self._process is None or not self._process.processId():
            return
        self._stopped = True
        self.changed.emit()
        if sys.platform == "win32":
            self._process.terminate()  # closes its windows
        else:
            os.kill(self._process.processId(), signal.SIGINT)
        timeout = QtCore.QTimer(self._process)
        timeout.setSingleShot(True)
        timeout.timeout.connect(self._process.kill)
        timeout.start(STOP_TIMEOUT_MS)

    @QtCore.pyqtSlot()
    def shutdownComputer(self):
        subprocess.Popen(["systemctl", "poweroff"])

    def close(self):
        self._closing.set()
        self._timer.stop()
        if self._process is not None:
            process = self._process
            process.finished.disconnect(self._on_finished)
            self.stop()
            if not process.waitForFinished(STOP_TIMEOUT_MS):
                process.kill()
                process.waitForFinished(1000)
            self._end_helpers()
            if self._running.transmits and (process.exitCode() != 0 or process.exitStatus() != QtCore.QProcess.ExitStatus.NormalExit):
                self._silence(self.setup.hosts)
            self._process = None
        for settings in self._settings.values():
            settings.close()
        self._workers.shutdown(wait=True, cancel_futures=True)
        self._files.cleanup()


class BoardMeshes(QtCore.QObject):
    def __init__(self, geometries, parent):
        super().__init__(parent)
        self._geometries = geometries

    @QtCore.pyqtProperty(QtCore.QObject, constant=True)
    def body(self):
        return self._geometries[0]

    @QtCore.pyqtProperty(QtCore.QObject, constant=True)
    def face(self):
        return self._geometries[1]


class BoardScene(QtCore.QObject):
    """The array model for ArrayScene.qml."""

    def __init__(self, directory, parent=None):
        from demos.launcher.board_model import MeshGeometry, read_model

        super().__init__(parent)
        self._geometry, self._model = MeshGeometry, read_model()
        self._texture = Path(directory) / "board.png"
        self._texture.write_bytes(self._model["texture"])

    @QtCore.pyqtSlot(result=QtCore.QObject)
    def createMeshes(self):
        """Meshes for one 3D view. Qt cannot share them between views that are not in a window yet."""
        return BoardMeshes([self._geometry(self._model[name]) for name in ("case", "board")], self)

    @QtCore.pyqtProperty(QtCore.QUrl, constant=True)
    def boardTexture(self):
        return QtCore.QUrl.fromLocalFile(str(self._texture))


def load_scene(launcher):
    """The 3D model, or None. Some Linux distributions package Qt Quick 3D separately."""
    try:
        return BoardScene(launcher.temporary_directory, launcher)
    except (ImportError, OSError, ValueError, KeyError) as error:
        print(f"Showing arrays as a drawing, because the 3D view is not available: {error}", file=sys.stderr)
        return None


def open_window(launcher):
    """Return the QML engine, which owns the window. Let go of it before the launcher."""
    for font in Path(__file__).parent.glob("fonts/*.ttf"):
        QtGui.QFontDatabase.addApplicationFont(str(font))
    QtWidgets.QApplication.setFont(QtGui.QFont("Carlito", 11))
    engine = QtQml.QQmlApplicationEngine()
    engine.rootContext().setContextProperty("launcher3d", load_scene(launcher))
    engine.setInitialProperties({"launcher": launcher})
    engine.load(QtCore.QUrl.fromLocalFile(str(Path(__file__).with_name("Main.qml"))))
    return engine


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", nargs="?", help="Launcher file or array layout (YAML) with known arrays. Without it, the launcher searches the network.")
    parser.add_argument("--kiosk", action="store_true", help="Full screen, limited to the arrays in the file")
    arguments = parser.parse_args(argv)
    try:
        content = LauncherFile.load(arguments.file) if arguments.file else LauncherFile()
        if (arguments.kiosk or content.kiosk) and not content.setups:
            raise ValueError("Kiosk mode needs a file with at least one setup")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError) as error:
        parser.error(str(error))

    os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "Material")
    if sys.platform == "win32":
        os.environ.setdefault("QSG_RENDER_LOOP", "basic")  # as for the demos
    logging.getLogger("pyespargos.board").setLevel(logging.WARNING)  # boards are identified again and again
    app = QtWidgets.QApplication(sys.argv[:1])
    app.setApplicationName("ESPARGOS")
    app.setDesktopFileName("espargos-launcher")
    app.setWindowIcon(QtGui.QIcon(str(Path(__file__).with_name("icon.svg"))))
    sys.excepthook = traceback.print_exception  # otherwise, an error in a button handler ends the program
    signal.signal(signal.SIGINT, lambda *_: app.quit())
    wake = QtCore.QTimer()  # lets Python notice Ctrl+C
    wake.start(200)
    wake.timeout.connect(lambda: None)

    launcher = Launcher(content, kiosk=arguments.kiosk)
    engine = open_window(launcher)
    if not engine.rootObjects():
        launcher.close()
        return 1
    if not content.setups:
        launcher.search()
    launcher.check_for_update()
    try:
        return app.exec()
    finally:
        del engine  # the window goes before the object it shows
        launcher.close()


if __name__ == "__main__":
    sys.exit(main())
