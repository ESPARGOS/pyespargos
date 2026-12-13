"""Decode the signed 10-bit I and Q components shared by ESPARGOS sample formats."""

import numpy as np


def unpack_words(data, offset, packed):
    if not packed:
        return np.frombuffer(data, "<u4", offset=offset)
    # Two 20-bit words share five little-endian bytes. Read overlapping
    # 32-bit views so neither word needs to be assembled byte by byte.
    pairs = np.frombuffer(data, np.uint8, offset=offset).reshape(-1, 5)
    raw = np.empty(2 * len(pairs), np.uint32)
    raw[::2] = pairs[:, :4].view("<u4")[:, 0] & 0xFFFFF
    raw[1::2] = pairs[:, 1:].view("<u4")[:, 0] >> 12
    return raw


def complex_samples(raw, *, conjugate=False, dtype=np.complex64):
    words = np.asarray(raw, dtype=np.uint32)
    samples = np.empty(words.shape, dtype=dtype)
    # Move each ten-bit sign bit to bit 31, then shift back with sign
    # extension. This also discards gain and AGC flags above bit 19.
    samples.real = (words << 22).view(np.int32) >> 22
    q = (words << 12).view(np.int32) >> 22
    samples.imag = -q if conjugate else q
    return samples
