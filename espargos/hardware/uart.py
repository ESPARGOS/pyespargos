#!/usr/bin/env python

import errno
import logging
import os
import queue
import struct
import threading
import time

if os.name == "posix":
    import termios

import serial
import serial.tools.list_ports

__all__ = [
    "UARTClient",
    "UARTControlResponse",
    "UARTProtocolError",
    "UARTTimeoutError",
    "is_uart_host",
    "parse_uart_host",
]

UART_PROTOCOL_VERSION = 1

FRAME_TYPE_HELLO_REQ = 0x01
FRAME_TYPE_HELLO_RESP = 0x02
FRAME_TYPE_RPC_REQ = 0x10
FRAME_TYPE_RPC_RESP = 0x11
FRAME_TYPE_SENSOR_DATA = 0x20
FRAME_TYPE_STREAM_CTRL = 0x21
FRAME_TYPE_LOG = 0x30
UART_ACTIVATION_TOKEN = b"ESPARGOS-UART-MODE\n"

STREAM_ID_SENSOR_DATA = 1
STREAM_ID_TRANSPORT = 0

RPC_METHOD_GET = 0
RPC_METHOD_POST = 1

DEFAULT_UART_BAUDRATE = 3000000
FT231XQ_UART_BAUDRATE = 2000000
CP2102C_UART_BAUDRATE = 3000000
CP2102N_UART_BAUDRATE = 3000000
DEFAULT_BOOT_BAUDRATE = 115200
DEFAULT_TIMEOUT = 5.0
DEFAULT_READ_TIMEOUT = 0.05
# Replies can include a whole file from the 3 MiB web partition plus framing.
MAX_ENCODED_FRAME = 4 * 1024 * 1024
DEFAULT_LATENCY_TIMER_MS = 1
DEFAULT_ACTIVATION_RETRY_INTERVAL = 0.05
DEFAULT_KEEPALIVE_INTERVAL = 1.0
DEFAULT_MODEM_IDLE_DTR = False
DEFAULT_MODEM_IDLE_RTS = False
USB_UART_BAUDRATES = {
    (0x0403, 0x6015): FT231XQ_UART_BAUDRATE,  # FTDI FT231XQ USB UART
    (0x10C4, 0xEA60): CP2102N_UART_BAUDRATE,  # SiLabs CP2102N USB to UART Bridge Controller
    (0x10C4, 0xEA64): CP2102C_UART_BAUDRATE,  # SiLabs CP2102C USB to UART Bridge Controller
}
NO_RESET_MODEM_STATES = {
    (0x0403, 0x6015): (True, True),  # FTDI FT231X USB UART
    (0x10C4, 0xEA60): (True, True),  # SiLabs CP2102N USB to UART Bridge Controller
    (0x10C4, 0xEA64): (True, True),  # SiLabs CP2102C USB to UART Bridge Controller
}


class UARTProtocolError(Exception):
    "Raised when the ESPARGOS UART protocol encounters malformed frames or unexpected responses."

    pass


class UARTTimeoutError(TimeoutError):
    "Raised when a UART request times out."

    pass


def is_uart_host(host: str) -> bool:
    return host.startswith("uart:")


def parse_uart_host(host: str) -> tuple[str, dict]:
    if not is_uart_host(host):
        raise ValueError(f"Unsupported UART host specifier: {host!r}")

    spec = host[len("uart:") :]
    if not spec:
        raise ValueError("UART host specifier is empty")

    device = spec
    params = {}

    if "@" in device:
        device, baud = device.rsplit("@", 1)
        if not baud or not baud.isdigit():
            raise ValueError(f"Invalid UART baudrate in host specifier: {host!r}")
        params["baud"] = baud

    if not device:
        raise ValueError("UART device path is empty")

    return device, params


def cobs_encode(data: bytes) -> bytes:
    if not data:
        return b"\x01"

    out = bytearray()
    code_index = 0
    out.append(0)
    code = 1

    for b in data:
        if b == 0:
            out[code_index] = code
            code_index = len(out)
            out.append(0)
            code = 1
        else:
            out.append(b)
            code += 1
            if code == 0xFF:
                out[code_index] = code
                code_index = len(out)
                out.append(0)
                code = 1

    out[code_index] = code
    return bytes(out)


def _decode_cobs_in_place(frame: bytearray) -> memoryview:
    if not frame:
        raise UARTProtocolError("Received empty COBS frame")

    # Each length byte becomes the zero between runs. A full 254-byte run
    # has no following zero, so compact only at these boundaries.
    view = memoryview(frame)
    length = len(frame)
    pos = written = 0
    start = 1
    while pos < length:
        code = frame[pos]
        if not code:
            raise UARTProtocolError("COBS frame contains zero byte")
        frame[pos] = 0
        pos += code
        if code == 255 and pos < length:
            count = pos - start
            view[written : written + count] = view[start:pos]
            written += count
            start = pos + 1
    if pos != length:
        raise UARTProtocolError("COBS frame is truncated")
    if start == 1:
        return view[1:]
    count = length - start
    view[written : written + count] = view[start:]
    return view[: written + count]


def cobs_decode(data: bytes) -> bytes:
    return bytes(_decode_cobs_in_place(bytearray(data)))


def _build_frame(frame_type: int, request_id: int, payload: bytes) -> bytes:
    header = struct.pack("<BBHI", UART_PROTOCOL_VERSION, frame_type, request_id & 0xFFFF, len(payload))
    return cobs_encode(header + payload) + b"\x00"


def _parse_frame(frame: bytearray) -> tuple[int, int, bytes]:
    decoded = _decode_cobs_in_place(frame)
    if len(decoded) < 8:
        raise UARTProtocolError("Frame too short")

    version, frame_type, request_id, payload_len = struct.unpack("<BBHI", decoded[:8])
    if version != UART_PROTOCOL_VERSION:
        raise UARTProtocolError(f"Unsupported UART protocol version {version}")
    payload = bytes(decoded[8:])
    if len(payload) != payload_len:
        raise UARTProtocolError("Frame payload length mismatch")
    return frame_type, request_id, payload


class UARTControlResponse:
    def __init__(self, status: int, content_type: str, body: bytes):
        self.status = status
        self.content_type = content_type
        self.body = body

    def body_text(self) -> str:
        return self.body.decode("utf-8")


class UARTClient:
    def __init__(self, host: str, *, timeout: float = DEFAULT_TIMEOUT):
        self._logger = logging.getLogger("pyespargos.hardware.uart")
        self.timeout = timeout

        self.device, params = parse_uart_host(host)

        self.boot_baudrate = int(params.get("boot_baud", DEFAULT_BOOT_BAUDRATE))
        self.baudrate = int(params.get("baud", self._detect_default_baudrate()))
        self.read_timeout = float(params.get("read_timeout", DEFAULT_READ_TIMEOUT))
        self.latency_timer_ms = int(params.get("latency_ms", DEFAULT_LATENCY_TIMER_MS))
        self.activation_retry_interval = float(params.get("activation_interval", DEFAULT_ACTIVATION_RETRY_INTERVAL))
        self.keepalive_interval = float(params.get("keepalive_interval", DEFAULT_KEEPALIVE_INTERVAL))

        self._serial = None
        self._reader_thread = None
        self._keepalive_thread = None
        self._stop_event = threading.Event()
        self._last_rx = 0.0
        self._write_lock = threading.Lock()
        self._request_lock = threading.Lock()
        self._pending: dict[int, queue.Queue] = {}
        self._pending_lock = threading.Lock()
        self._reqid = 1
        self._stream_callbacks = []
        self._log_callbacks = []
        self._rx_buffer = bytearray()
        self._rx_scanned = 0
        self._discarding_frame = False
        self._connected = False
        self._latency_timer_restore_path = None
        self._latency_timer_restore_value = None
        self._modem_idle_state = self._detect_modem_idle_state()

    @property
    def connected(self) -> bool:
        """False as soon as the reader or keepalive detects a lost link."""
        return self._connected and not self._stop_event.is_set()

    def connect(self):
        if self._connected:
            if not self._stop_event.is_set():
                return
            self.close()

        self._stop_event = threading.Event()
        self._reset_receiver()
        try:
            self._serial = self._open_serial(self.baudrate)
            self._serial.write(b"\0")  # End any partial request from the previous session.
            try:
                self.hello(timeout=min(1.0, self.timeout))
            except (UARTProtocolError, UARTTimeoutError, serial.SerialException):
                # A reboot may leave the UART console unavailable for a few
                # seconds. Probe after each activation instead of sleeping
                # through the rest of the controller's startup.
                deadline = time.monotonic() + max(20.0, self.timeout)
                while True:
                    try:
                        self._activate_transport_mode()
                        break
                    except UARTTimeoutError:
                        if time.monotonic() >= deadline:
                            raise
        except Exception:
            # Failed activation must not leave an exclusively opened port behind.
            self.close()
            raise

        self._logger.info(f"Connected to ESPARGOS UART on {self.device}")
        self._connected = True
        self._reader_thread = threading.Thread(target=self._reader_loop, name=f"uart-reader-{self.device}", daemon=True)
        self._reader_thread.start()
        self._start_keepalive_thread()

    def _activate_transport_mode(self) -> None:
        if self._serial is None:
            raise UARTProtocolError("UART is not connected")

        self._serial.baudrate = self.boot_baudrate
        self._reset_receiver()
        self._serial.reset_input_buffer()
        self._serial.reset_output_buffer()

        # The initial binary probe can leave a partial line at the console baud.
        # Terminate it before sending the activation command.
        self._serial.write(f"\nESPARGOS-UART-MODE:{self.baudrate}\n".encode("ascii"))
        self._serial.flush()
        time.sleep(max(self.activation_retry_interval, 0.1))

        self._serial.baudrate = self.baudrate
        time.sleep(0.1)
        self._serial.reset_input_buffer()
        self._serial.reset_output_buffer()
        self._serial.write(b"\0")
        self.hello(timeout=min(1.0, self.timeout))

    def close(self):
        if self._serial is None:
            return

        self._stop_requests("UART connection closed")
        if self._keepalive_thread is not None:
            self._keepalive_thread.join(timeout=1.0)
            self._keepalive_thread = None
        try:
            self.disable_sensor_stream()
        except Exception:
            pass
        try:
            self.disable_transport_mode()
        except Exception:
            pass

        if self._reader_thread is not None:
            if self._reader_thread is not threading.current_thread():
                self._reader_thread.join(timeout=1.0)
            self._reader_thread = None

        try:
            try:
                self._apply_modem_idle_state(self._serial)
            except Exception:
                pass
            self._serial.close()
        finally:
            self._restore_latency_timer()
            self._serial = None
            self._connected = False
            self._reset_receiver()

    def add_stream_callback(self, callback):
        self._stream_callbacks.append(callback)

    def remove_stream_callback(self, callback):
        if callback in self._stream_callbacks:
            self._stream_callbacks.remove(callback)

    def add_log_callback(self, callback):
        self._log_callbacks.append(callback)

    def remove_log_callback(self, callback):
        if callback in self._log_callbacks:
            self._log_callbacks.remove(callback)

    def hello(self, timeout: float | None = None) -> dict:
        payload = self._request_frame(FRAME_TYPE_HELLO_REQ, b"", timeout=timeout)
        if len(payload) == 0:
            return {}
        if len(payload) < 8:
            raise UARTProtocolError("HELLO response too short")
        device_len, revision_len, api_major, api_minor = struct.unpack("<HHHH", payload[:8])
        expected = 8 + device_len + revision_len
        if len(payload) != expected:
            raise UARTProtocolError("HELLO response has invalid payload length")
        device = payload[8 : 8 + device_len].decode("utf-8")
        revision = payload[8 + device_len : expected].decode("utf-8")
        return {
            "device": device,
            "revision": revision,
            "api-major": api_major,
            "api-minor": api_minor,
        }

    def request(self, method: str, path: str, body: bytes | str | None = None, timeout: float | None = None) -> UARTControlResponse:
        if body is None:
            body_bytes = b""
        elif isinstance(body, bytes):
            body_bytes = body
        else:
            body_bytes = str(body).encode("utf-8")

        method = method.upper()
        if method not in {"GET", "POST"}:
            raise ValueError(f"Unsupported UART RPC method: {method}")
        method_id = RPC_METHOD_GET if method == "GET" else RPC_METHOD_POST
        path_bytes = path.partition("?")[0].lstrip("/").encode("utf-8")
        payload = struct.pack("<BHI", method_id, len(path_bytes), len(body_bytes)) + path_bytes + body_bytes
        response = self._request_frame(FRAME_TYPE_RPC_REQ, payload, timeout=timeout)
        if len(response) < 8:
            raise UARTProtocolError("RPC response too short")

        status, content_type_len, body_len = struct.unpack("<HHI", response[:8])
        expected = 8 + content_type_len + body_len
        if len(response) != expected:
            raise UARTProtocolError("RPC response length mismatch")

        content_type = response[8 : 8 + content_type_len].decode("utf-8")
        body = response[8 + content_type_len : expected]
        return UARTControlResponse(status, content_type, body)

    def enable_sensor_stream(self):
        self._send_frame(FRAME_TYPE_STREAM_CTRL, 0, struct.pack("<BB", STREAM_ID_SENSOR_DATA, 1))

    def disable_sensor_stream(self):
        self._send_frame(FRAME_TYPE_STREAM_CTRL, 0, struct.pack("<BB", STREAM_ID_SENSOR_DATA, 0))

    def disable_transport_mode(self):
        self._send_frame(FRAME_TYPE_STREAM_CTRL, 0, struct.pack("<BB", STREAM_ID_TRANSPORT, 0))
        if self._serial is not None:
            self._serial.flush()
            time.sleep(0.05)

    def _request_frame(self, frame_type: int, payload: bytes, timeout: float | None = None) -> bytes:
        port = self._serial
        with self._request_lock:
            if port is None or port is not self._serial or self._stop_event.is_set():
                raise UARTProtocolError("UART disconnected. Reconnect to continue.")
            reqid = self._reqid
            self._reqid = 1 if reqid == 0xFFFF else reqid + 1
            if self._reader_thread is None:  # Activation, before the background reader starts
                return self._request_frame_sync(reqid, frame_type, payload, timeout)
            return self._request_frame_async(reqid, frame_type, payload, timeout)

    def _request_frame_async(self, reqid: int, frame_type: int, payload: bytes, timeout: float | None = None) -> bytes:
        q = queue.Queue(maxsize=1)
        with self._pending_lock:
            if self._stop_event.is_set():
                raise UARTProtocolError("UART disconnected. Reconnect to continue.")
            self._pending[reqid] = q
        try:
            self._send_frame(frame_type, reqid, payload)
            wait = self.timeout if timeout is None else timeout
            while True:
                try:
                    reply = q.get(timeout=wait)
                    break
                except queue.Empty as exc:
                    # An explicit deadline is absolute. With the default,
                    # allow a file reply to finish while bytes keep arriving.
                    if timeout is None and self._partial_reply_id() == reqid:
                        wait = self._last_rx + self.timeout - time.monotonic()
                        if wait > 0:
                            continue
                    raise UARTTimeoutError(f"Timed out waiting for UART response to request {reqid}") from exc

            if isinstance(reply, UARTProtocolError):
                raise reply
            response_type, response_payload = reply
            expected_type = FRAME_TYPE_HELLO_RESP if frame_type == FRAME_TYPE_HELLO_REQ else FRAME_TYPE_RPC_RESP
            if response_type != expected_type:
                raise UARTProtocolError(f"Unexpected response type 0x{response_type:02x} for request {reqid}")
            return response_payload
        finally:
            with self._pending_lock:
                self._pending.pop(reqid, None)

    def _request_frame_sync(self, reqid: int, frame_type: int, payload: bytes, timeout: float | None = None) -> bytes:
        expected_type = FRAME_TYPE_HELLO_RESP if frame_type == FRAME_TYPE_HELLO_REQ else FRAME_TYPE_RPC_RESP
        timeout = self.timeout if timeout is None else timeout

        self._send_frame(frame_type, reqid, payload)
        end_time = time.monotonic() + timeout
        while True:
            remaining = end_time - time.monotonic()
            if remaining <= 0:
                raise UARTTimeoutError(f"Timed out waiting for UART response to request {reqid}")

            frame_type_rx, request_id_rx, payload_rx = self._read_one_frame(timeout=min(0.5, remaining))
            if frame_type_rx is None:
                continue

            if request_id_rx == reqid and frame_type_rx == expected_type:
                return payload_rx

            self._handle_frame(frame_type_rx, request_id_rx, payload_rx)

    def _send_frame(self, frame_type: int, request_id: int, payload: bytes):
        port = self._serial
        if port is None:
            raise UARTProtocolError("UART is not connected")
        data = _build_frame(frame_type, request_id, payload)
        with self._write_lock:
            if self._serial is not port:
                raise UARTProtocolError("UART connection closed")
            port.write(data)
            port.flush()

    def _stop_requests(self, reason):
        with self._pending_lock:
            self._stop_event.set()
            for waiter in self._pending.values():
                waiter.put_nowait(UARTProtocolError(reason))
            self._pending.clear()

    def _start_keepalive_thread(self):
        if self.keepalive_interval <= 0 or self._keepalive_thread is not None:
            return
        self._keepalive_thread = threading.Thread(target=self._keepalive_loop, name=f"uart-keepalive-{self.device}", daemon=True)
        self._keepalive_thread.start()

    def _keepalive_loop(self):
        # HELLO also refreshes the controller's idle timer. Its reply distinguishes
        # a quiet array from a reboot behind a still-connected USB adapter.
        stop = self._stop_event
        last_reply = self._last_rx
        quiet_since = None
        while not stop.wait(self.keepalive_interval):
            now = time.monotonic()
            if self._last_rx != last_reply:
                last_reply = self._last_rx
                quiet_since = None
            if quiet_since is None:
                quiet_since = now
            elif now - quiet_since >= self.timeout:
                # The controller services RPCs serially. A slow operation is
                # allowed its caller's timeout before we declare the link lost.
                with self._pending_lock:
                    waiting = bool(self._pending)
                if not waiting:
                    self._stop_requests("The controller stopped responding over USB. Reconnect to continue.")
                    break
            try:
                self._send_frame(FRAME_TYPE_HELLO_REQ, 0, b"")
            except OSError as exc:
                self._stop_requests(f"UART keepalive failed: {exc}")
                break

    def _open_serial(self, baudrate: int) -> serial.Serial:
        # Known ESPARGOS USB-UART adapters need specific modem-control levels
        # applied before opening the port, otherwise the standard ESP32 auto-
        # reset circuitry reboots the board as soon as the port is opened.
        ser = serial.Serial(
            port=None,
            baudrate=baudrate,
            timeout=self.read_timeout,
            exclusive=True,
            xonxoff=False,
            rtscts=False,
            dsrdtr=False,
        )
        self._apply_modem_idle_state(ser)
        ser.port = self.device
        ser.open()
        if os.name == "nt":
            # At 2 Mbaud pyserial's 4 KiB receive queue covers only 20 ms.
            # Allow for Windows scheduling delays during CSI and RPC bursts.
            ser.set_buffer_size(rx_size=65536, tx_size=4096)
        self._configure_termios(ser)
        self._apply_modem_idle_state(ser)
        self._apply_low_latency_tuning()
        ser.reset_input_buffer()
        ser.reset_output_buffer()
        return ser

    def _configure_termios(self, ser: serial.Serial):
        if os.name != "posix":
            return

        try:
            attrs = termios.tcgetattr(ser.fileno())
        except Exception as exc:
            self._logger.debug(f"Could not read termios state for {self.device}: {exc}")
            return

        attrs[2] |= termios.CLOCAL
        if hasattr(termios, "HUPCL"):
            attrs[2] &= ~termios.HUPCL

        try:
            termios.tcsetattr(ser.fileno(), termios.TCSANOW, attrs)
        except Exception as exc:
            self._logger.debug(f"Could not update termios state for {self.device}: {exc}")

    def _apply_modem_idle_state(self, ser: serial.Serial):
        ser.dtr, ser.rts = self._modem_idle_state

    def _matching_port_info(self):
        def port_key(device):
            if os.name == "nt":
                # COM names are case-insensitive, and pyserial also accepts
                # the Win32 device prefix (commonly used for COM10 and up).
                return device.removeprefix("\\\\.\\").upper()
            return os.path.realpath(device)

        device_key = port_key(self.device)
        for portinfo in serial.tools.list_ports.comports():
            if port_key(portinfo.device) != device_key:
                continue
            return portinfo
        return None

    def _detect_default_baudrate(self) -> int:
        portinfo = self._matching_port_info()
        adapter_id = self._adapter_id(portinfo)
        if adapter_id in USB_UART_BAUDRATES:
            baudrate = USB_UART_BAUDRATES[adapter_id]
            self._logger.debug(f"Using {baudrate} baud for USB-UART adapter VID:PID {adapter_id[0]:04x}:{adapter_id[1]:04x}")
            return baudrate
        return DEFAULT_UART_BAUDRATE

    def _detect_modem_idle_state(self) -> tuple[bool, bool]:
        portinfo = self._matching_port_info()
        adapter_id = self._adapter_id(portinfo)
        # On Windows the FTDI driver drops the lines on close. Asserting
        # them again on open can pulse reset and lose the live radio settings.
        if os.name == "nt" and adapter_id == (0x0403, 0x6015):
            return False, False
        if adapter_id in NO_RESET_MODEM_STATES:
            return NO_RESET_MODEM_STATES[adapter_id]
        return DEFAULT_MODEM_IDLE_DTR, DEFAULT_MODEM_IDLE_RTS

    @staticmethod
    def _adapter_id(portinfo) -> tuple[int, int] | None:
        if portinfo is None or portinfo.vid is None or portinfo.pid is None:
            return None
        return portinfo.vid, portinfo.pid

    def _apply_low_latency_tuning(self):
        if os.name != "posix":
            return

        devname = os.path.basename(os.path.realpath(self.device))
        latency_path = f"/sys/class/tty/{devname}/device/latency_timer"
        if not os.path.exists(latency_path):
            return

        try:
            current = open(latency_path, "r", encoding="ascii").read().strip()
        except OSError as exc:
            self._logger.debug(f"Could not read UART latency timer for {self.device}: {exc}")
            return

        if current == str(self.latency_timer_ms):
            return

        try:
            with open(latency_path, "w", encoding="ascii") as f:
                f.write(str(self.latency_timer_ms))
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EROFS, errno.EPERM):
                self._logger.debug(f"Could not set UART latency timer for {self.device}: {exc}")
            return

        self._latency_timer_restore_path = latency_path
        self._latency_timer_restore_value = current
        self._logger.info(f"Set UART latency timer for {self.device} to {self.latency_timer_ms} ms")

    def _restore_latency_timer(self):
        if self._latency_timer_restore_path is None or self._latency_timer_restore_value is None:
            return
        try:
            with open(self._latency_timer_restore_path, "w", encoding="ascii") as f:
                f.write(self._latency_timer_restore_value)
        except OSError:
            pass
        finally:
            self._latency_timer_restore_path = None
            self._latency_timer_restore_value = None

    def _partial_reply_id(self):
        # The first four decoded bytes always fit in five wire bytes.
        prefix = self._rx_buffer[:5]
        if self._discarding_frame or len(prefix) < 5 or 0 in prefix:
            return None
        pos = prefix[0]
        while pos < len(prefix):
            code = prefix[pos]
            prefix[pos] = 0
            pos += code
        version, kind, reqid = struct.unpack_from("<BBH", prefix, 1)
        return reqid if version == UART_PROTOCOL_VERSION and kind == FRAME_TYPE_RPC_RESP else None

    def _reset_receiver(self):
        self._rx_buffer.clear()
        self._rx_scanned = 0
        self._discarding_frame = False

    def _read_one_frame(self, timeout: float) -> tuple[int | None, int | None, bytes | None]:
        end_time = time.monotonic() + timeout
        stop = self._stop_event
        while not stop.is_set():
            delimiter = self._rx_buffer.find(0, self._rx_scanned)
            if delimiter >= 0:
                valid = not self._discarding_frame and 0 < delimiter <= MAX_ENCODED_FRAME
                raw = self._rx_buffer[:delimiter] if valid else None
                del self._rx_buffer[: delimiter + 1]
                self._rx_scanned = 0
                self._discarding_frame = False
                if raw:
                    try:
                        return _parse_frame(raw)
                    except UARTProtocolError as exc:
                        self._logger.debug(f"Ignoring invalid UART frame while resynchronizing: {exc}")
                continue

            if self._discarding_frame or len(self._rx_buffer) > MAX_ENCODED_FRAME:
                self._discarding_frame = True
                self._rx_buffer.clear()
            self._rx_scanned = len(self._rx_buffer)
            if time.monotonic() >= end_time:
                break
            # A single-byte blocking read wakes as soon as the port receives data.
            chunk = self._serial.read(min(self._serial.in_waiting, 65536) or 1)
            if chunk and not stop.is_set():
                self._last_rx = time.monotonic()
                self._rx_buffer.extend(chunk)
        return None, None, None

    def _reader_loop(self):
        stop = self._stop_event
        while not stop.is_set():
            try:
                frame_type, request_id, payload = self._read_one_frame(timeout=0.2)
            except OSError as exc:
                if stop.is_set():
                    break
                self._stop_requests(f"UART connection lost: {exc}")
                self._logger.error(f"UART read error on {self.device}: {exc}")
                break
            if frame_type is None or stop.is_set():
                continue
            self._handle_frame(frame_type, request_id, payload)

    def _handle_frame(self, frame_type: int, request_id: int, payload: bytes):
        if frame_type in (FRAME_TYPE_HELLO_RESP, FRAME_TYPE_RPC_RESP):
            with self._pending_lock:
                q = self._pending.pop(request_id, None)
                if q is not None:
                    q.put_nowait((frame_type, payload))
            return

        if frame_type == FRAME_TYPE_SENSOR_DATA:
            for callback in list(self._stream_callbacks):
                try:
                    callback(payload)
                except Exception:
                    self._logger.exception("UART sensor stream callback failed")
            return

        if frame_type == FRAME_TYPE_LOG:
            text = payload.decode("utf-8", errors="replace")
            for callback in list(self._log_callbacks):
                try:
                    callback(text)
                except Exception:
                    self._logger.exception("UART log callback failed")
            return

        self._logger.debug(f"Ignoring UART frame type 0x{frame_type:02x}")
