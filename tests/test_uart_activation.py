"""Exercise console-to-framed transport activation after a baud-rate probe."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from espargos.hardware.uart import UARTClient


class Console:
    def __init__(self, partial_line):
        self.line = bytearray(partial_line)
        self.active_baud = None
        self.baudrate = None

    def reset_input_buffer(self):
        pass

    def reset_output_buffer(self):
        pass

    def flush(self):
        pass

    def write(self, data):
        for byte in data:
            self.line.append(byte)
            if byte == 10:
                prefix = b"ESPARGOS-UART-MODE:"
                if self.line.startswith(prefix):
                    self.active_baud = int(self.line[len(prefix) :])
                self.line.clear()


class UARTActivationTests(unittest.TestCase):
    def test_windows_port_aliases_use_the_adapter_baud_and_modem_state(self):
        adapter = SimpleNamespace(device="COM15", vid=0x0403, pid=0x6015)
        with patch("espargos.hardware.uart.os.name", "nt"), patch("serial.tools.list_ports.comports", return_value=[adapter]):
            for name in ("COM15", "com15", r"\\.\COM15", r"\\.\com15"):
                with self.subTest(name=name):
                    client = UARTClient("uart:" + name)
                    self.assertEqual(client.baudrate, 2_000_000)
                    self.assertEqual(client._modem_idle_state, (False, False))
            self.assertEqual(UARTClient("uart:com15@115200").baudrate, 115200)
            self.assertEqual(UARTClient("uart:COM1").baudrate, 3_000_000)

    def test_other_adapters_keep_their_idle_levels(self):
        for system, vid, pid in (("posix", 0x0403, 0x6015), ("nt", 0x10C4, 0xEA60), ("nt", 0x10C4, 0xEA64)):
            with self.subTest(system=system, pid=pid):
                adapter = SimpleNamespace(device="COM5", vid=vid, pid=pid)
                with patch("espargos.hardware.uart.os.name", system), patch("serial.tools.list_ports.comports", return_value=[adapter]):
                    self.assertEqual(UARTClient("uart:COM5")._modem_idle_state, (True, True))

    def test_windows_requests_a_larger_receive_queue_after_opening(self):
        client = UARTClient("uart:COM5@2000000")
        with patch("espargos.hardware.uart.os.name", "nt"), patch("serial.Serial") as serial:
            port = client._open_serial(client.baudrate)
            port.set_buffer_size.assert_called_once_with(rx_size=65536, tx_size=4096)
            methods = [call[0] for call in port.method_calls]
            self.assertLess(methods.index("open"), methods.index("set_buffer_size"))

    def test_activation_after_probe_or_clean_console(self):
        for partial in (b"", b"\x13probe-at-wrong-baud"):
            for baud in (2_000_000, 3_000_000):
                with self.subTest(partial=partial, baud=baud):
                    client = UARTClient(f"uart:test@{baud}")
                    client._serial = Console(partial)

                    def hello(timeout=None):
                        self.assertEqual(client._serial.active_baud, baud)
                        self.assertEqual(client._serial.baudrate, baud)

                    client.hello = hello
                    with patch("espargos.hardware.uart.time.sleep"):
                        client._activate_transport_mode()


if __name__ == "__main__":
    unittest.main()
