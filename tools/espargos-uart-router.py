#!/usr/bin/env python3

import argparse
import asyncio
import contextlib
import json
import logging
import pathlib
import sys

from aiohttp import web

sys.path.append(str(pathlib.Path(__file__).resolve().parents[1]))

from espargos.uart import UARTClient, UARTProtocolError, UARTTimeoutError, is_uart_host

ASSET_TYPES = {".js": "text/javascript", ".css": "text/css", ".wasm": "application/wasm", ".svg": "image/svg+xml"}


class UARTRouter:
    def __init__(self, uart_host: str):
        self.logger = logging.getLogger("pyespargos.router")
        self.uart = UARTClient(uart_host)
        self._stream_clients = set()
        self._rpc_lock = asyncio.Lock()
        self._loop = None
        self._closing = False
        self._closed = False

    async def start(self):
        self._loop = asyncio.get_running_loop()
        self.uart.connect()
        self.uart.add_stream_callback(self._on_stream_frame)

    async def close(self):
        if self._closed:
            return
        self._closed = True
        self._closing = True

        clients = list(self._stream_clients)
        self._stream_clients.clear()
        for queue, ws in clients:
            with contextlib.suppress(Exception):
                queue.put_nowait(None)
            if not ws.closed:
                with contextlib.suppress(Exception):
                    await ws.close(code=1001, message=b"router shutting down")

        with contextlib.suppress(Exception):
            self.uart.remove_stream_callback(self._on_stream_frame)
        with contextlib.suppress(Exception):
            self.uart.close()

    async def handle_http(self, request: web.Request) -> web.StreamResponse:
        path = request.match_info.get("path", "")
        if request.method not in {"GET", "HEAD", "POST"}:
            raise web.HTTPMethodNotAllowed(request.method, ["GET", "HEAD", "POST"])
        method = "GET" if request.method == "HEAD" else request.method
        if method == "GET" and path in {"get_transport", "api/v6/device/transport"}:
            return web.json_response({"transport": "uart"})

        if method == "POST" and path in {
            "api/v6/updates/controller",
            "api/v6/updates/sensors/application",
            "api/v6/updates/partition",
            "api/v6/updates/start",
            "api/v6/updates/sensors/flash",
            "update_firmware",
            "update_sensor_application",
            "upload_partition",
            "trigger_webupdate",
            "flash_sensor_firmware",
        }:
            return web.Response(
                status=501,
                content_type="text/plain",
                text="updates are not supported over the UART router",
            )

        body = await request.read()
        asset_type = ASSET_TYPES.get(pathlib.PurePosixPath(path).suffix) if method == "GET" and not path.startswith("api/") else None
        headers = {"Vary": "Accept-Encoding"} if asset_type else {}
        try:
            async with self._rpc_lock:
                response = None
                if asset_type and "gzip" in (token.strip().lower() for token in request.headers.get("Accept-Encoding", "").split(",")):
                    response = await asyncio.to_thread(self.uart.request, method, path + ".gz", body)
                    if response.status == 200:
                        headers.update({"Content-Type": asset_type, "Content-Encoding": "gzip"})
                if response is None or response.status == 404:
                    response = await asyncio.to_thread(self.uart.request, method, path, body)
        except UARTTimeoutError:
            return web.Response(status=504, text="")
        except (UARTProtocolError, OSError):
            return web.Response(status=502, text="")
        if response.content_type:
            headers.setdefault("Content-Type", response.content_type)
        return web.Response(status=response.status, headers=headers, body=response.body)

    async def handle_stream(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)

        owner = None
        if request.query.get("passive") == "1":
            try:
                async with self._rpc_lock:
                    status = await asyncio.to_thread(self.uart.request, "GET", "api/v6/stream/status")
                owner = json.loads(status.body).get("transport") if status.status == 200 else None
            except (OSError, UARTProtocolError, ValueError, AttributeError):
                owner = None
            if owner not in ("none", "uart"):
                await ws.send_json({"type": "stream_busy"})
                await ws.close()
                return ws

        queue = asyncio.Queue(maxsize=64)
        client = (queue, ws)
        self._stream_clients.add(client)
        self.logger.info("Local sensor-stream WebSocket client connected")

        async def send_frames():
            while True:
                payload = await queue.get()
                if payload is None:
                    return
                await ws.send_bytes(payload)

        async def read_until_close():
            async for _ in ws:
                pass

        tasks = []
        try:
            if owner != "uart" or len(self._stream_clients) == 1:
                async with self._rpc_lock:
                    self.uart.enable_sensor_stream()
            tasks = [asyncio.create_task(send_frames()), asyncio.create_task(read_until_close())]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self._stream_clients.discard(client)
            if not self._closing and not self._stream_clients:
                with contextlib.suppress(Exception):
                    self.uart.disable_sensor_stream()
            if not ws.closed:
                with contextlib.suppress(Exception):
                    await ws.close()
            self.logger.info("Local sensor-stream WebSocket client disconnected")

        return ws

    def _on_stream_frame(self, payload: bytes):
        if self._closing or self._loop is None:
            return
        self._loop.call_soon_threadsafe(self._distribute_frame, payload)

    def _distribute_frame(self, payload):
        for queue, ws in list(self._stream_clients):
            if queue.full():
                # End a lagging client's stream rather than silently losing records.
                self._stream_clients.discard((queue, ws))
                if not ws.closed:
                    asyncio.create_task(ws.close(code=1013, message=b"Client cannot keep up"))
            else:
                queue.put_nowait(payload)


def build_app(router: UARTRouter) -> web.Application:
    app = web.Application()
    app.router.add_get("/api/v6/stream", router.handle_stream)
    app.router.add_get("/stream", router.handle_stream)
    app.router.add_get("/csi", router.handle_stream)
    app.router.add_route("*", "/{path:.*}", router.handle_http)

    async def on_startup(app):
        await router.start()

    async def on_cleanup(app):
        await router.close()

    app.on_startup.append(on_startup)
    app.on_shutdown.append(on_cleanup)
    app.on_cleanup.append(on_cleanup)
    return app


def main(argv=None):
    parser = argparse.ArgumentParser(description="Expose an ESPARGOS UART link as a local HTTP/WebSocket endpoint")
    parser.add_argument("uart_host", help='UART host specifier, for example "uart:/dev/ttyUSB0"')
    parser.add_argument("--listen-host", default="127.0.0.1", help="Local listen address")
    parser.add_argument("--listen-port", type=int, default=8400, help="Local listen port")
    args = parser.parse_args(argv)
    if not is_uart_host(args.uart_host):
        parser.error('uart_host must be a UART host specifier such as "uart:/dev/ttyUSB0"')

    router = UARTRouter(args.uart_host)
    app = build_app(router)
    web.run_app(app, host=args.listen_host, port=args.listen_port)


if __name__ == "__main__":
    main()
