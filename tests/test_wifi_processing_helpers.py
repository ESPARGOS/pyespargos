import numpy as np

from espargos.delivery.backlog import BacklogField, SensorBacklog
from espargos.wifi import processing
from espargos.wifi.native import cluster as csi_cluster
from espargos.wifi.native.cluster import CSICluster


def test_primary_channel_extracted_from_ht40_lies_on_the_20_mhz_grid():
    for primary, secondary, relative in ((6, 10, 1), (10, 6, -1)):
        bonded = processing.get_frequencies_ht40(primary, secondary).astype(complex)
        valid = slice(2, None) if relative > 0 else slice(None, -2)
        np.testing.assert_array_equal(processing.extract_ht20_subcarriers_from_ht40(bonded, relative).real[valid], processing.get_frequencies_ht20(primary)[valid])
        np.testing.assert_array_equal(processing.extract_lltf_subcarriers_from_ht40(bonded, relative).real, processing.get_frequencies_lltf(primary))


def test_bonded_center_frequency_is_ten_megahertz_from_the_primary():
    assert processing.get_center_frequency(10, 14) == 2467e6
    assert processing.get_center_frequency(6, 2) == 2427e6
    assert processing.get_center_frequency(14) == 2484e6


def test_sampling_delay_keeps_the_phase_of_the_absolute_timestamp():
    cluster = CSICluster.__new__(CSICluster)
    cluster._shape = (1, 2, 4)
    period_ns = 3200

    class Control:
        def __init__(self, raw):
            self.rxstart_time_cyc = raw

    class Packet:
        def __init__(self, us, cycles):
            self.global_timestamp_us, self.rx_ctrl = us, cycles

    packets = {(0, 0, 0): Packet(5, 3), (0, 1, 2): Packet(10**13 + 7, 55)}
    cluster._foreach_complete_sensor = lambda visit: [visit(*position, packet) for position, packet in packets.items()]
    original = csi_cluster.csi_packet.WiFiPacketRxControlV3
    csi_cluster.csi_packet.WiFiPacketRxControlV3 = Control
    try:
        delay = cluster._sampling_delay(period_ns)
    finally:
        csi_cluster.csi_packet.WiFiPacketRxControlV3 = original
    for position, packet in packets.items():
        exact_half_ns = packet.global_timestamp_us * 2000 - 41_600 + packet.rx_ctrl * 25
        assert round(delay[position] * 2e9) == exact_half_ns % (2 * period_ns)
        assert 0 <= delay[position] < period_ns / 1e9
    assert np.isnan(delay[0, 0, 1])


def test_valid_rows_are_counted_for_fields_without_nan():
    class Backlog(SensorBacklog):
        FIELD_SPECS = {"packets": BacklogField((), object, per_sensor=False, fill_value=None), "gain": BacklogField((), np.uint8, per_sensor=False, fill_value=0xFF)}

    backlog = Backlog.__new__(Backlog)
    backlog._field_specs = Backlog.FIELD_SPECS
    data = {"packets": np.array([None, "a", "b"], dtype=object), "gain": np.array([0xFF, 3, 0xFF], dtype=np.uint8)}
    backlog.get = lambda key: data[key]
    assert backlog.count_valid_datapoints("packets") == 2
    assert backlog.count_valid_datapoints("gain") == 1
