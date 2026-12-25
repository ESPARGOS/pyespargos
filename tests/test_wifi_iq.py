"""Exercise the packet-IQ wire adapter and CSI backlog with a recorded WiFi waveform."""

from clock_group_helpers import connected_pool
import struct
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from espargos import CSIBacklog, source_mac_matches, SensorMessage, WiFiIQPacket, WiFiIQReceiver
from espargos.revisions import EspargosOne
from espargos.wifi.iq import gain_normalized_csi

FIXTURE = Path(__file__).resolve().parents[1] / "external/espargos-packet-decoders/tests/fixtures/wifi_ofdm_native.npz"
MAC = bytes.fromhex("024553504951")


def test_gain_normalization_preserves_phase_and_spatial_stream_ratios():
    # One common gain per receiver applies to both streams and every tone.
    streams = np.array([[1j, 2], [-3j, 4j]], dtype=np.complex64)
    raw = np.stack([streams, 10 * streams, streams])
    normalized = gain_normalized_csi(raw, [20, 40, np.nan])
    np.testing.assert_allclose(normalized[:2], [streams, streams])
    assert np.isnan(normalized[2]).all()


def record(kind, time_us=10000, *, missing=0, ticks=None):
    with np.load(FIXTURE) as fixture:
        words = fixture["native_ofdm_6"] if kind != b"WFM1" else np.array([], np.uint32)
    header = bytearray(160 if kind.startswith(b"WFN") else 136)
    header[:4] = kind
    struct.pack_into("<QQQ", header, 8, 8000, time_us, time_us)
    struct.pack_into("<I", header, 44, 2)
    if ticks is not None:
        struct.pack_into("<IQ", header, 44, 2 | (1 << 9), ticks)
    struct.pack_into("<II", header, 56, len(words), len(words))
    candidate = kind.startswith(b"WFC")
    evidence = 1 << 18 if candidate else (1 << 18) | 15
    struct.pack_into("<III", header, 72, 20000000, 2432000000, evidence)
    struct.pack_into("<6H", header, 84, 65535 if candidate else 194, 0, 1200, 2048, 68, 32)
    header[96] = 255 if candidate else 0
    header[98] = 2
    if not candidate:
        header[104:110] = MAC
        header[110] = 24
        header[112] = 8
    if len(words):
        struct.pack_into("<Q", header, len(header) - 24, missing)
        header[-16] = 30
    return bytes(header) + words.astype("<u4").tobytes()


@pytest.mark.parametrize("split", ["native", "metadata first", "waveform first"])
def test_csi_backlog_from_two_receivers(split):
    board = SimpleNamespace(host="board", revision=EspargosOne(), wifi_iq=Mock(), subscribe=Mock(), unsubscribe=Mock())
    receiver = WiFiIQReceiver(connected_pool([board]))
    expected = receiver._expected[0]
    expected[:] = False
    for antenna in (0, 7):
        expected[board.revision.sensor_index_to_row_col(antenna)] = True
    backlog = CSIBacklog(receiver.measurements, delivery="first", accept_when=lambda c: c.expected_sensors_present, fields=["lltf", "mac", "rf_switch_state", "timestamp"], apply_calibration=False)
    backlog.add_filter(source_mac_matches(MAC.hex()))
    for antenna in (0, 7):
        tags = [b"WFN2"] if split == "native" else [b"WFM1", b"WFC2"]
        if split == "waveform first":
            tags.reverse()
        for tag in tags:
            p = WiFiIQPacket(record(tag, 10000 + antenna * 5, ticks=None if tag == b"WFC2" else (1 << 39) + antenna))
            p.rf_switch = 2 if antenna == 0 else 3
            receiver._input_queue.put_nowait((0, SensorMessage(1, antenna, p)))
    receiver._run(0)
    channels, mac, feeds = backlog.get_multiple(["lltf", "mac", "rf_switch_state"])
    for antenna, route in ((0, 2), (7, 3)):
        row, col = board.revision.sensor_index_to_row_col(antenna)
        assert feeds[0, 0, row, col] == route
        assert backlog.get_latest("timestamp")[0, row, col] == (((1 << 39) + antenna) * 12.5 - 20800) / 1e9
    assert channels.shape == (1, 1, 2, 4, 53)
    assert mac.tobytes() == MAC
    assert np.isfinite(channels[0, 0, expected]).all()
    assert np.isnan(channels[0, 0, ~expected]).all()
    np.testing.assert_allclose(*channels[0, 0, expected])


def test_late_rx_timestamp_updates_only_the_matching_capture():
    board = SimpleNamespace(host="board", revision=EspargosOne(), wifi_iq=Mock(), subscribe=Mock(), unsubscribe=Mock())
    receiver = WiFiIQReceiver(connected_pool([board]))

    def deliver(ticks=None, end=10000):
        packet = WiFiIQPacket(record(b"WFN2", end, ticks=ticks))
        return receiver._add_sensor_message(0, SensorMessage(1, 0, packet))

    cluster = deliver()[2]
    first = cluster.snapshot(None, receiver._expected)
    assert np.isfinite(first.capture_timestamps).sum() == 1
    assert np.isnan(first.sensor_timestamps).all()
    assert deliver(800000, end=10001) is None
    assert deliver(800001)[2] is cluster
    assert np.isnan(first.sensor_timestamps).all()
    assert np.nanmax(cluster.sensor_timestamps) == (800001 * 12.5 - 20800) / 1e9
    assert deliver(800001) is None


def test_delayed_datagram_after_reboot_and_generation_wrap():
    board = SimpleNamespace(host="board", revision=EspargosOne(), wifi_iq=Mock(), subscribe=Mock(), unsubscribe=Mock())
    receiver = WiFiIQReceiver(connected_pool([board]))

    def deliver(clock, generation, time_us):
        p = WiFiIQPacket(record(b"WFN2", time_us))
        p.clock_epoch = clock
        p.generation = generation
        return receiver._add_sensor_message(0, SensorMessage(1, 0, p))

    assert deliver(501, 0xFFFFFFFF, 10000)
    assert deliver(501, 0, 20000)
    assert deliver(501, 0xFFFFFFFF, 30000) is None
    board.wifi_iq.set_config.return_value = {"clock_epoch": 812, "generation": 1}
    receiver._apply_config(0, {"rx_gain": 35})
    assert deliver(501, 2, 40000) is None
    assert deliver(812, 1, 50000)


def _publish_reference(receiver, cluster, gain=30.0, **kwargs):
    from espargos.calibration import CalibrationGroup, SensorCorrection

    states = cluster.states
    group = CalibrationGroup(tuple(SensorCorrection(state, 0.0, 0.0) for state in states.values()), details={"rx_gain": {sensor: gain for sensor in states}}, **kwargs)
    receiver._owner.calibrations.publish(group)
    return group


def test_clock_correction_uses_the_packet_calibration_and_preserves_missing_times():
    board = SimpleNamespace(host="board", revision=EspargosOne(), wifi_iq=Mock(), subscribe=Mock(), unsubscribe=Mock())
    receiver = WiFiIQReceiver(connected_pool([board]))

    def deliver(antenna, time, ticks):
        packet = WiFiIQPacket(record(b"WFN2", time, ticks=ticks))
        return receiver._add_sensor_message(0, SensorMessage(1, antenna, packet))[2]

    for antenna in range(3):
        cluster = deliver(antenna, 10000, None)
    offsets = {sensor: sensor.index * 0.1 for sensor in cluster.states}
    _publish_reference(receiver, cluster, sample_clock_offsets_s=offsets)
    backlog = CSIBacklog(receiver.measurements, fields=["timestamp", "calibrated_timestamp"])
    for antenna, ticks in enumerate((80000000, 88000001, None)):
        packet = deliver(antenna, 20000, ticks)
    receiver._try_callbacks(packet, final=True)
    raw, aligned = backlog.get_multiple(["timestamp", "calibrated_timestamp"])
    a, b, missing = [packet.get_sensor_position(0, i) for i in range(3)]
    assert raw[0][b] - raw[0][a] == pytest.approx(0.1000000125, abs=1e-14)
    assert aligned[0][b] - aligned[0][a] == pytest.approx(12.5e-9, abs=1e-14)
    assert np.isnan(aligned[0][missing])
    assert cluster.clock_offsets is None


@pytest.mark.parametrize("changed", ["generation", "clock_epoch", "receiver_epoch"])
def test_stream_reports_invalidate_calibration(changed):
    board = SimpleNamespace(host="board", revision=EspargosOne(), wifi_iq=Mock(), subscribe=Mock(), unsubscribe=Mock())
    receiver = WiFiIQReceiver(connected_pool([board]))
    first = WiFiIQPacket(record(b"WFN2"))
    _, _, cluster = receiver._add_sensor_message(0, SensorMessage(1, 0, first))
    group = _publish_reference(receiver, cluster)
    _, _, same = receiver._add_sensor_message(0, SensorMessage(1, 0, WiFiIQPacket(record(b"WFN2", 20000))))
    assert receiver.reference_id(same) == group.reference_id
    assert receiver._owner.calibrations.covers(same.states.values())
    second = WiFiIQPacket(record(b"WFN2", 30000))
    setattr(second, changed, getattr(first, changed) + 1)
    _, _, changed_cluster = receiver._add_sensor_message(0, SensorMessage(1, 0, second))
    assert receiver.reference_id(changed_cluster) is None
    assert not receiver._owner.calibrations.covers(changed_cluster.states.values())


def _two_boards(groups=None):
    boards = [SimpleNamespace(host=host, revision=EspargosOne(), wifi_iq=Mock(), subscribe=Mock(), unsubscribe=Mock()) for host in ("first", "second")]
    return WiFiIQReceiver(connected_pool(boards, groups))


def _deliver(receiver, board_index, antenna, time_us, *, sequence=None, switch=None):
    p = WiFiIQPacket(record(b"WFN2", time_us))
    if sequence is not None:
        p.sequence_control = sequence
    if switch is not None:
        p.rf_switch = switch
    return receiver._add_sensor_message(board_index, SensorMessage(1, antenna, p))


def test_leaving_wifi_iq_forgets_only_that_boards_receiver_states():
    receiver = _two_boards()
    for b in (0, 1):
        for a in (1, 4):
            receiver._on_cluster_updated(*_deliver(receiver, b, a, 10000))
    assert len(receiver._tracked_states()) == 4
    receiver.modes_changed(0, ["wifi_iq"] * 8, ["wifi"] * 8)
    assert {(s.host, s.index) for s in receiver._tracked_states()} == {("second", 1), ("second", 4)}
    receiver._on_cluster_updated(*_deliver(receiver, 0, 1, 20000, switch=1))
    assert len(receiver._tracked_states()) == 2


def test_changing_one_board_keeps_another_boards_partial_packet():
    receiver = _two_boards()
    _, _, other = _deliver(receiver, 1, 0, 10000)
    _deliver(receiver, 0, 0, 11000, sequence=48)
    receiver.modes_changed(0, ["wifi_iq"] * 8, ["wifi"] * 8)
    assert receiver._get_cluster_cache_snapshot("packets") == [other]
    assert _deliver(receiver, 1, 1, 10000)[2] is other


def test_reference_sequence_groups_reports_despite_uart_clock_offset():
    board = SimpleNamespace(host="board", revision=EspargosOne(), wifi_iq=Mock(), subscribe=Mock(), unsubscribe=Mock())
    receiver = WiFiIQReceiver(connected_pool([board]))
    _, _, first = _deliver(receiver, 0, 0, 10000, switch=1)
    # 750 us apart is a different packet for an ordinary transmitter.
    assert _deliver(receiver, 0, 7, 10750, switch=1)[2] is not first
    receiver._clear_cluster_cache("packets")
    _, _, first = _deliver(receiver, 0, 0, 10000, switch=1)
    receiver._calibration_reference = {0: (first._contexts[0][1], first.source_mac)}
    assert _deliver(receiver, 0, 7, 10750, switch=1)[2] is first
    assert _deliver(receiver, 0, 6, 10750, sequence=48, switch=1)[2] is not first


def test_one_packet_on_two_boards_is_one_cluster():
    receiver = _two_boards()
    # The timestamp counters of the two boards are unrelated.
    offset = 36_000_000_000
    _, _, cluster = _deliver(receiver, 0, 0, 10000, sequence=16)
    assert _deliver(receiver, 1, 0, 10000 + offset, sequence=16)[2] is cluster
    assert _deliver(receiver, 1, 3, 10020 + offset, sequence=16)[2] is cluster
    assert {s.host for s in cluster.states} == {"first", "second"}
    assert cluster.completion.sum() == 3
    # Another sequence number is another packet.
    assert _deliver(receiver, 1, 0, 30000 + offset, sequence=32)[2] is not cluster


def test_packet_of_independent_arrays_uses_the_reference_of_each():
    from espargos import ClockGroup
    from espargos.calibration import CalibrationError, CalibrationGroup, SensorCorrection

    receiver = _two_boards([ClockGroup(["first"]), ClockGroup(["second"])])

    def packet(time_us, sequence):
        for board, antenna in ((0, 0), (0, 5), (1, 2)):
            cluster = _deliver(receiver, board, antenna, time_us, sequence=sequence)[2]
        return cluster

    # Every sensor gets another phase, and each array a reference of its own
    states = packet(10000, 16).states
    phases = {sensor: 0.2 * (sensor.index + 1) + (sensor.host == "second") for sensor in states}
    for host in ("first", "second"):
        members = [state for sensor, state in states.items() if sensor.host == host]
        receiver._owner.calibrations.publish(CalibrationGroup(tuple(SensorCorrection(state, phases[state.sensor], 0.0) for state in members), details={"rx_gain": {state.sensor: 30.0 for state in members}}))
    raw = CSIBacklog(receiver.measurements, fields=["lltf"], apply_calibration=False)
    backlog = CSIBacklog(receiver.measurements, fields=["lltf"])
    both = packet(20000, 32)
    receiver._try_callbacks(both, final=True)
    with np.errstate(invalid="ignore"):  # no data on the carrier in the middle
        applied = backlog.get("lltf")[0] / raw.get("lltf")[0]
    positions = {sensor: both.get_sensor_position(["first", "second"].index(sensor.host), sensor.index) for sensor in phases}
    # All sensors have the same gain, which leaves one common factor
    common = [np.nanmean(applied[position]) * np.exp(-1j * phases[sensor]) for sensor, position in positions.items()]
    np.testing.assert_allclose(common, common[0], atol=1e-4)
    assert np.isfinite(applied).any(axis=-1).sum() == len(phases) == 3
    # As one coherent measurement, the packet is still refused
    with pytest.raises(CalibrationError, match="2 separate phase references"):
        receiver.apply_calibration(both)


def test_known_counter_offset_rejects_a_repeated_sequence_number():
    receiver = _two_boards()
    offset = 36_000_000_000
    for i, time_us in enumerate((10000, 20000)):
        _, _, cluster = _deliver(receiver, 0, 0, time_us, sequence=16 * (i + 1))
        assert _deliver(receiver, 1, 0, time_us + offset, sequence=16 * (i + 1))[2] is cluster
    # Two packets agreed on the offset. The same sequence number 100 ms later is a different transmission.
    _, _, cluster = _deliver(receiver, 0, 0, 30000, sequence=48)
    assert _deliver(receiver, 1, 0, 130000 + offset, sequence=48)[2] is not cluster
    assert _deliver(receiver, 1, 1, 30040 + offset, sequence=48)[2] is cluster


def test_expected_sensors_cover_the_boards_on_the_packets_channel():
    receiver = _two_boards()
    _, _, cluster = _deliver(receiver, 0, 0, 10000)
    assert receiver._expected_for(cluster).all()
    receiver._board_frequency[1] = cluster.frame.frequency + 5000000
    expected = receiver._expected_for(cluster)
    assert expected[0].all() and not expected[1].any()


def test_window_timing_keeps_clock_groups_apart():
    from espargos.wifi.iq.receiver import _WindowTiming

    timing = _WindowTiming((4,), period=256, domains=[0, 0, 1, 1])
    timing.shifts(np.array([100, 120, 140, 150]), np.ones(4))
    # Sensors 2 and 3 share a clock with each other only: sensor 0 moving does not shift them.
    shifts = timing.shifts(np.array([110, 131, 150, 162]), np.ones(4))
    np.testing.assert_array_equal(shifts, [0, 1, 0, 2])
    assert timing.compare_packet((0, 1, 100), (2, 1, 140)) is None


def test_training_crossing_missing_chunk_is_excluded():
    assert WiFiIQPacket(record(b"WFN2", missing=1 << 7)).ofdm is None
    with pytest.raises(ValueError):
        WiFiIQPacket(record(b"WFN2")[:-1])


def test_calibrated_channel_tracks_gain_changes_and_excludes_unknown_gains():
    from espargos.calibration import CalibrationGroup, CalibrationState, Sensor, SensorCorrection
    from espargos.hardware.gain_phase_calibration import GAIN_PHASE_SHIFT_BY_GAIN_RAD
    from espargos.wifi.iq.receiver import _PhaseCorrection

    revision = EspargosOne()
    shifts = np.array(GAIN_PHASE_SHIFT_BY_GAIN_RAD)
    sensors = [Sensor("board", a) for a in range(3)]
    positions = [(0, *revision.sensor_index_to_row_col(a)) for a in range(3)]
    states = [CalibrationState(sensor, "wifi_iq", 2432e6, 20e6, 1, 1, (("generation", 4),)) for sensor in sensors]
    group = CalibrationGroup(tuple(SensorCorrection(state, float(-shifts[30]), 0.0) for state in states), details={"rx_gain": {sensor: 30.0 for sensor in sensors}})
    correction = _PhaseCorrection(group, ("board",), (revision,))
    completion = np.zeros((1, 2, 4), bool)
    rx_gain = np.full((1, 2, 4), np.nan)
    channel = np.full((1, 2, 4, 53), np.nan + 0j)
    for position, gain, shift in zip(positions, (24, 44, np.nan), shifts[[24, 44, 30]]):
        completion[position], rx_gain[position], channel[position] = True, gain, np.exp(1j * shift)
    cluster = SimpleNamespace(completion=completion, rx_gain=rx_gain)
    measured = correction.for_cluster(cluster).apply_lltf(channel)
    np.testing.assert_allclose([measured[p] for p in positions[:2]], 1, atol=1e-6)
    assert np.isnan(measured[positions[2]]).all()
    cluster.rx_gain = np.where(completion, 30.0, np.nan)
    assert correction.for_cluster(cluster) is correction


def test_fft_window_timing_between_samples():
    from espargos.wifi.iq.receiver import _WindowTiming

    tones = np.arange(-26, 27)
    for lag in (-15, -3, 0, 4, 15):
        for fraction in (-0.49, 0.49):
            channel = np.exp(2j * np.pi * tones * (lag + fraction) / 64)
            assert _WindowTiming._initial_shift(np.ones_like(channel), channel) == lag


def test_fft_window_timing_preserves_channel_delay_and_missing_antennas():
    from espargos.wifi.iq.receiver import _WindowTiming, _WINDOW_ROTATION

    timing = _WindowTiming((3,))
    # Derive counter origins from a common packet near the ring wrap. The next
    # packet starts 10 samples later and its local FFT starts differ by +1/-1.
    np.testing.assert_array_equal(timing.shifts(np.array([62, 19, 35]), np.ones(3)), 0)
    shifts = timing.shifts(np.array([8, 30, 44]), np.ones(3))
    tones = np.arange(-26, 27)
    # A new propagation delay on antenna 1 is independent of its FFT start.
    channel = np.exp(-2j * np.pi / 64 * np.outer([0, 3.25, 0.4], tones))
    measured = channel * np.exp(2j * np.pi / 64 * np.outer([0, 1, -1], tones))
    np.testing.assert_allclose(measured * _WINDOW_ROTATION[shifts], channel, atol=1e-6)

    # With the first antenna missing the common FFT origin can move, while
    # the measured transfer function between the remaining antennas stays put.
    shifts = timing.shifts(np.array([-1, 30, 44]), np.ones(3))
    aligned = measured * _WINDOW_ROTATION[shifts]
    np.testing.assert_allclose(aligned[2] / aligned[1], channel[2] / channel[1], atol=1e-6)


def test_fft_window_timing_links_disjoint_partial_packets():
    from espargos.wifi.iq.receiver import _WindowTiming

    clock = _WindowTiming((4,))
    for positions in ([10, 15, -1, -1], [-1, -1, 50, 47], [-1, 25, 33, -1]):
        clock.shifts(np.array(positions), np.ones(4))
    # Groups 0/1 and 2/3 first overlapped on antennas 1 and 2.
    np.testing.assert_array_equal(clock.shifts(np.array([61, 2, 11, 7]), np.ones(4)), [0, 0, 1, 0])


def test_estimator_uses_selected_fields_and_skips_missing_samples():
    from espargos.wifi.iq.estimator import refine_channels

    packet = WiFiIQPacket(record(b"WFN2"))
    packet.half_rate = 12
    packets = dict.fromkeys(range(3), packet)
    training = np.stack([packet.ofdm[3]] * 3)
    headers = refine_channels(packets, "headers", training)
    payload = refine_channels(packets, "payload", training)
    assert np.max(abs(headers - training)) > 1
    assert np.max(abs(payload - headers)) > 1
    packet.invalid_chunks = (1 << 64) - 1
    np.testing.assert_allclose(refine_channels(packets, "payload", training), training, rtol=1e-6)


def test_symbol_constellation_contains_measured_data_and_drops_missing_payload():
    from espargos.wifi.iq.symbols import symbol_constellation

    packet = WiFiIQPacket(record(b"WFN2"))
    packet.half_rate = 12
    points = symbol_constellation([packet])
    assert len(points["Preamble"]) == 104 and len(points["L-SIG"]) == 48
    assert points["Pilots"] and not points["HT-SIG"]
    data = np.asarray(points["Data"])
    assert data.size == 384
    error = np.sqrt(np.mean(np.minimum(abs(data - 1), abs(data + 1)) ** 2))
    assert 0.001 < error < 0.3
    first_data_chunk = (packet.ofdm[0] + 224) // 32
    packet.invalid_chunks = ((1 << 64) - 1) ^ ((1 << first_data_chunk) - 1)
    truncated = symbol_constellation([packet])
    assert truncated["Preamble"] and not truncated["Data"]


def test_barker_channel_and_symbols_from_recorded_cck_packet():
    from espargos.packet_decoders import wifi
    from espargos.wifi.iq.symbols import symbol_constellation

    with np.load(FIXTURE.with_name("wifi_cck_iq.npz")) as fixture:
        raw = fixture["native_rate7"]
    decoded = wifi(raw)
    board = SimpleNamespace(host="board", revision=EspargosOne(), wifi_iq=Mock(), subscribe=Mock(), unsubscribe=Mock())
    rx = WiFiIQReceiver(connected_pool([board]))
    backlog = CSIBacklog(rx.measurements, delivery="first", fields=["lltf", "dsss", "iq_packets"], apply_calibration=False, accept_when=lambda c: c.completion.sum() == 2)
    # Remove one SYNC symbol from the second antenna's training window and
    # rotate its entire waveform by 180 degrees. Both shifts must survive
    # association without introducing a phase slope or a polarity ambiguity.
    for antenna in (0, 1):
        p = WiFiIQPacket(record(b"WFN2"))
        p.raw = raw if not antenna else ((-raw & 1023) | ((-(raw >> 10) & 1023) << 10))
        p.phy = 1
        p.training = decoded["training_start"] + antenna * 20
        p.training_words = decoded["training_words"] - antenna * 20
        p.cfo = decoded["cfo_hz"]
        rx._input_queue.put_nowait((0, SensorMessage(0, antenna, p)))
    rx._run(0)
    assert np.isnan(backlog.get_latest("lltf")).all()
    a, b = (backlog.get_latest("dsss")[(0, *board.revision.sensor_index_to_row_col(i))] for i in (0, 1))
    assert a.shape == (35,) and np.isfinite(a).all()
    np.testing.assert_allclose(b, -a, atol=0.05 * np.max(abs(a)))
    symbols = symbol_constellation(backlog.get_latest("iq_packets"))
    assert len(symbols["Preamble"]) > 10 and len(symbols["Data"]) > 100
    assert not symbols["Pilots"]


def test_barker_sign_match_must_agree_with_learned_adc_timing():
    from espargos.packet_decoders import wifi

    with np.load(FIXTURE.with_name("wifi_cck_iq.npz")) as fixture:
        raw = fixture["native_rate7"]
    decoded = wifi(raw)
    board = SimpleNamespace(host="board", revision=EspargosOne(), wifi_iq=Mock(), subscribe=Mock(), unsubscribe=Mock())
    rx = WiFiIQReceiver(connected_pool([board]))

    def deliver(sensor, time, ring):
        p = WiFiIQPacket(record(b"WFN2", time))
        p.raw, p.phy, p.ring_start = raw, 1, ring
        p.training, p.training_words, p.cfo = decoded["training_start"], decoded["training_words"], decoded["cfo_hz"]
        result = rx._add_sensor_message(0, SensorMessage(1, sensor, p))
        if result:
            rx._on_cluster_updated(*result)
        return result

    # Learn the origins across a counter wrap. Even an exact SYNC sign
    # match must not move one sensor's channel by a whole symbol.
    deliver(0, 10000, 16380)
    assert deliver(1, 10000, 12)[2].completion.sum() == 2
    cluster = deliver(0, 20000, 100)[2]
    deliver(1, 20000, 136)
    assert cluster.completion.sum() == 1
    assert deliver(1, 20000, 117)[2].completion.sum() == 2


def test_rejoining_receiver_learns_a_new_ring_origin():
    from espargos.wifi.iq.receiver import _WindowTiming

    clock = _WindowTiming((3,), period=256)
    clock.shifts(np.array([100, 120, 140]), np.array([1, 1, 1]))
    shifts = clock.shifts(np.array([150, 171, 63]), np.array([1, 1, 2]))
    np.testing.assert_array_equal(shifts, [0, 1, 0])
    shifts = clock.shifts(np.array([200, 221, 115]), np.array([1, 1, 2]))
    np.testing.assert_array_equal(shifts, [0, 1, 2])


def test_first_preamble_can_already_have_different_fft_starts():
    from espargos.wifi.iq.receiver import _WindowTiming

    clock = _WindowTiming((2,), period=256)
    tones = np.arange(-26, 27)
    for offset, path_delay in [(5, 0.2), (-2, 3.2)]:
        channel = np.array([np.ones(53), np.exp(2j * np.pi * tones * (offset - path_delay) / 64)])
        shifts = clock.shifts(np.array([850, 1200 + offset]), np.ones(2), channel)
        assert (shifts[1] - shifts[0] - offset) % 256 == 0


def test_one_measurement_calibrates_the_boards_of_a_clock_group_together():
    from espargos import ClockGroup
    from espargos.calibration import Sensor

    generations = {"master": 5, "other": 7, "alone": 3}
    boards = [SimpleNamespace(host=host, revision=EspargosOne(), wifi_iq=Mock(), subscribe=Mock(), unsubscribe=Mock()) for host in generations]
    for board in boards:
        board.wifi_iq.get_config.side_effect = lambda host=board.host: {"generation": generations[host], "clock_epoch": 501}
    receiver = WiFiIQReceiver(connected_pool(boards, [ClockGroup(["master", "other"]), ClockGroup(["alone"])]))
    receiver._owner._read_clocks = Mock()
    calls = []

    def measure(clock, selection, timeout, restore):
        calls.append(sorted(selection))
        mean = {(b, *boards[b].revision.sensor_index_to_row_col(a)): np.ones(53, complex) for b, indices in selection.items() for a in indices}
        measured = {b: generations[boards[b].host] for b in selection}
        # Generating the reference advances the clock master's counter once more.
        generations[clock.hosts[0]] += 2
        return dict(mean=mean, epochs=np.ones(receiver.shape, np.uint32), gains=np.full(receiver.shape, 30.0), frequency=2437000000, clock_epochs=dict.fromkeys(selection, 501), generations=measured)

    receiver._measure_reference = measure
    sensors = [Sensor(board.host, a) for board in boards for a in range(8)]
    result = receiver._calibrate(sensors)
    assert calls == [[0, 1], [2]]
    assert sorted(len(group.corrections) for group in result.groups) == [8, 16]
    shared = max(result.groups, key=lambda group: len(group.corrections))
    assert {c.state.sensor.host for c in shared.corrections} == {"master", "other"}
    # The stored states follow the configuration counters that the boards have now.
    assert {(c.state.sensor.host, dict(c.state.settings)["generation"]) for g in result.groups for c in g.corrections} == set(generations.items())
    states = [c.state for g in result.groups for c in g.corrections]
    snapshot = receiver._owner.calibrations.snapshot
    assert snapshot.provides([s for s in states if s.sensor.host != "alone"]) == {"FR"}
    assert "FR" not in snapshot.provides(states)


def test_primary_timing_requires_distinct_packets_and_handles_ring_wrap():
    from espargos.wifi.iq.receiver import _WindowTiming

    timing = _WindowTiming((2,), ring_size=8192)
    a, b = (0, 1, 8190), (1, 1, 0)
    for when in (100, 101, 110, 2100):
        assert timing.compare_packet(a, b, header_time_us=when) is None
    assert timing.compare_packet(a, b) is None
    assert timing.compare_packet((0, 1, 1), b, header_time_us=4100) is None
    assert timing.compare_packet(a, b)
    assert not timing.compare_packet(a, (1, 1, 200))
    assert timing.compare_packet(a, (1, 2, 0)) is None


def _ht_report(receiver, antenna, identified, *, sig=b"\x80abcde", delay=0, sequence=16, ring=None):
    packet = WiFiIQPacket(record(b"WFN2", 10000 + delay))
    packet.phy = 2
    if ring is not None:
        packet.evidence &= ~(1 << 18)
        packet.ring_start = ring
    packet.phy_header = dict(phy=2, prefix=sig, training_start=packet.training, training_words=128, cfo_hz=0, length_bytes=packet.length)
    packet.sequence_control = sequence
    if not identified:
        packet.source_mac = None
        packet.crc_valid = False
    return receiver._add_sensor_message(0, SensorMessage(1, antenna, packet))[2]


@pytest.mark.parametrize("first_mac, antenna", [(True, 1), (False, 1), (False, 0)])
def test_ht_phy_and_mac_reports_share_one_cluster(first_mac, antenna):
    receiver = _two_boards()
    first = _ht_report(receiver, 0, first_mac)
    assert _ht_report(receiver, antenna, not first_mac) is first
    assert first.source_mac == first.frame.source_mac == MAC.hex()
    assert first.completion.sum() == 1 + antenna
    assert _ht_report(receiver, 2, True, sequence=32) is not first


@pytest.mark.parametrize("different", [dict(delay=30), dict(sig=b"\x80other")])
def test_ht_mixed_reports_require_both_timing_and_signalling(different):
    receiver = _two_boards()
    first = _ht_report(receiver, 0, True)
    assert _ht_report(receiver, 1, False, **different) is not first


def test_ht_independent_mixed_reports_require_known_counter_offset():
    receiver = _two_boards()
    for i in range(2):
        first = _ht_report(receiver, 0, True, delay=2000 * i, ring=30, sequence=16 * i)
        assert _ht_report(receiver, 1, True, delay=2000 * i + 50, ring=100, sequence=16 * i) is first
    first = _ht_report(receiver, 0, True, delay=4000, ring=500)
    assert _ht_report(receiver, 1, False, delay=4050, ring=570) is first
    first = _ht_report(receiver, 0, True, delay=6000, ring=500)
    assert _ht_report(receiver, 1, False, delay=6050, ring=900) is not first
