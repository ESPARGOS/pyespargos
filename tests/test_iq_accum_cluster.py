from types import SimpleNamespace
from clock_group_helpers import iq_receiver

import numpy as np

from espargos.iq.rx.accum_cluster import IQAccumCluster
from espargos.iq.rx.cluster import IQCluster


class _Revision:
    @staticmethod
    def sensor_index_to_row_col(sensor_index):
        return divmod(sensor_index, 4)


def _packet(lane, sensor_index=0, count=7, coverage_hash=None):
    value = 10 * sensor_index + lane
    if coverage_hash is None:
        coverage_hash = 1000 + lane
    return SimpleNamespace(
        fire_time_ns=1000000,
        sync_info=(1 << 16) | 1,
        window_index=9,
        source_chunk_start=4096,
        source_chunk_end=4224,
        vector_chunks=2,
        vector_chunk_index=lane,
        nominal_chunks=64,
        accumulated_chunks=count,
        coverage_hash=coverage_hash,
        deadline_aborts=0,
        adc_decimation=1,
        sample_rate_hz=80_000_000,
        center_freq_hz=2_437_000_000,
        rx_gain=60,
        gain_mode=1,
        config_generation=5,
        flags=1,
        decode_iq=lambda: np.full(256, value + 1j * value, dtype=np.complex64),
        sample_rx_gain=lambda: np.full(256, 60, dtype=np.uint8),
    )


def _message(sensor_index, packet):
    return SimpleNamespace(sensor_index=sensor_index, payload=packet)


def test_cluster_orders_sections_and_tracks_sensor_completion():
    cluster = IQAccumCluster(_packet(0), [_Revision()])
    cluster.add_message(0, _message(0, _packet(1)))
    assert not cluster.completion[0, 0, 0]
    cluster.add_message(0, _message(0, _packet(0)))
    assert cluster.completion[0, 0, 0]
    np.testing.assert_array_equal(cluster.iq[0, 0, 0, :256], 0)
    np.testing.assert_array_equal(cluster.iq[0, 0, 0, 256:], 1 + 1j)


def test_complete_cluster_requires_identical_coverage_across_sensors():
    cluster = IQAccumCluster(_packet(0), [_Revision()])
    for sensor_index in range(8):
        for lane in range(2):
            packet = _packet(lane, sensor_index)
            if sensor_index == 7 and lane == 1:
                packet.coverage_hash += 1
            cluster.add_message(0, _message(sensor_index, packet))
    assert cluster.complete
    assert not cluster.coverage_consistent


def test_matching_empty_sections_do_not_produce_a_usable_average():
    cluster = IQAccumCluster(_packet(0), [_Revision()])
    for sensor_index in range(8):
        for lane in range(2):
            cluster.add_message(0, _message(sensor_index, _packet(lane, sensor_index, count=0)))
    assert cluster.complete
    assert not cluster.coverage_consistent
    assert not cluster.input_coverage.any()


def test_raw_and_accumulation_callbacks_do_not_block_each_other():
    pool = iq_receiver()
    pool._expected = np.ones((1, 2, 4), dtype=bool)
    seen = []
    pool.measurements["interval"].subscribe(on_first=lambda cluster: seen.append(("raw", cluster)), accept_when=lambda c: c.expected_sensors_present)
    pool.measurements["accumulate"].subscribe(on_first=lambda cluster: seen.append(("accum", cluster)), accept_when=lambda c: c.coverage_consistent)

    raw = IQCluster(1, [_Revision()], gain_phase_compensation=False)
    raw.clock_group = pool._board_clocks[0]
    raw._completion[:] = True
    pool._try_callbacks(raw)

    accum = IQAccumCluster(_packet(0), [_Revision()])
    accum.clock_group = pool._board_clocks[0]
    accum._completion[:] = True
    accum._counts[:] = 7
    accum._coverage_hashes[:] = np.asarray([1000, 1001], dtype=np.uint32)
    pool._try_callbacks(accum)
    assert [kind for kind, _cluster in seen] == ["raw", "accum"]


def test_accumulation_callback_accepts_only_the_configured_receivers():
    receiver = iq_receiver()
    receiver._expected = np.ones((1, 2, 4), dtype=bool)
    receiver._expected[0, 0, 3] = False
    receiver._expected[0, 1, 0] = False
    seen = []
    receiver.measurements["accumulate"].subscribe(on_first=seen.append, accept_when=lambda c: c.coverage_consistent)
    cluster = IQAccumCluster(_packet(0), [_Revision()])
    cluster.clock_group = receiver._board_clocks[0]
    for antid in (0, 1, 2, 5, 6, 7):
        for lane in range(2):
            cluster.add_message(0, _message(antid, _packet(lane, antid)))
    assert not cluster.complete
    assert receiver._on_cluster_updated("accumulations", 1, cluster)
    assert [c.id for c in seen] == [cluster.id]


def test_mixed_accumulation_rejects_mismatched_coverage():
    receiver = iq_receiver()
    receiver._expected = np.zeros((1, 2, 4), dtype=bool)
    receiver._expected[0, 0, :2] = True
    seen = []
    receiver.measurements["accumulate"].subscribe(on_first=seen.append, accept_when=lambda c: c.coverage_consistent)
    cluster = IQAccumCluster(_packet(0), [_Revision()])
    cluster.clock_group = receiver._board_clocks[0]
    for antid in (0, 1):
        for lane in range(2):
            cluster.add_message(0, _message(antid, _packet(lane, antid, coverage_hash=antid)))
    receiver._try_callbacks(cluster)
    assert not seen


def test_combined_accumulation_accepts_controller_local_generations():
    cluster = IQAccumCluster(_packet(0), [_Revision(), _Revision()])
    for board in range(2):
        for antenna in range(8):
            for lane in range(2):
                packet = _packet(lane, antenna)
                packet.config_generation = 5 + board * 17
                cluster.add_message(board, _message(antenna, packet))
    assert cluster.complete
    assert cluster.coverage_consistent
    np.testing.assert_array_equal(cluster.config_generation[0], 5)
    np.testing.assert_array_equal(cluster.config_generation[1], 22)


def test_accumulation_replaces_old_generation_without_mixing_sections():
    cluster = IQAccumCluster(_packet(0), [_Revision(), _Revision()])
    for board in range(2):
        for lane in range(2):
            cluster.add_message(board, _message(0, _packet(lane)))
    packet = _packet(1)
    packet.config_generation += 1
    assert cluster.add_message(0, _message(0, packet))
    assert not cluster.completion[0, 0, 0]
    assert cluster.completion[1, 0, 0]
    assert np.isnan(cluster.iq_sections[0, 0, 0, 0]).all()
    assert not cluster.add_message(0, _message(0, _packet(0)))
    packet = _packet(0)
    packet.config_generation += 1
    assert cluster.add_message(0, _message(0, packet))
    assert cluster.completion[0, 0, 0]
    assert cluster.config_generation[0, 0, 0] == 6


def test_accumulation_generation_wrap():
    cluster = IQAccumCluster(_packet(0), [_Revision()])
    packet = _packet(0)
    packet.config_generation = 0xFFFFFFFF
    cluster.add_message(0, _message(0, packet))
    newer = _packet(0)
    newer.config_generation = 1
    assert cluster.add_message(0, _message(0, newer))
    assert not cluster.add_message(0, _message(1, packet))
    assert cluster.config_generation[0, 0, 0] == 1


def test_accumulation_key_is_shared_across_controller_generations():
    receiver = iq_receiver(2)
    from espargos.iq.rx.packet import IQAccumPacket

    first, second = IQAccumPacket.__new__(IQAccumPacket), IQAccumPacket.__new__(IQAccumPacket)
    first.__dict__.update(vars(_packet(0)))
    second.__dict__.update(vars(_packet(0)))
    second.config_generation += 10
    assert receiver._get_cluster_key(0, _message(0, first)) == receiver._get_cluster_key(1, _message(0, second))
    second.sync_info += 1
    assert receiver._get_cluster_key(0, _message(0, first)) != receiver._get_cluster_key(1, _message(0, second))
    second.sync_info = first.sync_info
    second.source_chunk_start += 64
    assert receiver._get_cluster_key(0, _message(0, first)) != receiver._get_cluster_key(1, _message(0, second))


def test_mixed_raw_cluster_is_released_after_all_receivers_arrive():
    receiver = iq_receiver()
    receiver._expected = np.zeros((1, 2, 4), dtype=bool)
    receiver._expected[0, 0, :2] = True
    seen = []
    receiver.measurements["interval"].subscribe(on_first=seen.append, accept_when=lambda c: c.expected_sensors_present)
    cluster = IQCluster(1, [_Revision()], gain_phase_compensation=False)
    cluster.clock_group = receiver._board_clocks[0]
    cluster._completion[0, 0, 0] = True
    assert not receiver._on_cluster_updated("chunks", 1, cluster)
    assert not seen
    cluster._completion[0, 0, 1] = True
    assert not cluster.complete
    assert receiver._on_cluster_updated("chunks", 1, cluster)
    assert [c.id for c in seen] == [cluster.id]


def test_accumulated_peak_precedes_phase_correction_and_resets_with_generation():
    packet = _packet(0)
    packet.decode_iq = lambda: np.full(256, 400 + 400j, dtype=np.complex64)
    cluster = IQAccumCluster(packet, [_Revision()], gain_phase_compensation=True)
    cluster.add_message(0, _message(0, packet))
    assert cluster.adc_peak[0, 0, 0, 0] == 400
    # Discard old peak readings when the board starts a new generation.
    newer = _packet(1)
    newer.config_generation += 1
    cluster.add_message(0, _message(0, newer))
    assert np.isnan(cluster.adc_peak[0, 0, 0, 0])
    assert cluster.adc_peak[0, 0, 0, 1] == 1


def test_bluetooth_accumulation_keeps_measured_phase():
    packet = _packet(1)
    packet.adc_decimation = 0
    cluster = IQAccumCluster(packet, [_Revision()], gain_phase_compensation=True)
    cluster.add_message(0, _message(0, packet))
    np.testing.assert_array_equal(cluster.iq_sections[0, 0, 0, 1], packet.decode_iq())


def test_batched_profile_reports_input_coverage_even_with_missing_sections():
    packet = _packet(0, count=12)
    packet.flags = 1 << 9
    cluster = IQAccumCluster(packet, [_Revision()])
    cluster.add_message(0, _message(0, packet))
    assert cluster.is_batched
    assert cluster.input_coverage[0, 0, 0] == 12 / 128
    assert cluster.input_coverage[0, 0, 1] == 0


def test_mode_subscriptions_follow_reports_and_keep_previews_separate():
    from espargos.iq.rx.stream import IQStreamCluster, IQStreamPacket
    from test_iq_rx_stream import record

    receiver = iq_receiver()
    all_reports, by_mode, preview = [], {}, []
    try:
        receiver.measurements.subscribe(all_reports.append)
        for mode in ("interval", "signal", "accumulate", "batched_accumulate", "downsample"):
            by_mode[mode] = []
            receiver.measurements[mode].subscribe(by_mode[mode].append)
        receiver.measurements["signal"].chunks.subscribe(preview.append)
        interval = IQCluster(1, [_Revision()])
        signal = IQCluster(2, [_Revision()])
        signal.signal_board_index = 0
        average = IQAccumCluster(_packet(0), [_Revision()])
        batch = IQAccumCluster(_packet(0), [_Revision()])
        batch.is_batched = True
        stream = IQStreamCluster(IQStreamPacket(record()), [_Revision()])
        for cluster in (interval, batch, signal, stream, average):
            cluster.clock_group = receiver._board_clocks[0]
            receiver._try_callbacks(cluster, final=True)
        assert [c.trigger_mode for c in all_reports] == ["interval", "batched_accumulate", "downsample", "accumulate"]
        assert [c.id for c in preview] == [signal.id]
        assert not by_mode["signal"]
        for c in all_reports:
            assert by_mode[c.trigger_mode] == [c]
    finally:
        receiver._close()


def test_late_bank_is_unusable_even_when_all_counts_and_hashes_match():
    from espargos.iq.rx.packet import IQ_ACCUM_FLAG_DEADLINE_ABORT

    cluster = IQAccumCluster(_packet(0), [_Revision()])
    for sensor_index in range(8):
        for lane in range(2):
            packet = _packet(lane, sensor_index, count=64)
            packet.flags = IQ_ACCUM_FLAG_DEADLINE_ABORT if sensor_index == 3 else 0
            cluster.add_message(0, _message(sensor_index, packet))
    assert cluster.complete
    assert not cluster.coverage_consistent
