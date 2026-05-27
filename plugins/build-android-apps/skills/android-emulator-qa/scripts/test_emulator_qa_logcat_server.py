"""Focused HTTP hardening tests for the emulator QA viewer server."""

from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import emulator_qa_logcat_server as server


class _Store:
    device = "emulator"
    max_buffer_lines = 10

    def snapshot(self, limit):
        return []

    def subscribe(self):
        return asyncio.Queue()

    def unsubscribe(self, queue):
        pass


class LogcatServerHttpHardeningTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._old_limits = {
            "REQUEST_LINE_TIMEOUT_SECONDS": server.REQUEST_LINE_TIMEOUT_SECONDS,
            "HEADER_TIMEOUT_SECONDS": server.HEADER_TIMEOUT_SECONDS,
            "MAX_HEADER_LINES": server.MAX_HEADER_LINES,
            "MAX_HEADER_BYTES": server.MAX_HEADER_BYTES,
        }
        server.REQUEST_LINE_TIMEOUT_SECONDS = 0.05
        server.HEADER_TIMEOUT_SECONDS = 0.05
        server.MAX_HEADER_LINES = 2
        server.MAX_HEADER_BYTES = 64
        self.adb_calls: list[list[str]] = []
        self.raw_calls: list[list[str]] = []

        async def run_adb(command: list[str]) -> tuple[int, str]:
            self.adb_calls.append(command)
            return 0, ""

        async def run_raw(command: list[str]) -> tuple[int, bytes]:
            self.raw_calls.append(command)
            return 0, b"\x89PNG\r\n\x1a\n"

        context = server.LogcatViewerContext(
            static=server.ViewerStaticConfig((1, 1), "png", False),
            screen=server.ScreenStream(
                session=object(),
                adb_path="adb",
                screen_size=(1, 1),
                backend="png",
                scrcpy_state=object(),
                scrcpy_version="",
                container_name=None,
                run_raw=run_raw,
            ),
            input=server.ViewerInput(run_adb),
        )
        self.server = await server.bind_logcat_server("127.0.0.1", 0, _Store(), context)
        self.host, self.port = self.server.sockets[0].getsockname()

    async def asyncTearDown(self) -> None:
        await server.close_logcat_viewer_server(self.server)
        for name, value in self._old_limits.items():
            setattr(server, name, value)

    async def test_malformed_request_line_returns_400(self) -> None:
        status = await self._request_status(b"GET\r\n\r\n")
        self.assertEqual(status, "HTTP/1.1 400 Bad Request")

    async def test_too_many_headers_returns_400(self) -> None:
        status = await self._request_status(
            b"GET /health HTTP/1.1\r\nHost: localhost\r\nAccept: */*\r\nX-Extra: no\r\n\r\n"
        )
        self.assertEqual(status, "HTTP/1.1 400 Bad Request")

    async def test_header_timeout_returns_408(self) -> None:
        status = await self._request_status(b"GET /health HTTP/1.1\r\nHost: localhost\r\n")
        self.assertEqual(status, "HTTP/1.1 408 Request Timeout")

    async def test_non_get_method_returns_405(self) -> None:
        status = await self._request_status(b"POST /health HTTP/1.1\r\nHost: localhost\r\n\r\n")
        self.assertEqual(status, "HTTP/1.1 405 Method Not Allowed")

    async def test_normal_viewer_routes_pass_under_limits(self) -> None:
        requests = [
            b"GET / HTTP/1.1\r\nHost: localhost\r\nAccept: text/html\r\n\r\n",
            b"GET /health HTTP/1.1\r\nHost: localhost\r\nAccept: */*\r\n\r\n",
            b"GET /screen.png?t=1 HTTP/1.1\r\nHost: localhost\r\nAccept: image/png\r\n\r\n",
            b"GET /tap?x=12.9&y=45.1 HTTP/1.1\r\nHost: localhost\r\nAccept: */*\r\n\r\n",
            b"GET /text?text=hello%20world HTTP/1.1\r\nHost: localhost\r\nAccept: */*\r\n\r\n",
        ]

        for request in requests:
            with self.subTest(request=request.splitlines()[0]):
                self.assertEqual(await self._request_status(request), "HTTP/1.1 200 OK")

        self.assertEqual(
            [
                ["shell", "input", "tap", "12", "45"],
                ["shell", "input", "text", "hello%sworld"],
            ],
            self.adb_calls,
        )
        self.assertEqual([["adb", "exec-out", "screencap", "-p"]], self.raw_calls)

    async def _request_status(self, payload: bytes) -> str:
        reader, writer = await asyncio.open_connection(self.host, self.port)
        writer.write(payload)
        await writer.drain()
        try:
            data = await asyncio.wait_for(reader.read(4096), timeout=1)
        finally:
            writer.close()
            await writer.wait_closed()
        return data.splitlines()[0].decode("ascii")


if __name__ == "__main__":
    unittest.main()
