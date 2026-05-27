"""Screen streaming routes for the emulator QA viewer."""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from dataclasses import dataclass
from typing import Awaitable, Callable, Sequence

from emulator_qa_logcat_http import http_response
from emulator_qa_scrcpy import stream_scrcpy_h264_response, stream_scrcpy_mp4_response

RunRaw = Callable[[Sequence[str]], Awaitable[tuple[int, bytes]]]


@dataclass
class ScreenStream:
    session: object
    adb_path: str
    screen_size: tuple[int, int]
    backend: str
    scrcpy_state: object
    scrcpy_version: str
    container_name: str | None
    run_raw: RunRaw

    @property
    def scrcpy_available(self) -> bool:
        return bool(getattr(self.scrcpy_state, "available", False))


async def handle_screen_route(
    writer: asyncio.StreamWriter, screen: ScreenStream, path: str
) -> bool:
    if path == "/screen.mp4":
        await _screen_mp4_response(writer, screen)
    elif path == "/screen.h264":
        await _screen_h264_response(writer, screen)
    elif path == "/screen.png":
        await _screen_png_response(writer, screen.adb_path, screen.run_raw)
    elif path == "/screenshot.png":
        await _screenshot_response(writer, screen.adb_path, screen.run_raw)
    else:
        return False
    return True


async def _screen_mp4_response(writer: asyncio.StreamWriter, screen: ScreenStream) -> None:
    if screen.backend == "scrcpy" and await screen.scrcpy_state.ensure_prepared():
        try:
            if await stream_scrcpy_mp4_response(
                writer,
                screen.session,
                adb_path=screen.adb_path,
                scrcpy_version=screen.scrcpy_version,
                container_name=screen.container_name,
            ):
                return
        except (ConnectionError, BrokenPipeError, asyncio.IncompleteReadError):
            return
        except Exception as exc:
            print(f"WARNING: scrcpy screen stream failed; falling back to screenrecord: {exc}")
            if writer.is_closing():
                return
    await _screenrecord_h264_response(writer, screen.adb_path, screen.run_raw)


async def _screen_h264_response(writer: asyncio.StreamWriter, screen: ScreenStream) -> None:
    if screen.backend == "scrcpy" and await screen.scrcpy_state.ensure_prepared():
        if await stream_scrcpy_h264_response(
            writer,
            screen.session,
            adb_path=screen.adb_path,
            scrcpy_version=screen.scrcpy_version,
            container_name=screen.container_name,
        ):
            return
    await http_response(
        writer, "404 Not Found", "text/plain; charset=utf-8", b"h264 live stream unavailable"
    )


async def _screenrecord_h264_response(
    writer: asyncio.StreamWriter, adb_path: str, run_raw: RunRaw
) -> None:
    device_recording = f"/data/local/tmp/android-viewer-screen-{uuid.uuid4().hex}.mp4"
    status = 1
    data = b""
    try:
        status, _ = await run_raw(
            [
                adb_path,
                "shell",
                "screenrecord",
                "--time-limit",
                "1",
                "--bit-rate",
                "8000000",
                device_recording,
            ]
        )
        if status == 0:
            status, data = await run_raw([adb_path, "exec-out", "cat", device_recording])
    except Exception as exc:
        print(f"WARNING: screenrecord capture failed: {exc}")
    finally:
        with contextlib.suppress(Exception):
            await run_raw([adb_path, "shell", "rm", "-f", device_recording])

    if status != 0 or not data:
        await http_response(
            writer,
            "500 Internal Server Error",
            "text/plain; charset=utf-8",
            b"h264 screen capture failed",
        )
        return

    headers = (
        "HTTP/1.1 200 OK\r\n"
        "Content-Type: video/mp4\r\n"
        "X-Screen-Backend: screenrecord\r\n"
        f"Content-Length: {len(data)}\r\n"
        "Cache-Control: no-store\r\n"
        "Connection: close\r\n"
        "\r\n"
    ).encode("utf-8")
    writer.write(headers)
    writer.write(data)
    await writer.drain()


async def _screenshot_response(
    writer: asyncio.StreamWriter, adb_path: str, run_raw: RunRaw
) -> None:
    status, data = await run_raw([adb_path, "exec-out", "screencap", "-p"])
    if status != 0 or not data:
        await http_response(
            writer, "500 Internal Server Error", "text/plain; charset=utf-8", b"screenshot failed"
        )
        return

    headers = (
        "HTTP/1.1 200 OK\r\n"
        "Content-Type: image/png\r\n"
        f"Content-Length: {len(data)}\r\n"
        "Cache-Control: no-store\r\n"
        f'Content-Disposition: attachment; filename="emulator-{time.strftime("%Y%m%d-%H%M%S")}.png"\r\n'
        "Connection: close\r\n"
        "\r\n"
    ).encode("utf-8")
    writer.write(headers)
    writer.write(data)
    await writer.drain()


async def _screen_png_response(
    writer: asyncio.StreamWriter, adb_path: str, run_raw: RunRaw
) -> None:
    status, data = await run_raw([adb_path, "exec-out", "screencap", "-p"])
    if status != 0 or not data:
        await http_response(
            writer,
            "500 Internal Server Error",
            "text/plain; charset=utf-8",
            b"screen capture failed",
        )
        return
    await http_response(writer, "200 OK", "image/png", data)
