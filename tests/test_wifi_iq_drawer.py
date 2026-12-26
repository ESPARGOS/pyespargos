"""Radio changes and transmitter selection in the WiFi IQ camera."""

import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PyQt6")
from PyQt6.QtWidgets import QApplication
from demos.wifi_iq.common.receiver import WiFiIQControls
from demo_settings import config_manager
from espargos import Sensor, WiFiIQReceiver, WiFiTransceiver


def sensor_settings(**settings):
    return {Sensor("test", a): dict(settings) for a in range(8)}


def test_failed_calibration_keeps_actual_settings_and_allows_retry():
    app = QApplication.instance() or QApplication([])
    pool = Mock()
    pool.configuration.return_value = sensor_settings(channel=5, rx_gain=30)
    pool.configuration.return_value[Sensor("test", 3)]["rx_gain"] = 36
    pool.calibrate.side_effect = [TimeoutError("No reference packets"), None]
    controls = WiFiIQControls(pool)
    try:
        controls.start({}).result(timeout=2)
        pool.configure.assert_not_called()
        pool.configuration.assert_called_with(per_sensor=True)
        app.processEvents()
        assert not controls.busy
        assert controls.settings["channel"] == 5
        assert controls.settings["rx_gain"] == [30, 30, 30, 36, 30, 30, 30, 30]
        assert controls.status == "No reference packets"

        controls.calibrate()
        controls.close()
        assert pool.calibrate.call_count == 2
    finally:
        controls.close()


def test_edits_during_radio_update_apply_latest_values_without_recalibrating():
    import time

    app = QApplication.instance() or QApplication([])
    pool = Mock()
    pool.calibrations.covers.return_value = True
    pool.configuration.return_value = sensor_settings(channel=5)
    controls = WiFiIQControls(pool)
    try:
        controls.apply({"rx_gain": 24.0})
        controls.apply({"max_pps": 50, "rx_gain": 30})
        controls.apply({"rx_gain": 36})
        deadline = time.monotonic() + 2
        while controls.busy and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.001)
        assert not controls.busy
        assert [c.kwargs for c in pool.configure.call_args_list] == [{"rx_gain": 24}, {"max_pps": 50, "rx_gain": 36}]
        assert type(pool.configure.call_args_list[0].kwargs["rx_gain"]) is int
        pool.calibrate.assert_not_called()
    finally:
        controls.close()


def test_channel_change_waits_for_manual_calibration_and_tracks_external_loss():
    app = QApplication.instance() or QApplication([])
    pool = Mock()
    pool.configuration.return_value = sensor_settings(channel=7)
    covers = pool.calibrations.covers
    covers.return_value = True
    pool.configure.side_effect = lambda **settings: setattr(covers, "return_value", False)
    pool.calibrate.side_effect = lambda: setattr(covers, "return_value", True)
    controls = WiFiIQControls(pool)
    try:
        controls._refresh_calibration()
        assert controls.calibrated
        covers.assert_called_with(pool)
        controls._submit({"channel": 7}).result(timeout=2)
        app.processEvents()
        assert not controls.calibrated
        pool.calibrate.assert_not_called()
        controls.calibrate()
        controls._executor.submit(lambda: None).result(timeout=2)
        app.processEvents()
        assert controls.calibrated
        covers.return_value = False
        controls._refresh_calibration()
        assert not controls.calibrated
        pool.calibrate.assert_called_once_with()
    finally:
        controls.close()


def test_mac_filter_uses_backlog_without_touching_radio():
    pool = Mock()
    controls = WiFiIQControls(pool)
    backlog = Mock()
    controls.attach_backlog(backlog)
    try:
        controls.setMacFilter("3C:DC:75:88:88:01")
        selected = backlog.add_filter.call_args.args[0]
        assert selected(Mock(source_mac="3cdc75888801"))
        controls.setMacFilter("invalid")
        assert controls.macFilter == "3c:dc:75:88:88:01"
        controls.setMacFilter("")
        backlog.remove_filter.assert_called_once_with(selected)
        pool.configure.assert_not_called()
    finally:
        controls.close()


@pytest.mark.parametrize("receiver_type", [WiFiIQReceiver, WiFiTransceiver])
def test_backlog_stores_only_fields_provided_by_receiver(receiver_type):
    from demos.wifi.common.application import CSIBacklogMixin, ESPARGOSWiFiApplication, SingleCSIFormatMixin

    class Demo(SingleCSIFormatMixin, CSIBacklogMixin, ESPARGOSWiFiApplication):
        storedFormatsChanged = Mock()  # Qt does not know this object

    receiver = receiver_type(SimpleNamespace(boards=[]))
    demo = Demo.__new__(Demo)
    demo.receiver, demo.pool = receiver, Mock()
    demo.appconfig = config_manager(Demo, packets={"backlog_size": 12})
    try:
        demo._finalize_pool_init(lambda cluster: cluster.expected_sensors_present, True)
        measured = {"he20", "ht20", "ht40"} if receiver_type is WiFiTransceiver else set()
        assert demo.backlog.fields & set(Demo.CSI_FORMATS) == {"lltf"} | measured
        assert demo.backlog.size == 12
        demo.pool.start_processing.assert_called_once()
        # The switches of the panel
        demo.storeFormat("lltf", False)
        demo.storeFormat("mac", False)
        assert demo.backlog.fields & set(Demo.CSI_FORMATS) == measured and "mac" in demo.backlog.fields
        assert set(demo.storedFormats) == measured
    finally:
        demo.backlog.close()
        receiver._close()


def test_camera_expires_last_packet_and_clears_power_display_only_once():
    import numpy as np
    from demos.wifi.camera.backend import CSICamera

    now = 500
    app = SimpleNamespace(
        get_backlog_csi=Mock(return_value=("lltf", np.ones((1, 1, 2, 4, 53)), np.array([now - 2.0]), np.zeros((1, 6)), np.full((1, 1, 2, 4), 2))),
        backlog=SimpleNamespace(version=1),
        _has_image=True,
        _last_read=None,
        _polarization_channels=lambda: (5, 0),
        overlay=Mock(),
        power_unit="dBFS",
        level_fields=(),
        steering_vectors_2d=np.zeros((2, 4, 16, 8)),
        appconfig=Mock(),
    )
    app.appconfig.get.return_value = 0.5
    app._clear_measurements = lambda: CSICamera._clear_measurements(app)
    from unittest.mock import patch

    with patch("demos.wifi.camera.backend.time.time", return_value=now):
        CSICamera.updateSpatialSpectrum(app)
        CSICamera.updateSpatialSpectrum(app)
    app.get_backlog_csi.assert_called_once()
    app.overlay.set_polarization_available.assert_called_once_with(False)
    app.overlay.publish_receiver_statistics.assert_called_once_with(-np.inf, "dBFS", 0)
    name, rgba = app.overlay.publish_image.call_args.args
    assert name == "spatial" and rgba.shape == (8, 16, 4) and not rgba.any()
    app.overlay.publish_image.assert_called_once()


@pytest.mark.parametrize("offset", [0, 1])
@pytest.mark.parametrize(("one_packet", "method"), [(one, method) for one in (False, True) for method in ("Bartlett", "MUSIC", "MVDR")] + [(False, "Root-MUSIC")])
def test_camera_renders_known_wifi_iq_polarization_with_missing_feed(offset, one_packet, method):
    import numpy as np
    from espargos.algorithms.beamforming import steering_vectors_2d
    from espargos import Pool
    from espargos.wifi.processing import get_frequencies_lltf
    from espargos.polarization import antenna_response
    from demos.wifi_iq.camera.main import WiFiIQCamera

    pool = Pool.from_config({"boards": {"a": {"host": "test"}}, "apertures": {"panel": {"boards": {"a": {"top_left": [offset, offset]}}}}})
    rows, cols = pool.indexing_matrix.shape
    qt_app = QApplication.instance() or QApplication([])
    cfg = config_manager(WiFiIQCamera)
    cfg.set({"beamformer": {"method": method, "resolution_azimuth": 32, "resolution_elevation": 24}, "display": {"polarization": True}})
    frequencies = get_frequencies_lltf(6)
    grid = steering_vectors_2d(rows, cols, 32, 24, frequency_hz=frequencies[26], pixel_centers=True)
    target = (18, 9)
    incident = np.array([1, 0.5j])
    feeds = grid[offset:, offset:, target[0], target[1], None, None] * (antenna_response(frequencies) @ incident)
    patterns = np.indices((2, 4)).sum(axis=0) % 2
    routes = np.stack([patterns, 1 - patterns, np.zeros_like(patterns), np.ones_like(patterns)])
    routes[:, 1, 3] = 0
    if one_packet:
        routes = routes[:1]
    values = np.take_along_axis(feeds[None, ...], routes[..., None, None], axis=-1)[..., 0]
    gains = np.where(routes == 0, 12, 18)
    values *= 10.0 ** (gains[..., None] / 20)
    app = SimpleNamespace(
        appconfig=cfg,
        controls=SimpleNamespace(settings={"channel": 6, "gain_mode": "auto"}),
        antenna_orientations=pool.antenna_orientations,
        pool=pool,
        steering_vectors_2d=grid,
        n_rows=rows,
        n_cols=cols,
        backlog=SimpleNamespace(version=1),
        _has_image=False,
        _last_read=None,
        overlay=Mock(),
        level_fields=("rx_gain",),
        power_unit="dBFS",
        get_backlog_csi=lambda *_args, **_kwargs: ("lltf", values[:, None], np.arange(float(len(routes))), np.zeros((len(routes), 6)), routes[:, None] + 2, gains[:, None]),
        _polarization_channels=lambda: (6, 0),
        received_power=lambda csi, levels: np.zeros(csi.shape[:-1]),
    )
    app.normalize_channel = lambda c, levels: WiFiIQCamera.normalize_channel(app, c, levels)
    app._snapshot_beamformer = WiFiIQCamera._snapshot_beamformer.__get__(app)
    app._center_frequency = WiFiIQCamera._center_frequency.__get__(app)
    app.matched_beams = WiFiIQCamera.matched_beams.__get__(app)
    app._fit_sparse_packet = WiFiIQCamera._fit_sparse_packet.__get__(app)
    app._jones_response = lambda fmt, inverse: WiFiIQCamera._jones_response(app, fmt, inverse=inverse)
    app.correct_polarization = lambda c, fmt: WiFiIQCamera.correct_polarization(app, c, fmt)
    WiFiIQCamera.updateSpatialSpectrum(app)
    assert np.unravel_index(app.beamspace_power.argmax(), grid.shape[-2:]) == target
    app.overlay.set_polarization_available.assert_called_once_with(True)
    vertical, horizontal = app.overlay.publish_polarization.call_args.args
    np.testing.assert_allclose(vertical[target] / horizontal[target], incident[1], atol=0.03)


def test_common_feed_bartlett_corrects_opposite_panels_before_combining():
    import numpy as np
    from espargos import Pool
    from demos.wifi.common.beamforming import direction_grid, MatchedBeamformingMixin

    panel = {"a": {"top_left": [0, 0]}, "b": {"top_left": [2, 0], "rotation_deg": 180}}
    pool = Pool.from_config({"boards": {"a": {"host": "a"}, "b": {"host": "b"}}, "apertures": {"panel": {"boards": panel}}})
    grid = direction_grid(4, 4, 33, 25, 2432e6)
    target = (19, 9)
    # Both H/V components reverse sign when the second panel is inverted.
    measured = grid[:, :, *target].copy()
    measured[2:] *= -1
    values = measured.ravel()[pool.indexing_matrix.ravel().argsort()].reshape(2, 2, 4)
    gains = np.array([1, 2j, -1, -2j])
    csi = gains[:, None, None, None, None] * values[None, ..., None]
    feeds = np.broadcast_to(np.array([2, 3, 2, 3])[:, None, None, None], csi.shape[:-1])
    beams = MatchedBeamformingMixin.matched_beams(SimpleNamespace(pool=pool), csi, feeds, "lltf", grid)
    assert not beams.polarized
    assert np.unravel_index(beams.power.argmax(), beams.power.shape) == target
    assert beams.power[target] == pytest.approx(np.mean(abs(gains) ** 2))


def test_bartlett_short_channel_preserves_complex_taps_and_rejects_late_echo():
    import numpy as np
    from demos.wifi.common.beamforming import _short_channel

    for tones in (33, 53, 114, 245):
        impulse = np.zeros((2, 4, tones, 2), complex)
        impulse[:, :, [0, 3, 16, -16]] = np.array([1j, 0.3, -0.5j, 0.1])[None, None, :, None] * [1, -1j]
        expected = np.concatenate((impulse[:, :, :17], impulse[:, :, -16:]), axis=2)
        if tones > 33:
            impulse[:, :, 17] = 4
        field = np.fft.fftshift(np.fft.fft(impulse, axis=2), axes=2)
        short = _short_channel(field, 33)
        np.testing.assert_allclose(np.fft.ifft(np.fft.ifftshift(short, axes=2), axis=2), expected, atol=1e-14)


@pytest.mark.parametrize("secondary, center", [(1, 2447e6), (-1, 2427e6)])
def test_ht40_camera_uses_bonded_center_and_fft_size(secondary, center):
    import numpy as np
    from demos.wifi.common.polarization import csi_frequencies
    from demos.wifi_iq.camera.main import WiFiIQCamera

    app = SimpleNamespace(controls=SimpleNamespace(settings={"channel": 6, "secondary_channel": secondary}))
    frequencies = csi_frequencies("ht40", *WiFiIQCamera._polarization_channels(app))
    assert frequencies[len(frequencies) // 2] == center
    normalized = WiFiIQCamera.adc_normalized_channel(np.full(frequencies.size, 128 * 512))
    np.testing.assert_allclose(normalized, 1)


def test_auto_ht40_uses_both_channels_and_keeps_metadata_aligned():
    import numpy as np
    from demos.wifi_iq.common.application import ESPARGOSWiFiIQApplication
    from demos.wifi.common.application import CSIBacklogMixin, SingleCSIFormatMixin

    class Demo(SingleCSIFormatMixin, CSIBacklogMixin, ESPARGOSWiFiIQApplication):
        pass

    demo = Demo.__new__(Demo)
    demo.receiver = SimpleNamespace(shape=(1, 2, 4))
    demo.appconfig = config_manager(Demo)
    demo.backlog = Mock(fields={"spatial_csi", "lltf", "dsss"})
    tones = np.r_[-58:-1, 2:59]
    channel = np.broadcast_to(tones, (1, 2, 4, 1, 114)).astype(np.complex64)
    channel[0, 0, 1] = np.nan
    ht = SimpleNamespace(phy="HT40", coefficients=channel, frequencies_hz=tones * 312500, rx_gain=np.full((1, 2, 4), 35))
    demo.backlog.get_multiple.return_value = ([ht, None, ht], np.arange(3))
    fmt, (data, times, gain) = demo._read_channel_fields(["host_timestamp", "rx_gain"], True)
    assert fmt == "ht40"
    demo._interpolate_gaps(fmt, data)
    np.testing.assert_array_equal(data[0, 0, 0, 0], np.arange(-58, 59))
    assert np.isnan(data[:, 0, 0, 1]).all()
    np.testing.assert_array_equal(times, [0, 2])
    np.testing.assert_array_equal(gain, 35)
    demo.backlog.get_latest.return_value = None
    demo.backlog.get_multiple.side_effect = [([None, ht, None],), (np.ones((3, 1, 2, 4, 53)),)]
    assert demo._read_channel_fields([], True)[0] == "lltf"
