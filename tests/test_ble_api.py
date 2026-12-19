"""BLE API and association tests independent of Qt and the camera application."""

import json
import logging
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import numpy as np

import espargos
from espargos import (
    Board,
    BLEPacket,
    BLECluster,
    BLEReceiver,
    Pool,
    SensorMessage,
    EspargosOne,
    ClusterCollisionError,
    BLECalibrationError,
)
from espargos.delivery.assembler import ClusterAssembler
from espargos.ble import control as ble_control
from conftest import bound_controls, make_mode
from espargos.ble.processing import BLEPhase, Waveform, WaveformAlignment, estimate_phase
from test_ble_camera import record


def reference_response(phase):
    from espargos.ble.iq import BLEChannelResponse

    offsets = np.linspace(-0.5e6, 0.5e6, 33)
    response = np.broadcast_to(phase.relative_phasors[..., None], (*phase.relative_phasors.shape, len(offsets)))
    return BLEChannelResponse(offsets, response, np.ones(response.shape), np.ones(phase.relative_phasors.shape))


def seed(receiver, board_index=0):
    """Publish a BLE reference for one board as calibrate() would."""
    from espargos.calibration import CalibrationGroup, CalibrationState, Sensor, SensorCorrection
    from espargos.ble.packet import channel_frequency

    board = receiver.boards[board_index]
    words = board.ble.packet_settings(board.config)
    corrections = []
    for a in range(8):
        word = words[a] if isinstance(words, tuple) else words
        state = CalibrationState(Sensor(board.host, a), "ble", channel_frequency(board.config["channel"]), 1e6, 1, 2, (("generation", board.config["generation"]), ("settings", word)))
        corrections.append(SensorCorrection(state, 0.0, 0.0))
    group = CalibrationGroup(tuple(corrections), clock_group=receiver._owner._clock_by_host[board.host], sample_clock_offsets_s={c.state.sensor: 0.0 for c in corrections})
    receiver._published(group)
    receiver._owner.calibrations.publish(group)
    return group


def stored(receiver, board_index=0):
    from espargos.calibration import Sensor

    board = receiver.boards[board_index]
    return receiver._owner.calibrations.select(sensors=[Sensor(board.host, a) for a in range(8)], mode="ble").groups


def calibrated(receiver, board_index=0):
    return bool(stored(receiver, board_index))


def stored_settings(receiver, board_index=0):
    return dict(stored(receiver, board_index)[0].corrections[0].state.settings)


class FakeBoard(Board):
    def __init__(self, host="test"):
        self.host = host
        self.api_version = (5, 0)
        self.revision = EspargosOne()
        self._logger = logging.getLogger("test.ble")
        self.callbacks = []
        self.writes = []
        self.config = dict(channel=37, phy="LE1M", gain_mode="manual", rx_gain=40, rf_switch=2, generation=3, reference_source=0, reference_mode=1, reference_address="00:01:02:03:04:05")
        self.controller_mode = "ble"
        self.modes = ["ble"] * 8
        self.wifi_rx = SimpleNamespace(get_config=lambda: {"calib-source": self.config["reference_source"]})
        self.ble = bound_controls(ble_control, self)
        self.iq = SimpleNamespace(get_config=lambda: {"modes": self.modes})
        self.control = SimpleNamespace(get_json=lambda path: {"mode": self.controller_mode} if path == "get_controller_mode" else dict(self.config), post_json=self.post)
        from espargos.hardware.control_legacy import LegacyControllerResources

        self.api = LegacyControllerResources(self.control)
        self.closed = False

    def sensor_modes(self):
        return tuple(self.modes)

    def set_sensor_modes(self, modes):
        if isinstance(modes, str):
            modes = dict.fromkeys(range(8), modes)
        self.modes = [modes.get(a, mode) for a, mode in enumerate(self.modes)]

    def post(self, path, value):
        self.writes.append((path, value))
        if path == "set_controller_mode":
            self.controller_mode = value["mode"]
            return "{}"
        self.config.update(value)
        self.config["generation"] += 1
        return json.dumps(self.config)

    def subscribe_sensor_messages(self, header, callback):
        self.callbacks.append(callback)
        return callback

    def unsubscribe_sensor_messages(self, handle):
        self.callbacks.remove(handle)
        return True

    def start(self, **kwargs):
        pass

    def close(self):
        self.closed = True

    def emit(self, antenna=0, **kwargs):
        for callback in self.callbacks[:]:
            callback(SensorMessage(antenna << 29 | 1, antenna, record(**kwargs)))


def message(a=0, **kwargs):
    return SensorMessage(a << 29 | 1, a, BLEPacket(record(**kwargs)))


class ClusterTests(unittest.TestCase):
    def test_mapping_variable_iq_duplicates_and_collisions(self):
        revisions = [EspargosOne()] * 2
        first = message()
        cluster = BLECluster("event", 1, first.payload, revisions)
        self.assertTrue(cluster.add_message(1, first))
        self.assertFalse(cluster.add_message(1, first))
        self.assertIs(cluster.get_packet(1, 0), first.payload)
        self.assertEqual(cluster.shape, (2, 2, 4))
        self.assertFalse(cluster.completion[0].any())
        for a in range(1, 8):
            cluster.add_message(1, message(a, samples=np.ones(256)))
        self.assertEqual(cluster.boards, (1,))
        self.assertTrue(cluster.completion[1].all())
        self.assertFalse(cluster.complete)
        self.assertEqual(len(cluster.get_packet(1, 1).samples), 256)
        with self.assertRaises(ClusterCollisionError):
            cluster.add_message(1, message(0, sequence=2))
        self.assertIs(cluster.get_packet(1, 0), first.payload)
        # Another board can report the same transmission.
        self.assertTrue(cluster.add_message(0, first))
        self.assertEqual(cluster.boards, (0, 1))

    def test_event_window_boundaries_and_board_medians(self):
        from espargos.ble.association import WINDOW_US, board_time

        cluster = BLECluster("event", 0, message().payload, [EspargosOne()])
        for antenna, offset in enumerate([WINDOW_US, 0, 100, 300]):
            cluster.add_message(0, message(antenna, time_us=100_000 + offset))
        self.assertEqual(board_time(cluster, 0), 100_200)
        for offset in (-1, WINDOW_US + 1):
            with self.assertRaises(ClusterCollisionError):
                cluster.add_message(0, message(4, time_us=100_000 + offset))
        selected = cluster.completion.copy()
        selected[cluster.get_sensor_position(0, 0)] = False
        view = cluster.snapshot(selected, cluster.completion)
        self.assertEqual(board_time(view, 0), 100_100)
        self.assertEqual(board_time(cluster, 0), 100_200)

    def test_unvalidated_peer_cannot_be_added(self):
        cluster = BLECluster("event", 0, message().payload, [EspargosOne()])
        with self.assertRaises(ClusterCollisionError):
            cluster.add_message(0, message(1, crc=False))
        self.assertFalse(cluster.completion.any())

    def test_phase_is_separate_and_array_shaped(self):
        cluster = BLECluster("event", 0, message().payload, [EspargosOne()])
        for a in range(8):
            cluster.add_message(0, message(a))
        with patch("espargos.ble.iq.waveform", return_value=Waveform(np.ones(600, complex), 100, 500, 4, 0)), patch("espargos.ble.iq.align_waveforms", return_value=WaveformAlignment(0, 0.4, 0.99)):
            phase = estimate_phase(cluster)
        self.assertEqual(phase.relative_phasors.shape, cluster.shape)
        self.assertTrue(phase.valid.all())
        self.assertTrue(cluster.complete)
        cluster.packet.phy = 3
        for a in range(8):
            cluster.get_packet(0, a).phy = 3
        with self.assertRaisesRegex(ValueError, "LE1M, LE2M and LE Coded"):
            estimate_phase(cluster)
        self.assertTrue(cluster.complete)  # Raw captures remain usable.


class ReceiverTests(unittest.TestCase):
    def setUp(self):
        self.board = FakeBoard()
        self.pool = Pool([self.board])
        self.receiver = self.pool.ble
        self.addCleanup(self.pool.close)

    def test_lazy_pool_ownership_and_no_radio_changes(self):
        self.assertIs(self.pool.get_endpoint("ble"), self.receiver)
        self.assertIsInstance(self.receiver, ClusterAssembler)
        self.assertEqual(self.board.writes, [])
        self.assertEqual(len(self.board.callbacks), 1)
        self.pool.close()
        self.assertEqual(self.board.callbacks, [])
        self.assertTrue(self.board.closed)
        self.assertEqual(self.board.writes, [])

    def test_raw_subscription_preserves_message_metadata(self):
        seen = []
        handle = self.board.subscribe(BLEPacket, seen.append)
        self.board.emit(5, crc=False)
        self.assertIsInstance(seen[0].payload, BLEPacket)
        self.assertEqual(seen[0].sensor_index, 5)
        self.assertFalse(seen[0].payload.crc_valid)
        self.board.unsubscribe(handle)

    def test_independent_discovery_complete_partial_and_duplicate_callbacks(self):
        early, complete, partial = [], [], []
        self.receiver.measurements.subscribe(on_first=early.append)
        self.receiver.measurements.subscribe(on_first=complete.append, accept_when=lambda c: c.expected_sensors_present)
        self.receiver.measurements.subscribe(partial.append)
        self.board.emit(0)
        self.pool.run(0)
        self.assertEqual(len(early), 1)
        self.assertEqual(complete, [])
        for a in range(1, 8):
            self.board.emit(a)
        self.pool.run(0)
        self.assertEqual(len(complete), 1)
        self.assertEqual(len(partial), 1)
        self.board.emit(0)  # Duplicate sequence must not create another event.
        self.pool.run(0)
        self.assertEqual(len(early), 1)
        self.board.emit(0, sequence=2)
        self.pool.run(0)
        self.receiver.settle_timeout = 0
        self.pool.run(0)
        self.assertEqual(len(complete), 1)
        self.assertEqual(len(partial), 2)
        self.assertTrue(partial[-1].settled)
        self.assertFalse(partial[-1].complete)

    def test_unqualified_captures_cannot_borrow_an_identity(self):
        seen = []
        self.receiver.measurements.subscribe(on_first=seen.append, accept_when=lambda c: c.expected_sensors_present)
        for a in range(1, 8):
            self.board.emit(a, crc=False)
        self.board.emit(0)
        self.pool.run(0)
        self.assertEqual(seen, [])
        clusters = self.receiver._get_cluster_cache_snapshot("packets")
        self.assertEqual(len(clusters), 1)
        self.assertEqual(clusters[0].completion.sum(), 1)

    def test_unknown_connection_crc_is_not_claimed_as_verified(self):
        seen = []
        self.receiver.measurements.subscribe(on_first=seen.append, accept_when=lambda c: c.expected_sensors_present)
        for antenna in range(8):
            data = bytearray(record())
            data[80:84] = (0x12345678).to_bytes(4, "little")
            data[84:88] = (0xABCDEF).to_bytes(4, "little")
            data[88:92] = (1).to_bytes(4, "little")
            packet = BLEPacket(data)
            self.assertTrue(packet.qualified)
            self.assertFalse(packet.crc_valid)
            self.assertIsNone(packet.advertiser)
            self.receiver._add_sensor_message(0, SensorMessage(antenna << 29 | 1, antenna, packet))
        clusters = self.receiver._get_cluster_cache_snapshot("packets")
        self.assertEqual(len(clusters), 1)
        self.assertTrue(clusters[0].complete)
        self.assertEqual(clusters[0].crc_valid.sum(), 0)

    def test_random_polarization_clusters_keep_each_sensors_actual_input(self):
        seen = []
        self.receiver.measurements.subscribe(on_first=seen.append, accept_when=lambda c: c.expected_sensors_present)
        for a in range(8):
            self.board.emit(a, settings=37 | 4 << 8 | 40 << 16, actual_rf=2 + a % 2)
        self.pool.run(0)
        self.assertEqual(len(seen), 1)
        self.assertTrue(seen[0].complete)
        self.assertEqual(set(seen[0].rf_switch_state.flatten()), {2, 3})
        for a in range(8):
            self.assertEqual(seen[0].get_packet(0, a).rf_switch, 2 + a % 2)

    def test_nonadvertising_packets_are_delivered(self):
        seen = []
        self.receiver.measurements.subscribe(on_first=seen.append, accept_when=lambda c: c.expected_sensors_present)
        prefix = b"\x03\x0c" + bytes(range(12))
        for a in range(8):
            self.board.emit(a, prefix=prefix)
        self.pool.run(0)
        self.assertEqual(len(seen), 1)
        self.assertFalse(seen[0].packet.is_advertisement)

    def test_changed_context_invalidates_calibration_and_pending_events(self):
        self.board.emit(0)
        self.pool.run(0)
        seed(self.receiver)
        self.board.emit(0, sequence=2, settings=38 | 2 << 8 | 40 << 16)
        self.pool.run(0)
        self.assertFalse(calibrated(self.receiver))
        clusters = self.receiver._get_cluster_cache_snapshot("packets")
        self.assertEqual(len(clusters), 1)
        self.assertEqual(clusters[0].packet.channel, 38)
        with self.assertRaises(BLECalibrationError):
            self.receiver.apply_calibration(clusters[0]).phase()

    def test_new_generation_continues_raw_delivery_and_rejects_stale_reports(self):
        seen = []
        self.receiver.measurements.subscribe(on_first=seen.append)
        self.board.emit(0)
        self.pool.run(0)
        seed(self.receiver)
        self.board.emit(0, sequence=2, generation=4)
        self.pool.run(0)
        self.assertFalse(calibrated(self.receiver))
        self.board.emit(1, sequence=2, generation=3)
        self.pool.run(0)
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[-1].packet.generation, 4)
        self.assertEqual(seen[-1].completion.sum(), 1)

    def test_settings_change_discards_pending_events_in_same_batch(self):
        seen = []
        self.receiver.measurements.subscribe(on_first=seen.append)
        self.board.emit(0, generation=3)
        self.board.emit(1, generation=4)
        self.pool.run(0)
        self.assertEqual([c.packet.generation for c in seen], [4])

    def test_leaving_ble_forgets_reported_receiver_states(self):
        self.board.emit(0)
        self.pool.run(0)
        self.assertTrue(self.receiver._tracked_states())
        self.receiver.modes_changed(0, ["ble"] * 8, ["wifi"] * 8)
        self.assertFalse(self.receiver._tracked_states())

    def test_first_complete_event_after_external_settings_change(self):
        seen = []
        self.receiver.measurements.subscribe(seen.append)
        for generation in (3, 4):
            for antenna in range(8):
                self.board.emit(antenna, generation=generation)
                self.pool.run(0)
        self.assertEqual([c.packet.generation for c in seen], [3, 4])
        self.assertTrue(all(c.complete for c in seen))

    def test_controller_reboot_restarts_generation_and_discards_old_datagrams(self):
        seen = []
        self.receiver.measurements.subscribe(on_first=seen.append)
        for clock, generation in [(1, 93), (2, 1), (1, 94), (2, 2)]:
            self.board.emit(0, clock_epoch=clock, generation=generation)
            self.pool.run(0)
        self.assertEqual([(c.packet.clock_epoch, c.packet.generation) for c in seen], [(1, 93), (2, 1), (2, 2)])

    def test_retiring_delivered_packets_is_not_a_drop(self):
        self.receiver.max_clusters = 1
        self.board.modes[4:] = ["off"] * 4
        self.pool._refresh_endpoints()
        events = []
        self.receiver.measurements.subscribe(events.append)
        for i in range(3):
            for a in range(4):
                self.board.emit(a, sequence=i + 1, time_us=i * 10_000)
            self.pool.run(0)
        self.assertEqual(len(events), 3)
        self.assertEqual(self.receiver.dropped, 0)

    def test_cache_bounds(self):
        self.receiver.max_clusters = 3
        partial, complete = [], []
        self.receiver.measurements.subscribe(partial.append)
        self.receiver.measurements.subscribe(on_first=complete.append, accept_when=lambda c: c.expected_sensors_present)
        for i in range(10):
            self.board.emit(0, sequence=i + 1)
        self.pool.run(0)
        self.assertEqual(len(self.receiver._get_cluster_cache_snapshot("packets")), 3)
        self.assertEqual(self.receiver.dropped, 7)
        self.assertEqual([c.packet.sequence for c in partial], list(range(1, 8)))
        self.assertTrue(all(c.settled for c in partial))
        self.assertFalse(complete)

    def test_periodic_numbered_references_align_boards_before_ordinary_advertisements(self):
        other = FakeBoard("other")
        with Pool([self.board, other]) as pool:
            seen = []
            pool.ble.measurements.subscribe(on_first=seen.append, accept_when=lambda c: len(c.boards) == 2)
            for i in (1, 2):
                prefix = bytes.fromhex("42190504030201000201060fffffff") + b"ESPB"
                prefix += i.to_bytes(4, "little") + (0xFFFFFFFF ^ i).to_bytes(4, "little")
                for board, offset in ((self.board, 0), (other, 9_000_000)):
                    for antenna in range(8):
                        board.emit(antenna, prefix=prefix, settings=37 | 1 << 8, sequence=i, time_us=offset + i * 100_000)
                    pool.run(0)
                self.assertEqual(pool.ble._board_clocks.difference(0, 0, 1, 9_000_000) is None, i == 1)
            self.board.emit(sequence=3, time_us=300_000)
            other.emit(sequence=3, time_us=9_300_000)
            pool.run(0)
            self.assertEqual([c.packet.sequence for c in seen], [1, 2, 3])

    def test_boards_share_an_event_once_their_counter_offset_is_known(self):
        other = FakeBoard("other")
        # The timestamp counters of two boards are unrelated.
        offset = 2_000_000_000
        with Pool([self.board, other]) as pool:
            seen = []
            pool.ble.measurements.subscribe(on_first=seen.append, accept_when=lambda c: c.expected_sensors_present)

            # An advertiser repeats its packet unchanged and delays each advertising event by a random time.
            jitter = [0, 3100, 7400, 1200, 5600, 2700, 9400]

            def advertise(event):
                for a in range(8):
                    self.board.emit(a, sequence=event, time_us=100_000 + event * 50_000 + jitter[event] + a)
                    other.emit(a, sequence=event, time_us=100_000 + event * 50_000 + jitter[event] + a + offset)
                pool.run(0)

            # Until the offset is known, each board keeps its own events.
            for event in range(1, 6):
                advertise(event)
            self.assertFalse(seen)
            events = pool.ble._get_cluster_cache_snapshot("packets")
            self.assertTrue(all(len(c.boards) == 1 for c in events))
            # Five events agreed on the offset.
            advertise(6)
            self.assertEqual(len(seen), 1)
            self.assertEqual(seen[0].boards, (0, 1))
            self.assertTrue(seen[0].complete and seen[0].completion.sum() == 16)
            self.assertEqual({s.host for s in seen[0].states}, {self.board.host, "other"})

    def test_board_can_lag_by_an_entire_advertising_interval(self):
        other = FakeBoard("other")
        with Pool([self.board, other]) as pool:
            seen = []
            pool.ble.measurements.subscribe(on_first=seen.append, accept_when=lambda c: len(c.boards) > 1)
            times = [100_000, 206_000, 307_000, 414_000, 518_000, 627_000, 730_000, 835_000]
            for i, t in enumerate(times):
                self.board.emit(0, sequence=i + 1, time_us=t)
                if i:
                    other.emit(0, sequence=i, time_us=times[i - 1] + 9_000_000)
                pool.run(0)
            pool.ble.settle_timeout = 0
            pool.run(0)
            self.assertTrue(seen)
            for packet in seen:
                self.assertEqual(packet.get_packet(0, 0).sequence, packet.get_packet(1, 0).sequence)

    def test_missing_periodic_packets_do_not_turn_a_one_event_shift_into_a_clock_offset(self):
        from espargos.delivery.board_clocks import BoardClocks

        clocks = BoardClocks()
        for event in (0, 2, 5, 7, 8, 11):
            # One board lost the original report. Its following repetition
            # looks like an excellent match even with timestamp jitter.
            instant = event * 20_000
            clocks.observe(0, instant, 1, instant + 5_020_000 + event, certain=False, now=event * 0.02)
            self.assertIsNone(clocks.difference(0, 0, 1, 5_000_000, now=event * 0.02))

    def test_old_offset_needs_new_evidence_even_before_the_next_lookup(self):
        from espargos.delivery.board_clocks import BoardClocks

        clocks = BoardClocks(lifetime_s=1)
        for t in (0, 0.1, 2):
            clocks.observe(0, t * 1e6, 1, t * 1e6 + 4000, now=t)
        self.assertIsNone(clocks.difference(0, 0, 1, 4000, now=2))
        clocks.observe(0, 2_100_000, 1, 2_104_000, now=2.1)
        self.assertEqual(clocks.difference(0, 0, 1, 4000, now=2.1)[0], 0)

    def test_strictly_periodic_repetitions_do_not_decide_the_counter_offset(self):
        from espargos.delivery.board_clocks import BoardClocks

        clocks = BoardClocks()
        # Each packet of board 1 pairs with this transmission and with the previous one, 20 ms earlier.
        for event in range(8):
            clocks.observe(0, event * 20_000, 1, event * 20_000 + 5_000_000, certain=False, now=event * 0.02)
            clocks.observe(0, (event - 1) * 20_000, 1, event * 20_000 + 5_000_000, certain=False, now=event * 0.02)
        self.assertIsNone(clocks.difference(0, 0, 1, 5_000_000, now=0.2))
        # A packet that names its transmission settles it.
        for event in range(2):
            clocks.observe(0, event * 20_000, 1, event * 20_000 + 5_000_000, now=0.2)
        difference, window = clocks.difference(0, 0, 1, 5_000_000, now=0.2)
        self.assertEqual(difference, 0)
        self.assertLess(abs(clocks.difference(1, 5_020_000, 0, 0, now=0.2)[0] + 20_000), 1)


class GainMetadataTests(unittest.TestCase):
    def test_measured_gain_is_distinct_from_configured_gain(self):
        settings = 37 | 2 << 8 | 40 << 16 | 1 << 24
        packet = BLEPacket(record(settings=settings, measured_gain=0))
        self.assertEqual(packet.rx_gain, 0)
        self.assertTrue(packet.gain_reported)
        self.assertIsNone(BLEPacket(record(settings=settings)).rx_gain)
        self.assertEqual(BLEPacket(record()).rx_gain, 40)
        with self.assertRaises(ValueError):
            BLEPacket(record(settings=settings, measured_gain=77))

    def test_phase_and_amplitude_remove_independent_sensor_gains(self):
        from espargos.hardware.gain_phase_calibration import GAIN_PHASE_SHIFT_BY_GAIN_RAD

        gains = [0, 15, 35, 43, 49, 55, 65, 75]
        settings = 37 | 2 << 8 | 40 << 16 | 1 << 24
        first = message(settings=settings, measured_gain=gains[0])
        cluster = BLECluster("gain", 0, first.payload, [EspargosOne()])
        expected = np.zeros(cluster.shape, complex)
        amplitudes = np.zeros(cluster.shape)
        for antenna, gain in enumerate(gains):
            cluster.add_message(0, message(antenna, settings=settings, measured_gain=gain))
            position = cluster.get_sensor_position(0, antenna)
            expected[position] = np.exp(1j * antenna * 0.13)
            amplitudes[position] = 1 + antenna / 10

        def wave(packet, phy=None, payload_length=None, coding=None):
            antenna = gains.index(packet.rx_gain)
            phase = antenna * 0.13 + GAIN_PHASE_SHIFT_BY_GAIN_RAD[packet.rx_gain]
            samples = np.full(128, (1 + antenna / 10) * 10 ** (packet.rx_gain / 20) * np.exp(-1j * phase))
            return Waveform(samples, 10, 100, 4, 0)

        def relative(a, b, recovery=False):
            return np.angle(np.vdot(a.samples, b.samples)), 1.0

        with patch("espargos.ble.iq.waveform", side_effect=wave), patch("espargos.ble.iq.align_waveforms", return_value=WaveformAlignment(0, 0, 1)):
            phase = estimate_phase(cluster)
        expected *= np.conj(expected.flat[0])
        np.testing.assert_allclose(phase.relative_phasors, expected, atol=1e-6)
        np.testing.assert_allclose(phase.rms_amplitude, amplitudes, atol=1e-6)
        cluster.get_packet(0, 7).rx_gain = None
        with patch("espargos.ble.iq.waveform", side_effect=wave), patch("espargos.ble.iq.align_waveforms", return_value=WaveformAlignment(0, 0, 1)):
            partial = estimate_phase(cluster)
        position = cluster.get_sensor_position(0, 7)
        self.assertFalse(partial.valid[position])
        self.assertTrue(np.isnan(partial.rms_amplitude[position]))
        self.assertEqual(partial.valid.sum(), 7)


class PoolExtensionTests(unittest.TestCase):
    def test_additional_receiver_uses_shared_processing_and_cleanup(self):
        from espargos import Mode, register_mode

        register_mode(make_mode("test_packet_capture", open=BLEReceiver, sensor_mode="ble"))
        board = FakeBoard()
        with Pool([board]) as pool:
            ordinary, extra = [], []
            pool.ble.measurements.subscribe(on_first=ordinary.append, accept_when=lambda c: c.expected_sensors_present)
            extension = pool.get_endpoint("test_packet_capture")
            extension.measurements.subscribe(on_first=extra.append, accept_when=lambda c: c.expected_sensors_present)
            self.assertIs(pool.get_endpoint("test_packet_capture"), extension)
            for a in range(8):
                board.emit(a)
            pool.run(0)
            self.assertEqual(len(ordinary), 1)
            self.assertEqual(len(extra), 1)
            self.assertIsNot(ordinary[0], extra[0])
            self.assertEqual(len(board.callbacks), 2)
        self.assertEqual(board.callbacks, [])
        self.assertEqual(board.writes, [])


class CalibrationTests(unittest.TestCase):
    def test_reference_result_applies_only_to_matching_context(self):
        board = FakeBoard()
        with Pool([board]) as pool:
            receiver = pool.ble
            pool.start_processing()

            def reference():
                deadline = time.monotonic() + 1
                while board.config["rf_switch"] != 1 and time.monotonic() < deadline:
                    time.sleep(0.001)
                for seq in range(1, 4):
                    for a in range(8):
                        board.emit(a, sequence=seq * 2 - 1, time_us=100_000 + seq * 6000 - 3000, settings=37 | 1 << 8 | 40 << 16, generation=board.config["generation"], prefix=b"\x00\x06" + bytes.fromhex("ffeeddccbbaa"))
                    for a in range(8):
                        board.emit(
                            a,
                            sequence=seq * 2,
                            time_us=100_000 + seq * 6000,
                            settings=37 | 1 << 8 | 40 << 16,
                            generation=board.config["generation"],
                        )

            producer = threading.Thread(target=reference)
            frequency = 2402e6
            receiver_phase = np.arange(8).reshape(receiver.shape) * 0.17
            ref_phase = receiver_phase - 2 * np.pi * frequency * board.revision.calib_trace_delays
            phase = BLEPhase(np.exp(1j * ref_phase), np.ones(receiver.shape), np.ones(receiver.shape, bool))
            with patch("espargos.ble.calibration.align_packet_iq", return_value=SimpleNamespace(phase=lambda: phase, delays=np.zeros(receiver.shape), sample_rate=4e6)) as estimate, patch(
                "espargos.ble.calibration.channel_response", return_value=reference_response(phase)
            ):
                producer.start()
                calibration = pool.calibrate(espargos.BLEReference(samples=3, timeout=2))
                producer.join()
            self.assertEqual(estimate.call_count, 3)
            offsets = calibration.groups[0].sample_clock_offsets_s
            self.assertEqual(len(offsets), 8)
            with tempfile.TemporaryDirectory() as directory:
                saved = Path(directory) / "calibration.json"
                calibration.save(saved)
                self.assertEqual(espargos.Calibration.load(saved).groups[0].sample_clock_offsets_s, offsets)
            self.assertTrue(calibrated(receiver))
            self.assertEqual(board.config["rf_switch"], 2)
            first = message(generation=board.config["generation"])
            cluster = receiver._create_cluster("packets", "event", 0, first)
            for a in range(8):
                cluster.add_message(0, message(a, generation=board.config["generation"]))
            self.assertEqual(receiver.reference_id(cluster), calibration.groups[0].reference_id)
            arrival_phase = np.arange(8).reshape(receiver.shape) * -0.23
            measured = BLEPhase(np.exp(1j * (receiver_phase + arrival_phase)), np.ones(receiver.shape), np.ones(receiver.shape, bool))
            from espargos.ble.iq import BLEPacketIQ

            iq = BLEPacketIQ(np.repeat(measured.relative_phasors[..., None], 128, axis=-1), 4e6, frequency, 2e6, np.zeros(receiver.shape), np.ones(receiver.shape), (0, 0, 0))
            with patch("espargos.ble.iq.align_packet_iq", return_value=iq):
                corrected = receiver.apply_calibration(cluster).phase()
                self.assertEqual(corrected.relative_phasors.shape, receiver.shape)
                # Recover the incident phase after removing receiver and REF-only propagation.
                np.testing.assert_allclose(corrected.relative_phasors / corrected.relative_phasors.flat[0], np.exp(1j * arrival_phase), atol=1e-6)
                for route, gain in ((3, 40), (4, 25), (2, 60)):
                    pool.configure(feed={2: "antenna_r", 3: "antenna_l", 4: "random"}[route], rx_gain=gain)
                    self.assertTrue(calibrated(receiver))
                    settings = 37 | route << 8 | gain << 16
                    changed = receiver._create_cluster("packets", "changed", 0, message(settings=settings, generation=board.config["generation"], actual_rf=2))
                    for a in range(8):
                        changed.add_message(0, message(a, settings=settings, generation=board.config["generation"], actual_rf=2))
                    changed_phase = receiver.apply_calibration(changed).phase().relative_phasors
                    np.testing.assert_allclose(changed_phase / changed_phase.flat[0], np.exp(1j * arrival_phase), atol=1e-6)
                cluster = changed
                cluster.get_packet(0, 3).receiver_epoch += 1
                with self.assertRaises(BLECalibrationError):
                    receiver.apply_calibration(cluster).phase()

    def test_capture_changes_preserve_calibration_but_tuning_does_not(self):
        for change, preserved in (({"decimation": 8}, True), ({"channel": 38}, False), ({"phy": "LE2M"}, False), ({"expert_gain_words": [1, 2, 3]}, False), ({"gain_mode": "expert"}, False)):
            with self.subTest(change=change), Pool([FakeBoard()]) as pool:
                receiver = pool.ble
                board = pool.boards[0]
                group = seed(receiver)
                pool.configure(**change)
                self.assertEqual(calibrated(receiver), preserved)
                if preserved:
                    self.assertEqual(stored(receiver)[0].reference_id, group.reference_id)
                    self.assertEqual(stored_settings(receiver)["generation"], board.config["generation"])

    def test_preserved_calibration_checks_first_packet_epoch(self):
        board = FakeBoard()
        with Pool([board]) as pool:
            receiver = pool.ble
            seed(receiver)
            pool.configure(rx_gain=55)
            self.assertTrue(calibrated(receiver))
            board.emit(0, generation=board.config["generation"], settings=board.ble.packet_settings(board.config), receiver_epoch=3)
            pool.run(0)
            self.assertFalse(calibrated(receiver))

    def test_packet_settings_preserves_gain_mode(self):
        config = FakeBoard().config
        for mode, value in (("manual", 0), ("auto", 1), ("expert", 2)):
            config["gain_mode"] = mode
            self.assertEqual(ble_control.packet_settings(config), 37 | 2 << 8 | 40 << 16 | value << 24)

    def test_external_reference_requires_explicit_identity(self):
        board = FakeBoard()
        board.config["reference_source"] = 2
        with Pool([board]) as pool:
            receiver = pool.ble
            pool.start_processing()
            with self.assertRaisesRegex(ValueError, "exactly one clock source"):
                pool.calibrate(espargos.BLEReference(timeout=0.01))
            self.assertEqual(board.writes, [])
            with self.assertRaisesRegex(BLECalibrationError, "Insufficient BLE reference measurements"):
                pool.calibrate(espargos.BLEReference(reference_address="AA:BB:CC:DD:EE:FF", timeout=0.01))
            self.assertEqual(board.config["rf_switch"], 2)
            self.assertFalse(calibrated(receiver))

    def test_gain_modes_during_and_after_failed_reference_acquisition(self):
        for user_gain, reference_gain in (("auto", "manual"), ("expert", "expert")):
            board = FakeBoard()
            board.config["gain_mode"] = user_gain
            with self.subTest(gain=user_gain), Pool([board]) as pool:
                receiver = pool.ble
                pool.start_processing()
                with self.assertRaisesRegex(BLECalibrationError, "Insufficient BLE reference measurements"):
                    pool.calibrate(espargos.BLEReference(timeout=0.01))
                self.assertEqual(board.writes[0][1], {"rf_switch": 1, "gain_mode": reference_gain})
                self.assertEqual(board.config["gain_mode"], user_gain)
                self.assertEqual(board.config["rf_switch"], 2)
                self.assertFalse(calibrated(receiver))

    def test_cabled_reference_uses_probe_gain_and_restores_antenna_gain(self):
        board = FakeBoard()
        board.config.update(reference_source=2, rx_gain=53, gain_mode="auto")
        with Pool([board]) as pool:
            receiver = pool.ble
            pool.start_processing()
            with self.assertRaisesRegex(BLECalibrationError, board.host):
                pool.calibrate(espargos.BLEReference(reference_address=board.config["reference_address"], timeout=0.01))
            self.assertEqual(board.writes[0][1], {"rf_switch": 1, "gain_mode": "manual", "rx_gain": 24})
            self.assertEqual((board.config["rx_gain"], board.config["gain_mode"], board.config["rf_switch"]), (53, "auto", 2))

    def test_auto_gain_calibration_restores_mode_and_can_be_reused(self):
        board = FakeBoard()
        board.config["gain_mode"] = "auto"
        with Pool([board]) as pool:
            receiver = pool.ble
            pool.start_processing()

            def reference():
                deadline = time.monotonic() + 1
                while board.config["rf_switch"] != 1 and time.monotonic() < deadline:
                    time.sleep(0.001)
                for sequence in range(1, 5):
                    for antenna in range(8):
                        if antenna == (2 if sequence % 2 else 3):
                            continue
                        board.emit(antenna, sequence=sequence, time_us=sequence * 5000, generation=board.config["generation"], settings=board.ble.packet_settings(board.config))

            def align(cluster):
                valid = cluster.completion.copy()
                vector = np.where(valid, 1.0 + 0j, np.nan + 1j * np.nan)
                phase = BLEPhase(vector, np.ones(receiver.shape), valid)
                return SimpleNamespace(phase=lambda: phase, delays=np.zeros(receiver.shape), sample_rate=4e6)

            producer = threading.Thread(target=reference)
            with patch("espargos.ble.calibration.align_packet_iq", side_effect=align), patch("espargos.ble.calibration.channel_response", side_effect=lambda iq: reference_response(iq.phase())):
                producer.start()
                result = pool.calibrate(espargos.BLEReference(samples=2, timeout=2))
                producer.join()
            self.assertEqual(board.config["gain_mode"], "auto")
            self.assertEqual(dict(result.groups[0].corrections[0].state.settings)["settings"] >> 24, 1)
            pool.configure(gain_mode="manual")
            self.assertTrue(calibrated(receiver))
            self.assertEqual(stored_settings(receiver)["settings"] >> 24, 0)

    def test_failed_reference_acquisition_restores_route(self):
        board = FakeBoard()
        board.controller_mode = "wifi_iq"
        board.config["reference_source"] = 1
        with Pool([board]) as pool:
            receiver = pool.ble
            pool.start_processing()
            with self.assertRaises(BLECalibrationError):
                pool.calibrate(espargos.BLEReference(timeout=0.01))
            self.assertEqual(board.config["rf_switch"], 2)
            self.assertEqual(board.controller_mode, "wifi_iq")
            self.assertFalse(calibrated(receiver))
            self.assertEqual(receiver._cluster_callbacks, [])

    def test_restore_failure_cannot_publish_calibration(self):
        board = FakeBoard()
        with Pool([board]) as pool:
            receiver = pool.ble
            pool.start_processing()
            original = board.post

            def post(path, value):
                if value.get("rf_switch") == 2:
                    raise RuntimeError("restore failed")
                return original(path, value)

            board.control.post_json = post
            with self.assertRaisesRegex(RuntimeError, "restore failed"):
                pool.calibrate(espargos.BLEReference(timeout=0.01))
            self.assertFalse(calibrated(receiver))
            self.assertEqual(receiver._cluster_callbacks, [])


if __name__ == "__main__":
    unittest.main()


class HostDecodingTests(unittest.TestCase):
    def test_sensor_qualified_iq_preserves_identity_and_crc_provenance(self):
        import struct

        for crc in (False, True):
            data = bytearray(record())
            expected = BLEPacket(data)
            struct.pack_into("<I", data, 88, 64 | 16 | 1 | (2 if crc else 0))
            with patch.object(BLEPacket, "_decode_on_host", side_effect=AssertionError):
                packet = BLEPacket(data)
            self.assertEqual(packet.identity, expected.identity)
            self.assertEqual(packet.crc_valid, crc)
            self.assertFalse(packet.host_decoded)
            np.testing.assert_array_equal(packet.samples, expected.samples)

    def test_raw_metadata_and_subscription(self):
        import struct

        board = FakeBoard()
        received = []
        board.subscribe(BLEPacket, received.append)
        data = bytearray(record())
        struct.pack_into("<I", data, 88, 16 | 3 | 32)
        board.callbacks[0](SensorMessage(1, 0, bytes(data)))
        packet = received[0].payload
        self.assertTrue(packet.raw_capture)
        self.assertFalse(packet.host_decoded)
        self.assertFalse(packet.qualified)
        self.assertFalse(packet.crc_valid)
        self.assertIsNone(packet.identity)
        self.assertIsNone(packet.advertiser)
        self.assertGreater(len(packet.samples), 0)

    def test_host_mode_calibration_attempts_reference_acquisition(self):
        with Pool([FakeBoard()]) as pool:
            receiver = pool.ble
            board = pool.boards[0]
            pool.start_processing()
            try:
                with self.assertRaisesRegex(BLECalibrationError, "Insufficient BLE reference measurements"):
                    pool.calibrate(espargos.BLEReference(timeout=0.01))
                self.assertTrue(any(value.get("rf_switch") == 1 for _, value in board.writes))
            finally:
                pool.stop_processing()
