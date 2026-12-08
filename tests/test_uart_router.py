import asyncio
import gzip
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import Mock

from aiohttp.test_utils import TestClient, TestServer

from espargos.hardware.uart import UARTClient, UARTControlResponse

spec = importlib.util.spec_from_file_location("uart_router", Path(__file__).resolve().parents[1] / "tools/espargos-uart-router.py")
router_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(router_module)


class RouterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        router = router_module.UARTRouter("uart:test")
        self.uart = router.uart = Mock(spec=UARTClient)
        self.client = TestClient(TestServer(router_module.build_app(router)))
        self.addAsyncCleanup(self.client.close)
        await self.client.start_server()

    async def test_close_releases_a_quiet_stream_after_the_last_client(self):
        disabled = asyncio.Event()
        self.uart.disable_sensor_stream.side_effect = disabled.set
        first = await self.client.ws_connect("/api/v6/stream")
        second = await self.client.ws_connect("/csi")
        await asyncio.wait_for(first.close(), 1)
        self.assertFalse(disabled.is_set())
        await asyncio.wait_for(second.close(), 1)
        await asyncio.wait_for(disabled.wait(), 1)

    async def test_passive_open_checks_whether_ethernet_has_taken_over(self):
        first = await self.client.ws_connect("/stream")
        self.uart.request.return_value = UARTControlResponse(200, "application/json", b'{"transport":"udp"}')
        passive = await self.client.ws_connect("/api/v6/stream?passive=1")
        self.assertEqual(await passive.receive_json(), {"type": "stream_busy"})
        self.uart.enable_sensor_stream.assert_called_once()
        await passive.close()
        await first.close()

    async def test_sensor_provisioning_uses_the_onboard_image(self):
        path = "api/v6/updates/sensors/flash"
        selection = b'{"sensor":"all"}'
        self.uart.request.return_value = UARTControlResponse(202, "application/json", b'{"state":"running"}')
        response = await self.client.post("/" + path, data=selection)
        self.assertEqual(response.status, 202)
        self.uart.request.assert_called_once_with("POST", path, selection)
        self.assertEqual((await self.client.post("/api/v6/updates/sensors/application", data=b"image")).status, 501)
        self.assertEqual(self.uart.request.call_count, 1)

    async def test_precompressed_assets_and_plain_fallback(self):
        asset = b"export const value = 42;"
        self.uart.request.return_value = UARTControlResponse(200, "text/plain", gzip.compress(asset))
        response = await self.client.get("/bundle.js")
        self.assertEqual(await response.read(), asset)
        self.assertEqual(response.content_type, "text/javascript")
        self.assertEqual(response.headers["Content-Encoding"], "gzip")
        self.uart.request.assert_called_once_with("GET", "bundle.js.gz", b"")

        self.uart.request.side_effect = [UARTControlResponse(404, "text/plain", b""), UARTControlResponse(200, "text/javascript", asset)]
        response = await self.client.get("/older.js")
        self.assertNotIn("Content-Encoding", response.headers)
        self.assertEqual(await response.read(), asset)
        self.uart.request.assert_called_with("GET", "older.js", b"")

    async def test_head_and_unsupported_methods_never_issue_a_post(self):
        self.uart.request.return_value = UARTControlResponse(200, "text/plain", b"test")
        response = await self.client.head("/api/v6/device")
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.read(), b"")
        self.assertEqual((await self.client.delete("/api/v6/device")).status, 405)
        self.uart.request.assert_called_once_with("GET", "api/v6/device", b"")
