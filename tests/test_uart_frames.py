import threading
import unittest
from unittest.mock import patch

from espargos.hardware import uart


class UARTFrames(unittest.TestCase):
    def test_fragmented_reply_after_boot_output(self):
        # The controller's empty HELLO response, including its delimiter.
        hello = bytes.fromhex("04 01 02 25 01 01 01 01 01 00")
        data = bytearray(b"boot " * 120 + hello + hello)

        class Port:
            in_waiting = 3

            def read(self, size):
                part = data[:size]
                del data[:size]
                return part

        client = uart.UARTClient("uart:test")
        client._serial = Port()
        with patch.object(uart, "MAX_ENCODED_FRAME", 128):
            self.assertEqual(client._read_one_frame(1), (uart.FRAME_TYPE_HELLO_RESP, 37, b""))
        self.assertFalse(data)

    def test_full_cobs_blocks_next_to_zero_bytes(self):
        for size in (0, 1, 253, 254, 255, 507, 508, 509):
            with self.subTest(size=size):
                data = b"\0" + b"\xff" * size + b"\0\0" + b"x" * size
                self.assertEqual(uart.cobs_decode(uart.cobs_encode(data)), data)

    def test_read_failure_wakes_pending_request(self):
        client = uart.UARTClient("uart:test", timeout=30)
        sent = threading.Event()

        class DisconnectedPort:
            in_waiting = 0

            def read(self, size):
                sent.wait(1)
                raise OSError("port closed")

        client._serial = DisconnectedPort()
        client._connected = True
        self.assertTrue(client.connected)
        client._reader_thread = threading.Thread(target=client._reader_loop)
        with patch.object(client, "_send_frame", side_effect=lambda *args: sent.set()):
            client._reader_thread.start()
            with self.assertRaisesRegex(uart.UARTProtocolError, "port closed"):
                client.hello(timeout=1)
            client._reader_thread.join(1)
            self.assertFalse(client._reader_thread.is_alive())
            self.assertFalse(client.connected)
            self.assertFalse(client._pending)
            with self.assertRaisesRegex(uart.UARTProtocolError, "Reconnect"):
                client.hello()

    def test_slow_reply_keeps_its_request_id_across_cobs_boundaries(self):
        client = uart.UARTClient("uart:test")
        for reqid in (1, 0x100, 0x1234, 0xFFFF):
            with self.subTest(reqid=reqid):
                reply = uart._build_frame(uart.FRAME_TYPE_RPC_RESP, reqid, b"abc")
                client._rx_buffer[:] = reply[:5]
                self.assertEqual(client._partial_reply_id(), reqid)
                stream = uart._build_frame(uart.FRAME_TYPE_SENSOR_DATA, reqid, b"abc")
                client._rx_buffer[:] = stream[:5]
                self.assertIsNone(client._partial_reply_id())
