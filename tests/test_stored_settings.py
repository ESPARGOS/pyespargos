"""Settings that the array stores apply until somebody chooses others."""

import copy
import importlib.util
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PyQt6")
from PyQt6.QtWidgets import QApplication
import yaml

from demo_settings import settings as start_settings
from demos.common.config_manager import ConfigManager, deep_update
from demos.common.settings import Schema, flatten, nested
from demos.iq.common.application import IQCaptureApplication, IQController
from demos.iq.common.settings import from_pool, to_pool
from demos.wifi.common.application import ESPARGOSWiFiApplication
from demos.wifi.common.wifi_transceiver_drawer import WiFiTransceiverDrawer
from demos.wifi_iq.common.receiver import WiFiIQControls
from espargos import Sensor
from espargos.board import EspargosHTTPStatusError

ROOT = Path(__file__).resolve().parents[1]


def load(demo, module="main"):
    path = ROOT / "demos" / demo / f"{module}.py"
    spec = importlib.util.spec_from_file_location(f"{demo.replace('/', '_').replace('-', '_')}_{module}", path)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def wait_for(app, condition):
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        app.processEvents()
        time.sleep(0.002)
    app.processEvents()


class Array:
    """Boards that remember what ``configure()`` gives them."""

    def __init__(self, stored, *others):
        self.rows = {Sensor(f"board{board}", index): copy.deepcopy(values) for board, values in enumerate((stored, *({**stored, **other} for other in others))) for index in range(8)}
        self.writes = []
        self.wifi = SimpleNamespace(gain_phase_compensation=True, emit_calibration_csi=False)
        self.wifi_iq = SimpleNamespace(estimator="headers")
        self.iq_rx = SimpleNamespace(gain_phase_compensation=True, measurements=SimpleNamespace(subscribe=lambda _: None))
        self.calibrations = SimpleNamespace(covers=lambda _: True, select=lambda **_: SimpleNamespace(groups=()))
        self.sensors, self.boards = tuple(self.rows), ()

    def configuration(self, per_sensor):
        return copy.deepcopy(self.rows)

    def configure(self, **settings):
        self.writes.append(settings)
        for row in self.rows.values():
            for name, value in settings.items():
                if name == "mac_filter":
                    value = {"enable": bool(value), "mac": value or ""}
                if isinstance(value, dict) and isinstance(row.get(name), dict) and name != "trigger":
                    row[name].update(value)
                else:
                    row[name] = value

    def calibrate(self, *_, **__):
        pass


WIFI = {
    "channel": 5,
    "secondary_channel": 1,
    "feed": "antenna_l",
    "gain": {"rx_gain_enable": True, "rx_gain_value": 41, "fft_scale_enable": True, "fft_scale_value": 3},
    "mac_filter": {"enable": False, "mac": ""},
    "cfo_correction_hz": "auto",
    "csi_acquisition": {"acquire_csi_force_lltf": True, "compress_csi": False, "lltf_8bit_mode": False},
}


class WiFiDemo:
    """The receiver settings of a WiFi demo, as they are when it starts with ``chosen``."""

    def __init__(self, app, array, chosen):
        schema = Schema.of(ESPARGOSWiFiApplication)
        self.app, self.array = app, array
        self.shown = ConfigManager(nested({**flatten(start_settings(ESPARGOSWiFiApplication)["receiver"]), **chosen}))
        self.errors, ready = [], []
        self.drawer = WiFiTransceiverDrawer(array, self.shown, chosen, schema.receiver_settings)
        self.drawer.initComplete.connect(lambda: ready.append(True))
        self.drawer.initFailed.connect(self.errors.append)
        # The panel confirms updates
        self.shown.updateUIState.connect(lambda _: self.shown.updateUIStateHandled.emit())
        wait_for(app, lambda: ready or self.errors)


def test_wifi_demo_takes_the_settings_of_the_array(app):
    array = Array(WIFI)
    demo = WiFiDemo(app, array, {})
    assert array.writes == [] and not demo.errors
    shown = demo.shown.get()
    assert {name: shown[name] for name in ("channel", "secondary_channel", "feed", "gain_mode", "rx_gain", "fft_gain", "mac_filter", "force_lltf")} == {
        "channel": 5,
        "secondary_channel": 1,
        "feed": "antenna_l",
        "gain_mode": "manual",
        "rx_gain": 41,
        "fft_gain": 3,
        "mac_filter": "",
        "force_lltf": True,
    }
    assert demo.shown.chosen == set()  # nothing to export, as nobody chose anything


def test_chosen_wifi_settings_replace_those_of_the_array(app):
    array = Array(WIFI)
    demo = WiFiDemo(app, array, {"channel": 9})
    assert array.writes == [{"channel": 9}]  # and nothing else
    assert demo.shown.get("channel") == 9 and demo.shown.get("rx_gain") == 41


def test_a_chosen_channel_can_exclude_the_stored_secondary_channel(app):
    array = Array(WIFI)  # secondary channel above
    WiFiDemo(app, array, {"channel": 12})
    assert [settings for settings in array.writes] == [{"channel": 12, "secondary_channel": 0}]
    array = Array(WIFI)
    WiFiDemo(app, array, {"channel": 9})
    assert array.writes == [{"channel": 9}]


def test_boards_that_disagree_need_a_choice(app):
    boards = Array(WIFI, {"channel": 7})
    demo = WiFiDemo(app, boards, {})
    assert "channel" in demo.errors[0] and "5 on board0, 7 on board1" in demo.errors[0] and "receiver.channel" in demo.errors[0]
    assert boards.writes == []

    demo = WiFiDemo(app, boards, {"channel": 7})
    assert not demo.errors
    assert {row["channel"] for row in boards.rows.values()} == {7}


def test_the_message_names_only_the_options_that_help(app):
    acquisition = WIFI["csi_acquisition"]
    boards = Array(WIFI, {"csi_acquisition": {**acquisition, "compress_csi": not acquisition["compress_csi"]}})
    message = WiFiDemo(app, boards, {}).errors[0]
    # Named as in the launcher and as on the command line, and only what differs
    assert message.endswith(': "Compress on the sensors" (receiver.compress_csi)')
    assert WiFiDemo(app, boards, {"force_lltf": True}).errors, "Another part of the same setting does not settle it"

    demo = WiFiDemo(app, boards, {"compress_csi": True})
    assert not demo.errors
    assert demo.shown.get("force_lltf") == acquisition["acquire_csi_force_lltf"]
    assert {row["csi_acquisition"]["compress_csi"] for row in boards.rows.values()} == {True}


WIFI_IQ = {
    "channel": 5,
    "secondary_channel": 0,
    "feed": "antenna_r",
    "gain_mode": "auto",
    "rx_gain": 30,
    "filter_bw_mhz": 0,
    "boot_sync": True,
    "boot_trigger_mask": 0b11,
    "ofdm_words": 1536,
    "dsss_words": 1024,
    "max_pps": 50,
}


@pytest.mark.parametrize("chosen, written", [({}, []), ({"channel": 14}, [{"channel": 14, "secondary_channel": 0}]), ({"channel": 11, "trigger_sensors": [0, 7]}, [{"channel": 11, "boot_trigger_mask": 0x81}])])
def test_wifi_iq_demo(app, chosen, written):
    array = Array({**WIFI_IQ, "secondary_channel": 1} if chosen.get("channel") == 14 else WIFI_IQ)
    schema = Schema.of(load("wifi_iq/tdoas-over-time").EspargosDemoTDOAOverTime)
    config = ConfigManager({**schema.defaults()["receiver"], **chosen})
    controls = WiFiIQControls(array, config)
    try:
        controls.start(chosen, calibrate=False).result(timeout=5)
        wait_for(app, lambda: not controls.busy)
        assert array.writes == written
        shown = config.get()
        assert shown["channel"] == chosen.get("channel", 5) and shown["max_pps"] == 50 and shown["boot_sync"] is True
        assert shown["trigger_sensors"] == chosen.get("trigger_sensors", [0, 1])
        assert shown["capture_words"] == 1536
        assert config.chosen == set()
    finally:
        controls.close()


SIGNAL = {"mode": "signal", "threshold": 90, "antennas": (0, 1), "holdoff_ms": 1, "capture_chunks": 56, "quiet_threshold": 0}
INTERVAL = {"mode": "interval", "interval_chunks": 2048, "offset_chunks": 7, "burst_chunks": 4}
IQ = {
    "mode": "iq_rx",
    "frequency_hz": 2457000000,
    "feed": "antenna_l",
    "gain_mode": "manual",
    "rx_gain": 22,
    "capture_path": "wifi",
    "sample_rate_hz": 20000000,
    "bandwidth_hz": 13000000,
    "trigger": INTERVAL,
}


@pytest.fixture(scope="module")
def analyzer():
    return Schema.of(load("iq/signal-analyzer").EspargosSignalAnalyzer)


def start_analyzer(schema, array, chosen):
    demo = SimpleNamespace(schema=schema, initial_config=deep_update(schema.defaults(), nested({f"receiver.{name}": value for name, value in chosen.items()})))
    return IQCaptureApplication._apply_receiver_settings(demo, array)


def test_signal_analyzer_keeps_the_settings_of_the_array(analyzer):
    array = Array(IQ)
    start_analyzer(analyzer, array, {})
    assert array.writes == []


def test_a_part_of_the_trigger_keeps_the_rest(analyzer):
    array = Array(IQ)
    start_analyzer(analyzer, array, {"trigger.burst_chunks": 2, "rx_gain": 30})
    assert array.writes == [{"rx_gain": 30}, {"trigger": {**INTERVAL, "burst_chunks": 2}}]


def test_another_trigger_starts_with_its_defaults(analyzer):
    array = Array(IQ)
    start_analyzer(analyzer, array, {"trigger.mode": "signal", "trigger.threshold": 90, "trigger.antennas": [0, 1]})
    _, write = array.writes if len(array.writes) == 2 else ({}, array.writes[0])
    assert {**write["trigger"], "antennas": tuple(write["trigger"]["antennas"])} == SIGNAL


def test_settings_that_do_not_belong_to_the_trigger_leave_it_alone(analyzer):
    array = Array(IQ)
    start_analyzer(analyzer, array, {"trigger.threshold": 90})  # the array records at regular intervals
    assert all("trigger" not in write for write in array.writes)


def test_downsampling_has_its_own_signal_path(analyzer):
    settings = analyzer.receiver_settings
    streaming = to_pool({"trigger.mode": "downsample", "trigger.sample_rate_hz": 32000, "sample_rate_hz": 80000000}, {}, settings)
    assert streaming == {"capture_path": "bluetooth", "bandwidth_hz": 1200000, "sample_rate_hz": 32000, "trigger": {"mode": "downsample", "sample_rate_hz": 32000}}
    shown = from_pool(streaming, settings)
    assert shown == {"trigger.mode": "downsample", "trigger.sample_rate_hz": 32000}
    # Afterwards, the previous path applies again
    back = to_pool({"trigger.mode": "interval"}, {"trigger.mode": "downsample", "capture_path": "wifi", "sample_rate_hz": 40000000, "bandwidth_hz": 20000000}, settings)
    assert back["capture_path"] == "wifi" and back["sample_rate_hz"] == 40000000 and back["bandwidth_hz"] == 20000000
    assert back["trigger"]["mode"] == "interval"


def test_another_signal_path_brings_a_rate_and_filter_that_fit(analyzer):
    settings = analyzer.receiver_settings
    result = to_pool({"capture_path": "bluetooth"}, {"trigger.mode": "interval", "capture_path": "wifi", "sample_rate_hz": 80000000, "bandwidth_hz": 40000000}, settings)
    assert result["sample_rate_hz"] == 32000000 and result["bandwidth_hz"] == 8300000


def test_what_the_array_reports_is_what_it_was_given(analyzer):
    settings = analyzer.receiver_settings
    for trigger in (SIGNAL, INTERVAL):
        shown = from_pool({**IQ, "trigger": trigger}, settings)
        written = to_pool(shown, {}, settings)
        assert written.pop("adc_source_sel") == 15
        if "antennas" in written["trigger"]:
            written["trigger"]["antennas"] = tuple(written["trigger"]["antennas"])
        assert {"mode": "iq_rx", **written} == {**IQ, "trigger": trigger}


def test_edits_of_the_analyzer_reach_the_array_and_come_back(app, analyzer):
    array = Array(IQ)
    config = ConfigManager(analyzer.defaults()["receiver"])
    config.updateUIState.connect(lambda _: config.updateUIStateHandled.emit())
    controller = IQController(array, config=config, settings=analyzer.receiver_settings)
    try:
        controller.request_config()
        wait_for(app, lambda: config.get("frequency_hz") == 2457000000)
        assert config.get("trigger", "interval_chunks") == 2048 and config.chosen == set()
        config.setConfigFromUI('{"trigger": {"offset_chunks": 9}}')
        wait_for(app, lambda: array.writes)
        assert array.writes == [{"trigger": {**INTERVAL, "offset_chunks": 9}}]
        assert config.chosen == {"trigger.offset_chunks"}
    finally:
        controller.close()


def test_a_refused_edit_shows_the_reason_and_goes_back(app, analyzer):
    array = Array(IQ)
    config = ConfigManager(analyzer.defaults()["receiver"])
    config.updateUIState.connect(lambda _: config.updateUIStateHandled.emit())
    errors = []
    config.showError.connect(lambda title, message: errors.append(message))
    controller = IQController(array, config=config, settings=analyzer.receiver_settings)
    try:
        controller.request_config()
        wait_for(app, lambda: config.get("frequency_hz") == 2457000000)

        def refuse(**_):
            raise EspargosHTTPStatusError(400, "api/v6/iq/rx", "the burst must fit within the interval")

        array.configure = refuse
        config.setConfigFromUI('{"trigger": {"burst_chunks": 4000}}')
        wait_for(app, lambda: errors and config.get("trigger", "burst_chunks") == INTERVAL["burst_chunks"])
        assert errors == ["the burst must fit within the interval"]
    finally:
        controller.close()


@pytest.mark.parametrize("calibration", [None, object()])
def test_the_wifi_radar_transmits_only_with_a_calibration(monkeypatch, calibration):
    radar = load("wifi/radar").EspargosDemoRadarCSI
    monkeypatch.setattr(ESPARGOSWiFiApplication, "_on_update_app_state", lambda self, newcfg: None)
    sent = []

    class Radar(radar):
        ready = _radar_enabled = True
        pooldrawer = SimpleNamespace(calibration_running=False)
        receiver = SimpleNamespace(calibration=calibration)

        def __init__(self):
            pass

        def _transmit_in_turns(self):
            sent.append(True)

    Radar()._on_update_app_state({"transmitter": {"slot_s": 0.002}})
    assert bool(sent) == (calibration is not None)


@pytest.mark.parametrize(
    "demo",
    ["azimuth-delay", "camera", "instantaneous-csi", "music-spectrum", "phases-by-antenna", "phases-over-time", "polarization", "power-over-time", "radiation-pattern-3d", "stochastic-fading", "tdoas-over-time"],
)
def test_wifi_demos_store_every_training_field_they_can_show(monkeypatch, demo):
    """Packets without an L-LTF estimate stay invisible otherwise."""
    monkeypatch.syspath_prepend(str(ROOT / "demos/wifi" / demo))
    module = load(f"wifi/{demo}")
    monkeypatch.delitem(sys.modules, "backend", raising=False)
    demos = [value for value in vars(module).values() if isinstance(value, type) and value.__module__ == module.__name__ and issubclass(value, ESPARGOSWiFiApplication)]
    assert demos
    for base in demos:

        class Demo(base):
            def __init__(self, chosen):
                self.appconfig = SimpleNamespace(get=lambda *path: {("packets", "format"): chosen}[path])

        assert Demo("auto")._stored_csi_formats() == {"lltf", "ht20", "ht40", "he20"}
        assert Demo("ht40")._stored_csi_formats() == {"ht40"}


def test_transmit_beams():
    beams = load("iq/transmit-beamforming", "beam_settings")
    schema = Schema.of(type("Demo", (), {"SETTINGS": beams.SETTINGS}))
    start = beams.control_data(schema.defaults())
    # The array decides about these four
    assert not {"frequency", "gain_a", "bandwidth", "samples"} & start.keys()
    assert start["beams"][0] == beams.default_beam_settings()

    chosen = {"transmitter.frequency_hz": 2412345000, "transmitter.bandwidth_hz": 20000000, "beams.count": 2, "beams.beam_2.waveform": "lfm", "beams.beam_2.duration_s": 1.6e-6, "beams.beam_2.start_hz": -5e6}
    schema.check(nested(chosen))
    data = beams.control_data(deep_update(schema.defaults(), nested(chosen)))
    assert data["frequency"] == 2412.345 and data["bandwidth"] == 20 and data["count"] == 2
    assert data["beams"][1]["type"] == "lfm" and data["beams"][1]["duration_us"] == 1.6 and data["beams"][1]["start_mhz"] == -5
    back = beams.from_control({**{key: 0 for key, _ in beams.CONTROLS.values()}, **data})
    assert {name: back[name] for name in chosen} == chosen
    assert set(back) == {name for name in schema.settings if not name.startswith("generic.")}


def test_export_from_a_running_demo(app):
    """It contains what the user chose at the start or later. Everything else stays up to the demo and the array."""
    from demos.common.application import ESPARGOSApplication

    receiver = ConfigManager({**start_settings(ESPARGOSWiFiApplication)["receiver"]})
    receiver.set({"channel": 5, "rx_gain": 41})  # from the array
    receiver.setConfigFromUI('{"feed": "antenna_r"}')
    camera = load("wifi/camera").CSICameraDemo
    appconfig = ConfigManager({name: values for name, values in start_settings(camera, beamformer={"method": "MVDR"}, camera={"fov_azimuth": 60}).items() if name not in ("receiver", "generic")})
    for config in (receiver, appconfig):
        config.updateAppState.connect(lambda _, config=config: config.updateAppStateHandled.emit())
    appconfig.setConfigFromUI('{"display": {"space": "beamspace"}, "beamformer": {"resolution_azimuth": 32}}')
    appconfig.setConfigFromUI('{"beamformer": {"resolution_azimuth": 64}}')  # the default again
    wait_for(app, lambda: appconfig.get("beamformer", "resolution_azimuth") == 64 and receiver.get("feed") == "antenna_r")
    demo = SimpleNamespace(schema=Schema.of(camera), appconfig=appconfig, receiverconfig=receiver, RECEIVER_PANEL=True, chosen_settings={"beamformer.method": "MVDR", "camera.fov_azimuth": 60, "receiver.channel": 5})
    exported = yaml.safe_load(ESPARGOSApplication.settings_as_yaml(demo))
    assert exported == {"receiver": {"channel": 5, "feed": "antenna_r"}, "beamformer": {"method": "MVDR"}, "camera": {"fov_azimuth": 60}, "display": {"space": "beamspace"}}
    assert Schema.of(camera).check(exported)
