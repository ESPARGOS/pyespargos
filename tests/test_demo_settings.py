"""The settings of every demo, the panel that the launcher draws from them and the controls in the demos."""

import functools
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PyQt6")

ROOT = Path(__file__).resolve().parents[1]
DEMOS = sorted(path.parent.relative_to(ROOT / "demos").as_posix() for path in ROOT.glob("demos/*/*/main.py") if path.parts[-3] in ("ble", "iq", "wifi", "wifi_iq"))


def run(demo, *arguments):
    return subprocess.run([sys.executable, str(ROOT / "demos" / demo / "main.py"), *arguments], capture_output=True, text=True, timeout=60)


@functools.cache
def descriptions():
    with ThreadPoolExecutor(4) as workers:
        results = dict(zip(DEMOS, workers.map(lambda demo: run(demo, "--describe-settings"), DEMOS)))
    for demo, result in results.items():
        assert result.returncode == 0, (demo, result.stderr)
    return {demo: json.loads(result.stdout) for demo, result in results.items()}


@pytest.mark.parametrize("demo", DEMOS)
def test_every_setting_is_described_for_users(demo):
    groups = descriptions()[demo]
    settings = {setting["key"]: setting for group in groups for setting in group["settings"]}
    assert any(setting["level"] == "essential" for setting in settings.values()), "The launcher shows these first"
    assert len(settings) == sum(len(group["settings"]) for group in groups)
    for group in groups:
        assert group["title"], group["key"]
    for key, setting in settings.items():
        assert re.fullmatch(r"[a-z0-9_]+(\.[a-z0-9_]+)+", key)
        label, help = setting["label"], setting["help"]
        assert label and not label[0].islower() and len(label) <= 32 and not label.endswith("."), (key, label)
        assert not help.endswith("."), (key, help)
        assert setting["level"] in ("essential", "normal", "expert")
        for condition in setting["when"]:
            other = settings[condition["key"]]
            assert condition["values"]
            if other["kind"] == "choice":
                assert set(condition["values"]) <= {option["value"] for option in other["options"]} | {None}, key
        for other in (setting["limited_by"], setting["above"], setting.get("below", "")):
            assert not other or other in settings
        if setting["kind"] == "choice":
            assert all(option["text"] for option in setting["options"])
        if setting["kind"] == "number" and not setting["scale"] == 1:
            assert setting["unit"]


def test_the_command_line_names_mistakes():
    result = run("wifi/phases-over-time", "192.168.1.2", "-o", "receiver.chanel=6")
    assert result.returncode == 2 and "Did you mean receiver.channel?" in result.stderr
    result = run("iq/pulse-radar", "-s", "192.168.1.2", "-o", "receiver.sample_rate_hz=10000000", "-o", "transmitter.pulse_period_chunks=4")
    assert result.returncode == 2 and "The closest value is 2" in result.stderr
    result = run("iq/pulse-radar", "-s", "192.168.1.2", "-o", "processing.range_maximum=10")
    assert result.returncode == 2 and "processing.range_maximum" in result.stderr


@pytest.fixture(scope="module")
def panel():
    """Draws a group of settings with a configuration manager. Returns the window, the manager and all messages of Qt."""
    from PyQt6 import QtCore, QtQml, QtWidgets
    from demos.common.config_manager import ConfigManager
    from demos.common.settings import nested

    os.environ["QT_QUICK_CONTROLS_STYLE"] = "Material"
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    messages, engines = [], []

    def keep(kind, context, message):
        # Without a screen, Qt has no fonts on Windows
        if not message.startswith("QFontDatabase: Cannot find font directory"):
            messages.append(message)

    previous = QtCore.qInstallMessageHandler(keep)
    qml = """
import QtQuick
import QtQuick.Controls
import "%s" as Common
import "%s" as Launcher
ApplicationWindow {
    width: 700; height: 900; visible: true
    Common.ConfigManager { id: manager; endpoint: settingsConfig; Component.onCompleted: fetchAndApply() }
    ScrollView {
        id: view
        anchors.fill: parent
        contentWidth: availableWidth
        Launcher.SettingsPanel {
            width: view.availableWidth
            groups: described
            configManager: manager
            showAll: true
        }
    }
}
""" % ((ROOT / "demos/common").as_uri(), (ROOT / "demos/launcher").as_uri())

    def draw(groups):
        messages.clear()
        settings = [setting for group in groups for setting in group["settings"]]
        config = ConfigManager(nested({setting["key"]: None if setting["stored"] else setting["default"] for setting in settings}))
        config.edits = []
        config.updateAppState.connect(config.edits.append)
        config.updateAppState.connect(lambda _: config.updateAppStateHandled.emit())
        engine = QtQml.QQmlApplicationEngine()
        engines.append((engine, config))
        for name, value in dict(settingsConfig=config, described=groups).items():
            engine.rootContext().setContextProperty(name, value)
        engine.loadData(qml.encode())
        assert engine.rootObjects(), messages
        drain()
        return engine.rootObjects()[0], config, messages

    def drain():
        # Changes travel between both sides of the configuration manager with timers
        deadline = time.monotonic() + 0.05
        while time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.002)

    draw.drain = drain
    yield draw
    for engine, _ in engines:
        for window in engine.rootObjects():
            window.close()
        engine.deleteLater()
    app.processEvents()
    QtCore.qInstallMessageHandler(previous)


@pytest.mark.parametrize("demo", DEMOS)
def test_every_setting_has_a_control(panel, demo):
    from demo_settings import setting_row

    groups = descriptions()[demo]
    window, config, messages = panel(groups)
    for group in groups:
        for setting in group["settings"]:
            row = setting_row(window, setting["key"])
            assert row is not None, setting["key"]
            # What has no effect is greyed out and says why, but it does not disappear
            assert row.isVisible() and row.isEnabled() == (row.property("reason") == ""), setting["key"]
    # Drawing the panel is no choice of the user
    assert not config.edits
    assert not messages, messages
    window.close()


def choose(panel, window, name, value):
    from PyQt6 import QtCore
    from demo_settings import setting_row

    QtCore.QMetaObject.invokeMethod(setting_row(window, name), "choose", QtCore.Q_ARG("QVariant", value))
    panel.drain()


def test_choices_reach_the_program_and_limit_each_other(panel):
    from demo_settings import setting_row
    from demos.common.settings import flatten

    window, config, _ = panel(descriptions()["iq/pulse-radar"])
    choose(panel, window, "transmitter.pulse_period_chunks", 4)
    choose(panel, window, "receiver.sample_rate_hz", 10000000)
    assert config.get("transmitter", "pulse_period_chunks") == 2
    assert {name for edit in config.edits for name in flatten(edit)} == {"receiver.sample_rate_hz", "transmitter.pulse_period_chunks"}
    choose(panel, window, "display.floor_db", 50)
    assert config.get("display", "floor_db") == 18  # stays below the brightest color
    limit = setting_row(window, "scan.limit")
    assert limit.isVisible() and not limit.isEnabled() and limit.property("reason").startswith("Only if “")
    choose(panel, window, "scan.step", 10)
    assert limit.isVisible() and limit.isEnabled() and not limit.property("reason")
    window.close()

    window, config, _ = panel(descriptions()["iq/transmit-beamforming"])
    assert setting_row(window, "beams.beam_2.waveform").property("reason") == "Only if “Number of beams” is 2, 3 or 4"
    choose(panel, window, "beams.beam_1.amplitude", 0.8)
    assert config.get("beams", "beam_1", "amplitude") == 0.4
    choose(panel, window, "transmitter.high_power", True)
    choose(panel, window, "beams.beam_1.amplitude", 0.8)
    assert config.get("beams", "beam_1", "amplitude") == 0.8
    choose(panel, window, "transmitter.high_power", False)
    assert config.get("beams", "beam_1", "amplitude") == 0.4
    window.close()


def test_stored_settings_can_go_back_to_the_array(panel):
    window, config, _ = panel(descriptions()["wifi/phases-over-time"])
    assert config.get("receiver", "channel") is None
    choose(panel, window, "receiver.channel", 11)
    assert config.get("receiver", "channel") == 11
    choose(panel, window, "receiver.channel", None)
    assert config.get("receiver", "channel") is None
    window.close()


def test_the_radars_use_existing_settings():
    """The radar threads read settings by name, some of them only once data arrives."""
    known = {setting["key"] for demo in ("iq/mimo-radar", "iq/pulse-radar") for group in descriptions()[demo] for setting in group["settings"]}
    used = set()
    for folder in ("radar", "mimo-radar", "pulse-radar"):
        for source in (ROOT / "demos/iq" / folder).glob("*.py"):
            used |= set(re.findall(r"""_settings(?:\.get\(|\[)["']([\w.]+)["']""", source.read_text()))
    assert len(used) > 10
    assert used <= known, used - known


def documented_options():
    """Every ``-o name=value`` in the documentation, with the demo that the text or its directory names."""
    files = [path for pattern in ("README.md", "docs/*.rst", "demos/*/*/README.md") for path in ROOT.glob(pattern) if "custom" not in path.parts]
    for path in files:
        demo = path.parent.relative_to(ROOT / "demos").as_posix() if path.name == "README.md" and path.parent != ROOT else None
        for line in path.read_text(encoding="utf-8").replace("\\\n", " ").splitlines():
            named = re.search(r"demos/([\w-]+/[\w-]+)/main\.py", line)
            for option in re.findall(r"-o '?([\w.]+=[^\s`',]*(?:\"[^\s`']*)?)", line):
                yield path.relative_to(ROOT).as_posix(), named[1] if named else demo, option


def test_options_in_the_documentation():
    options = list(documented_options())
    assert len(options) > 30
    for file, demo, option in options:
        name, _, value = option.partition("=")
        if value in ("…", "VALUE"):
            continue
        candidates = [demo] if demo in DEMOS else DEMOS
        settings = [setting for candidate in candidates for group in descriptions()[candidate] for setting in group["settings"] if setting["key"] == name]
        assert settings, f"{file}: {option}"
        value = yaml.safe_load(value)
        for setting in settings:
            if setting["kind"] == "choice" and value is not None:
                assert value in [choice["value"] for choice in setting["options"]], f"{file}: {option}"
            if setting["kind"] == "number" and value is not None:
                low, high = setting["range"]
                assert low <= value <= high, f"{file}: {option}"
