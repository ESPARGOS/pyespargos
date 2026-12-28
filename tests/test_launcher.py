"""The launcher against simulated controllers: search, setups, manifests and starting demos."""

from http.server import BaseHTTPRequestHandler
from concurrent.futures import ThreadPoolExecutor
import contextlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

import numpy as np
import pytest
import yaml

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PyQt6")
from PyQt6.QtWidgets import QApplication

from demos.launcher import firmware
from demos.launcher import main as launcher_main
from demos.launcher.board_model import read_model
from demos.launcher.catalog import DEMOS, Demo, load_demos
from demos.launcher.setups import LauncherFile, Setup, assemble_kit, kit_presets
from espargos import discovery
from espargos.discovery import DiscoveredBoard
from fake_controller import OLD_FIRMWARE, FakeController, FakeUpdateServer, LocalServer

HOSTS = ["10.0.0.3", "10.0.0.4", "10.0.0.5", "10.0.0.6"]


def launcher_file(path, setup, **others):
    path.write_text(yaml.safe_dump({"setups": [{"name": setup.name, "layout": setup.layout}], **others}), encoding="utf-8")
    return LauncherFile.load(path)


def board(host, role="internal", authorized=True, problem=""):
    return DiscoveredBoard(host, "board-" + host, role, authorized, problem)


@pytest.fixture
def web_server():
    servers = []

    def start(body):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        server = LocalServer(Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"127.0.0.1:{server.server_port}"

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def test_probe_ignores_other_devices_and_reports_unsupported_firmware(web_server):
    assert discovery.probe(web_server(b"<html>a printer</html>")) is None
    assert discovery.probe(web_server(b'{"device": "toaster"}')) is None
    found = discovery.probe(web_server(json.dumps({"device": "espargos", "api-major": 99, "api-minor": 0, "revision": "densiflorus"}).encode()))
    assert found.problem


def test_discover_asks_each_address_once(monkeypatch):
    asked, reported = [], []

    def probe(host, **_):
        asked.append(host)
        return board(host) if host in ("10.0.0.5", "kit.local") else None

    monkeypatch.setattr(discovery, "probe", probe)
    found = discovery.discover(["kit.local", "10.0.0.5"], networks=["10.0.0.0/29"], on_found=reported.append)
    assert [b.host for b in found] == ["kit.local", "10.0.0.5"]
    assert sorted(asked) == sorted({"kit.local", discovery.FACTORY_ADDRESS, *(f"10.0.0.{i}" for i in range(1, 7))})
    assert len(reported) == 2
    assert discovery.discover(networks=["10.0.0.0/29"], cancelled=lambda: True) == []
    with pytest.raises(ValueError):
        discovery.discover(networks=["10.0.0.0/8"])


def test_targets_of_a_search():
    hosts, networks = discovery.parse_targets("192.168.0.20/24, espargos.local 10.0.0.7;uart:/dev/ttyUSB0")
    assert hosts == ["espargos.local", "10.0.0.7", "uart:/dev/ttyUSB0"] and [str(n) for n in networks] == ["192.168.0.0/24"]
    assert discovery.parse_targets("  ") == ([], [])
    for text in ("192.168.0.0/33", "espargos/24", "192.168.0", "192.168.0.300", "10.0.0.0/8", "10.0.0.0/22, 10.0.4.0/24"):
        with pytest.raises(ValueError):
            discovery.parse_targets(text)


def test_own_networks_are_small_enough_to_search():
    networks = launcher_main.local_networks()
    assert all(network.prefixlen >= 24 and not network.is_loopback for network in networks)
    discovery.parse_targets(", ".join(map(str, networks)))


def test_only_wifi_demos_run_over_usb():
    demos = load_demos()
    assert {demo.group for demo in demos if demo.usb} == {"WiFi"} == {demo.group for demo in demos} - {demo.group for demo in demos if not demo.usb}
    for host, usb in (("uart:/dev/ttyUSB0", True), (HOSTS[0], False)):
        setup, boards = Setup.single(host), {host: board(host)}
        for demo in demos:
            locked = usb and demo.group != "WiFi"
            assert demo.obstacle(setup, boards) == ("USB is too slow" if locked else "")
            assert ("raw I/Q" in demo.hint(setup, boards)) == locked


def test_manifests():
    demos = load_demos()
    assert len(demos) >= 18
    for demo in demos:
        assert (demo.directory / "main.py").is_file() and (demo.directory / "icon.svg").is_file()
        assert demo.description.endswith(".") and len(demo.description) <= 105
    # Every demo that checks for transmit authorization or sends must say so.
    assert {d.id for d in demos if d.transmits} == {"iq/mimo-radar", "iq/pulse-radar", "iq/duplex-pulse-radar", "iq/transmit-beamforming"}


def test_camera_demos_run_without_a_camera():
    demos = {demo.id: demo for demo in load_demos()}
    for demo in demos.values():
        assert demo.camera == demo.id.endswith("/camera")
        assert ("--no-camera" in demo.command("x.yml", {}, camera_available=False)[1]) == demo.camera
        assert "--no-camera" not in demo.command("x.yml", {})[1]


def test_every_demo_takes_the_command_line_of_the_launcher(tmp_path):
    """They get as far as connecting to the array, which is not there. Several arrays they accept or refuse as their manifest says."""
    kit = assemble_kit("kit", dict(kit_presets())["6 × 4 kit"], dict(zip(["ba1", "ba2", "ba3"], ("127.0.0.7:9", "127.0.0.8:9", "127.0.0.9:9"))))
    single = Setup.single("127.0.0.6:9")
    setups = {"single": single, "kit": kit, "wired": Setup.together([kit, single], shared_clock=True), "apart": Setup.together([kit, single])}
    for name, setup in setups.items():
        (tmp_path / f"{name}.yml").write_text(json.dumps(setup.layout))

    def check(demo):
        failures = run(demo, "single" if demo.max_boards == 1 else "kit")
        name = "apart" if demo.separate_clocks else "wired"
        output = run(demo, name) if demo.id != "iq/transmit-beamforming" else "This demo needs one"  # shows that only in its window
        if output and demo.separate_places or "This demo needs one" not in output and not demo.separate_places:
            failures += f"{name}: {output or 'accepted'}"
        return failures

    def run(demo, setup):
        file = tmp_path / f"{setup}.yml"
        program, arguments = demo.command(file, {**demo.options, "generic.kiosk_mode": True}, camera_available=False)
        environment = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "PYTHONFAULTHANDLER": "1"}
        environment.pop("QSG_RENDER_LOOP", None)  # from test_launcher_window.py. Without a GPU, Qt can crash with the threaded loop when it draws text.
        process = subprocess.Popen([program, *arguments], env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
        stayed_open = threading.Event()  # transmit-beamforming shows the error only in its window
        end = process.kill if sys.platform == "win32" else lambda: os.killpg(process.pid, signal.SIGKILL)  # with its helpers
        timeout = threading.Timer(10 if sys.platform == "linux" else 40, lambda: (stayed_open.set(), end()))
        timeout.start()
        output = ""
        try:
            for line in process.stdout:
                output += line
                if "Could not connect to board" in line:
                    return ""
            if stayed_open.is_set() and "Traceback" not in output:
                return ""
            crash = output.find("Fatal Python error")
            return f"{output[-600:] if crash < 0 else output[crash:][:6000]}\nended with {process.wait()}"
        finally:
            timeout.cancel()
            if not stayed_open.is_set():
                with contextlib.suppress(ProcessLookupError, PermissionError):  # the latter from macOS
                    end()
            process.wait()
            process.stdout.close()

    demos = load_demos()
    with ThreadPoolExecutor(max_workers=6) as workers:
        failures = [f"{demo.id}: {output}" for demo, output in zip(demos, workers.map(check, demos)) if output]
    assert not failures, "\n\n".join(failures)


def test_transmitting_demos_need_authorization_on_every_board():
    kit = assemble_kit("kit", dict(kit_presets())["8 × 4 kit"], dict(zip(["ba1", "ba2", "ba3", "ba4"], HOSTS)))
    radar = Demo("iq/mimo-radar", "Radar", "", "Radar", transmits=True)
    camera = Demo("wifi/camera", "Camera", "", "WiFi")
    boards = {host: board(host) for host in HOSTS}
    assert radar.obstacle(kit, boards) == ""
    boards[HOSTS[2]] = board(HOSTS[2], authorized=False)
    assert radar.obstacle(kit, boards) == "Needs transmit authorization"
    assert "board-10.0.0.5" in radar.hint(kit, boards) and "board-10.0.0.3" not in radar.hint(kit, boards)
    assert camera.obstacle(kit, boards) == ""
    boards[HOSTS[0]] = None
    assert camera.obstacle(kit, boards) == "1 of 4 boards not connected"


def test_kits():
    kits = dict(kit_presets())
    assert list(kits) == ["4 × 4 kit", "6 × 4 kit", "8 × 4 kit", "8 × 4 kit, boards horizontal"]
    upper, lower = Setup("kit", kits["4 × 4 kit"]).tiles()
    assert (upper["host"], upper["x"], upper["y"], upper["columns"]) == ("192.168.1.3", 0, 0, 4)
    assert (lower["host"], lower["x"], lower["y"], lower["columns"]) == ("192.168.1.4", 0, 2, 4)
    assert Setup("kit", kits["4 × 4 kit"]).clock_problem({"192.168.1.3": "slave", "192.168.1.4": "master"}) == "The clock master is 192.168.1.4, not 192.168.1.3 as in the layout"


@pytest.mark.parametrize("name, layout", kit_presets())
def test_kits_round_trip_through_a_launcher_file(tmp_path, name, layout):
    kit = assemble_kit(name, layout, dict(zip(layout["boards"], HOSTS)))
    assert launcher_file(tmp_path / "launcher.yml", kit).setups == [kit]
    with pytest.raises(ValueError):
        assemble_kit(name, layout, {})
    with pytest.raises(ValueError):
        assemble_kit(name, layout, dict.fromkeys(layout["boards"], HOSTS[0]))


def test_setups_side_by_side(tmp_path):
    kit = assemble_kit("Kit", dict(kit_presets())["4 × 4 kit"], dict(zip(["ba1", "ba2"], HOSTS)))
    first, second = Setup.single(HOSTS[2], "First"), Setup.single(HOSTS[3], "Second")
    both = Setup.together([first, second])
    assert (both.name, both.hosts) == ("First + Second", [HOSTS[2], HOSTS[3]])
    assert both.layout["clock_groups"] == [{"boards": ["array"]}, {"boards": ["array-2"]}] and len(both.layout["apertures"]) == 2
    assert first.one_aperture and first.one_clock and kit.one_aperture and kit.one_clock and not both.one_aperture and not both.one_clock
    # Each array has its own clock, whatever its role is. With one clock, the roles have to fit
    assert both.clock_problem({HOSTS[2]: "internal", HOSTS[3]: "internal"}) == ""
    wired = Setup.together([kit, first], shared_clock=True)
    assert wired.one_clock and not wired.one_aperture and wired.layout["clock_groups"] == [{"boards": ["ba1", "ba2", "array"]}]
    assert "No board" in wired.clock_problem(dict.fromkeys(HOSTS, "internal"))
    assert wired.clock_problem({HOSTS[0]: "slave", HOSTS[1]: "slave", HOSTS[2]: "master"}) == ""

    # What belongs to a board moves along with its new name
    residual = {"frequency_hz": 2.4e9, "phase_rad": [0.0] * 8, "delay_s": [0.0] * 8}
    cabled = Setup("Cabled", {**second.layout, "clock_groups": [{"boards": ["array"], "master": "array", "reference_cables": {"array": {"length_m": 2.0}}}], "installation_residual": {"array": residual}})
    layout = Setup.together([first, cabled]).layout
    assert layout["clock_groups"][1] == {"boards": ["array-2"], "master": "array-2", "reference_cables": {"array-2": {"length_m": 2.0}}}
    assert layout["installation_residual"] == {"array-2": residual}
    assert launcher_file(tmp_path / "launcher.yml", both).setups == [both]

    # Drawn apart from each other
    for setups in ([first, second], [kit, first], [kit, first, second], [kit, *(Setup.single(f"10.0.1.{i}") for i in range(5))]):
        cells = [(tile["x"] + column, tile["y"] + row) for tile in Setup.together(setups).tiles() for column in range(tile["columns"]) for row in range(tile["rows"])]
        assert len(cells) == len(set(cells)) and min(cells)[0] >= 0


def test_launcher_files(tmp_path):
    content = LauncherFile.load(DEMOS / "launcher" / "example.yml")
    assert [len(setup.hosts) for setup in content.setups] == [1, 4] and not content.kiosk
    assert len(LauncherFile.load(DEMOS.parent / "config" / "aperture-kit-6x4.yml").setups[0].hosts) == 3
    for text in ("setup: []", "setups: [{name: a}]", "setups: [{name: a, host: b, layout: c}]", "options: {wifi/camera: 3}", "[]"):
        (tmp_path / "bad.yml").write_text(text)
        with pytest.raises(ValueError):
            LauncherFile.load(tmp_path / "bad.yml")


def test_clock_roles():
    kit = assemble_kit("kit", dict(kit_presets())["6 × 4 kit"], dict(zip(["ba1", "ba2", "ba3"], HOSTS)))
    a, b, c = HOSTS[:3]
    assert kit.clock_problem({a: "slave", b: "slave", c: "master"}) == ""
    assert "No board" in kit.clock_problem({a: "slave", b: "slave", c: "slave"})
    assert "Several" in kit.clock_problem({a: "master", b: "slave", c: "master"})
    assert "slave" in kit.clock_problem({a: "internal", b: "slave", c: "master"})
    assert kit.clock_problem({a: "slave", b: None}) == ""
    assert Setup.single(a).clock_problem({a: "internal"}) == ""


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def wait_for(condition, seconds=60):  # starting a demo can take long on a busy computer
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        QApplication.processEvents()
        time.sleep(0.01)


@pytest.fixture
def make_launcher(app, monkeypatch):
    online = {}
    launchers = []
    monkeypatch.setattr(discovery, "probe", lambda host, **_: online.get(host))

    def make(content, **options):
        launchers.append(launcher_main.Launcher(content, **options))
        return launchers[-1], online

    yield make
    for launcher in launchers:
        launcher.close()


@pytest.mark.parametrize(
    "answer, state",
    [
        ('{"version": "0.10.0", "more": "for later"}', "available"),
        ('{"version": "0.9.1"}', "current"),
        ('{"version": "0.9.0"}', "current"),
        (None, "unknown"),  # 404
        ("<html>Log in to this WiFi network</html>", "unknown"),
        ('["0.10.0"]', "unknown"),
        ('{"version": 1}', "unknown"),
        ('{"version": "next"}', "unknown"),
    ],
)
def test_newer_versions_are_pointed_out(make_launcher, monkeypatch, answer, state):
    class Site(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            content = (answer or "").encode()
            self.send_response(404 if answer is None else 200)
            self.send_header("Content-Length", str(len(content)))  # otherwise, Qt sometimes asks a second time
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, *_):
            pass

    monkeypatch.setattr(launcher_main, "__version__", "0.9.1")
    requests = []
    with LocalServer(Site) as site:
        threading.Thread(target=site.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{site.server_port}/launcher.json"
        launcher, _ = make_launcher(LauncherFile())
        launcher.check_for_update(url)
        launcher.check_for_update(url)  # one at a time
        assert launcher.update["state"] == "checking"
        wait_for(lambda: launcher.update["state"] == state)
        assert launcher.update["version"] == ("0.10.0" if state == "available" else launcher.update["version"])
        launcher.check_for_update(url)
        wait_for(lambda: len(requests) == 2 and launcher.update["state"] == state)
        site.shutdown()
    assert requests == ["/launcher.json"] * 2


NEW_BUILDS = {"controller": ("c7e7374", "2026-12-19T11:58:51Z"), "sensors": ("eb81894", "2026-12-19T11:59:02Z")}


@pytest.fixture
def update_server(monkeypatch):
    server = FakeUpdateServer()
    monkeypatch.setattr(firmware, "SERVER", server.url)
    monkeypatch.setattr(firmware, "RESTART_DELAY", 0.3)  # longer than FakeController needs
    yield server
    server.close()


@pytest.fixture
def old_arrays(app):
    """A launcher with simulated arrays that have an old firmware."""
    controllers, launchers = [], []

    def start(count=1, **options):
        for index in range(count):
            controllers.append(FakeController(f"array-{index}"))
            controllers[-1].firmware = dict(OLD_FIRMWARE)
        launchers.append(launcher_main.Launcher(LauncherFile([Setup.single(c.host) for c in controllers]), **options))
        launchers[-1]._choose(list(range(count)))
        launchers[-1].problems = []
        launchers[-1].failed.connect(lambda title, message, _: launchers[-1].problems.append((title, message)))
        return launchers[-1], controllers

    yield start
    for launcher in launchers:
        launcher.close()
    for controller in controllers:
        controller.close()


@pytest.mark.parametrize(
    "controller, sensors, parts",
    [
        (("old", "2026-12-01 10:00:00"), [("old", "2026-12-01 10:00:00")] * 8, ["sensors", "web", "controller"]),
        (("c7e7374", "2026-12-19 11:58:52"), [("old", "2026-12-01 10:00:00")] * 8, ["sensors"]),
        (("old", "2026-12-01 10:00:00"), [("eb81894", "2026-12-19 11:59:03")] * 8, ["web", "controller"]),
        (("c7e7374", "2026-12-19 11:58:52"), [("eb81894", "2026-12-19 11:59:03")] * 7 + [("old", "2026-12-01 10:00:00")], ["sensors"]),
        (("c7e7374", "2026-12-19 11:58:52"), [("eb81894", "2026-12-19 11:59:03")] * 8, []),
        (("c7e7374", "2026-12-19 11:58:52"), [("eb81894", "2026-12-01 11:59:03")] * 8, ["sensors"]),  # the same version, built again since
        (("c7e7374", "2026-12-24 14:10:39"), [("eb81894", "2026-12-24 14:10:39")] * 8, []),
        (("own", "2026-12-24 14:10:39"), [("own", "2026-12-24 14:10:39")] * 8, []),  # newer than the published one
    ],
)
def test_which_parts_get_new_firmware(controller, sensors, parts):
    assert firmware.find_updates(discovery.Firmware(controller, tuple(sensors)), NEW_BUILDS) == parts


def test_firmware_is_updated_on_one_array_after_the_other(old_arrays, update_server):
    launcher, controllers = old_arrays(3)
    controllers[1].firmware = {"controller": ("c7e7374", "2026-12-19 11:58:52"), "sensors": OLD_FIRMWARE["sensors"]}
    controllers[2].firmware = {"controller": ("c7e7374", "2026-12-19 11:58:52"), "sensors": [("eb81894", "2026-12-19 11:59:03")] * 8}
    wait_for(lambda: launcher.firmware["state"] == "available")
    wait_for(lambda: [entry["state"] for entry in launcher.firmware["boards"]] == ["available", "available", "current"])
    assert launcher.firmware["obstacle"] == ""
    assert "New: controller c7e7374 from 2026-12-19, sensors eb81894" in launcher.firmware["boards"][0]["text"]
    assert len(update_server.requests) == 2  # not once per array

    steps = []
    launcher.installingChanged.connect(lambda: steps.append(dict(launcher.installing)))
    launcher.updateFirmware()
    launcher.updateFirmware()  # one at a time
    launcher.launch("wifi/camera")  # not now
    launcher.search()
    assert launcher.running == {} and not launcher.searching
    wait_for(lambda: launcher.installing == {})
    assert launcher.problems == []
    images = {path.split("/")[-1]: content for path, content in update_server.files.items()}
    sensors, web, controller = images["espargos-sensor-firmware.bin"], images["espargos-controller-assets.bin"], images["espargos-controller-firmware.bin"]
    prefix = "/api/v6/updates/"
    assert controllers[0].uploads == [(prefix + "sensors/application", sensors), (prefix + "partition?partition=web", web), (prefix + "controller", controller)]
    assert controllers[1].uploads == [(prefix + "sensors/application", sensors)]
    assert controllers[2].uploads == []
    progress = [step["progress"] for step in steps[:-1]]
    assert progress == sorted(progress) and 0 <= progress[0] and 0.9 < progress[-1] <= 1
    names = [step["text"].split(":")[0] for step in steps if ":" in step.get("text", "")]
    assert names == sorted(names)
    wait_for(lambda: launcher.firmware["state"] == "current")


PUBLISHED_FIRMWARE = {"controller": ("c7e7374", "2026-12-19 11:58:52"), "sensors": [("eb81894", "2026-12-19 11:59:03")] * 8}
OWN_FIRMWARE = {"controller": ("own", "2026-12-24 14:10:39"), "sensors": [("own", "2026-12-24 14:10:39")] * 8}


def test_the_same_firmware_can_be_installed_again(old_arrays, update_server):
    launcher, controllers = old_arrays(2)
    for controller in controllers:
        controller.firmware = dict(PUBLISHED_FIRMWARE)
    wait_for(lambda: launcher.firmware["state"] == "current")
    assert launcher.firmware["installable"] and launcher.firmware["obstacle"] == ""
    launcher.updateFirmware()
    wait_for(lambda: launcher.installing == {})
    assert launcher.problems == []
    for controller in controllers:
        assert len(controller.uploads) == 3
        assert controller.interrupted == []  # the version alone does not tell that the array has restarted

    controllers[0].stream = {"transport": "udp", "address": "::ffff:10.0.0.99", "port": 1}
    launcher._choose([0])
    launcher.poll()
    wait_for(lambda: "In use by 10.0.0.99" in launcher.firmware["obstacle"])
    launcher.updateFirmware()
    assert launcher.installing == {} and len(controllers[0].uploads) == 3


def test_a_new_build_of_the_same_version_is_an_update(old_arrays, update_server):
    launcher, (controller,) = old_arrays()
    controller.firmware = dict(OLD_FIRMWARE, sensors=[("eb81894", "2026-12-01 10:00:00")] * 8)
    wait_for(lambda: "sensors eb81894 rebuilt on 2026-12-19" in launcher.firmware["boards"][0]["text"])
    assert launcher.firmware["boards"][0]["text"] == "New: controller c7e7374 from 2026-12-19, sensors eb81894 rebuilt on 2026-12-19"
    launcher.updateFirmware()
    wait_for(lambda: launcher.installing == {})
    assert launcher.problems == [] and len(controller.uploads) == 3  # with the sensors


def test_a_newer_firmware_can_be_replaced_by_the_published_one(old_arrays, update_server):
    launcher, controllers = old_arrays(4)
    for controller, installed in zip(controllers[1:], (OWN_FIRMWARE, dict(OWN_FIRMWARE, sensors=PUBLISHED_FIRMWARE["sensors"]), PUBLISHED_FIRMWARE)):
        controller.firmware = dict(installed)

    def names():
        return [[path.split("/")[-1] for path, _ in controller.uploads] for controller in controllers]

    # An update does not touch the arrays with a newer firmware
    wait_for(lambda: [entry["state"] for entry in launcher.firmware["boards"]] == ["available", "newer", "newer", "current"])
    assert launcher.firmware["state"] == "available"
    assert launcher.firmware["boards"][1]["text"] == "Newer than on espargos.net: controller c7e7374 from 2026-12-19, sensors eb81894 from 2026-12-19"
    assert launcher.firmware["boards"][2]["text"] == "Newer than on espargos.net: controller c7e7374 from 2026-12-19"
    everything = ["application", "partition?partition=web", "controller"]
    launcher.updateFirmware()
    wait_for(lambda: launcher.installing == {} and launcher.firmware["state"] == "newer")
    assert names() == [everything, [], [], []]

    launcher.updateFirmware()
    wait_for(lambda: launcher.installing == {} and launcher.firmware["state"] == "current")
    assert names() == [everything, everything, everything[1:], []]
    assert launcher.problems == [] and not any(controller.interrupted for controller in controllers)


def test_a_failed_firmware_update_can_be_repeated(old_arrays, update_server):
    launcher, (first, second) = old_arrays(2)
    first.refuse = {"/updates/controller": "Validation / Activation Error"}
    wait_for(lambda: [entry["state"] for entry in launcher.firmware["boards"]] == ["available"] * 2)
    launcher.updateFirmware()
    wait_for(lambda: launcher.problems)
    assert launcher.problems == [("The update of array-0 failed", "Validation / Activation Error")] and launcher.installing == {}
    assert not second.uploads
    # The controller changes last, so this array still needs the update
    wait_for(lambda: [entry["state"] for entry in launcher.firmware["boards"]] == ["available"] * 2)
    first.refuse, first.uploads = {}, []
    launcher.updateFirmware()
    wait_for(lambda: launcher.firmware["state"] == "current")
    assert [path.split("/")[-1] for path, _ in first.uploads] == ["partition?partition=web", "controller"]
    assert len(second.uploads) == 3 and len(launcher.problems) == 1


@pytest.mark.parametrize("part", ["controller", "sensors", "web"])
def test_a_wrong_firmware_file_is_not_installed(old_arrays, update_server, part):
    launcher, (controller,) = old_arrays()
    wait_for(lambda: launcher.firmware["state"] == "available")
    path = "/stable/" + firmware.IMAGES[part].file
    for content in (b"<html>Log in to this WiFi network</html>", update_server.files["/stable/espargos-controller-firmware.bin"].replace(b"c7e7374", b"c7e7375"), None):
        update_server.files[path] = content
        launcher.problems.clear()
        launcher.updateFirmware()
        wait_for(lambda: launcher.problems)
        assert launcher.problems[0][0] == "Nothing was updated"
        assert ("Could not download" if content is None else "is not the expected one") in launcher.problems[0][1]
        wait_for(lambda: launcher.firmware["state"] == "available")
    assert controller.uploads == []


def test_an_array_that_keeps_its_old_firmware(old_arrays, update_server, monkeypatch):
    launcher, (controller,) = old_arrays()
    monkeypatch.setattr(firmware, "RESTART_TIMEOUT", 1)
    monkeypatch.setattr(controller, "install", lambda path, image: None)
    wait_for(lambda: launcher.firmware["state"] == "available")
    launcher.updateFirmware()
    wait_for(lambda: launcher.problems)
    assert launcher.problems[0][0] == "The update of array-0 failed" and "does not report the new sensor firmware" in launcher.problems[0][1]


def test_closing_waits_for_the_running_upload(old_arrays, update_server, monkeypatch):
    launcher, (controller,) = old_arrays()
    install = controller.install

    def slow(path, image):
        if "partition" in path:
            assert launcher._closing.wait(20)
        install(path, image)

    monkeypatch.setattr(controller, "install", slow)
    wait_for(lambda: launcher.firmware["state"] == "available")
    launcher.updateFirmware()
    wait_for(lambda: "web interface" in launcher.installing["text"])
    launcher.close()
    assert [path.split("/")[-1] for path, _ in controller.uploads] == ["application", "partition?partition=web"]


def test_unknown_firmware_says_why(old_arrays, update_server):
    launcher, (controller,) = old_arrays()

    def expect(state, text, **changes):
        for name, value in changes.items():
            setattr(controller, name, value)
        launcher.checkFirmware()
        wait_for(lambda: launcher.firmware["state"] == state and text in launcher.firmware["boards"][0]["text"])

    expect("available", "New: ")
    expect("unknown", "Only 6 of 8 sensors", firmware=dict(OLD_FIRMWARE, sensors=OLD_FIRMWARE["sensors"][:6]))
    expect("unknown", "cannot be read", firmware=dict(OLD_FIRMWARE, controller=("a", "yesterday")))
    expect("unknown", "Does not report", firmware=None)
    expect("unknown", "its own update server", firmware=OLD_FIRMWARE, updates={"channel": "stable", "server": "example.org", "token_set": False})
    expect("unknown", "its own update server", updates={"channel": "../..", "server": "espargos.net", "token_set": False})
    expect("unknown", "Could not ask espargos.net", updates={"channel": "dev", "server": "espargos.net", "token_set": False})  # nothing there
    expect("available", "New: ", updates={"channel": "stable", "server": "espargos.net", "token_set": False})
    update_server.files["/stable/espargos-sensor-artifact.json"] = b"<html>Log in to this WiFi network</html>"
    expect("unknown", "Could not ask espargos.net")
    launcher.updateFirmware()
    assert launcher.installing == {} and controller.uploads == []


def test_firmware_that_the_launcher_does_not_update(old_arrays, update_server, monkeypatch):
    opened = []
    monkeypatch.setattr(launcher_main.QtGui.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    launcher, (controller,) = old_arrays()
    host = controller.host
    wait_for(lambda: launcher.firmware["state"] == "available")
    controller.stream = {"transport": "udp", "address": "::ffff:10.0.0.99", "port": 1}
    launcher.poll()
    wait_for(lambda: launcher.firmware["obstacle"] == "In use by 10.0.0.99. An update would interrupt that.")
    controller.legacy = True
    launcher.poll()
    wait_for(lambda: "too old" in launcher.firmware["obstacle"])
    launcher._boards["uart:/dev/ttyUSB7"] = launcher._boards[host]
    launcher._add(Setup.single("uart:/dev/ttyUSB7"))
    monkeypatch.setattr(discovery, "usb_connected", lambda _: True)
    assert launcher.firmware["state"] == "available" and "network connection" in launcher.firmware["obstacle"]
    assert launcher.firmware["boards"][0]["page"] == ""
    launcher.updateFirmware()
    assert launcher.installing == {} and controller.uploads == []
    launcher.openUpdatePage(host)
    assert opened == [f"http://{host}/#update"]


@pytest.mark.parametrize("legacy", [False, True])
def test_blink_and_clock_role_over_http(app, legacy):
    controller = FakeController("array", "master", authorized=False, legacy=legacy)
    launcher = launcher_main.Launcher(LauncherFile([Setup.single(controller.host)]))
    try:
        wait_for(lambda: launcher.online)
        assert launcher.webInterfaces == [{"host": controller.host, "name": "array"}]
        assert discovery.probe(controller.host) == DiscoveredBoard(controller.host, "array", "master", False, address="127.0.0.1")
        assert launcher.obstacles["iq/mimo-radar"]["text"] == "Needs transmit authorization"
        launcher.blink(controller.host)
        wait_for(lambda: controller.blinked)
        for transport, address, text in (("websocket", "::ffff:10.0.0.9", "In use by 10.0.0.9"), ("udp", "127.0.0.1", "In use by another program on this computer"), ("uart", "", "In use by USB"), ("none", "", "Ready")):
            controller.stream = {"transport": transport, "address": address, "port": 0}
            wait_for(lambda: launcher.poll() or launcher.status == text)
        # Switched on in the web interface
        controller.authorized = True
        launcher.poll()
        wait_for(lambda: launcher.obstacles["iq/mimo-radar"]["text"] == "")
        controller.close()
        launcher.poll()
        wait_for(lambda: not launcher.online)
        assert launcher.obstacles["wifi/camera"]["text"] == "Not connected"
    finally:
        launcher.close()


def test_board_model():
    model = read_model()
    case, face = model["case"][0], model["board"][0]
    # The grid cells are 60 mm wide. The antenna face is at the front.
    for mesh in (case, face):
        assert abs(mesh[:, :2].max(axis=0) - (120, 60)).max() < 0.6 and abs(mesh[:, :2].min(axis=0) + (120, 60)).max() < 0.6
    assert face[:, 2].min() > -1 and case[:, 2].min() < -20 and case[:, 2].max() < face[:, 2].max() < 0.1
    # The tripod mount is a hole in the middle of the lower edge
    middle = case[abs(case[:, 0]) < 8]
    assert (abs(middle[:, 1] + 60) < 0.5).sum() > 20 and (abs(middle[:, 1] - 60) < 0.5).sum() < 5
    # "TL" is printed near the lower right corner of the picture, upside down
    corner = np.argmin(face[:, 0] - face[:, 1] - face[:, 2])
    assert model["board"][2][corner][0] > 0.5 and model["board"][2][corner][1] < 0.5
    normals = model["case"][1]
    assert abs((normals**2).sum(axis=1) - 1).max() < 1e-3
    assert model["texture"].startswith(b"\x89PNG")


def test_search_then_build_a_kit(make_launcher, monkeypatch):
    launcher, online = make_launcher(LauncherFile())
    online.update({host: board(host, "master" if host == HOSTS[1] else "slave") for host in HOSTS[:3]})
    monkeypatch.setattr(discovery, "discover", lambda hosts, on_found, **_: [on_found(b) for b in online.values()])
    assert launcher.status == "No array yet"
    launcher.search()
    wait_for(lambda: not launcher.searching)
    assert len(launcher.found) == 3 and launcher.setup is None

    failures = []
    launcher.failed.connect(lambda *message: failures.append(message))
    preset = [kit["name"] for kit in launcher.kits].index("6 × 4 kit")
    assert not launcher.createKit(preset, {"ba1": HOSTS[0]})
    assert failures
    assert launcher.createKit(preset, dict(zip(["ba1", "ba2", "ba3"], HOSTS)))
    wait_for(lambda: launcher.status == "Ready")
    assert len(launcher.webInterfaces) == 3


def test_a_single_found_board_is_used_right_away(make_launcher, monkeypatch):
    launcher, online = make_launcher(LauncherFile())
    online[HOSTS[0]] = board(HOSTS[0])
    monkeypatch.setattr(discovery, "discover", lambda hosts, on_found, **_: on_found(online[HOSTS[0]]))
    launcher.search()
    wait_for(lambda: launcher.status == "Ready")
    assert launcher.setupNames == ["board-" + HOSTS[0]]


def test_several_arrays_at_once(make_launcher):
    kit = assemble_kit("Kit", dict(kit_presets())["4 × 4 kit"], dict(zip(["ba1", "ba2"], HOSTS)))
    launcher, online = make_launcher(LauncherFile([Setup.single(HOSTS[0], "a"), Setup.single(HOSTS[2], "b"), kit, Setup.single(HOSTS[3], "c")]))
    online.update({host: board(host) for host in HOSTS[2:4]}, **{HOSTS[0]: board(HOSTS[0], "master"), HOSTS[1]: board(HOSTS[1], "slave")})
    channel, difference, camera = "wifi/instantaneous-csi", "wifi_iq/tdoas-over-time", "wifi/camera"
    obstacle = lambda demo: launcher.obstacles[demo]["text"]
    launcher.toggle(0)
    assert launcher.selected == [0]  # one stays
    launcher.toggle(3)
    assert launcher.selected == [0, 3] and launcher.title == "a + c" and len(launcher.tiles) == 2
    wait_for(lambda: launcher.status == "Ready")
    assert not launcher.sharedClock and (obstacle(channel), obstacle(difference), obstacle(camera)) == ("", "Needs a shared clock", "Only for one array or kit")
    assert all(launcher.obstacles[demo]["hint"] for demo in (difference, camera))
    launcher.sharedClock = True
    assert (obstacle(channel), obstacle(difference), obstacle(camera)) == ("", "", "Only for one array or kit")
    assert "slave" in launcher.status

    # A board of the kit is not used twice. The choice of the clock was for the other arrays
    launcher.toggle(2)
    assert launcher.selected == [2, 3] and launcher.setup.hosts == [HOSTS[0], HOSTS[1], HOSTS[3]] and not launcher.sharedClock
    launcher.toggle(2)
    assert launcher.selected == [3] and launcher.setup.name == "c"

    # The clock roles tell which arrays are wired together
    online[HOSTS[2]], online[HOSTS[3]] = board(HOSTS[2], "slave"), board(HOSTS[3], "slave")
    for index in (0, 1):
        launcher.toggle(index)
    launcher.poll()
    wait_for(lambda: launcher.sharedClock and launcher.status == "Ready")
    assert launcher.setup.one_clock and obstacle(difference) == ""
    launcher.select(1)
    assert launcher.selected == [1] and launcher.selectedHosts == [HOSTS[2]]


def test_several_arrays_after_a_scan(make_launcher):
    launcher, online = make_launcher(LauncherFile())
    scan = lambda: (launcher.search("10.0.0.0/28"), wait_for(lambda: not launcher.searching))
    online.update({host: board(host) for host in HOSTS[:3]})
    scan()
    for host in HOSTS[1:3]:
        launcher.toggleBoard(host)
    wait_for(lambda: launcher.status == "Ready")
    launcher.sharedClock = True
    online[HOSTS[0]] = discovery.DiscoveredBoard(HOSTS[0], "zebra", "internal", True)  # moves to the end of the list
    scan()
    assert launcher.setup.hosts == HOSTS[1:3] and launcher.sharedClock
    del online[HOSTS[2]]
    launcher.poll()
    wait_for(lambda: not launcher.online)
    scan()
    assert launcher.setup.hosts == [HOSTS[1]]  # the other one is gone


def test_an_array_that_is_listed_twice(make_launcher):
    launcher, online = make_launcher(LauncherFile([Setup.single(HOSTS[0], "a"), Setup.single(HOSTS[0], "b")]))
    online[HOSTS[0]] = board(HOSTS[0])
    launcher.search("10.0.0.0/28")
    wait_for(lambda: not launcher.searching and launcher.status == "Ready")
    launcher.toggle(1)
    assert launcher.selected == [1] and launcher.setup.hosts == [HOSTS[0]]


def test_scan_says_what_it_does(make_launcher, monkeypatch):
    launcher, online = make_launcher(LauncherFile())
    online.update({host: board(host) for host in HOSTS[:2]})
    launcher.search("10.0.0.99/28")  # only the board at .3 is asked again below
    assert launcher.searching and launcher.scan["text"] == "Scanning 10.0.0.96/28 and the factory address 192.168.1.2 …" == launcher.status
    wait_for(lambda: not launcher.searching)
    assert launcher.scan == {"text": "No array answered on 10.0.0.96/28 and the factory address 192.168.1.2.", "failed": False, "progress": 1.0}

    launcher.search("10.0.0.0/29")
    wait_for(lambda: not launcher.searching)
    assert launcher.scan["text"] == "Found 2 arrays." and [b["host"] for b in launcher.found] == HOSTS[:2]

    # The arrays in the list are asked again wherever the scan looks, and forgotten if they do not answer
    del online[HOSTS[0]]
    launcher.search("10.9.9.9")
    wait_for(lambda: not launcher.searching)
    assert [b["host"] for b in launcher.found] == [HOSTS[1]]

    for text in ("10.0.0.0/8", "10.0.0"):
        launcher.search(text)
        assert not launcher.searching and launcher.scan["failed"] and launcher.scan["text"]


def test_every_scan_updates_the_list_of_arrays(make_launcher):
    known = Setup.single(HOSTS[3], "From the file")
    launcher, online = make_launcher(LauncherFile([known]))

    def scan(names):
        launcher.search("10.0.0.0/28")
        wait_for(lambda: not launcher.searching)
        assert launcher.setupNames == names

    online.update({host: DiscoveredBoard(host, name) for host, name in zip(HOSTS, ("left", "right"))})
    scan(["From the file", "left", "right"])
    assert launcher.setup is known
    launcher.useBoard(HOSTS[0])
    wait_for(lambda: launcher.online)

    # Another name, an array that is gone and a new one. Equal names get their address.
    online.update({HOSTS[0]: DiscoveredBoard(HOSTS[0], "middle"), HOSTS[2]: DiscoveredBoard(HOSTS[2], "middle")})
    del online[HOSTS[1]]
    scan(["From the file", f"middle ({HOSTS[0]})", f"middle ({HOSTS[2]})"])
    assert launcher.setup.hosts == [HOSTS[0]]

    # Boards of a kit are not offered again when they come back
    preset = [kit["name"] for kit in launcher.kits].index("4 × 4 kit")
    assert launcher.createKit(preset, {"ba1": HOSTS[0], "ba2": HOSTS[2]})
    boards = dict(online)
    online.clear()
    scan(["From the file", "4 × 4 kit"])
    online.update(boards)
    scan(["From the file", "4 × 4 kit"])
    assert launcher.setup.name == "4 × 4 kit"

    # The array in use is gone, too
    online[HOSTS[1]] = DiscoveredBoard(HOSTS[1], "right")
    scan(["From the file", "4 × 4 kit", "right"])
    launcher.useBoard(HOSTS[1])
    wait_for(lambda: launcher.online)
    online.clear()
    launcher.poll()
    wait_for(lambda: not launcher.online)
    scan(["From the file", "4 × 4 kit"])
    assert launcher.setup is None


def test_scan_can_be_stopped(make_launcher, monkeypatch):
    launcher, online = make_launcher(LauncherFile())
    asked = []

    def slow(host, **_):
        asked.append(host)
        time.sleep(0.05)

    monkeypatch.setattr(discovery, "probe", slow)
    launcher.search("10.0.0.0/22")
    wait_for(lambda: launcher.scan["progress"] > 0)
    launcher.stopSearch()
    wait_for(lambda: not launcher.searching)
    assert len(asked) < 500 and launcher.scan["text"] == "Scan stopped, no arrays so far."
    launcher.search(HOSTS[0])  # the next one runs to its end
    wait_for(lambda: not launcher.searching)
    assert launcher.scan["text"].startswith("No array answered")


def test_a_demo_ends_the_scan(make_launcher, monkeypatch, tmp_path):
    (tmp_path / "main.py").write_text("import time\ntime.sleep(60)")
    monkeypatch.setattr(Demo, "command", lambda *_, **__: (sys.executable, [str(tmp_path / "main.py")]))
    launcher, online = make_launcher(LauncherFile([Setup.single(HOSTS[0])]))
    online[HOSTS[0]] = board(HOSTS[0])
    wait_for(lambda: launcher.online or launcher.poll())
    monkeypatch.setattr(discovery, "probe", lambda host, **_: time.sleep(0.05))
    launcher.search("10.0.0.0/22")
    launcher.launch("wifi/camera")
    wait_for(lambda: not launcher.searching, 2)
    assert launcher.running
    launcher.search()  # and there is no new one meanwhile
    assert not launcher.searching


def test_usb(make_launcher, monkeypatch, tmp_path):
    port = tmp_path / "ttyUSB0"
    host = f"uart:{port}"
    launcher, online = make_launcher(LauncherFile())
    monkeypatch.setattr(discovery, "usb_hosts", lambda: [])
    launcher.searchUsb()
    assert launcher.scan["failed"] and "No USB serial port" in launcher.scan["text"]

    monkeypatch.setattr(discovery, "usb_hosts", lambda: [host])
    port.touch()
    if os.name == "posix" and os.getuid() != 0:
        port.chmod(0)
        launcher.searchUsb()
        assert "not allowed" in launcher.scan["text"] and not launcher.searching
        port.chmod(0o600)

    online[host] = DiscoveredBoard(host, "array", address=HOSTS[0])
    launcher.searchUsb()
    wait_for(lambda: launcher.status == "Ready, connected over USB")
    assert launcher.scan["text"] == "Found 1 array over USB."
    assert launcher.found[0]["usb"] and launcher.webInterfaces == []
    assert launcher.obstacles["wifi/camera"]["text"] == "" and launcher.obstacles["ble/camera"]["text"] == "USB is too slow"
    launcher.launch("ble/camera")
    assert not launcher.running

    # The array may be on the network, too
    failures = []
    launcher.failed.connect(lambda *message: failures.append(message))
    assert launcher.networkAddress == HOSTS[0] and launcher.setupNames == ["array (USB)"]
    launcher.switchToNetwork()
    wait_for(lambda: not launcher.searching)
    assert HOSTS[0] in failures[0][1] and launcher.setup.hosts == [host]
    online[HOSTS[0]] = board(HOSTS[0])
    launcher.switchToNetwork()
    wait_for(lambda: launcher.status == "Ready")
    assert launcher.setup.hosts == [HOSTS[0]] and launcher.obstacles["ble/camera"]["text"] == "" and launcher.networkAddress == ""
    launcher.select(0)

    # The port is not opened again, but an unplugged cable is noticed
    wait_for(lambda: not launcher._polling)
    monkeypatch.setattr(discovery, "probe", lambda *_, **__: pytest.fail("opened the port again"))
    launcher.poll()
    wait_for(lambda: not launcher._polling)
    assert launcher.online
    port.unlink()
    launcher.poll()
    wait_for(lambda: not launcher.online)
    assert "USB cable" in launcher.obstacles["wifi/camera"]["hint"]


def test_run_and_stop_a_demo(make_launcher, monkeypatch, tmp_path):
    script = tmp_path / "main.py"
    script.write_text("import sys, time\nprint(*sys.argv[1:], flush=True)\nopen(sys.argv[2]).read()\ntime.sleep(60 if 'app.wait=true' in sys.argv else 0)\nsys.exit('it broke')\n")
    monkeypatch.setattr(Demo, "command", lambda self, layout, options, **_: (sys.executable, [str(script), "-c", str(layout), *(f"{k}={json.dumps(v)}" for k, v in options.items())]))
    launcher, online = make_launcher(LauncherFile([Setup.single(HOSTS[0])], options={"wifi/camera": {"app.wait": True}}), kiosk=True)
    failures = []
    launcher.failed.connect(lambda *message: failures.append(message))

    launcher.launch("wifi/camera")
    assert not launcher.running  # the array did not answer yet
    online[HOSTS[0]] = board(HOSTS[0], authorized=False)
    wait_for(lambda: not launcher._polling)
    launcher.poll()
    wait_for(lambda: launcher.online)
    launcher.launch("iq/mimo-radar")
    assert not launcher.running  # not authorized to transmit

    launcher.launch("wifi/camera")
    assert launcher.running["name"] == "WiFi Camera"
    wait_for(lambda: b"generic.kiosk_mode=true generic.kiosk_mode_allow_shutdown=false app.wait=true" in launcher._output)
    launcher.stop()
    wait_for(lambda: not launcher.running)
    assert not failures  # stopping is not a failure

    launcher.launch("wifi/azimuth-delay")
    wait_for(lambda: not launcher.running)
    assert "stopped unexpectedly" in failures[0][0] and "it broke" in failures[0][1]


def test_messages_of_a_demo_keep_their_characters(make_launcher, monkeypatch, tmp_path):
    script = tmp_path / "main.py"
    script.write_text("import sys\nprint('Gerät → fehlt')\nsys.exit(1)", encoding="utf-8")
    monkeypatch.setattr(Demo, "command", lambda *_, **__: (sys.executable, [str(script)]))
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")  # the default on many Windows computers
    launcher, online = make_launcher(LauncherFile([Setup.single(HOSTS[0])]))
    failures = []
    launcher.failed.connect(lambda *message: failures.append(message))
    online[HOSTS[0]] = board(HOSTS[0])
    wait_for(lambda: launcher.online or launcher.poll())
    launcher.launch("wifi/camera")
    wait_for(lambda: not launcher.running)
    assert "Gerät → fehlt" in failures[0][1]


@pytest.mark.parametrize("end", ["by itself", "crash", "stop", "close"])
def test_array_is_silent_after_a_demo_that_could_not_clean_up(app, monkeypatch, tmp_path, end):
    script = tmp_path / "main.py"
    script.write_text("import signal, sys, time\nsignal.signal(signal.SIGINT, signal.SIG_IGN)\nprint('ready', flush=True)\n" + {"by itself": "", "crash": "sys.exit(1)"}.get(end, "time.sleep(60)"))
    monkeypatch.setattr(Demo, "command", lambda *_, **__: (sys.executable, [str(script)]))
    monkeypatch.setattr(launcher_main, "STOP_TIMEOUT_MS", 300)
    controller = FakeController()
    launcher = launcher_main.Launcher(LauncherFile([Setup.single(controller.host)]))
    try:
        wait_for(lambda: launcher.online)
        launcher.launch("iq/transmit-beamforming")
        wait_for(lambda: b"ready" in launcher._output)
        if end in ("stop", "close"):
            getattr(launcher, end)()
        wait_for(lambda: not launcher.running or end == "close")
    finally:
        launcher.close()
        controller.close()
    assert controller.muted == (end != "by itself")


@pytest.mark.skipif(sys.platform != "win32", reason="other systems use signals")
def test_a_demo_can_close_itself_on_windows(make_launcher, monkeypatch, tmp_path):
    script = tmp_path / "main.py"
    script.write_text(
        "import sys\nfrom PyQt6 import QtWidgets\napp = QtWidgets.QApplication(['', '-platform', 'windows'])\nwindow = QtWidgets.QWidget()\nwindow.show()\nprint('ready', sys.executable, flush=True)\napp.exec()\nprint('cleaned up', flush=True)"
    )
    monkeypatch.setattr(Demo, "command", lambda *_, **__: (sys.executable, [str(script)]))
    launcher, online = make_launcher(LauncherFile([Setup.single(HOSTS[0])]))
    online[HOSTS[0]] = board(HOSTS[0])
    wait_for(lambda: launcher.online or launcher.poll())
    launcher.launch("wifi/camera")
    wait_for(lambda: b"ready" in launcher._output)
    launcher.stop()
    wait_for(lambda: not launcher.running)
    assert b"cleaned up" in launcher._output
    assert sys.executable.encode() in launcher._output  # still in the virtual environment


@pytest.mark.skipif(sys.platform == "win32", reason="process groups")
@pytest.mark.parametrize("end", ["crash", "close"])
def test_helpers_of_a_demo_do_not_stay_behind(make_launcher, monkeypatch, tmp_path, end):
    script = tmp_path / "main.py"
    script.write_text("import os, subprocess, sys, time\nprint(subprocess.Popen(['sleep', '60']).pid, flush=True)\n" + ("time.sleep(0.3)\nos.abort()" if end == "crash" else "time.sleep(60)"))
    monkeypatch.setattr(Demo, "command", lambda *_, **__: (sys.executable, [str(script)]))
    launcher, online = make_launcher(LauncherFile([Setup.single(HOSTS[0])]))
    online[HOSTS[0]] = board(HOSTS[0])
    wait_for(lambda: launcher.online or launcher.poll())
    launcher.launch("wifi/camera")
    wait_for(lambda: launcher._output.endswith(b"\n"))
    helper = int(launcher._output.split()[0])
    if end == "crash":
        wait_for(lambda: not launcher.running)
    else:
        launcher.close()

    def gone():
        try:
            os.kill(helper, 0)
        except ProcessLookupError:
            return True
        with contextlib.suppress(OSError):  # ended, but not collected yet
            return Path(f"/proc/{helper}/stat").read_text().split()[2] == "Z"

    wait_for(gone)


def test_demos_inherit_only_a_kiosk_mode_that_is_on(make_launcher, monkeypatch, tmp_path):
    (tmp_path / "main.py").write_text("")
    options = []
    monkeypatch.setattr(Demo, "command", lambda self, layout, given, **_: options.append(given) or (sys.executable, [str(tmp_path / "main.py")]))
    (tmp_path / "launcher.yml").write_text(f"kiosk: true\nsetups: [{{name: a, host: {HOSTS[0]}}}]\noptions: {{ble/camera: {{generic.kiosk_mode: false}}}}")
    for content in (LauncherFile([Setup.single(HOSTS[0])]), LauncherFile.load(tmp_path / "launcher.yml")):
        launcher, online = make_launcher(content)
        online[HOSTS[0]] = board(HOSTS[0])
        wait_for(lambda: launcher.online or launcher.poll())
        for demo in ("wifi/camera", "ble/camera"):
            launcher.launch(demo)
            wait_for(lambda: not launcher.running)
    no_shutdown = {"generic.kiosk_mode_allow_shutdown": False}  # the exit button leads back to the launcher
    assert options == [{}, {}, {"generic.kiosk_mode": True, **no_shutdown}, {"generic.kiosk_mode": False, **no_shutdown}]


def test_settings_before_the_start(make_launcher, monkeypatch, tmp_path):
    (tmp_path / "main.py").write_text("")
    started = []
    monkeypatch.setattr(Demo, "command", lambda self, layout, given, **_: started.append(given) or (sys.executable, [str(tmp_path / "main.py")]))
    launcher, online = make_launcher(LauncherFile([Setup.single(HOSTS[0])], options={"wifi/camera": {"receiver.channel": 11, "camera.fov_azimuth": 60}}))
    online[HOSTS[0]] = board(HOSTS[0])
    wait_for(lambda: launcher.online or launcher.poll())

    def start():
        launcher.launch("wifi/camera")
        wait_for(lambda: not launcher.running)
        return started[-1]

    settings = launcher.settingsOf("wifi/camera")
    wait_for(lambda: settings.groups)
    shown = json.loads(settings.getConfigFromUI())
    assert shown["receiver"]["channel"] == 11 and shown["camera"]["fov_azimuth"] == 60
    assert shown["receiver"]["rx_gain"] is None  # the array decides
    assert start() == {"receiver.channel": 11, "camera.fov_azimuth": 60}

    settings.setConfigFromUI(json.dumps({"receiver": {"channel": None}, "beamformer": {"method": "MUSIC"}}))
    assert launcher.customized == ["wifi/camera"]
    assert start() == start() == {"receiver.channel": None, "camera.fov_azimuth": 60, "beamformer.method": "MUSIC"}
    # Going back by hand is the same as a reset
    settings.setConfigFromUI(json.dumps({"receiver": {"channel": 11}, "beamformer": {"method": "Bartlett"}}))
    assert launcher.customized == []
    settings.setConfigFromUI(json.dumps({"receiver": {"channel": 3}}))
    launcher.forgetVisitor()  # only means something in kiosk mode
    assert start()["receiver.channel"] == 3
    settings.reset()
    assert start() == {"receiver.channel": 11, "camera.fov_azimuth": 60}


def test_visitors_of_a_kiosk_do_not_keep_settings(make_launcher):
    launcher, _ = make_launcher(LauncherFile([Setup.single(HOSTS[0])], options={"wifi/camera": {"receiver.channel": 11}}), kiosk=True)
    settings = launcher.settingsOf("wifi/camera")
    settings.setConfigFromUI(json.dumps({"receiver": {"channel": 3}}))
    assert settings.options["receiver.channel"] == 3
    launcher.forgetVisitor()
    assert settings.options["receiver.channel"] == 11 and not settings.chosen


def test_a_demo_that_cannot_describe_itself(make_launcher, monkeypatch):
    monkeypatch.setattr(Demo, "describe_command", lambda self: (sys.executable, ["-c", "raise SystemExit('no numpy')"]))
    launcher, _ = make_launcher(LauncherFile())
    settings = launcher.settingsOf("wifi/camera")
    wait_for(lambda: settings.error)
    assert settings.error == "no numpy" and not settings.groups


def test_wrong_settings_are_explained(make_launcher, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    launcher, online = make_launcher(LauncherFile([Setup.single(HOSTS[0])], options={"wifi/azimuth-delay": {"receiver.chanel": 11}}))
    online[HOSTS[0]] = board(HOSTS[0])
    wait_for(lambda: launcher.online or launcher.poll())
    failures = []
    launcher.failed.connect(lambda *message: failures.append(message))
    launcher.launch("wifi/azimuth-delay")
    wait_for(lambda: failures)
    title, message, log = failures[0]
    assert title == "Azimuth and Delay cannot start with these settings"
    assert "receiver.chanel" in message and "receiver.channel" in message and not log


def test_export(make_launcher, tmp_path):
    """The copied file brings back the array and the settings."""
    content = launcher_file(tmp_path / "launcher.yml", Setup.single(HOSTS[0], "Büro"), options={"wifi/camera": {"camera": {"fov_azimuth": 60}}})
    assert content == LauncherFile([Setup.single(HOSTS[0], "Büro")], options={"wifi/camera": {"camera.fov_azimuth": 60}})
    launcher, _ = make_launcher(content)
    launcher.settingsOf("wifi/camera").setConfigFromUI(json.dumps({"receiver": {"channel": 3}}))
    launcher.settingsOf("iq/pulse-radar").setConfigFromUI(json.dumps({"receiver": {"sample_rate_hz": 10000000}}))  # not in the file of another demo
    launcher.copyDemo("wifi/camera")
    text = QApplication.clipboard().text()
    assert text.startswith("# WiFi Camera")
    assert yaml.safe_load(text) == {**Setup.single(HOSTS[0]).layout, "camera": {"fov_azimuth": 60}, "receiver": {"channel": 3}}


@pytest.mark.parametrize("demo", load_demos(), ids=lambda demo: demo.id)
def test_settings_in_manifests(demo):
    """They have to be settings of the demo, with valid values."""
    if demo.options:
        main = str(demo.directory / "main.py")
        arguments = [argument for name, value in demo.options.items() for argument in ("-o", f"{name}={json.dumps(value)}")]
        result = subprocess.run([sys.executable, main, "-c", "missing.yml", *arguments], env={**os.environ, "QT_QPA_PLATFORM": "offscreen"}, capture_output=True, text=True)
        assert "missing.yml" in result.stderr.splitlines()[-1]


def test_options_must_name_a_demo_in_the_launcher(app):
    with pytest.raises(ValueError, match="wifi/kamera"):
        launcher_main.Launcher(LauncherFile(options={"wifi/kamera": {}}))
