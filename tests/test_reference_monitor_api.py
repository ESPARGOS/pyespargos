import unittest
from unittest.mock import Mock, patch
from espargos import Pool


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.pool = Pool("localhost")
        self.pool.open = Mock(return_value=self.pool)
        self.board = Mock(host="localhost")
        self.pool._masters[self.pool.clock_groups[0]] = self.board

    def test_monitor_does_not_create_transmitter(self):
        with patch("espargos.pool._rpc") as rpc, patch("espargos.iq.calibration.reference_monitor.ReferenceMonitor") as capture:
            monitor = self.pool.configure_monitor({"rx_gain": 0})
            self.assertIsNone(self.pool._tx)
            self.assertIs(monitor, capture.return_value)
            self.assertIs(self.pool.configure_monitor({"rx_gain": 1}), monitor)
            capture.assert_called_once_with(self.board)
            self.pool.configure_monitor({"enabled": False})
            monitor.close.assert_called_once()
            self.assertFalse(self.pool._monitors)
            rpc.assert_called_with(self.board, "iq/monitor", {"enabled": False})

    def test_configuration_failure_releases_new_subscription(self):
        with patch("espargos.pool._rpc", side_effect=TimeoutError), patch("espargos.iq.calibration.reference_monitor.ReferenceMonitor") as capture:
            with self.assertRaises(TimeoutError):
                self.pool.configure_monitor({})
            capture.return_value.close.assert_called_once()
            self.assertFalse(self.pool._monitors)

    def test_pool_close_stops_monitor(self):
        monitor = Mock(board=self.board)
        self.pool._monitors[self.board] = monitor
        self.pool._receivers.clear()
        with patch("espargos.pool._rpc") as rpc:
            self.pool.close()
            rpc.assert_called_once_with(self.board, "iq/monitor", {"enabled": False})
            monitor.close.assert_called_once()
