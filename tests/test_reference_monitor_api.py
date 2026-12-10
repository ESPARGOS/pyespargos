import unittest
from unittest.mock import Mock, patch
from espargos import Pool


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

    def test_pool_close_stops_monitor(self):
        monitor = Mock(board=self.board)
        self.pool.reference._monitor = (self.board, monitor)
        self.pool.close()
        self.board.api.post.assert_called_once_with("iq/monitor", {"enabled": False})
        monitor.close.assert_called_once()
