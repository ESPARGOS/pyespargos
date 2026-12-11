from types import SimpleNamespace

import numpy as np

from espargos.hardware import gain_phase_calibration
from espargos.iq.rx.cluster import IQCluster
from espargos.iq.rx.packet import RX_GAIN_TABLE_ENTRIES, IQChunkPacket


class Revision:
    @staticmethod
    def sensor_index_to_row_col(antid):
        return divmod(antid, 4)


def payload(rng, gains, path="wifi"):
    words = rng.integers(0, 1 << 20, 256, dtype=np.uint32) | (np.asarray(gains, np.uint32) << 20) | (rng.integers(0, 16, 256, dtype=np.uint32) << 28)
    packet = SimpleNamespace(samples=words, capture_path=path, chunk_counter=0, config_generation=1, sync_info=0x10001)
    packet.decode_iq = lambda: IQChunkPacket.decode_iq(packet)
    packet.sample_rx_gain = lambda: IQChunkPacket.sample_rx_gain(packet)
    return packet


def expected(packet, compensate):
    iq = packet.decode_iq()
    peak = max(np.abs(iq.real).max(), np.abs(iq.imag).max())
    gains = packet.sample_rx_gain()
    if compensate and packet.capture_path == "wifi" and gains.max() < RX_GAIN_TABLE_ENTRIES:
        iq = gain_phase_calibration.apply(iq, gains)
    return iq, peak, gains


def test_reports_decoded_together_match_reports_decoded_alone():
    rng = np.random.default_rng(1)
    shadow = np.full(256, 40)
    shadow[10:14] = 79  # stamps of the DC-offset servo's shadow slot
    cases = [
        np.full(256, 40),
        np.full(256, 12),
        rng.choice([5, 20, 45, 60], 256),
        shadow,
        np.full(256, 79),
        np.full(256, 40),
        rng.integers(0, RX_GAIN_TABLE_ENTRIES, 256),
        np.full(256, 60),
    ]
    for compensate in (False, True):
        for split in (8, 3):
            packets = [payload(rng, gains, "bluetooth" if antenna == 5 else "wifi") for antenna, gains in enumerate(cases)]
            cluster = IQCluster(0, [Revision()], gain_phase_compensation=compensate)
            for antenna, packet in enumerate(packets):
                cluster.add_message(0, SimpleNamespace(sensor_index=antenna, payload=packet))
                if antenna + 1 == split:
                    cluster.iq  # A reader between reports decodes what has arrived.
            for antenna, packet in enumerate(packets):
                iq, peak, gains = expected(packet, compensate)
                position = divmod(antenna, 4)
                np.testing.assert_array_equal(cluster.iq[0][position], iq)
                np.testing.assert_array_equal(cluster.sample_rx_gain[0][position], gains)
                assert cluster.adc_peak[0][position] == peak


def test_snapshot_keeps_reports_that_arrive_later_out():
    rng = np.random.default_rng(2)
    cluster = IQCluster(0, [Revision()])
    cluster.add_message(0, SimpleNamespace(sensor_index=0, payload=payload(rng, np.full(256, 40))))
    early = cluster.snapshot(None, np.ones(cluster.shape, bool))
    cluster.add_message(0, SimpleNamespace(sensor_index=1, payload=payload(rng, np.full(256, 40))))
    assert np.isfinite(cluster.iq[0, 0, :2]).all()
    assert np.isfinite(early.iq[0, 0, 0]).all() and np.isnan(early.iq[0, 0, 1]).all()


def test_repeated_report_is_recognised_before_and_after_decoding():
    rng = np.random.default_rng(3)
    packet = payload(rng, np.full(256, 40))
    cluster = IQCluster(0, [Revision()], gain_phase_compensation=True)
    message = SimpleNamespace(sensor_index=0, payload=packet)
    assert cluster.add_message(0, message)
    assert not cluster.add_message(0, message)
    cluster.iq
    assert not cluster.add_message(0, message)
