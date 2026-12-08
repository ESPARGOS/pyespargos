"""Exercise Python host decoding with independent GFSK fixtures."""

import struct
import numpy as np

from pathlib import Path
import sys

# Exercise SDK packet records with the same RF fixtures as the shared decoder.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "external/espargos-packet-decoders/tests"))
from ble_waveforms import waveform, coded_waveform
from espargos.ble.packet import BLEPacket
from espargos import BLECluster, SensorMessage, BoardRevisionDensiflorus


def interop_cases():
    """Valid/invalid advertisements and unknown-address packets across rates."""
    for phy in (0, 1):
        for divider in ((1, 2, 4, 8) if phy == 0 else (1, 2, 4)):
            for address in (0x8E89BED6, 0x12345678):
                for corrupt in (False, True) if address == 0x8E89BED6 else (False,):
                    for cfo, dc in ((-100_000, 0), (0, 180 + 70j), (100_000, 0)):
                        z, pdu = waveform(address, phy=phy, divider=divider, corrupt=corrupt, cfo=cfo, noise=0.04)
                        z = np.pad(z + dc, (0, -len(z) % 8))
                        raw = ((z.real.astype(np.int32) & 1023) | ((z.imag.astype(np.int32) & 1023) << 10)).astype("<u4")
                        yield dict(raw=raw, pdu=pdu, address=address, phy=phy, divider=divider, valid=not corrupt)

    # Long data PDUs, truncation and noise also exercise parser rejection paths.
    for phy, divider in ((0, 8), (1, 4)):
        for length in (0, 1, 27, 251, 255):
            z, pdu = waveform(0x12345678, phy=phy, divider=divider, length=length)
            raw = ((z.real.astype(np.int32) & 1023) | ((z.imag.astype(np.int32) & 1023) << 10)).astype("<u4")
            yield dict(raw=raw, pdu=pdu, address=0x12345678, phy=phy, divider=divider, valid=True)
        z, _ = waveform(0x8E89BED6, phy=phy, divider=divider)
        raw = ((z.real.astype(np.int32) & 1023) | ((z.imag.astype(np.int32) & 1023) << 10)).astype("<u4")
        yield dict(raw=raw[:300], pdu=b"", address=0, phy=phy, divider=divider, valid=False)
        rng = np.random.default_rng(72)
        for _ in range(30):
            raw = ((rng.normal(0, 50, 16384).astype(np.int32) & 1023) | ((rng.normal(0, 50, 16384).astype(np.int32) & 1023) << 10)).astype("<u4")
            yield dict(raw=raw, pdu=b"", address=0, phy=phy, divider=divider, valid=False)
    for coding in (2, 8):
        for divider in (4, 8):
            for cfo in (-100000, 0, 100000):
                for corrupt in (False, True):
                    z, pdu = coded_waveform(coding=coding, divider=divider, cfo=cfo, noise=0.04, corrupt=corrupt)
                    z = np.pad(z, (0, -len(z) % 8))
                    if len(z) > 16384:
                        continue
                    raw = ((z.real.astype(np.int32) & 1023) | ((z.imag.astype(np.int32) & 1023) << 10)).astype("<u4")
                    yield dict(raw=raw, pdu=pdu, address=0x8E89BED6, phy=0, divider=divider, valid=not corrupt, coding=coding)
                    yield dict(raw=raw[: len(raw) // 2], pdu=b"", address=0, phy=0, divider=divider, valid=False, coding=coding)


def test_host_decoder_interoperability():
    for case in interop_cases():
        raw, phy, divider = case["raw"], case["phy"], case["divider"]
        raw = np.pad(raw, (0, -len(raw) % 8))
        h = [0x35514C42, 1, 0, 0, 0, 0, 100000, 0, 1, 2, 37 | 2 << 8 | 40 << 16, 3, 15, divider, len(raw), len(raw), 1, 0]
        data = struct.pack("<18I", *h) + struct.pack("<Ii3I4B32s", 32000000 // divider, 2000000, 0, 0, 16, phy, 0, 2, 0, b"") + raw.tobytes()
        packet = BLEPacket(data)
        assert packet.qualified == case["valid"], case
        assert packet.host_decoded == case["valid"]
        assert packet.raw_capture
        assert bytes(packet) == data
        if case["valid"]:
            assert packet.coding == case.get("coding", 0)
            assert packet.capture_phy == phy
            assert packet.phy == (2 if packet.coding else phy)
            assert packet.access_address == case["address"] and packet.prefix == case["pdu"][:32]
            assert packet.crc_valid == (case["address"] == 0x8E89BED6)
            cluster = BLECluster("test", 0, packet, [BoardRevisionDensiflorus()])
            for antenna in range(8):
                cluster.add_message(0, SensorMessage(antenna << 29 | 1, antenna, BLEPacket(data)))
            assert cluster.complete
            if packet.coding:
                from espargos.ble.calibration import BLECalibration

                calibration = BLECalibration(None, 0, packet.generation, packet.settings, phy, {a: (packet.clock_epoch, packet.receiver_epoch) for a in range(8)})
                assert calibration.matches(cluster)
