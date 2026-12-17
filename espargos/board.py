#!/usr/bin/env python

from __future__ import annotations

import websockets.sync.client
import http.client
import threading
import logging
import select
import socket
import json
from collections import deque
import time
from dataclasses import dataclass
from typing import Any, Callable

from . import revisions
from .hardware import sensor
from .hardware import uart

__all__ = [
    "Board",
    "BoardControl",
    "EspargosAPIVersionError",
    "EspargosHTTPStatusError",
    "EspargosStreamConnectionError",
    "EspargosUnexpectedResponseError",
    "SensorMessageSubscription",
    "ControllerMessageSubscription",
]

# Port used by the controller as the source port for UDP sensor packets
STREAM_CONTROLLER_SRC_PORT = 53330
WEBSOCKET_STREAM_PATHS = ("stream", "csi")
UDP_STREAM_CONTROL_PATHS = ("stream_udp", "csi_udp")
# Sensor transport frames are at most about 4 KiB. This absorbs a few seconds
# without allowing an unbounded Python backlog.
STREAM_DISPATCH_QUEUE_PACKETS = 4096
STREAM_UDP_BATCH_PACKETS = 64


class _StreamQueue:
    """One reader and one dispatcher. The limit counts frames, including inside UDP batches."""

    def __init__(self, capacity):
        self._capacity = capacity
        self._pending = 0
        self._batches = deque()
        self._closed = False
        self._ready = threading.Condition(threading.Lock())

    def put(self, frames, *, block):
        if len(frames) > self._capacity:
            raise ValueError("Stream batch exceeds queue capacity")
        with self._ready:
            while not self._closed and self._pending + len(frames) > self._capacity:
                if not block:
                    return False
                self._ready.wait()
            if self._closed:
                return False
            self._batches.append(frames)
            self._pending += len(frames)
            self._ready.notify()
            return True

    def take(self):
        with self._ready:
            while not self._batches:
                if self._closed:
                    return None
                self._ready.wait()
            frames = self._batches.popleft()
            self._pending -= len(frames)
            self._ready.notify()
            return frames

    def close(self):
        # Release a blocked producer even if a callback requested shutdown.
        # The dispatcher still drains all batches already accepted.
        with self._ready:
            self._closed = True
            self._ready.notify_all()


class EspargosHTTPStatusError(Exception):
    "Raised when the ESPARGOS HTTP API returns an invalid status code"

    def __init__(self, status=None, path=None, body=None):
        self.status = status
        self.path = path
        self.body = body

        message = "ESPARGOS HTTP API returned an invalid status code"
        if status is not None:
            message += f" {status}"
        if path is not None:
            message += f" for /{path}"
        if body:
            message += f": {body}"
        super().__init__(message)


class EspargosUnexpectedResponseError(Exception):
    "Raised when the server (ESPARGOS controller) provides unexpected response. Is the server really ESPARGOS?"

    pass


class EspargosStreamConnectionError(Exception):
    "Raised when the sensor-message stream connection could not be established."

    pass


class EspargosAPIVersionError(Exception):
    "Raised when the ESPARGOS controller runs an unsupported API version"

    pass


@dataclass(frozen=True, eq=False)
class SensorMessageSubscription:
    """Handle for one sensor-message callback subscription."""

    type_header: int | tuple[int, ...]
    callback: Callable[[sensor.SensorMessage[bytes]], None]


@dataclass(frozen=True, eq=False)
class ControllerMessageSubscription:
    """Handle for a controller-originated frame, such as an IQ monitor burst."""

    type_header: int
    callback: Callable[[bytes], None]


# Magic bytes sent by the controller to confirm a valid sensor stream
STREAM_MAGIC = bytes([0xE5, 0xA7, 0x60, 0x00])

# Supported controller API major versions (inclusive).
SUPPORTED_API_MAJOR_MIN = 3
SUPPORTED_API_MAJOR_MAX = 6


class BoardControl:
    """Public, message-agnostic access to the controller request API."""

    def __init__(self, board: Board):
        self._board = board

    def fetch(self, path: str, data: str | bytes | None = None) -> str:
        """Fetch one controller endpoint and return its response as text.

        Supplying ``data`` sends a POST request. Otherwise a GET request is
        used.
        """

        path = path.lstrip("/")
        if not path:
            raise ValueError("path must not be empty")
        return self._board._fetch(path, data)

    def get_json(self, path: str) -> Any:
        """GET a controller endpoint and decode its JSON response."""

        response = self.fetch(path)
        try:
            return json.loads(response)
        except (json.JSONDecodeError, TypeError):
            self._board._logger.error(f"Invalid response: {response}")
            raise EspargosUnexpectedResponseError(str(response))

    def post_json(self, path: str, payload: Any) -> str:
        """POST a JSON value and return the controller response as text."""

        return self.fetch(path, json.dumps(payload))

    def command(
        self,
        path: str,
        payload: Any | None = None,
        expected_response: str = "ok",
    ) -> str:
        """Call a command endpoint and require its expected text response."""

        response = self.fetch(path) if payload is None else self.post_json(path, payload)
        if response != expected_response:
            self._board._logger.error(f"Invalid response: {response}")
            raise EspargosUnexpectedResponseError(str(response))
        return response


class Board(object):
    """Connection to one ESPARGOS board, with its controller API and sensor stream."""

    _udp_control_paths = UDP_STREAM_CONTROL_PATHS
    _websocket_paths = WEBSOCKET_STREAM_PATHS
    _stream_timeout = 5

    def __init__(self, host: str):
        """
        Connect to an ESPARGOS controller and identify its hardware and API.

        The board itself knows no sensor mode. :attr:`api` reaches the
        controller's settings, :meth:`subscribe` delivers what the sensors
        send, and the packages of the sensor modes build on both.

        :param host: The IP address or hostname of the ESPARGOS controller

        :raises TimeoutError: If the connection to the ESPARGOS controller times out
        :raises EspargosUnexpectedResponseError: If the server at the given host is not an ESPARGOS controller or the request was invalid
        """
        self._logger = logging.getLogger("pyespargos.board")

        self.host = host
        self.control = BoardControl(self)
        self._uart_client = None
        self._http_lock = threading.Lock()
        self._http_connection = None
        self._transport_kind = "network"
        self._stream_connected = False
        self._stream_lifecycle_lock = threading.RLock()
        self._sensor_message_reassembler = sensor.SensorMessageReassembler(logger=self._logger)
        self._sensor_message_subscriptions: dict[int, tuple[SensorMessageSubscription, ...]] = {}
        self._controller_message_subscriptions: dict[int, tuple[ControllerMessageSubscription, ...]] = {}
        self._sensor_message_subscriptions_lock = threading.Lock()

        try:
            self._identify()
        except BaseException:
            self.close()
            raise

    def _identify(self):
        if uart.is_uart_host(self.host):
            self._transport_kind = "uart"
            self._uart_client = uart.UARTClient(self.host)
            self._uart_client.add_log_callback(self._handle_uart_log)
            self._uart_client.connect()
        try:
            api_info_raw = self.control.fetch("api_info")
            try:
                api_info = json.loads(api_info_raw)
            except (json.JSONDecodeError, TypeError):
                raise EspargosUnexpectedResponseError(f"Server at {self.host} did not provide valid API information. Check if the host is correct and the server is running ESPARGOS firmware.")
        except TimeoutError:
            self._logger.error(f"Could not connect to {self.host} to fetch API information")
            raise
        except EspargosHTTPStatusError:
            raise EspargosAPIVersionError(
                f"ESPARGOS controller at {self.host} did not provide API version information. " f"This version of pyespargos supports API major versions {SUPPORTED_API_MAJOR_MIN}–{SUPPORTED_API_MAJOR_MAX}. " "Please update the controller firmware."
            )

        if "api-major" not in api_info or "api-minor" not in api_info:
            raise EspargosUnexpectedResponseError(f"Server at {self.host} did not provide API version information in api_info response.")

        api_major = api_info["api-major"]
        api_minor = api_info.get("api-minor", 0)

        # A controller can advertise its command API version and its resource API version separately.
        if api_info.get("control_api") == "/api/v6":
            api_major, api_minor = 6, int(api_info.get("control_api_minor", api_minor if api_major == 6 else 0))
        if not SUPPORTED_API_MAJOR_MIN <= api_major <= SUPPORTED_API_MAJOR_MAX:
            raise EspargosAPIVersionError(
                f"ESPARGOS controller at {self.host} runs API version {api_major}.{api_minor}, "
                f"but this version of pyespargos supports CSI with API majors {SUPPORTED_API_MAJOR_MIN}–{SUPPORTED_API_MAJOR_MAX} and IQ with majors 4–6. "
                + ("Please update pyespargos." if api_major > SUPPORTED_API_MAJOR_MAX else "Please update the controller firmware.")
            )

        self.api_version = (api_major, api_minor)
        if self.api_version >= (6, 1):
            self._udp_control_paths = ("api/v6/stream/udp",)
            self._websocket_paths = ("api/v6/stream",)
        from .hardware.control_api import ControllerResources
        from .hardware.control_legacy import LegacyControllerResources

        if api_major == 6:
            self.api = ControllerResources(self.control, minor=api_minor)
        else:
            self.api = LegacyControllerResources(self.control, api_major=api_major)

        self.revision = None
        device = api_info.get("device", "")
        revision_name = api_info.get("revision", "")
        for rev in revisions._ALL_REVISIONS:
            if (device, revision_name) == rev.identification:
                self.revision = rev
                break

        if self.revision is None:
            raise EspargosUnexpectedResponseError(f"Unknown ESPARGOS revision: device={device!r}, revision={revision_name!r}")

        self.netconf = self.api.network()
        self.ip_info = self.api.network_status()

        self._logger.info(f"Identified ESPARGOS at {self.ip_info['ip']} as {self.name}")

    @property
    def name(self):
        """
        Returns the hostname of the ESPARGOS controller as configured in the web interface.

        :return: The hostname of the ESPARGOS controller
        """
        return self.netconf["hostname"]

    def trigger_config(self) -> dict:
        """Read the board's physical source, active source and discovered network."""
        if tuple(self.api_version) < (6, 6):
            raise EspargosAPIVersionError("Trigger selection requires controller API 6.6")
        return self.api.read("trigger")

    def set_trigger_source(self, source: str) -> dict:
        """Select network or legacy for this board. Use pool.configure for automatic selection."""
        if source not in ("legacy", "network"):
            raise ValueError("A board accepts only legacy or network")
        if tuple(self.api_version) < (6, 6):
            raise EspargosAPIVersionError("Trigger selection requires controller API 6.6")
        return json.loads(self.api.post("trigger", {"source": source}))

    def trigger_networks(self) -> tuple[dict | None, ...]:
        """Last trigger network ID and participant count per antenna, including self.

        Entries are None for unavailable or legacy sensors. Discovery freezes
        during BLE and IQ operation, so a report can describe the preceding idle period.
        """
        networks = [None] * 8
        if self.api_version[0] >= 6:
            for sensor in self.api.read("device/firmware").get("sensors", ()):
                networks[sensor["antid"]] = sensor.get("trigger_network")
        return tuple(networks)

    def sensor_modes(self) -> tuple[str, ...]:
        """The mode of each of the eight sensors, by sensor index.

        This is what the controller requests. :meth:`applied_sensor_modes`
        tells what the sensors run.
        """
        if self.api_version[0] < 4:
            return ("wifi",) * 8
        return self.api.sensor_modes()

    def applied_sensor_modes(self) -> tuple[str | None, ...]:
        """The mode each sensor reports to run, by sensor index. None for a sensor that does not answer."""
        if self.api_version[0] < 4:
            return ("wifi",) * 8
        return self.api.applied_sensor_modes()

    def set_sensor_modes(self, modes, *, timeout: float | None = 10.0):
        """Switch sensors to a mode: one name for all sensors or ``{sensor_index: name}``.

        Only the given sensors change. The call returns once they run the new
        mode and raises :class:`TimeoutError` after ``timeout`` seconds. Pass
        ``timeout=None`` to return without waiting. The settings of the new
        mode are not touched. ``pool.configure(mode=...)`` sets both.
        """
        if isinstance(modes, str):
            modes = dict.fromkeys(range(8), modes)
        modes = {int(a): str(mode) for a, mode in dict(modes).items()}
        if any(not 0 <= a < 8 for a in modes):
            raise ValueError("Sensor indices range from 0 to 7")
        if self.api_version[0] < 4:
            if any(mode != "wifi" for mode in modes.values()):
                raise EspargosAPIVersionError("This controller firmware only supports WiFi mode")
            return
        if not modes:
            return
        self.api.set_sensor_modes(modes)
        if timeout is None:
            return
        deadline = time.monotonic() + timeout
        while True:
            applied = self.applied_sensor_modes()
            if all(applied[a] == mode for a, mode in modes.items()):
                return
            if time.monotonic() >= deadline:
                waiting = sorted(a for a, mode in modes.items() if applied[a] != mode)
                raise TimeoutError(f"{self.host}: sensors {waiting} did not switch their mode")
            time.sleep(0.03)

    def get_controller_mode(self) -> str:
        """Read the mode of the controller radio that supplies the reference."""
        return self.api.read("roles/controller")["mode"]

    def set_controller_mode(self, mode: str):
        """Select the controller radio independently of the eight sensor roles."""
        self.api.post("roles/controller", {"mode": mode})

    @property
    def transmit_authorized(self) -> bool:
        """Whether the controller currently permits transmission."""
        return self.api.read("config/transmit-authorization")["authorized"]

    @property
    def is_stream_connected(self) -> bool:
        """Return whether a sensor-stream transport is currently connected."""

        return self._stream_connected and (self._stream_transport != "uart" or self._uart_client.connected)

    def start(self, transports=None):
        """
        Start receiving sensor messages from the ESPARGOS controller.

        The controller forwards transport packets containing fragments from its
        sensors. This board reassembles complete sensor messages and dispatches
        them to callbacks registered with :meth:`subscribe_sensor_messages`.
        Reception continues until :meth:`stop` is called.

        Each board has exactly one sensor stream, shared by all consumers:
        calling :meth:`start` on an already running stream is a no-op, while
        :meth:`stop` tears the stream down for everyone and is reserved for
        the board's lifecycle owner (other consumers detach by closing their
        subscriptions). If the stream died on its
        own (``is_stream_connected`` became False), calling :meth:`start` again
        reconnects cleanly.

        Supported transports:

        - "udp": The controller sends sensor packets to a local UDP socket. This transport is lower-latency and more efficient (higher throughput), but may not work in all network environments.
        - "websocket": The controller sends sensor packets over a WebSocket connection. This transport is more widely compatible but may have higher latency and overhead.
        - "uart": The controller streams sensor packets over the local serial/UART link. This transport is only available for hosts specified as ``uart:<port>``.

        :param transports: Optional list of transports to try, in order of
            preference. Network boards support ``"udp"`` and ``"websocket"``.
            UART boards use ``"uart"``. If omitted, network boards try UDP
            first and then WebSocket, while UART boards use UART.

        :raises EspargosStreamConnectionError: If none of the enabled
            sensor-message transports can be established.
        """
        if self._transport_kind == "uart":
            available = {"uart": self._try_start_uart}
        else:
            available = {"udp": self._try_start_udp, "websocket": self._try_start_websocket}

        if threading.current_thread() is getattr(self, "_stream_dispatch_thread", None):
            if not self.is_stream_connected:
                self._defer_stream_change(self.start, transports)
            return

        with self._stream_lifecycle_lock:
            if self.is_stream_connected:
                self._logger.debug(f"Sensor stream for {self.name} is already running, ignoring start()")
                return

            # If a previous stream died on its own, its loop thread has exited
            # but its transport resources are still allocated; release them
            # before establishing the new stream.
            self._stream_connected = False
            self._cleanup_stream_session()

            # Parsing, fragment reassembly and subscriber callbacks are common
            # to every transport. Keep them off the UDP/WebSocket/UART receive
            # path so a short Python scheduling or callback pause does not stop
            # the transport from accepting an otherwise complete burst.
            self._start_stream_dispatch()

            failures = []
            try:
                for transport in (available if transports is None else transports):
                    if transport not in available:
                        failures.append(f"unsupported transport {transport!r}")
                        continue
                    error = available[transport]()
                    if error is None:
                        return
                    failures.append(f"{transport}: {error}")
                    self._logger.warning("%s sensor stream failed for %s: %s", transport, self.name, error)

                detail = "; ".join(failures) or "no transports enabled"
                raise EspargosStreamConnectionError(f"Could not establish sensor stream to {self.host}: {detail}")
            except BaseException:
                self._stream_connected = False
                self._cleanup_stream_session()
                raise

    def _try_start_uart(self) -> str | None:
        if self._uart_client is None:
            return f"Host {self.host!r} is not a UART host"

        self._logger.info(f"Trying UART sensor stream for {self.name}")
        try:
            # Opens the link again after it was lost. A live link is left alone.
            self._uart_client.connect()
        except Exception as e:
            return f"Could not connect to UART: {e}"

        def _callback(payload: bytes):
            if payload:  # An empty UART data frame is a keepalive.
                self._enqueue_stream_message(payload)

        self._uart_stream_callback = _callback
        self._uart_client.add_stream_callback(self._uart_stream_callback)
        self._stream_transport = "uart"
        self._stream_connected = True
        try:
            self._uart_client.enable_sensor_stream()
        except Exception as e:
            self._stream_connected = False
            self._stream_transport = None
            self._uart_client.remove_stream_callback(self._uart_stream_callback)
            return f"Could not enable UART sensor stream: {e}"

        self._logger.info(f"Started UART sensor stream for {self.name} on {self.host}")
        return None

    def _try_start_udp(self) -> str | None:
        """
        Try to start the sensor stream via UDP.
        Returns None on success, or an error message string on failure.
        """
        self._logger.info(f"Trying UDP sensor stream for {self.name}")

        # The controller sends UDP to the peer of the HTTP registration request.
        # A dual-stack hostname can resolve to both families. Use the address
        # that actually connected, including the interface scope on IPv6.
        udp_family, peer = self._http_peer
        udp_remote_addr = (peer[0], STREAM_CONTROLLER_SRC_PORT, *peer[2:])
        try:
            udp_sock = socket.socket(udp_family, socket.SOCK_DGRAM)
        except OSError as e:
            return f"Could not create UDP socket: {e}"
        try:
            udp_sock.bind(("::" if udp_family == socket.AF_INET6 else "", 0))
            local_port = udp_sock.getsockname()[1]
        except OSError as e:
            udp_sock.close()
            return f"Could not configure UDP socket: {e}"

        # A large receive buffer rides out pauses of the reader. Some systems
        # refuse sizes above their limit instead of clamping them.
        size = 16 * 1024 * 1024
        while size >= 256 * 1024:
            try:
                udp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, size)
                break
            except OSError:
                size //= 2

        # Send an empty packet to the controller's source port to punch a hole
        # in the Windows firewall so that incoming UDP packets are allowed through
        try:
            udp_sock.sendto(b"", udp_remote_addr)
        except OSError as e:
            self._logger.warning(f"Could not send firewall-punch packet: {e}")

        # Tell the server to start streaming to us via UDP
        udp_control_error = self._enable_udp_stream(local_port)
        if udp_control_error is not None:
            udp_sock.close()
            return udp_control_error

        # An already-active capture can send data before the handshake packet.
        deadline = time.monotonic() + 3
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise socket.timeout()
                udp_sock.settimeout(remaining)
                data, addr = udp_sock.recvfrom(65535)
                if data == STREAM_MAGIC and addr == udp_remote_addr:
                    break
        except socket.timeout:
            self._disable_udp_stream(local_port)
            udp_sock.close()
            return "Timeout waiting for UDP magic packet"
        except OSError as e:
            self._disable_udp_stream(local_port)
            udp_sock.close()
            return f"Error receiving UDP magic packet: {e}"

        # UDP stream established successfully
        self._udp_sock = udp_sock
        self._udp_remote_addr = udp_remote_addr
        self._stream_transport = "udp"
        self._stream_connected = True
        self._stream_thread = threading.Thread(target=self._stream_loop_udp, daemon=True)
        self._stream_thread.start()

        # Start keepalive thread that periodically sends empty packets to punch through the firewall
        self._udp_keepalive_stop = threading.Event()
        self._udp_keepalive_thread = threading.Thread(target=self._udp_keepalive_loop, daemon=True)
        self._udp_keepalive_thread.start()

        self._logger.info(f"Started UDP sensor stream for {self.name} on local port {local_port}")
        return None

    def _enable_udp_stream(self, local_port: int) -> str | None:
        errors = []
        for path in self._udp_control_paths:
            try:
                self.control.command(path, {"enable": True, "port": local_port})
            except Exception as exc:
                errors.append(f"/{path}: {exc}")
                # Only a missing endpoint warrants trying the legacy alias. A
                # lost response may already have transferred stream ownership.
                if not isinstance(exc, EspargosHTTPStatusError) or exc.status not in (404, 405):
                    break
                continue
            self._udp_stream_control_path = path
            return None
        return f"HTTP request to enable UDP stream failed ({'; '.join(errors)})"

    def _try_start_websocket(self) -> str | None:
        """Prefer the WebSocket endpoint served by ESPARGOS controllers."""

        errors = []
        for path in self._websocket_paths:
            error = self._try_start_websocket_path(path)
            if error is None:
                return None
            errors.append(f"/{path}: {error}")
        return "; ".join(errors)

    def _try_start_websocket_path(self, path: str) -> str | None:
        self._logger.info(f"Trying WebSocket sensor stream for {self.name} via /{path}")

        try:
            websocket = websockets.sync.client.connect(
                f"ws://{self.host}/{path}",
                open_timeout=3,
                close_timeout=0.5,
            )
        except Exception as exc:
            return f"Could not connect to sensor stream WebSocket on {self.host}: {exc}"

        self._stream_websocket = websocket
        self._stream_transport = "websocket"
        self._stream_connected = True
        self._stream_thread = threading.Thread(target=self._stream_loop_websocket, args=(websocket,), daemon=True)
        self._stream_thread.start()

        self._logger.info(f"Started WebSocket sensor stream for {self.name} via /{path}")
        return None

    def _disable_udp_stream(self, local_port: int):
        """Tell the server to stop the UDP stream (best-effort)."""
        try:
            path = getattr(self, "_udp_stream_control_path", self._udp_control_paths[0])
            self.control.command(path, {"enable": False, "port": local_port})
        except Exception:
            pass

    def _join_stream_thread(self):
        """Wait for the stream transport reader to exit, if any.

        Caller must hold the lifecycle lock, with ``stream_connected`` False.
        """
        stream_thread = getattr(self, "_stream_thread", None)
        if stream_thread is not None and stream_thread is not threading.current_thread():
            stream_thread.join()
            self._stream_thread = None

    def _start_stream_dispatch(self):
        """Start one transport-independent message dispatcher."""

        self._stream_dispatch_queue = _StreamQueue(STREAM_DISPATCH_QUEUE_PACKETS)
        self._deferred_stream_change = None
        self._stream_dispatch_thread = threading.Thread(
            target=self._stream_dispatch_loop,
            args=(self._stream_dispatch_queue,),
            name=f"espargos-stream-dispatch-{self.host}",
            daemon=True,
        )
        self._stream_dispatch_thread.start()

    def _enqueue_stream_message(self, message) -> bool:
        """Queue a frame while the stream is active, allowing network readers to wait."""

        dispatch_queue = getattr(self, "_stream_dispatch_queue", None)
        if dispatch_queue is None or not self._stream_connected:
            return False
        # The UART reader also delivers RPC replies. Waiting for a
        # subscriber that needs such a reply would deadlock it.
        uart_reader = self._stream_transport == "uart"
        frames = message if isinstance(message, list) else (message,)
        if dispatch_queue.put(frames, block=not uart_reader):
            return True
        if uart_reader and self._stream_connected:
            self._logger.error("UART stream dispatch queue full, disconnecting")
            self._stream_connected = False
        return False

    def _stream_dispatch_loop(self, dispatch_queue):
        while (frames := dispatch_queue.take()) is not None:
            for frame in frames:
                self._stream_handle_message(frame)

    def _defer_stream_change(self, action, *args):
        """A subscriber cannot wait for its own dispatch queue to drain."""
        dispatcher = getattr(self, "_stream_dispatch_thread", None)
        if threading.current_thread() is not dispatcher:
            return False

        self._stream_connected = False
        pending = self._deferred_stream_change is not None
        self._deferred_stream_change = dispatcher, action, args
        if not pending:

            def finish():
                with self._stream_lifecycle_lock:
                    # A concurrent stop may already have drained this session.
                    # Only a replacement dispatcher supersedes the request.
                    request = self._deferred_stream_change
                    if request is None or request[0] is not dispatcher:
                        return
                    if self._stream_dispatch_thread is dispatcher:
                        self._cleanup_stream_session()
                    # Draining the remaining callbacks can change the request.
                    _, operation, arguments = self._deferred_stream_change
                    self._deferred_stream_change = None
                    try:
                        operation(*arguments)
                    except Exception:
                        self._logger.exception("Deferred sensor stream operation failed")

            threading.Thread(target=finish, name=f"espargos-stream-close-{self.host}", daemon=True).start()
        return True

    def _teardown_stream_transport(self) -> bool:
        """Release the transport resources of a previous sensor stream, if any.

        Idempotent. Caller must hold the lifecycle lock, with the stream loop
        no longer running (stopped, or died silently, which leaves its
        socket and keepalive thread behind).

        :return: Whether there were transport resources to release.
        """
        transport = getattr(self, "_stream_transport", None)
        if transport is None:
            return False

        if transport == "udp":
            if hasattr(self, "_udp_keepalive_stop"):
                self._udp_keepalive_stop.set()
                self._udp_keepalive_thread.join()
            # Keep the local port reserved while the controller processes the
            # stop. A client taking over on another port keeps its stream.
            self._disable_udp_stream(self._udp_sock.getsockname()[1])
            self._udp_sock.close()
        elif transport == "uart":
            if hasattr(self, "_uart_stream_callback"):
                self._uart_client.remove_stream_callback(self._uart_stream_callback)
            if self._uart_client is not None and self._uart_client.connected:
                try:
                    self._uart_client.disable_sensor_stream()
                except (OSError, uart.UARTProtocolError) as error:
                    # An unplug during shutdown must not prevent a later reconnect.
                    self._logger.warning("Could not stop UART sensor stream: %s", error)
        # The WebSocket loop closes its connection itself when it exits.

        self._stream_transport = None
        return True

    def _cleanup_stream_session(self) -> bool:
        """Stop a transport producer, then drain its shared dispatcher."""

        if (dispatch_queue := getattr(self, "_stream_dispatch_queue", None)) is not None:
            dispatch_queue.close()
        self._join_stream_thread()
        had_transport = self._teardown_stream_transport()
        dispatcher = getattr(self, "_stream_dispatch_thread", None)
        if dispatcher is not None and dispatcher is not threading.current_thread():
            dispatcher.join()
        self._stream_dispatch_queue = None
        self._stream_dispatch_thread = None
        self._sensor_message_reassembler.clear()
        return had_transport

    def stop(self):
        """
        Stop receiving sensor messages from the ESPARGOS controller.

        The receiver stops after the current packet has been processed, or
        after a short transport timeout. This affects every consumer of the
        board's shared stream. See :meth:`start` for the sharing contract.
        When a subscriber calls stop, the transport stops accepting frames
        immediately and releases its resources after queued callbacks return.
        Safe to call on an already stopped or silently died stream.
        """
        if self._defer_stream_change(self.stop):
            return
        with self._stream_lifecycle_lock:
            was_connected = self._stream_connected
            self._stream_connected = False
            had_transport = self._cleanup_stream_session()

            if was_connected or had_transport:
                self._logger.info(f"Stopped sensor stream for {self.name}")

    def close(self):
        """
        End every subscription and close the transport of this board.

        For UART-backed boards, this releases the serial port lock. Calling this on
        network-backed boards is harmless.
        """
        if self._defer_stream_change(self.close):
            return
        with self._sensor_message_subscriptions_lock:
            self._sensor_message_subscriptions.clear()
            self._controller_message_subscriptions.clear()
        self.stop()
        with self._http_lock:
            if self._http_connection is not None:
                self._http_connection.close()
                self._http_connection = None
        if self._uart_client is not None:
            self._uart_client.close()

    def reboot(self):
        """
        Trigger a controller reboot.

        The controller responds with ``"ok"`` and then reboots shortly after
        sending the reply.

        :raises EspargosUnexpectedResponseError: If the server at the given host
            is not an ESPARGOS controller or the request was invalid
        """
        self.api.command("device/reboot", {})

    def subscribe(self, packet_type, callback: Callable[[sensor.SensorMessage[Any]], None]) -> SensorMessageSubscription:
        """Deliver the sensor messages of one packet class, decoded.

        ``packet_type`` is a packet class such as
        :class:`CSIPacket <espargos.wifi.native.packet.CSIPacket>`. It names
        its message type in ``TYPE_HEADER`` and decodes a payload when called
        with its bytes. The callback receives a
        :class:`SensorMessage <espargos.hardware.sensor.SensorMessage>` whose
        payload is the decoded packet. Malformed messages are dropped.
        Callbacks run on the board's dispatch thread and should return
        promptly. End the subscription with :meth:`unsubscribe`.
        """
        if not callable(callback):
            raise TypeError("callback must be callable")

        def decode_and_dispatch(message: sensor.SensorMessage[bytes]):
            try:
                decoded = sensor.decode_sensor_message(message, packet_type)
            except (AssertionError, ValueError) as exc:
                self._logger.debug(f"Ignoring malformed sensor message: {exc}")
                return
            callback(decoded)

        return self.subscribe_sensor_messages(packet_type.TYPE_HEADER, decode_and_dispatch)

    def unsubscribe(self, subscription: SensorMessageSubscription) -> bool:
        """End a subscription made with :meth:`subscribe`. Returns whether it was active."""
        return self.unsubscribe_sensor_messages(subscription)

    def subscribe_sensor_messages(
        self,
        type_header: int | tuple[int, ...],
        callback: Callable[[sensor.SensorMessage[bytes]], None],
    ) -> SensorMessageSubscription:
        """Subscribe a callback to one raw sensor-message type.

        The callback receives a complete, reassembled
        :class:`sensor.SensorMessage` whose payload is still raw ``bytes``.
        Parsing belongs to the consumer, keeping message-specific knowledge out
        of the board transport. Callbacks run serially on the board's dispatch
        thread. They should return promptly so its bounded burst buffer does not
        fill.

        :param type_header: A four-byte logical message type or a tuple of types.
        :param callback: Callable accepting a raw, reassembled
            :class:`sensor.SensorMessage`.
        :return: Subscription handle accepted by
            :meth:`unsubscribe_sensor_messages`.
        :raises ValueError: If the type header is invalid.
        :raises TypeError: If ``callback`` is not callable.
        """
        subscription = SensorMessageSubscription(type_header, callback)
        self._subscribe(self._sensor_message_subscriptions, subscription)
        return subscription

    def unsubscribe_sensor_messages(self, subscription: SensorMessageSubscription) -> bool:
        """Remove a sensor-message subscription.

        The type-header entry is discarded automatically when its final
        callback unsubscribes.

        :param subscription: Handle returned by
            :meth:`subscribe_sensor_messages`.
        :return: ``True`` if the subscription was active.
        """
        if not isinstance(subscription, SensorMessageSubscription):
            return False
        return self._unsubscribe(self._sensor_message_subscriptions, subscription)

    def subscribe_controller_messages(self, type_header: int, callback: Callable[[bytes], None]) -> ControllerMessageSubscription:
        """Receive raw controller frames on this board's existing stream.

        Unlike sensor messages these frames have no antenna ID or sensor
        fragmentation envelope. Callbacks run on the shared dispatch thread
        and must return promptly. The subscriber does not own the stream.
        """
        if not isinstance(type_header, int):
            raise ValueError("type_header must be a 32-bit unsigned integer")
        subscription = ControllerMessageSubscription(type_header, callback)
        self._subscribe(self._controller_message_subscriptions, subscription)
        return subscription

    def unsubscribe_controller_messages(self, subscription: ControllerMessageSubscription) -> bool:
        """Detach a controller-frame callback without stopping the stream."""
        if not isinstance(subscription, ControllerMessageSubscription):
            return False
        return self._unsubscribe(self._controller_message_subscriptions, subscription)

    def _subscribe(self, registry, subscription):
        header = subscription.type_header
        headers = header if isinstance(header, tuple) else (header,)
        if not headers or any(not isinstance(h, int) or not 0 <= h <= 0xFFFFFFFF for h in headers):
            raise ValueError("type_header must be a 32-bit unsigned integer")
        if not callable(subscription.callback):
            raise TypeError("callback must be callable")
        # Replace the callback tuple on changes. The dispatcher can keep its
        # snapshot even if a callback unsubscribes while handling a message.
        with self._sensor_message_subscriptions_lock:
            for h in set(headers):
                registry[h] = registry.get(h, ()) + (subscription,)

    def _unsubscribe(self, registry, subscription):
        header = subscription.type_header
        headers = header if isinstance(header, tuple) else (header,)
        with self._sensor_message_subscriptions_lock:
            if subscription not in registry.get(headers[0], ()):
                return False
            for h in set(headers):
                remaining = tuple(s for s in registry[h] if s is not subscription)
                if remaining:
                    registry[h] = remaining
                else:
                    del registry[h]
            return True

    def _stream_handle_message(self, message):
        if self._controller_message_subscriptions and isinstance(message, bytes) and len(message) >= 4:
            type_header = int.from_bytes(message[:4], "little")
            subscriptions = self._controller_message_subscriptions.get(type_header, ())
            if subscriptions:
                for subscription in subscriptions:
                    try:
                        subscription.callback(message)
                    except Exception:
                        self._logger.exception(f"Controller-message callback failed for type 0x{type_header:08x}")
                return
        try:
            sensor_packet = sensor.SensorPacket.from_bytes(message)
        except ValueError as exc:
            self._logger.debug(f"Ignoring malformed sensor packet: {exc}")
            return

        completed_messages = self._sensor_message_reassembler.push(sensor_packet)

        for message in completed_messages:
            try:
                type_header = sensor.get_sensor_message_type_header(message)
            except ValueError:
                self._logger.debug("Ignoring sensor message without a logical type header")
                continue

            subscriptions = self._sensor_message_subscriptions.get(type_header, ())
            if not subscriptions:
                continue

            for subscription in subscriptions:
                try:
                    subscription.callback(message)
                except Exception:
                    self._logger.exception(f"Sensor-message callback failed for type 0x{type_header:08x}")

    def _udp_keepalive_loop(self):
        """Periodically send empty UDP packets to the controller to keep the firewall hole open."""
        while not self._udp_keepalive_stop.wait(timeout=1.0):
            try:
                self._udp_sock.sendto(b"", self._udp_remote_addr)
            except OSError:
                break

    def _stream_loop_udp(self):
        # Reading everything that is waiting costs one wakeup per burst of
        # datagrams. One wakeup per datagram cannot keep up with several
        # boards that stream IQ data.
        udp_sock = self._udp_sock
        udp_sock.setblocking(False)
        batch_size = min(STREAM_UDP_BATCH_PACKETS, STREAM_DISPATCH_QUEUE_PACKETS)
        timeout_total = 0
        while self._stream_connected:
            try:
                readable, _, _ = select.select((udp_sock,), (), (), 0.2)
                messages = []
                if readable:
                    timeout_total = 0
                    try:
                        for _ in range(batch_size):
                            data = udp_sock.recv(65535)
                            if data:  # An empty datagram is a transport keepalive
                                messages.append(data)
                    except BlockingIOError:
                        pass
                else:
                    timeout_total += 0.2
                if messages and not self._enqueue_stream_message(messages):
                    break
            except (OSError, ValueError) as e:
                self._logger.error(f"Board {self.host} has error in UDP socket: {e}")
                self._stream_connected = False
                break

            if timeout_total > self._stream_timeout:
                self._logger.warning("UDP timeout, disconnecting")
                self._stream_connected = False

    def _stream_loop_websocket(self, websocket):
        with websocket:
            timeout_total = 0
            timeout_once = 0.2
            while self._stream_connected:
                try:
                    message = websocket.recv(timeout_once)
                    timeout_total = 0
                    if not isinstance(message, bytes) or not message or message == STREAM_MAGIC:
                        continue
                    if not self._enqueue_stream_message(message):
                        break
                except TimeoutError:
                    timeout_total = timeout_total + timeout_once
                except Exception as e:
                    self._logger.error(f"Board {self.host} has error in websocket: {e}")
                    self._stream_connected = False
                    break

                if timeout_total > self._stream_timeout:
                    self._logger.warning("WebSocket timeout, disconnecting")
                    self._stream_connected = False

    def send_stream_data(self, data: bytes):
        """Send one bounded uplink packet on the established stream transport."""
        if not self._stream_connected:
            raise ConnectionError("Sensor stream is disconnected")
        if len(data) > 1100:
            raise ValueError("Uplink packet exceeds 1100 bytes")
        if self._stream_transport == "udp":
            self._udp_sock.sendto(data, self._udp_remote_addr)
        elif self._stream_transport == "websocket":
            self._stream_websocket.send(data)
        else:
            raise RuntimeError("Transmit streaming requires UDP or WebSocket")

    def _fetch(self, path: str, data: str | bytes | None = None) -> str:
        method = "GET" if data is None else "POST"
        if self._uart_client is not None:
            response = self._uart_client.request(method, path, data, timeout=5)
            if not 200 <= response.status < 300:
                raise EspargosHTTPStatusError(response.status, path, response.body_text())
            return response.body_text()

        # Reuse one connection per board instead of opening a new TCP socket
        # for every control request.
        read_only = method == "GET" and path not in ("reboot", "factoryreset")
        with self._http_lock:
            for attempt in range(2):
                if self._http_connection is None:
                    self._http_connection = http.client.HTTPConnection(self.host, timeout=5)
                conn = self._http_connection
                connecting = conn.sock is None
                try:
                    if connecting:
                        conn.connect()
                        self._http_peer = (conn.sock.family, conn.sock.getpeername())
                        connecting = False
                    conn.request(method, "/" + path, data)
                    res = conn.getresponse()
                    body = res.read()
                    if res.status == 503 and read_only and attempt == 0:
                        time.sleep(0.1)
                        continue
                    if not 200 <= res.status < 300:
                        raise EspargosHTTPStatusError(res.status, path, body.decode("utf-8", errors="replace"))
                    return body.decode("utf-8")
                except BaseException as error:
                    conn.close()
                    self._http_connection = None
                    # Before connect succeeds no request bytes have been sent.
                    # After that only an idempotent read can be retried safely.
                    if attempt == 0 and (connecting or read_only) and isinstance(error, (http.client.RemoteDisconnected, ConnectionResetError, BrokenPipeError, TimeoutError)):
                        continue
                    raise

    def _handle_uart_log(self, message: str):
        self._logger.info(f"[device] {message.rstrip()}")
