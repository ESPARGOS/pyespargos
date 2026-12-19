"""WiFi packet captures at 20 or 40 MSa/s and legacy OFDM training estimates."""

import struct
from copy import copy
from functools import cached_property

import numpy as np

from espargos.wifi.frames import sampling_start_half_ns
from espargos.wifi.processing import interpolate_lltf_gap, scale_csi_by_reported_gain
from espargos.hardware.packet_iq import complex_samples, unpack_words

# The two repeated L-LTF symbols occupy tones -26 through +26.
# fmt: off
_LTF = np.array([
     1,  1, -1, -1,  1,  1, -1,  1, -1,  1,  1,  1,  1,
     1,  1, -1, -1,  1,  1, -1,  1, -1,  1,  1,  1,  1,
     0,
     1, -1, -1,  1,  1, -1,  1, -1,  1, -1, -1, -1, -1,
    -1,  1,  1, -1, -1,  1, -1,  1, -1,  1,  1,  1,  1,
])
# fmt: on
RECORD_TYPES = (b"WFQ1", b"WFN1", b"WFN2", b"WFC1", b"WFC2", b"WFM1")


def gain_normalized_csi(csi, rx_gain):
    """Refer WiFi IQ coefficients to normal-table RX gain 20 (the web display reference).

    Supply the measured gain of the training field used for these coefficients.
    Gain axes precede any stream and frequency axes. Missing gains yield NaN.
    """
    gains = np.asarray(rx_gain, dtype=np.float32)
    if gains.ndim >= np.ndim(csi):
        raise ValueError("RX gain must have one value per receiver, shared across its tones and streams")
    gains = np.where((gains >= 0) & (gains <= 76) & (gains == np.floor(gains)), gains, np.nan)
    gains = gains.reshape(gains.shape + (1,) * (np.ndim(csi) - gains.ndim - 1))
    return scale_csi_by_reported_gain(csi, gains - 20, 0)


class WiFiIQPacket:
    """One sensor report. Metadata-only records have an empty sample array."""

    #: All capture and metadata record types.
    TYPE_HEADER = tuple(int.from_bytes(tag, "little") for tag in RECORD_TYPES)

    def __init__(self, data):
        self.kind = data[:4]
        native = self.kind in (b"WFN1", b"WFN2")
        header = 160 if native else 136
        if self.kind not in RECORD_TYPES or len(data) < header:
            raise ValueError("Invalid WiFi IQ record header")
        h = struct.unpack_from("<18I", data)
        self.sequence = h[1]
        self.boot_us, self.local_end_us = struct.unpack_from("<QQ", data, 8)
        self.time_us = h[6] | h[7] << 32
        self.clock_epoch, self.receiver_epoch, self.settings, self.flags = h[8:12]
        # Index of raw[0] in the sensor's free-running 16K-sample ADC ring.
        self.ring_start = (self.flags >> 16) & 0x3FFF if self.flags & (1 << 8) else None
        # A local modem verdict can arrive separately from the ADC capture.
        self.rx_start_ticks = (h[12] | h[13] << 32) if self.flags & (1 << 9) else None
        self.generation = h[16]
        words = h[14]
        packed = self.flags & 4
        metadata = self.kind == b"WFM1"
        if (words != 0 if metadata else not 128 <= words <= 16384) or words % 8 or h[15] != words:
            raise ValueError("Invalid WiFi IQ capture size")
        if len(data) != header + words * (5 if packed else 8) // 2:
            raise ValueError("WiFi IQ payload size mismatch")
        self.sample_rate, self.frequency_hz, self.evidence = struct.unpack_from("<III", data, 72)
        self.training, self.training_words, self.frame, self.end, self.length, self.sequence_control = struct.unpack_from("<6H", data, 84)
        self.phy, self.half_rate, self.rf_switch, self.gain, self.cfo = struct.unpack_from("<4Bi", data, 96)
        if self.sample_rate not in (20_000_000, 40_000_000) or data[110] > 24 or self.training_words and self.training + self.training_words > words:
            raise ValueError("Invalid WiFi IQ training or packet metadata")
        self.source_mac = data[104:110].hex() if self.evidence & 2 else None
        self.prefix = data[112 : 112 + data[110]]
        self.crc_valid = self.evidence & 12 == 12
        self.invalid_chunks = 0
        if native or self.kind.startswith(b"WFC"):
            self.invalid_chunks = int.from_bytes(data[header - 24 : header - 16], "little")
            self._gain_trace = data[header - 16 : header]
        self.raw = unpack_words(data, header, packed)

    def get_hardware_rx_timestamp_ns(self) -> float:
        """Sensor-local timestamp in ns, with the same origin as native WiFi CSI.

        The modem latches RX start in 80 MHz ticks. A shared capture without
        a local verdict or firmware without this field returns NaN.
        """
        return np.nan if self.rx_start_ticks is None else sampling_start_half_ns(self.rx_start_ticks) / 2

    wide = None
    _offset = 0

    @property
    def primary(self) -> "WiFiIQPacket":
        """The primary 20 MHz channel. For bonded channels, wide retains the original capture."""
        if self.sample_rate == 20_000_000:
            return self
        from espargos.packet_decoders import primary20

        primary_hz = (2407 + 5 * (self.settings & 255)) * 1_000_000
        offset = self.frequency_hz - primary_hz
        if abs(offset) != 10_000_000:
            raise ValueError("Invalid WiFi IQ primary channel")
        # Anchor the Fs/4 mixer to the free-running ADC counter. Restarting it
        # at each trigger would add a random quarter turn to the measured phase.
        skip = (-(self.ring_start or 0)) % 4
        p = copy(self)
        p.wide = self
        p._offset = skip
        p.frequency_hz = primary_hz
        p.sample_rate = 20_000_000
        p.ring_start = None if self.ring_start is None else (self.ring_start + skip) // 2 % 8192
        for key in ("samples", "phy_header", "ofdm", "barker", "spatial_csi"):
            p.__dict__.pop(key, None)
        if self.raw.size:
            raw = self.raw[skip : self.raw.size - skip % 2]
            p.raw = np.frombuffer(primary20(raw, 1 if offset > 0 else 2), dtype="=u4")
        for key in ("training", "frame", "end"):
            n = getattr(self, key)
            if n != 65535:
                setattr(p, key, max(0, n - skip) // 2)
        p.training_words //= 2
        return p

    @cached_property
    def samples(self) -> np.ndarray:
        """Complex baseband samples in ADC counts, with the WiFi tap's Q polarity corrected."""
        return complex_samples(self.raw, conjugate=True)

    def normal_table_gain(self, gain):
        # Expert settings can assign arbitrary hardware gains to an index.
        return np.nan if self.settings >> 24 == 2 or gain is None else gain

    def _training_gain(self, start, end):
        if self.wide is not None:
            return self.wide._training_gain(2 * start + self._offset, 2 * end + self._offset)
        if self.kind == b"WFQ1":
            within_training = self.training <= start and end <= self.training + self.training_words
            if self.evidence & 128 and self.gain < 77 and (within_training or (start >= self.training and self.evidence & (1 << 20))):
                return self.gain
            return None
        if self.kind.endswith(b"2"):
            bits = int.from_bytes(self._gain_trace, "little")
            gain = bits & 127
            previous = 0
            for n in range(6):
                entry = bits >> (7 + 20 * n) & 0xFFFFF
                index = entry & 8191
                if not entry:
                    break
                if index <= previous or index >= len(self.raw) or start < index < end:
                    return None
                if index <= start:
                    gain = entry >> 13
                previous = index
            return gain if gain < 77 else None
        # First-generation gain traces report one gain per block.
        size = (len(self.raw) + 15) // 16
        gains = set(self._gain_trace[start // size : (end - 1) // size + 1])
        return gains.pop() if len(gains) == 1 and max(gains) < 77 else None

    def valid_samples(self, start, end) -> np.ndarray | None:
        """Return an intact interval of unsaturated ADC samples, if available."""
        if start < 0 or end > self.raw.size or end <= start:
            return None
        if self.wide is not None:
            if self.wide.valid_samples(2 * start + self._offset, 2 * end + self._offset) is None:
                return None
            return self.samples[start:end]
        chunk = 64 if self.raw.size > 2048 else 32
        if any(self.invalid_chunks & (1 << n) for n in range(start // chunk, (end - 1) // chunk + 1)):
            return None
        x = self.samples[start:end]
        return None if np.any(np.abs(x.real) >= 500) or np.any(np.abs(x.imag) >= 500) else x

    @cached_property
    def phy_header(self):
        """CRC-validated HT-SIG or HE-SIG-A from this capture, if present."""
        if self.sample_rate == 40_000_000:
            return self.primary.phy_header
        from espargos.packet_decoders import wifi

        if self.phy == 1 or self.raw.size < 384:
            return None
        # A ring capture can include a previous packet. A native timestamp
        # identifies which preamble belongs to this record.
        anchored = self.training != 65535 and (self.training_words or self.evidence & 1)
        begin = max(0, self.training - 96) if anchored else 0
        end = self.training + 512 if anchored else self.raw.size
        # Pass the packed words in one buffer. Iterating NumPy scalars in the
        # decoder binding costs more than decoding the header itself.
        h = wifi(self.raw[begin:end].astype("=u4", copy=False).tobytes(), stage="extended_header")
        if h is None or (h["phy"], len(h["prefix"])) not in ((2, 6), (4, 7)):
            return None
        start = h["training_start"] + begin
        h = dict(h, training_start=start)
        end = start + (368 if h["phy"] == 2 else 448)
        if self.valid_samples(start, end) is None:
            return None
        return h

    @cached_property
    def spatial_csi(self):
        """HT/HE channels by space-time stream and tone, or None without usable training.

        :rtype: espargos.wifi.iq.spatial.SpatialCSI | None
        """
        from .spatial import measure

        return measure(self.primary)

    @cached_property
    def barker(self):
        if self.phy == 1 and self.raw.size:
            from .barker import barker_training

            return barker_training(self.primary)

    @property
    def training_measurement(self) -> tuple | None:
        if self.phy == 1:
            b = self.barker
            return (b.start, b.cfo, b.gain, b.channel) if b is not None else None
        return self.ofdm

    @cached_property
    def ofdm(self) -> tuple | None:
        """Return (training offset, CFO, stable gain, L-LTF CSI), or None."""
        if self.phy == 1 or not self.raw.size:
            return None
        if self.sample_rate == 40_000_000:
            return self.primary.ofdm
        start, cfo = self.training, self.cfo
        if not self.training_words:
            from espargos.packet_decoders import wifi

            native = self.kind.startswith(b"WFN") or self.evidence & 1
            raw = self.raw[: self.frame] if native else self.raw
            if len(raw) < 128:
                return None
            result = self.phy_header if not native else None
            if result is None:
                result = wifi(
                    raw.astype("=u4", copy=False).tobytes(),
                    stage="native_ofdm" if native else "training",
                    training_hint=start if native and start != 65535 else 0,
                )
            if result is None:
                return None
            start, cfo = result["training_start"], result["cfo_hz"]
        elif self.training_words < 128:
            return None
        end = start + 128
        x = self.valid_samples(start, end)
        if x is None:
            return None
        # The L-LTF leaves DC empty. Remove the ADC offset before correcting
        # carrier frequency, or that offset spreads into the measured tones.
        x = (x - x.mean()) * np.exp(-2j * np.pi * cfo / self.sample_rate * np.arange(128))
        spectrum = np.fft.fftshift(np.fft.fft(x.reshape(2, 64).mean(axis=0)))[6:59] * _LTF
        interpolate_lltf_gap(spectrum)
        return start, cfo, self._training_gain(start, end), spectrum.astype(np.complex64)
