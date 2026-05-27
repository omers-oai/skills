#!/usr/bin/env python3
"""Focused tests for Android viewer streaming helpers."""

from __future__ import annotations

import asyncio
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from emulator_qa_logcat_screen import _screenrecord_h264_response
from emulator_qa_logcat_transport import PipeClosedError
from emulator_qa_scrcpy import (
    DEVICE_SCRCPY_SERVER_PATH,
    _LocalScrcpySocketStream,
    _pump_ffmpeg_to_http,
    _run_scrcpy_ffmpeg_pumps,
    _scrcpy_server_command,
)


class FakeWriter:
    def __init__(self) -> None:
        self.data = bytearray()
        self.drains = 0

    def write(self, data: bytes) -> None:
        self.data.extend(data)

    async def drain(self) -> None:
        self.drains += 1

    def is_closing(self) -> bool:
        return False


class FakeSocketReader:
    def __init__(self, *chunks: bytes) -> None:
        self.chunks = list(chunks)

    async def read(self, _limit: int) -> bytes:
        return self.chunks.pop(0) if self.chunks else b""


class FakeSocketWriter:
    def __init__(self) -> None:
        self.closed = False
        self.waited = False

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        self.waited = True


class FakeStdout:
    def __init__(self, *chunks: bytes) -> None:
        self.chunks = list(chunks)

    async def read(self, _limit: int) -> bytes:
        return self.chunks.pop(0) if self.chunks else b""


class FakeFfmpegProcess:
    def __init__(self, *chunks: bytes) -> None:
        self.stdout = FakeStdout(*chunks)


class ResettingWriter(FakeWriter):
    async def drain(self) -> None:
        raise ConnectionResetError("client disconnected")


class ScreenrecordFallbackTest(unittest.IsolatedAsyncioTestCase):
    async def test_screenrecord_uses_direct_adb_calls_and_cleans_up(self) -> None:
        calls: list[list[str]] = []

        async def run_raw(command):
            calls.append(list(command))
            if command[1:3] == ["exec-out", "cat"]:
                return 0, b"mp4data"
            return 0, b""

        writer = FakeWriter()
        with mock.patch(
            "emulator_qa_logcat_screen.uuid.uuid4", return_value=types.SimpleNamespace(hex="abc123")
        ):
            await _screenrecord_h264_response(writer, "adb", run_raw)

        remote_path = "/data/local/tmp/android-viewer-screen-abc123.mp4"
        self.assertEqual(
            calls,
            [
                [
                    "adb",
                    "shell",
                    "screenrecord",
                    "--time-limit",
                    "1",
                    "--bit-rate",
                    "8000000",
                    remote_path,
                ],
                ["adb", "exec-out", "cat", remote_path],
                ["adb", "shell", "rm", "-f", remote_path],
            ],
        )
        self.assertIn(b"HTTP/1.1 200 OK", writer.data)
        self.assertIn(b"Content-Type: video/mp4", writer.data)
        self.assertIn(b"X-Screen-Backend: screenrecord", writer.data)
        self.assertTrue(writer.data.endswith(b"mp4data"))

    async def test_screenrecord_failure_returns_500_and_still_cleans_up(self) -> None:
        calls: list[list[str]] = []

        async def run_raw(command):
            calls.append(list(command))
            if command[1:3] == ["shell", "screenrecord"]:
                return 1, b"screenrecord failed"
            return 0, b""

        writer = FakeWriter()
        with mock.patch(
            "emulator_qa_logcat_screen.uuid.uuid4", return_value=types.SimpleNamespace(hex="def456")
        ):
            await _screenrecord_h264_response(writer, "adb", run_raw)

        remote_path = "/data/local/tmp/android-viewer-screen-def456.mp4"
        self.assertEqual(
            calls,
            [
                [
                    "adb",
                    "shell",
                    "screenrecord",
                    "--time-limit",
                    "1",
                    "--bit-rate",
                    "8000000",
                    remote_path,
                ],
                ["adb", "shell", "rm", "-f", remote_path],
            ],
        )
        self.assertIn(b"HTTP/1.1 500 Internal Server Error", writer.data)
        self.assertIn(b"h264 screen capture failed", writer.data)


class ScrcpyHelperTest(unittest.IsolatedAsyncioTestCase):
    def test_scrcpy_server_command_has_no_host_shell(self) -> None:
        command = _scrcpy_server_command("/tmp/adb", "2.3")

        self.assertEqual(command[0:2], ["/tmp/adb", "shell"])
        self.assertNotIn("bash", command)
        self.assertNotIn("perl", command)
        self.assertIn(f"CLASSPATH={DEVICE_SCRCPY_SERVER_PATH}", command)
        self.assertIn("com.genymobile.scrcpy.Server", command)
        self.assertIn("raw_stream=true", command)

    async def test_local_scrcpy_stream_returns_prefetched_byte_then_socket_data(self) -> None:
        writer = FakeSocketWriter()
        stream = _LocalScrcpySocketStream(FakeSocketReader(b"tail"), writer, b"h")

        self.assertEqual(await stream.read(timeout=None), b"h")
        self.assertEqual(await stream.read(timeout=None), b"tail")
        with self.assertRaises(PipeClosedError):
            await stream.read(timeout=None)

        await stream.close()
        self.assertTrue(writer.closed)
        self.assertTrue(writer.waited)

    async def test_ffmpeg_http_pump_treats_client_disconnect_as_stream_end(self) -> None:
        headers_sent = [False]

        result = await _pump_ffmpeg_to_http(
            FakeFfmpegProcess(b"mp4"), ResettingWriter(), b"video/mp4", headers_sent
        )

        self.assertFalse(result)
        self.assertFalse(headers_sent[0])

    async def test_scrcpy_pumps_cancel_input_when_http_output_finishes(self) -> None:
        input_cancelled = False

        async def pump_input(_stream, _ffmpeg_process):
            nonlocal input_cancelled
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                input_cancelled = True
                raise

        async def pump_output(_ffmpeg_process, _writer, _content_type, _headers_sent):
            return True

        with (
            mock.patch("emulator_qa_scrcpy._pump_scrcpy_to_ffmpeg", side_effect=pump_input),
            mock.patch("emulator_qa_scrcpy._pump_ffmpeg_to_http", side_effect=pump_output),
        ):
            result = await _run_scrcpy_ffmpeg_pumps(object(), object(), FakeWriter(), [False])

        self.assertTrue(result)
        self.assertTrue(input_cancelled)


if __name__ == "__main__":
    unittest.main()
