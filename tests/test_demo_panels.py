"""The controls in the demos refer to settings and backend members that exist."""

import functools
import importlib
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PyQt6")
from test_demo_settings import DEMOS, ROOT, descriptions

QML = [path for folder in ("common", "ble", "iq", "wifi", "wifi_iq") for path in (ROOT / "demos" / folder).rglob("*.qml")]
# Controls that are more than their setting
EXTRA = {
    "receiver.mac_address",  # the panel remembers the address of a filter that is switched off
}
RADARS = ("iq/mimo-radar", "iq/pulse-radar", "iq/duplex-pulse-radar")  # shared radar window
MEMBERS = """
import json, runpy, sys
sys.path[:0] = [{root!r}, {folder!r}]
from demos.common.application import ESPARGOSApplication
names = runpy.run_path({main!r}, run_name="demo").values()
demos = [value for value in names if isinstance(value, type) and issubclass(value, ESPARGOSApplication)]
(demo,) = [one for one in set(demos) if not any(one is not other and issubclass(other, one) for other in demos)]
print(json.dumps(dir(demo)))
"""


@functools.cache
def members():
    """The attributes of each demo's application."""

    def read(demo):
        folder = ROOT / "demos" / demo
        script = MEMBERS.format(root=str(ROOT), folder=str(folder), main=str(folder / "main.py"))
        result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, (demo, result.stderr)
        return set(json.loads(result.stdout.splitlines()[-1]))

    with ThreadPoolExecutor(4) as workers:
        return dict(zip(DEMOS, workers.map(read, DEMOS)))


def sources(demo):
    """The text of all QML files that a demo uses, by path."""
    folder = "iq/radar" if demo in RADARS else demo
    found, waiting = {}, [ROOT / "demos" / folder / "Main.qml"]
    while waiting:
        path = waiting.pop()
        found[path] = re.sub(r"(?m)(^|\s)//.*$", "", path.read_text(encoding="utf-8"))
        folders = {"": path.parent, **{name: (path.parent / folder).resolve() for folder, name in re.findall(r'import "([^"]+)" as (\w+)', found[path])}}
        for module, name in re.findall(r"\b(?:(\w+)\.)?([A-Z]\w+)\s*\{", found[path]):
            used = folders.get(module, path.parent) / f"{name}.qml"
            if used.exists() and used not in found and used not in waiting:
                waiting.append(used)
    return found


@pytest.fixture(scope="module")
def engine():
    from PyQt6 import QtQml, QtWidgets

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    folder = ROOT / "demos/iq/transmit-beamforming"
    with pytest.MonkeyPatch.context() as patch:
        patch.syspath_prepend(str(folder))
        plot = importlib.import_module("plot")
    for name, module in list(sys.modules.items()):
        if Path(getattr(module, "__file__", None) or "").parent == folder:
            del sys.modules[name]
    QtQml.qmlRegisterType(plot.IQTxPlot, "ESPARGOS.Tx", 1, 0, "IQTxPlot")
    yield QtQml.QQmlEngine()
    app.processEvents()


@pytest.mark.parametrize("demo", DEMOS)
def test_windows_compile(engine, demo):
    from PyQt6 import QtCore, QtQml

    for path in sources(demo):
        component = QtQml.QQmlComponent(engine, QtCore.QUrl.fromLocalFile(str(path)))
        errors = [error.toString() for error in component.errors()]
        if any("is not installed" in error or "plugin cannot be loaded" in error for error in errors):
            pytest.skip(errors[-1])
        assert not errors, errors


@pytest.mark.parametrize("demo", DEMOS)
def test_controls_belong_to_settings(demo):
    known = {setting["key"] for group in descriptions()[demo] for setting in group["settings"]}
    keys = set()
    for path, text in sources(demo).items():
        prefix = "receiver." if "endpoint: receiverconfig" in text else "generic." if "endpoint: genericconfig" in text else ""
        keys |= {prefix + key for key in re.findall(r'configKey: "([^"]+)"', text)}
    if demo in RADARS:
        known = {setting["key"] for radar in RADARS for group in descriptions()[radar] for setting in group["settings"]}
    if demo == "wifi/radar":
        keys.discard("receiver.force_lltf")  # always on at the start
    if demo == "wifi/cfo-viewer" or demo.startswith("wifi_iq/"):
        keys.discard("packets.format")  # without effect in the first one, not shown in the others
    unknown = keys - known - EXTRA
    assert not unknown, unknown
    if demo != "iq/transmit-beamforming":  # its panels talk to the controller
        assert keys


@pytest.mark.parametrize("demo", DEMOS)
def test_panels_use_existing_backend_members(demo):
    used = {name for text in sources(demo).values() for name in re.findall(r"\bbackend\??\.(\w+)", text)}
    missing = used - members()[demo]
    if demo == "iq/mimo-radar":
        missing.discard("inspectEcho")  # only for sweeps
    assert used and not missing, missing


def test_demos_have_no_buttons_to_reload_or_reset_the_receiver():
    text = "".join(path.read_text(encoding="utf-8") for path in QML)
    assert "reload_config" not in text and "reset_config" not in text
