"""Exercise Python host decoding with independent GFSK fixtures."""

import struct
import numpy as np

from pathlib import Path
import sys

# Exercise SDK packet records with the same RF fixtures as the shared decoder.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "external/espargos-packet-decoders/tests"))
from ble_waveforms import interop_cases
from espargos.ble.packet import BLEPacket
from espargos import BLECluster, SensorMessage, EspargosOne


def test_host_decoder_interoperability():
    for case in interop_cases():
        raw, phy, divider = case["raw"], case["phy"], case["divider"]
        raw = np.pad(raw, (0, -len(raw) % 8))
        h = [0x36514C42, 1, 0, 0, 0, 0, 100000, 0, 1, 2, 37 | 2 << 8 | 40 << 16, 3, 15, divider, len(raw), len(raw), 1, 0]
        data = struct.pack("<18I", *h) + struct.pack("<Ii3I4B32s4x", 32000000 // divider, 2000000, 0, 0, 16, phy, 0, 2, 0, b"") + raw.tobytes()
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
            cluster = BLECluster("test", 0, packet, [EspargosOne()])
            for antenna in range(8):
                cluster.add_message(0, SensorMessage(antenna << 29 | 1, antenna, BLEPacket(data)))
            assert cluster.complete
            if packet.coding:
                # A coded packet is captured by the LE 1M receiver, so a reference measured there covers it.
                from types import SimpleNamespace
                from espargos.ble.calibration import state_of

                reference = SimpleNamespace(channel=packet.channel, phy=phy, clock_epoch=packet.clock_epoch, receiver_epoch=packet.receiver_epoch, generation=packet.generation, settings=packet.settings)
                cluster._hosts = ("test",)
                states = cluster.states
                assert len(states) == 8
                assert all(state == state_of(sensor.host, sensor.index, reference) for sensor, state in states.items())
