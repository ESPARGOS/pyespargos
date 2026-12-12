import logging
import socket
import threading
import unittest
from unittest.mock import MagicMock, Mock, patch

from espargos.board import Board, EspargosHTTPStatusError, EspargosStreamConnectionError, _StreamQueue


class ControllerStreamTests(unittest.TestCase):
    def board(self):
        b = Board.__new__(Board)
        b._sensor_message_subscriptions_lock = threading.Lock()
        b._sensor_message_reassembler = Mock()
        b._controller_message_subscriptions = {}
        b._sensor_message_subscriptions = {}
        b._logger = logging.getLogger("test")
        b._stream_transport = None
        b._uart_client = None
        b._http_lock = threading.Lock()
        b._http_connection = None
        b.host = "localhost"
        return b

    def test_subscription_changes_apply_to_next_message(self):
        board = self.board()
        frame = b"IQM1"
        header = int.from_bytes(frame, "little")
        received = []

        def switch(data):
            board.unsubscribe_controller_messages(second)
            board.unsubscribe_controller_messages(first)
            board.subscribe_controller_messages(header, lambda data: received.append("new"))

        first = board.subscribe_controller_messages(header, switch)
        second = board.subscribe_controller_messages(header, lambda data: received.append("original"))
        board._stream_handle_message(frame)
        self.assertEqual(received, ["original"])
        board._stream_handle_message(frame)
        self.assertEqual(received, ["original", "new"])

    def test_controller_frames_share_dispatch_without_sensor_reassembly(self):
        b = self.board()
        received = []
        s = b.subscribe_controller_messages(0x314D5149, received.append)
        frame = b"IQM1" + bytes(60)
        b._stream_handle_message(frame)
        self.assertEqual(received, [frame])
        b._sensor_message_reassembler.push.assert_not_called()
        self.assertTrue(b.unsubscribe_controller_messages(s))
        self.assertFalse(b.unsubscribe_controller_messages(s))
        self.assertEqual(b._controller_message_subscriptions, {})

    def test_udp_reader_passes_on_all_waiting_datagrams_at_once(self):
        board = self.board()
        receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(receiver.close)
        self.addCleanup(sender.close)
        receiver.bind(("127.0.0.1", 0))
        for datagram in (b"one", b"", b"two", b"three"):
            sender.sendto(datagram, receiver.getsockname())
        board._udp_sock = receiver
        board._stream_connected = True
        board._stream_timeout = 5
        batches = []

        def enqueue(batch):
            batches.append(batch)
            board._stream_connected = False
            return True

        board._enqueue_stream_message = enqueue
        board._stream_loop_udp()
        self.assertEqual(batches, [[b"one", b"two", b"three"]])

    def test_dispatcher_handles_each_datagram_of_a_batch(self):
        board = self.board()
        handled = []
        board._stream_handle_message = handled.append
        board._stream_connected = True
        frames = board._stream_dispatch_queue = _StreamQueue(3)
        board._enqueue_stream_message([b"one", b"two"])
        board._enqueue_stream_message(b"three")
        frames.close()
        board._stream_dispatch_loop(frames)
        self.assertEqual(handled, [b"one", b"two", b"three"])

    def test_callback_can_stop_with_a_full_dispatch_queue(self):
        board = self.board()
        board._stream_lifecycle_lock = threading.RLock()
        board._stream_connected = True
        entered = threading.Event()
        release = threading.Event()
        drained = threading.Event()

        def consume(frame):
            if frame == b"first":
                entered.set()
                release.wait(2)
                board.stop()
            else:
                drained.set()

        board._stream_handle_message = consume
        with patch("espargos.board.STREAM_DISPATCH_QUEUE_PACKETS", 1):
            board._start_stream_dispatch()
        self.assertTrue(board._enqueue_stream_message(b"first"))
        self.assertTrue(entered.wait(2))
        self.assertTrue(board._enqueue_stream_message(b"last"))
        release.set()
        self.assertTrue(drained.wait(2))
        board.stop()
        self.assertIsNone(board._stream_dispatch_thread)

    def test_network_backpressure_counts_frames_inside_batches(self):
        board = self.board()
        board._stream_transport = "udp"
        board._stream_connected = True
        frames = board._stream_dispatch_queue = _StreamQueue(3)
        board._enqueue_stream_message([b"one", b"two"])
        producer = threading.Thread(target=board._enqueue_stream_message, args=([b"three", b"four"],))
        producer.start()
        self.addCleanup(frames.close)
        producer.join(0.2)
        self.assertTrue(producer.is_alive())
        self.assertEqual(frames.take(), [b"one", b"two"])
        producer.join(2)
        self.assertFalse(producer.is_alive())
        frames.close()
        self.assertEqual(frames.take(), [b"three", b"four"])
        self.assertIsNone(frames.take())

    def test_close_releases_a_blocked_reader_without_discarding_accepted_frames(self):
        frames = _StreamQueue(1)
        self.assertTrue(frames.put([b"queued"], block=True))
        self.assertFalse(frames.put([b"uart"], block=False))
        accepted = []
        producer = threading.Thread(target=lambda: accepted.append(frames.put([b"blocked"], block=True)))
        producer.start()
        frames.close()
        producer.join(2)
        self.assertEqual(accepted, [False])
        self.assertEqual(frames.take(), [b"queued"])
        self.assertIsNone(frames.take())

    def test_websocket_keepalives_and_text_do_not_reach_sensor_dispatch(self):
        b = self.board()
        b._stream_connected = True
        b._enqueue_stream_message = Mock(return_value=False)
        ws = MagicMock()
        ws.recv.side_effect = [b"", "status", b"sensor data"]
        b._stream_loop_websocket(ws)
        b._enqueue_stream_message.assert_called_once_with(b"sensor data")

    def test_failed_start_releases_dispatcher(self):
        board = self.board()
        board.netconf = {"hostname": "test"}
        board._stream_connected = False
        board._stream_lifecycle_lock = threading.RLock()
        board._transport_kind = "uart"
        self.addCleanup(board.stop)
        with self.assertRaises(EspargosStreamConnectionError):
            board.start(["udp", "websocket"])
        self.assertIsNone(board._stream_dispatch_thread)
        with patch.object(board, "_try_start_uart", side_effect=RuntimeError("unexpected failure")):
            with self.assertRaisesRegex(RuntimeError, "unexpected failure"):
                board.start()
        self.assertIsNone(board._stream_dispatch_thread)

    def test_uart_stream_can_restart_after_reader_disconnect(self):
        board = self.board()
        board.netconf = {"hostname": "test"}
        board._stream_connected = False
        board._stream_lifecycle_lock = threading.RLock()
        board._transport_kind = "uart"
        client = board._uart_client = Mock(connected=True)
        self.addCleanup(board.close)
        board.start()
        self.assertTrue(board.is_stream_connected)
        first = board._uart_stream_callback
        client.connected = False
        self.assertFalse(board.is_stream_connected)
        client.connect.side_effect = lambda: setattr(client, "connected", True)
        board.start()
        client.remove_stream_callback.assert_called_once_with(first)
        self.assertEqual(client.enable_sensor_stream.call_count, 2)
        self.assertTrue(board.is_stream_connected)
        client.disable_sensor_stream.side_effect = OSError("USB disconnected")
        board.close()
        client.close.assert_called_once()
        self.assertIsNone(board._stream_dispatch_thread)

    def test_uart_keepalives_do_not_reach_sensor_dispatch(self):
        board = self.board()
        board._uart_client = Mock()
        board.netconf = {"hostname": "test"}
        board._enqueue_stream_message = Mock()
        board._try_start_uart()
        receive = board._uart_client.add_stream_callback.call_args.args[0]
        receive(b"")
        receive(b"sensor data")
        board._enqueue_stream_message.assert_called_once_with(b"sensor data")

    def test_uplink_reuses_connected_transport_and_bounds_datagrams(self):
        b = self.board()
        b._stream_connected = True
        b._stream_transport = "udp"
        b._udp_sock = Mock()
        b._udp_remote_addr = ("192.0.2.1", 53330)
        b.send_stream_data(b"sample")
        b._udp_sock.sendto.assert_called_once_with(b"sample", b._udp_remote_addr)
        with self.assertRaises(ValueError):
            b.send_stream_data(bytes(1101))
        b._stream_transport = "websocket"
        b._stream_websocket = Mock()
        b.send_stream_data(b"indices")
        b._stream_websocket.send.assert_called_once_with(b"indices")
        b._stream_connected = False
        with self.assertRaises(ConnectionError):
            b.send_stream_data(b"sample")

    def test_http_accepted_is_not_completion_or_an_error(self):
        b = self.board()
        with patch("espargos.board.http.client.HTTPConnection") as factory:
            conn = factory.return_value
            response = conn.getresponse.return_value
            response.status = 202
            response.read.return_value = b"sent; verify generation"
            self.assertEqual(b._fetch("upload_iq_tx_waveform", b"data"), "sent; verify generation")
            conn.close.assert_not_called()
            response.status = 409
            with self.assertRaises(EspargosHTTPStatusError):
                b._fetch("upload_iq_tx_waveform", b"data")
            self.assertEqual(conn.close.call_count, 1)


if __name__ == "__main__":
    unittest.main()
