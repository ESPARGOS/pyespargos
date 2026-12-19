"""Exercise the supported radar's configuration and QML without hardware."""

import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demos/iq/mimo-radar"


def test_yaml_overrides_gui_updates_and_validation(tmp_path):
    config = tmp_path / "radar.yml"
    config.write_text("app:\n  frequency: 2400\n  integration_time: 0.2\n  linear_scale: false\n")
    script = r"""
import json, sys, time
from PyQt6 import QtCore
from main import MIMORadar

# Keep the worker running without connecting to hardware.
MIMORadar._work = lambda self, config=None: self.stopping.wait()
app = MIMORadar(sys.argv)
root = app.engine.rootObjects()[0]
def drain():
    for _ in range(30):
        app.processEvents()
        time.sleep(.01)
try:
    app._state("Receiving", True, False)
    app.command("calibrate", 0)
    assert app.commands.get_nowait() == ("calibrate", 0)
    app._state("Receiving", True, False)
    drain()
    assert app._settings['frequency'] == 2412
    assert app._settings['integration_time'] == .2
    assert root.property('linearScale') is False
    app._busy = False
    field = root.findChild(QtCore.QObject, 'frequencyInput')
    QtCore.QMetaObject.invokeMethod(field, 'commit', QtCore.Q_ARG('QVariant', 2420))
    drain()
    name, value = app.commands.get_nowait()
    assert name == 'config' and value['frequency'] == 2420
    # GUI edits stay queued until the worker applies them.
    assert app._settings['frequency'] == 2412
    app._busy = False
    for key, value in [('amplitude', 2), ('integration_time', .01), ('sample_rate', 13),
                       ('rx_gain', 1.5), ('range_maximum', -1), ('range_maximum', float('inf')), ('frequency', float('nan')),
                       ('tx_feed', 2), ('tx_calibration', 'invalid')]:
        previous = app.appconfig.get()
        app.appconfig.setConfigFromUI(json.dumps({key: value}))
        drain()
        assert app.appconfig.get() == previous
        assert app.commands.empty()
    field = root.findChild(QtCore.QObject, 'rangeMaximumInput')
    assert field is not None
    QtCore.QMetaObject.invokeMethod(field, 'commit', QtCore.Q_ARG('QVariant', 900))
    drain()
    name, value = app.commands.get_nowait()
    assert name == 'config' and value['range_maximum'] == 900
    app._apply_radar_settings(value)
    assert app.rangeMaximum == 239  # Limited at 80 MSa/s.
    app._apply_radar_settings(dict(value, sample_rate=20))
    assert app.rangeMaximum == 900
    app._busy = False
    root.setProperty('fullVelocityRange', True)
    drain()
    assert app.appconfig.get('full_velocity_range') is True
    assert app.commands.empty()  # Display changes leave calibration alone.
finally:
    app.onAboutToQuit()
    root.deleteLater()
    QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
"""
    result = subprocess.run(
        [sys.executable, "-c", script, "-c", str(config), "-o", "app.frequency=2412"],
        cwd=DEMO,
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "QT_QUICK_BACKEND": ""},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ReferenceError" not in result.stderr
    assert "TypeError" not in result.stderr


def test_worker_applies_config_and_preserves_paused_state():
    script = r"""
import queue, threading
from types import SimpleNamespace
from unittest.mock import Mock
import main

from demos.iq.radar import application
application.ProcessPoolExecutor = Mock()
radar = SimpleNamespace(
    processor_type=main.MIMOProcessor, _settings=dict(main.MIMORadar.DEFAULT_CONFIG),
    RECALIBRATION_SETTINGS=main.MIMORadar.RECALIBRATION_SETTINGS,
    provider=Mock(), workerState=Mock(), workerError=Mock(), logger=Mock(),
    stopping=threading.Event(), commands=queue.Queue(),
)
radar._needs_calibration = lambda cfg: main.MIMORadar._needs_calibration(radar, cfg)
radar._apply_radar_settings = lambda cfg: main.MIMORadar._apply_radar_settings(radar, cfg)
radar._apply_radar_settings(radar._settings)
opened = []
def open_radar():
    opened.append(dict(radar._settings))
    radar._pool = object()
    radar._processor = SimpleNamespace(beamspace_period=2)
    radar._capturing = False if len(opened) == 1 else True
radar._open_radar = open_radar
radar._close_radar = Mock()
def set_running(value):
    assert value is False
    radar._capturing = value
    radar.stopping.set()
radar._set_running = set_running
changed = dict(radar._settings, frequency=2412, sample_rate=40, integration_time=.2,
               amplitude=.3, rx_gain=30, tx_calibration='reciprocity', tx_feed=0)
radar.commands.put(('config', changed))
main.MIMORadar._work(radar)
assert opened == [main.MIMORadar.DEFAULT_CONFIG, changed]
assert radar._sampling.rate == 40e6 and radar._settings["tx_feed"] == 0
assert radar.stopping.is_set() and radar._capturing is False
radar.provider.clear.assert_called_once()
radar.workerError.emit.assert_not_called()
assert radar._close_radar.call_count == 2  # Close once to reconfigure and once at shutdown.
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=DEMO,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_live_settings_retain_calibration_and_paused_state():
    script = r"""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock
import numpy as np
import main

for running in (False, True):
    for key, value in [('integration_time', .2), ('range_maximum', 200), ('amplitude', .3), ('rx_gain', 30), ('feeds', 0)]:
        config = dict(main.MIMORadar.DEFAULT_CONFIG, automatic_gain=key != 'rx_gain')
        pool = Mock()
        signals = [SimpleNamespace(amplitude=.4), SimpleNamespace(amplitude=.4)]
        pool.iq_tx.signals = signals
        pool.iq_tx.update.return_value = nullcontext()
        pool.iq_tx.positions = np.zeros((8, 2))
        previous = SimpleNamespace(range_weights=np.arange(256))
        processor = SimpleNamespace()
        main.MIMOProcessor = Mock(return_value=processor)
        radar = SimpleNamespace(
            processor_type=main.MIMOProcessor, RADAR_SETTINGS=main.MIMORadar.RADAR_SETTINGS,
            PROCESSING_SETTINGS=main.MIMORadar.PROCESSING_SETTINGS,
            _settings=config, _pool=pool, _capturing=running,
            _processor=previous, _frequency=2385e6, _history=20,
            _receivers=Mock(), _transmitters=Mock(),
            _capture_boundary=Mock(), _clear_history=Mock(), _check_transmitters=Mock(), _tune_gain=Mock(), _rx_gain=25,
        )
        radar._make_processor = lambda: main.MIMORadar._make_processor(radar)
        radar._apply_radar_settings = lambda cfg: main.MIMORadar._apply_radar_settings(radar, cfg)
        radar._set_gain = lambda gain: main.MIMORadar._set_gain(radar, gain)
        changes = dict(rx_feed=value, tx_feed=value) if key == 'feeds' else {key: value}
        main.MIMORadar._update_live_settings(radar, dict(config, **changes))
        assert radar._capturing == running
        pool.calibrate.assert_not_called()
        pool.calibrate_tx_rx_delay.assert_not_called()
        pool.close.assert_not_called()
        if key in ('integration_time', 'range_maximum'):
            np.testing.assert_array_equal(processor.range_weights, previous.range_weights)
            pool.select.assert_not_called()
            pool.iq_tx.update.assert_not_called()
            radar._capture_boundary.assert_not_called()
            radar._clear_history.assert_called_once()
            continue
        radar._capture_boundary.assert_called_once()
        if key == 'amplitude':
            assert all(s.amplitude == .3 for s in signals)
            assert radar._transmitters.stop_transmission.call_count == (0 if running else 1)
            # The level at the receivers changed, so the automatic gain follows while transmitting.
            assert radar._tune_gain.call_count == (1 if running else 0)
        elif key == 'feeds':
            radar._transmitters.configure.assert_called_once_with(feed="antenna_l")
            radar._receivers.configure.assert_called_once_with(feed="antenna_l")
        else:
            radar._receivers.configure.assert_called_once_with(rx_gain=30)
            radar._peak_dbfs = -6.0206
            radar._sampling = SimpleNamespace(pulse=False)
            text = main.MIMORadar._headroom_text(radar)
            assert '6.0 dB' in text and '-6.0 dBFS' in text and 'RX gain 30' in text and 'automatic' not in text
            radar._peak_dbfs = None
            assert '—' in main.MIMORadar._headroom_text(radar)
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=DEMO,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_automatic_gain_settles_just_below_full_scale():
    """The gain rises while there is headroom, backs off after clipping, and stops inside the target."""
    script = r"""
import queue
from types import SimpleNamespace
from unittest.mock import Mock
import main

for start, level_at_zero in ((25, -30.0), (40, -30.0), (25, -22.3)):
    radar = SimpleNamespace(GAIN_TARGET_DBFS=main.MIMORadar.GAIN_TARGET_DBFS, _rx_gain=start, _captures=queue.Queue(), _capture_boundary=Mock(), logger=Mock(), _peak_hold=0)
    radar._set_gain = lambda gain: setattr(radar, '_rx_gain', gain)

    def clear():
        # Each measurement sees the peak of the current gain, limited at full scale.
        while not radar._captures.empty():
            radar._captures.get_nowait()
        for _ in range(24):
            radar._captures.put(None)

    radar._clear_history = clear
    original_get = radar._captures.get

    def get(timeout=None):
        radar._peak_hold = min(0.0, level_at_zero + radar._rx_gain)
        return original_get(timeout=timeout)

    radar._captures.get = get
    main.MIMORadar._tune_gain(radar)
    peak = level_at_zero + radar._rx_gain
    assert -1.8 <= peak <= -0.8, (start, level_at_zero, radar._rx_gain)
"""
    result = subprocess.run([sys.executable, "-c", script], cwd=DEMO, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
