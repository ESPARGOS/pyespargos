"""Qt application support for CSI estimated from WiFi packet IQ."""

import sys

import numpy as np

from espargos import BufferPolicy
from espargos.wifi.processing import get_csi_sto_correction_frequencies
from demos.wifi.common.application import CSIApplication
from demos.common.settings import Choice, Group
from .receiver import RECEIVER_SETTINGS, WiFiIQControls


class ESPARGOSWiFiIQApplication(CSIApplication):
    """Configure a WiFi IQ receiver and expose its controls to the RX drawer."""

    CSI_FORMATS = ("lltf", "dsss")

    SETTINGS = {
        "receiver": RECEIVER_SETTINGS,
        "packets": Group(
            spatial_stream=Choice(
                "auto",
                "Spatial stream",
                "Transmitters with several antennas can send several streams, each with its own channel",
                options={"auto": "Automatic", 0: "Common preamble", **{stream: f"Stream {stream}" for stream in range(1, 9)}},
            ),
        ),
    }
    DEFAULTS = {"packets": {"exclude_11b": False}}  # The channel is also estimated from the waveform of 802.11b packets
    REMOVED_SETTINGS = ("packets.format",)

    CONTROLLER_MODE = SENSOR_MODE = "wifi_iq"

    @staticmethod
    def adc_normalized_channel(csi):
        # DSSS amplitudes are fitted in ADC counts. OFDM coefficients use
        # the unnormalized transform for the displayed subcarrier grid.
        bins = csi.shape[-1]
        fft_size = {35: 1, 53: 64, 57: 64, 117: 128, 245: 256}[bins]
        return csi / (512 * fft_size)

    def _select_channel(self):
        stream = self.appconfig.get("packets", "spatial_stream")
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

    def _read_channel_fields(self, additional_keys, allow_incomplete):
        stream = self.appconfig.get("packets", "spatial_stream")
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

    def _on_update_app_state(self, newcfg):
        if "spatial_stream" in newcfg.get("packets", {}) and hasattr(self, "backlog"):
            self._select_channel()
            if hasattr(self, "_clear_measurements"):
                self._clear_measurements()
        super()._on_update_app_state(newcfg)

    def _create_receiver(self, owner):
        # Check before reconfiguring hardware or starting the packet processing thread.
        try:
            from espargos import packet_decoders  # Loads the native extension.
        except ImportError as exc:
            raise RuntimeError("Build the packet decoders with this Python interpreter: " f"{sys.executable} -m pip install -e . (from the pyespargos checkout)") from exc
        self.request_mode(owner)
        receiver = owner.wifi_iq
        receiver.configure_buffering(BufferPolicy(capacity=256, max_age=0.4, batch_size=32))
        self.controls = WiFiIQControls(owner, self.receiverconfig, self)
        self.controls.changed.connect(self.progressChanged)
        self.controls.settingsTakenOver.connect(self.show_note)
        if self._uses_backlog():

            def attach():
                self.controls.attach_backlog(self.backlog)
                self.controls.setMacFilter(self.receiverconfig.get("mac_filter"))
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
        self.controls.start(self.chosen_receiver_settings(), calibrate=calibrate).result()
        # A failed measurement leaves the calibrated backlog empty until a retry succeeds.
        return True

    def onAboutToQuit(self):
        if hasattr(self, "controls"):
            self.controls.close()
        super().onAboutToQuit()
