"""Qt application support for CSI estimated from WiFi packet IQ."""

import sys

import numpy as np

from espargos import BufferPolicy
from espargos.wifi.processing import get_csi_sto_correction_frequencies
from demos.wifi.common.application import CSIApplication
from .receiver import WiFiIQControls


class ESPARGOSWiFiIQApplication(CSIApplication):
    """Configure a WiFi IQ receiver and expose its controls to the RX drawer."""

    CSI_FORMATS = ("lltf", "dsss")
    CSI_DEFAULT_CONFIG = {**CSIApplication.CSI_DEFAULT_CONFIG, "space_time_stream": "auto"}

    CONTROLLER_MODE = SENSOR_MODE = "wifi_iq"

    @staticmethod
    def adc_normalized_channel(csi):
        # DSSS amplitudes are fitted in ADC counts. OFDM coefficients use
        # the unnormalized transform for the displayed subcarrier grid.
        bins = csi.shape[-1]
        fft_size = {35: 1, 53: 64, 57: 64, 117: 128, 245: 256}[bins]
        return csi / (512 * fft_size)

    def _select_channel(self):
        stream = self.csiconfig.get("space_time_stream")
        fields = self.backlog.fields
        previous = getattr(self, "_stream_filter", None)
        if previous is not None:
            self.backlog.remove_filter(previous)
        self._stream_filter = None
        automatic = stream == "auto"
        if not automatic and stream:

            def has_stream(cluster):
                measurement = cluster.spatial_csi
                return measurement is not None and measurement.coefficients.shape[-2] >= stream

            self._stream_filter = has_stream
            self.backlog.add_filter(has_stream)
        needs_spatial = self.controls.settings.get("secondary_channel") if automatic else stream
        if needs_spatial:
            fields.add("spatial_csi")
        else:
            fields.discard("spatial_csi")
        if fields != self.backlog.fields:
            self.backlog.fields = fields
        self.backlog.clear()

    def _on_csi_config_updated(self, settings):
        if "space_time_stream" in settings and hasattr(self, "backlog"):
            self._select_channel()
            if hasattr(self, "_clear_measurements"):
                self._clear_measurements()
        super()._on_csi_config_updated(settings)

    def _read_channel_fields(self, additional_keys, allow_incomplete):
        stream = self.csiconfig.get("space_time_stream")
        if not stream or (stream == "auto" and "spatial_csi" not in self.backlog.fields):
            return super()._read_channel_fields(additional_keys, allow_incomplete)
        keys = [key for key in additional_keys if key != "rx_gain"]
        measurements, *extra = self.backlog.get_multiple(["spatial_csi", *keys])
        if stream == "auto":
            # Use a single frequency grid across the whole integration window.
            # An occasional beacon or missed HT-SIG must not resize the plots.
            selected = [(i, m) for i, m in enumerate(measurements) if m is not None and m.phy == "HT40"]
            if len(selected) * 2 <= len(measurements):
                return super()._read_channel_fields(additional_keys, allow_incomplete)
            stream = 1
        else:
            selected = [(i, m) for i, m in enumerate(measurements) if m is not None and m.coefficients.shape[-2] >= stream]
        if not selected:
            return None
        phy = selected[-1][1].phy
        selected = [(i, m) for i, m in selected if m.phy == phy]
        # Both demos expect a regularly spaced frequency axis. Interpolate
        # between measured tones for display while leaving the SDK data intact.
        frequencies, occupied = get_csi_sto_correction_frequencies(phy.lower())
        tones = frequencies[occupied]
        channels = np.full((len(selected), *self.receiver.shape, frequencies.size), np.nan, np.complex64)
        for j, (_, measurement) in enumerate(selected):
            if np.array_equal(measurement.frequencies_hz, tones):
                # Native CSI uses this same grid. Leave its nulls for the
                # shared gap interpolation step so they cannot bias the delay.
                channels[j][..., occupied] = measurement.coefficients[..., stream - 1, :]
                continue
            for pos in np.ndindex(self.receiver.shape):
                values = measurement.coefficients[pos][stream - 1]
                valid = np.isfinite(values)
                if valid.sum() >= 2:
                    channels[(j, *pos)] = np.interp(frequencies, measurement.frequencies_hz[valid], values[valid], left=np.nan, right=np.nan)
        indices = [i for i, _ in selected]
        fields = {key: field[indices] for key, field in zip(keys, extra)}
        if "rx_gain" in additional_keys:
            # HT/HE spatial training can follow an AGC change after the L-LTF.
            fields["rx_gain"] = np.stack([m.rx_gain for _, m in selected])
        return phy.lower(), [channels, *(fields[key] for key in additional_keys)]

    def _extend_default_config(self, config):
        super()._extend_default_config(config)
        config["wifi_iq"] = {"channel": None, "secondary_channel": None, "rx_gain": None, "gain_mode": None, "shared_trigger": None, "estimator": "headers"}

    def _process_args(self):
        super()._process_args()
        stream = self.initial_config["csi"]["space_time_stream"]
        if stream != "auto" and (type(stream) is not int or not 0 <= stream <= 8):
            raise ValueError("csi.space_time_stream must be auto, 0 (common preamble) or 1 through 8")
        self.initial_config["backlog"]["fields"]["spatial_csi"] = stream != "auto" and bool(stream)
        settings = self.initial_config["wifi_iq"]
        from espargos.wifi.iq.estimator import MODES

        if settings["estimator"] not in MODES:
            raise ValueError(f"wifi_iq.estimator must be one of {MODES}")
        if settings["shared_trigger"] is not None and type(settings["shared_trigger"]) is not bool:
            raise ValueError("wifi_iq.shared_trigger must be a boolean")
        if settings["gain_mode"] not in (None, "auto", "manual"):
            raise ValueError("wifi_iq.gain_mode must be auto or manual")
        for key, choices in (("channel", range(1, 15)), ("secondary_channel", range(-1, 2)), ("rx_gain", range(77))):
            if settings[key] is None:
                continue
            if type(settings[key]) is not int or settings[key] not in choices:
                raise ValueError(f"wifi_iq.{key} must be an integer from {choices.start} to {choices.stop - 1}")

    def _create_receiver(self, owner):
        # Check before reconfiguring hardware or starting the packet processing thread.
        try:
            from espargos import packet_decoders  # Loads the native extension.
        except ImportError as exc:
            raise RuntimeError("Build the packet decoders with this Python interpreter: " f"{sys.executable} -m pip install -e . (from the pyespargos checkout)") from exc
        self.request_mode(owner)
        receiver = owner.wifi_iq
        receiver.configure_buffering(BufferPolicy(capacity=256, max_age=0.4, batch_size=32))
        self.controls = WiFiIQControls(owner, self)
        self.controls.changed.connect(self.progressChanged)
        if self._uses_backlog():

            def attach():
                self.controls.attach_backlog(self.backlog)
                self.controls.settingsChanged.connect(self._select_channel)
                self._select_channel()

            self.initComplete.connect(attach)
        return receiver

    def _setup_qml_context(self, context):
        super()._setup_qml_context(context)
        context.setContextProperty("wifiIQControls", self.controls)

    def _calibration_message(self):
        return self.controls.status if self.controls.busy else ""

    def _calibrate_pool(self, calibrate, additional_calibrate_args):
        settings = self.get_initial_config("wifi_iq")
        self.controls.start(**settings, calibrate=calibrate).result()
        # A failed measurement leaves the calibrated backlog empty until a retry succeeds.
        return True

    def onAboutToQuit(self):
        if hasattr(self, "controls"):
            self.controls.close()
        super().onAboutToQuit()
