import struct
import zlib

import numpy as np
import pytest

from espargos.iq.rx.packet import IQAccumPacket


def make_packet(count=4, flags=0, dtype="<i4", window=4096, nominal=None):
    i_sum = np.arange(256, dtype=np.int32) * count
    q_sum = -np.arange(256, dtype=np.int32) * count
    interleaved = np.column_stack((i_sum, q_sum)).astype(dtype).tobytes()
    words = [
        7,  # sequence
        9,  # window index
        4096,
        4096 + window,
        2,  # vector chunks
        1,  # vector section
        nominal if nominal is not None else (64 if dtype == "<i2" else 2048),
        count,
        0x12345678,
        1,
        80_000_000,
        2_437_000_000,
        60,
        1,
        11,
        flags,
        3,
        2,
        0x89ABCDEF,
        0x01234567,
        0x00010001,
    ]
    header = b"IQA1" + struct.pack("<21I", *words)
    return header + interleaved + struct.pack("<I", zlib.crc32(header if flags & 4 else header + interleaved))


def test_accumulation_packet_decodes_exact_sums_and_normalized_iq():
    packet = IQAccumPacket(make_packet(count=4, flags=3))
    assert packet.vector_chunks == 2
    assert packet.vector_chunk_index == 1
    assert packet.accumulated_chunks == 4
    assert packet.is_partial
    assert packet.deadline_aborted
    np.testing.assert_array_equal(packet.i_sum, np.arange(256, dtype=np.int32) * 4)
    np.testing.assert_array_equal(packet.q_sum, -np.arange(256, dtype=np.int32) * 4)
    expected = np.arange(256, dtype=np.float32) * (1 + 1j)
    np.testing.assert_allclose(packet.decode_iq(), expected)


def test_sensor_reports_alternating_signs():
    assert IQAccumPacket(make_packet(flags=1 << 11)).is_alternating
    assert not IQAccumPacket(make_packet()).is_alternating


def test_two_chunk_vectors_in_thirteen_five_chunk_periods():
    assert IQAccumPacket(make_packet(window=65, nominal=13)).nominal_chunks == 13
    with pytest.raises(ValueError, match="nominal"):
        IQAccumPacket(make_packet(window=65, nominal=33))


def test_accumulation_packet_rejects_corrupt_crc():
    data = bytearray(make_packet())
    data[100] ^= 1
    with pytest.raises(ValueError, match="CRC"):
        IQAccumPacket(data)


@pytest.mark.parametrize("dtype, flags", [("<i2", 0x304), ("<i4", 4)])
def test_checksum_can_cover_only_the_header(dtype, flags):
    data = bytearray(make_packet(flags=flags, dtype=dtype))
    data[-4 - 512 * np.dtype(dtype).itemsize] ^= 1  # first sample
    assert IQAccumPacket(data).i_sum[0] == 1
    data[8] ^= 1  # window index
    with pytest.raises(ValueError, match="CRC"):
        IQAccumPacket(data)


@pytest.mark.parametrize("dtype, flags", [("<i2", 0x300), ("<i4", 0x200)])
def test_batched_profiles(dtype, flags):
    data = make_packet(flags=flags, dtype=dtype)
    packet = IQAccumPacket(data)
    assert packet.is_batched
    np.testing.assert_array_equal(packet.decode_iq(), np.arange(256) * (1 + 1j))
    with pytest.raises(ValueError, match="too short"):
        IQAccumPacket(data[:-1])
    corrupt = bytearray(data)
    corrupt[-5] ^= 1
    with pytest.raises(ValueError, match="CRC"):
        IQAccumPacket(corrupt)


def test_rounded_sums_are_scaled_back():
    packet = IQAccumPacket(make_packet(count=2, flags=0x300 | 1 << 11 | 3 << 12, dtype="<i2", window=8192, nominal=512))
    assert packet.is_batched and packet.is_alternating
    np.testing.assert_array_equal(packet.i_sum, np.arange(256) * 16)
    np.testing.assert_array_equal(packet.q_sum, np.arange(256) * -16)
