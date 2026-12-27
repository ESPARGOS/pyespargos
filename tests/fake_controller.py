"""An ESPARGOS controller as far as finding and identifying it goes, over real HTTP."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from socketserver import TCPServer
import threading
import time

SOURCES = {"internal": 0, "master": 1, "slave": 2}


class LocalServer(ThreadingHTTPServer):
    """Does not look up the name of this computer, which takes half a minute on some Macs."""

    daemon_threads = True

    def __init__(self, handler):
        super().__init__(("127.0.0.1", 0), handler)

    def server_bind(self):
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address


class FakeController:
    """``legacy`` answers like firmware from before the ``/api/v6`` resources.

    With ``firmware`` set to the versions of controller and sensors, it also reports
    and updates them. ``refuse`` maps the end of an address to an error message.
    """

    def __init__(self, name="array", role="internal", authorized=True, legacy=False):
        self.name, self.role, self.authorized, self.legacy = name, role, authorized, legacy
        self.stream = {"transport": "none", "address": "", "port": 0}
        self.requests = []
        self.muted = False
        self.firmware = None  # {"controller": (version, date), "sensors": [(version, date), ...]}
        self.updates = {"channel": "stable", "server": "espargos.net", "token_set": False}
        self.uploads, self.refuse = [], {}
        self.restarts_at = self.asleep_until = 0.0
        self.interrupted = []  # uploads that the restart after the previous one would have cut off
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def answer(self):
                if fake.restarts_at <= time.monotonic() < fake.asleep_until:
                    self.close_connection = True
                    return
                error = next((message for end, message in fake.refuse.items() if self.path.endswith(end)), None)
                if error is not None:
                    self.rfile.read(4096)
                    self.send_response(500)
                    self.send_header("Content-Length", str(len(error)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(error.encode())
                    self.wfile.flush()
                    time.sleep(0.2)  # otherwise, Windows may forget the answer
                    self.close_connection = True
                    return
                received = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                fake.requests.append((self.command, self.path))
                if self.command == "POST" and "/updates/" in self.path:
                    fake.install(self.path, received)
                if (self.command, self.path) == ("POST", "/api/v6/iq/tx"):
                    fake.muted = json.loads(received)["muted"]
                answer = fake.answer(self.command, self.path)
                body = json.dumps(answer).encode() if answer is not None else b"not found"
                self.send_response(200 if answer is not None else 404)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = answer

            def log_message(self, *_):
                pass

        self.server = LocalServer(Handler)
        self.host = f"127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def install(self, path, image):
        """Take a new firmware and restart. Like an array, answer for another moment before that."""
        if time.monotonic() < self.asleep_until:
            self.interrupted.append(path)
        self.uploads.append((path, image))
        version = image[48:80].rstrip(b"\0").decode()
        if path.endswith("/sensors/application"):
            self.firmware = dict(self.firmware, sensors=[(version, "2026-12-19 11:59:03")] * 8)
        elif path.endswith("/controller"):
            self.firmware = dict(self.firmware, controller=(version, "2026-12-19 11:58:52"))
        if "partition" not in path:
            self.restarts_at = time.monotonic() + 0.1
            self.asleep_until = self.restarts_at + 0.2

    def answer(self, method, path):
        info = {"device": "espargos", "revision": "densiflorus", "api-major": 5, "api-minor": 1}
        network, status, clock, authorization = {"hostname": self.name}, {"ip": "127.0.0.1"}, {"calib-source": SOURCES[self.role]}, {"authorized": self.authorized}
        if self.legacy:
            resources = {"/api_info": info, "/get_netconf": network, "/get_ip_info": status, "/get_wifi_runtime": clock, "/get_transmit_authorization": authorization, "/get_stream_status": self.stream, "/identify": "ok"}
            if self.firmware:
                resources["/fw_version"] = self.report()
            return resources.get(path) if method == "GET" else None
        if method == "POST" and "/updates/" in path:
            return "Update complete"
        if (method, path) == ("POST", "/api/v6/device/identify"):
            return "ok"
        if (method, path) == ("POST", "/api/v6/iq/tx"):
            return {"muted": self.muted}
        resources = {
            "/api_info": dict(info, control_api="/api/v6", control_api_minor=6),
            "/api/v6/config/network": network,
            "/api/v6/network/status": status,
            "/api/v6/reference/wifi": clock,
            "/api/v6/stream/status": self.stream,
            "/api/v6/config/transmit-authorization": authorization,
        }
        if self.firmware:
            resources |= {"/api/v6/device/firmware": self.report(), "/api/v6/config/updates": self.updates}
        return resources.get(path) if method == "GET" else None

    def report(self):
        controller, *sensors = ({"version": version, "build_date": date} for version, date in [self.firmware["controller"], *self.firmware["sensors"]])
        return {"controller": controller, "sensors": sensors}

    @property
    def blinked(self):
        return any(path.endswith("identify") for _, path in self.requests)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


OLD_FIRMWARE = {"controller": ("0ld0c", "2026-11-28 10:00:00"), "sensors": [("0ld05", "2026-11-28 10:00:00")] * 8}


class FakeUpdateServer:
    """What espargos.net has below /firmware, with one channel."""

    def __init__(self, channel="stable"):
        def image(name, version, size):
            return (b"\xe9" + bytes(47) + version.encode().ljust(32, b"\0") + name.encode()).ljust(size, b"\0")

        self.files = {
            f"/{channel}/espargos-controller-artifact.json": b'{"build_date": "2026-12-19T11:58:51Z", "build_version": "c7e7374"}',
            f"/{channel}/espargos-sensor-artifact.json": b'{"build_date": "2026-12-19T11:59:02Z", "build_version": "eb81894"}',
            f"/{channel}/espargos-controller-firmware.bin": image("espargos-controller-firmware", "c7e7374", 160_000),
            f"/{channel}/espargos-sensor-firmware.bin": image("espargos-sensor-firmware", "eb81894", 70_000),
            f"/{channel}/espargos-controller-assets.bin": bytes(3 << 20),
        }
        self.requests = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                server.requests.append(self.path)
                content = server.files.get(self.path)
                self.send_response(404 if content is None else 200)
                self.send_header("Content-Length", str(len(content or b"")))
                self.end_headers()
                self.wfile.write(content or b"")

            def log_message(self, *_):
                pass

        self.server = LocalServer(Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
