import struct
import unittest
from unittest.mock import Mock, patch
import numpy as np

from espargos import Pool
from espargos.iq.calibration.reference_monitor import ReferenceMonitor


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.pool = Pool("localhost")
        self.pool.open = Mock(return_value=self.pool)
        self.board = Mock(host="localhost")
        self.pool._masters[self.pool.clock_groups[0]] = self.board
        self.pool._opened = True

    def test_monitor_does_not_create_transmitter(self):
        with patch("espargos.iq.calibration.reference_monitor.ReferenceMonitor") as capture:
            monitor = self.pool.reference.configure_monitor({"rx_gain": 0})
            self.assertNotIn("iq_tx", self.pool._endpoints)
            self.assertIs(monitor, capture.return_value)
            self.assertIs(self.pool.reference.configure_monitor({"rx_gain": 1}), monitor)
            capture.assert_called_once_with(self.board)
            self.pool.reference.configure_monitor({"enabled": False})
            monitor.close.assert_called_once()
            self.assertIsNone(self.pool.reference._monitor)
            self.board.api.post.assert_called_with("iq/monitor", {"enabled": False})

    def test_configuration_failure_releases_new_subscription(self):
        self.board.api.post.side_effect = TimeoutError
        with patch("espargos.iq.calibration.reference_monitor.ReferenceMonitor") as capture:
            with self.assertRaises(TimeoutError):
                self.pool.reference.configure_monitor({})
            capture.return_value.close.assert_called_once()
            self.assertIsNone(self.pool.reference._monitor)

    def test_monitor_decodes_only_complete_bursts_in_sample_order(self):
        monitor = ReferenceMonitor(self.board)

        def fragment(capture, offset, count, value):
            header = struct.pack("<16I", 0x314D5149, capture, 4, 80000000, 0, 0, 0, 260, offset, count, 0, 0, 0, 0, 0, 0)
            return header + struct.pack("<I", value) * count

        tail = fragment(1, 256, 4, 511 | (512 << 10))
        monitor.receive(tail)
        monitor.receive(fragment(2, 0, 256, 0))
        monitor.receive(tail)
        monitor.receive(fragment(1, 0, 255, 0))
        self.assertIsNone(monitor.latest)
        monitor.receive(fragment(1, 0, 256, 512 | (511 << 10)))
        self.assertEqual(monitor.latest.dtype, np.complex128)
        np.testing.assert_array_equal(monitor.latest[:256], -512 - 511j)
        np.testing.assert_array_equal(monitor.latest[256:], 511 + 512j)
        monitor.receive(fragment(2, 256, 4, 0))
        self.assertEqual([burst[1] for burst in monitor.bursts], [1, 2])
        np.testing.assert_array_equal(monitor.latest, 0)

    def test_pool_close_stops_monitor(self):
        monitor = Mock(board=self.board)
        self.pool.reference._monitor = (self.board, monitor)
        self.pool.close()
        self.board.api.post.assert_called_once_with("iq/monitor", {"enabled": False})
        monitor.close.assert_called_once()
