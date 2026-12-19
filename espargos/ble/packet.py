"""BLE packet-IQ records and advertiser identity from decoded PDUs."""

from __future__ import annotations

from functools import cached_property
import struct
import numpy as np

from espargos.hardware.packet_iq import complex_samples, unpack_words

BLE_PACKET_TYPE_HEADER = 0x36514C42  # BLQ6
CLOCK_HZ = 160_000_000
CLOCK_PERIOD = 163840  # 1.024 ms, common to all BLE capture rates
HEADER_SIZE = 132
ADVERTISING_ACCESS_ADDRESS = 0x8E89BED6


def channel_frequency(channel):
    if not 0 <= channel <= 39:
        raise ValueError("BLE channel must be in 0..39")
    return (2402 if channel == 37 else 2426 if channel == 38 else 2480 if channel == 39 else 2404 + 2 * channel if channel < 11 else 2406 + 2 * channel) * 1_000_000


class BLEPacket:
    """One Bluetooth LE packet capture. Packet detection and CRC verification are reported separately.

    The retained PDU prefix is at most 32 bytes, so advertising data and names
    can be incomplete. IQ samples keep the native tap's I+jQ convention here.
    """

    TYPE_HEADER = BLE_PACKET_TYPE_HEADER

    def __init__(self, payload):
        self._data = bytes(payload)
        data = memoryview(self._data)
        if len(data) < HEADER_SIZE:
            raise ValueError("BLE record is shorter than its header")
        h = struct.unpack_from("<18I", data)
        if h[0] != BLE_PACKET_TYPE_HEADER:
            raise ValueError("Expected a BLQ6 record")
        ticks = struct.unpack_from("<I", data, 128)[0]
        if ticks >= CLOCK_PERIOD and ticks != 0xFFFFFFFF:
            raise ValueError("Invalid BLE sample timestamp")
        self.sample_ticks = None if ticks == 0xFFFFFFFF else ticks
        self.sequence = h[1]
        self.time_us = h[6] | h[7] << 32
        self.clock_epoch, self.receiver_epoch, self.settings, self.flags = h[8:12]
        self.channel = self.settings & 255
        self.rf_switch_mode = (self.settings >> 8) & 255
        self.rf_switch = self.rf_switch_mode
        self.generation = h[16]
        self.dropped = h[17]
        words, divider = h[14], h[13]
        packed = bool(self.flags & 4)
        if divider not in (1, 2, 4, 8) or not 128 <= words <= 16384 or words % 8 or h[15] != words:
            raise ValueError("Invalid BLE capture size or sample divider")
        if len(data) != HEADER_SIZE + words * (5 if packed else 8) // 2:
            raise ValueError("BLE payload size mismatch")
        self.sample_rate, self.if_hz, self.access_address, self.packet_crc, self.packet_flags = struct.unpack_from("<Ii3I", data, 72)
        self.phy, length, actual_rf_switch, reserved = struct.unpack_from("<4B", data, 92)
        if reserved or self.packet_crc > 0xFFFFFF:
            raise ValueError("Invalid BLE packet metadata")
        if self.rf_switch_mode == 4:
            if actual_rf_switch not in (2, 3):
                raise ValueError("Random polarization capture must report its effective antenna input")
            self.rf_switch = actual_rf_switch
        if self.sample_rate != 32_000_000 // divider or self.phy > 1 or length > 32 or self.channel > 39:
            raise ValueError("Invalid BLE modem metadata")
        self.gain_reported = bool(self.packet_flags & 8)
        self.rx_gain = (self.packet_flags >> 8) & 255 if self.packet_flags & 4 else None
        if self.rx_gain is not None and self.rx_gain > 76:
            raise ValueError("Invalid measured BLE gain")
        requested_gain = (self.settings >> 16) & 255
        if self.rx_gain is None and self.settings >> 24 == 0 and requested_gain <= 76:
            self.rx_gain = requested_gain
        self.capture_phy = self.phy
        self.coding = 0
        self.prefix = bytes(data[96 : 96 + length])
        if self.raw_capture:
            self.packet_flags &= ~32  # Host provenance is local to this decoder.
            if not (self.packet_flags & 64 and self.qualified):
                # Unfiltered IQ and coded preambles still need host demodulation.
                self.access_address = self.packet_crc = 0
                self.prefix = b""
                self.packet_flags &= ~(1 | 2)
                raw = unpack_words(data, HEADER_SIZE, packed)
                self._decode_on_host(raw)
                self.samples = complex_samples(raw)

    @cached_property
    def samples(self) -> np.ndarray:
        """Native complex IQ. Metadata-only subscribers need no ADC conversion."""
        return complex_samples(unpack_words(self._data, HEADER_SIZE, bool(self.flags & 4)))

    def _decode_on_host(self, raw):
        # Original wire bytes remain unchanged, including local CRC provenance.
        from espargos.packet_decoders import ble

        if self.if_hz != 2_000_000 or (self.phy == 1 and self.sample_rate < 8_000_000):
            return
        channel = 37 if self.channel < 37 and self.rf_switch == 1 and self.phy == 0 else self.channel
        decoded = ble(memoryview(raw.astype("=u4", copy=False)), sample_rate=self.sample_rate, channel=channel, phy=self.phy)
        if decoded is None or not decoded["identity_valid"] or (decoded["crc_checked"] and not decoded["crc_valid"]):
            return
        self.access_address = decoded["access_address"]
        self.packet_crc = decoded["packet_crc"]
        self.packet_flags |= 1 | 32
        if decoded["crc_valid"]:
            self.packet_flags |= 2
        self.prefix = decoded["prefix"]
        self.coding = decoded["coding"]
        self.phy = decoded["phy"]

    @property
    def host_decoded(self) -> bool:
        """Whether the host successfully decoded this observation's IQ."""
        return bool(self.packet_flags & 32)

    def __bytes__(self):
        return self._data

    @property
    def raw_capture(self) -> bool:
        """Whether the record contains raw candidate IQ."""
        return bool(self.packet_flags & 16)

    @property
    def qualified(self) -> bool:
        return bool(self.packet_flags & 1) and len(self.prefix) >= 2

    @property
    def crc_valid(self) -> bool:
        return self.packet_flags & 3 == 3 and len(self.prefix) >= 2

    @property
    def synchronized(self) -> bool:
        return self.flags & 3 == 3

    @cached_property
    def identity(self) -> tuple | None:
        return (self.access_address, self.phy, self.prefix, self.packet_crc) if self.qualified else None

    @property
    def is_numbered_reference(self) -> bool:
        """The controller includes a counter and its complement in each reference advertisement."""
        p = self.prefix
        return (
            self.rf_switch_mode == 1
            and self.is_advertisement
            and len(p) == 27
            and p[0] & 15 == 2
            and p[1] == 25
            and p[8:19] == b"\x02\x01\x06\x0f\xff\xff\xffESPB"
            and int.from_bytes(p[19:23], "little") ^ int.from_bytes(p[23:27], "little") == 0xFFFFFFFF
        )

    @property
    def advertiser(self) -> str | None:
        if not self.crc_valid or self.access_address != ADVERTISING_ACCESS_ADDRESS:
            return None
        p = self.prefix
        kind = p[0] & 15
        # SCAN_REQ and CONNECT_IND put the scanner/initiator first, AdvA second.
        if kind in (3, 5):
            address = p[8:14] if len(p) >= 14 else None
        elif kind == 7:
            address = p[4:10] if len(p) >= 10 and (p[2] & 63) >= 7 and p[3] & 1 else None
        elif kind in (0, 1, 2, 4, 6):
            address = p[2:8] if len(p) >= 8 else None
        else:
            address = None
        return ":".join(f"{b:02x}" for b in reversed(address)) if address else None

    @property
    def is_advertisement(self) -> bool:
        # Requests from a scanner name the advertiser but are transmitted by
        # someone else. Never attribute their direction to that advertiser.
        return self.advertiser is not None and self.prefix[0] & 15 in (0, 1, 2, 4, 6, 7)

    @property
    def address_type(self) -> str:
        """Type of the advertiser address, including RxAdd in scanner requests."""
        mask = 128 if self.prefix and self.prefix[0] & 15 in (3, 5) else 64
        return "random" if self.prefix and self.prefix[0] & mask else "public"

    @property
    def name(self) -> str:
        if not self.is_advertisement or self.prefix[0] & 15 not in (0, 2, 4, 6):
            return ""
        data = self.prefix[8 : min(len(self.prefix), 2 + self.prefix[1])]
        offset = 0
        while offset < len(data):
            size = data[offset]
            if not size or offset + size + 1 > len(data):
                break
            if size >= 2 and data[offset + 1] in (8, 9):
                return data[offset + 2 : offset + size + 1].decode("utf-8", errors="replace")
            offset += size + 1
        return ""
