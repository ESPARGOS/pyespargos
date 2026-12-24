"""An ESPARGOS controller as far as finding and identifying it goes, over real HTTP."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading

SOURCES = {"internal": 0, "master": 1, "slave": 2}


class FakeController:
    """``legacy`` answers like firmware from before the ``/api/v6`` resources."""

    def __init__(self, name="array", role="internal", authorized=True, legacy=False):
        self.name, self.role, self.authorized, self.legacy = name, role, authorized, legacy
        self.stream = {"transport": "none", "address": "", "port": 0}
        self.requests = []
        self.muted = False
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def answer(self):
                received = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                fake.requests.append((self.command, self.path))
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

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.host = f"127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def answer(self, method, path):
        info = {"device": "espargos", "revision": "densiflorus", "api-major": 5, "api-minor": 1}
        network, status, clock, authorization = {"hostname": self.name}, {"ip": "127.0.0.1"}, {"calib-source": SOURCES[self.role]}, {"authorized": self.authorized}
        if self.legacy:
            resources = {"/api_info": info, "/get_netconf": network, "/get_ip_info": status, "/get_wifi_runtime": clock, "/get_transmit_authorization": authorization, "/get_stream_status": self.stream, "/identify": "ok"}
            return resources.get(path) if method == "GET" else None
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
        return resources.get(path) if method == "GET" else None

    @property
    def blinked(self):
        return any(path.endswith("identify") for _, path in self.requests)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
