"""Static, event, and download routes for the emulator QA viewer."""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path

from emulator_qa_logcat_http import http_response
from emulator_qa_logcat_input import KEYBOARD_KEY_EVENTS

LOGCAT_HTML_PATH = Path(__file__).with_name("emulator_qa_viewer.html")
LOGCAT_JS_PATH = Path(__file__).with_name("emulator_qa_viewer.js")
LOGCAT_INPUT_JS_PATH = Path(__file__).with_name("emulator_qa_input.js")


@dataclass
class ViewerStaticConfig:
    screen_size: tuple[int, int]
    screen_backend: str
    scrcpy_available: bool
    theme: str = "system"
    logcat_open: bool = False
    viewstream_open: bool = True


async def handle_static_route(
    writer: asyncio.StreamWriter,
    store,
    config: ViewerStaticConfig,
    path: str,
    query: dict[str, list[str]],
) -> bool:
    if path == "/":
        await http_response(
            writer, "200 OK", "text/html; charset=utf-8", LOGCAT_HTML_PATH.read_bytes()
        )
    elif path == "/emulator_qa_viewer.js":
        await http_response(
            writer, "200 OK", "application/javascript; charset=utf-8", _logcat_js(config)
        )
    elif path == "/emulator_qa_input.js":
        await http_response(writer, "200 OK", "application/javascript; charset=utf-8", _input_js())
    elif path == "/events":
        await _sse_response(writer, store, _query_int(query, "limit", 2000, store.max_buffer_lines))
    elif path == "/dump":
        await _dump_response(
            writer,
            store,
            _query_int(query, "limit", store.max_buffer_lines, store.max_buffer_lines),
        )
    elif path == "/health":
        await http_response(writer, "200 OK", "text/plain; charset=utf-8", b"ok")
    else:
        return False
    return True


def _query_int(query: dict[str, list[str]], name: str, default: int, maximum: int) -> int:
    try:
        value = int(query.get(name, [str(default)])[0])
    except (TypeError, ValueError):
        return default
    return max(0, min(value, maximum))


def _logcat_js(config: ViewerStaticConfig) -> bytes:
    width, height = config.screen_size
    text = LOGCAT_JS_PATH.read_text(encoding="utf-8")
    text = text.replace("__SCREEN_WIDTH__", str(width))
    text = text.replace("__SCREEN_HEIGHT__", str(height))
    text = text.replace("__SCREEN_BACKEND__", json.dumps(config.screen_backend))
    text = text.replace("__SCRCPY_AVAILABLE__", json.dumps(config.scrcpy_available))
    text = text.replace("__VIEWER_THEME__", json.dumps(config.theme))
    text = text.replace("__LOGCAT_OPEN__", json.dumps(config.logcat_open))
    text = text.replace("__VIEWSTREAM_OPEN__", json.dumps(config.viewstream_open))
    return text.encode("utf-8")


def _input_js() -> bytes:
    text = LOGCAT_INPUT_JS_PATH.read_text(encoding="utf-8")
    text = text.replace(
        "__KEYBOARD_KEY_EVENTS__", json.dumps(KEYBOARD_KEY_EVENTS, separators=(",", ":"))
    )
    return text.encode("utf-8")


async def _sse_response(writer: asyncio.StreamWriter, store, limit: int) -> None:
    writer.write(
        b"HTTP/1.1 200 OK\r\n"
        b"Content-Type: text/event-stream; charset=utf-8\r\n"
        b"Cache-Control: no-store\r\n"
        b"Connection: keep-alive\r\n"
        b"X-Accel-Buffering: no\r\n"
        b"\r\n"
    )
    await writer.drain()

    for item in store.snapshot(limit):
        writer.write(_sse_item(item))
    await writer.drain()

    queue = store.subscribe()
    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=1)
                writer.write(_sse_item(item))
            except asyncio.TimeoutError:
                writer.write(b": keepalive\n\n")
            await writer.drain()
    finally:
        store.unsubscribe(queue)


def _sse_item(item: dict) -> bytes:
    return f"data: {json.dumps(item, separators=(',', ':'))}\n\n".encode("utf-8")


async def _dump_response(writer: asyncio.StreamWriter, store, limit: int) -> None:
    body = "\n".join(item["text"] for item in store.snapshot(limit)).encode("utf-8")
    filename = f"log-{_filename_part(store.device)}-{time.strftime('%Y%m%d-%H%M%S')}.log"
    headers = (
        f"HTTP/1.1 200 OK\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Cache-Control: no-store\r\n"
        f'Content-Disposition: attachment; filename="{filename}"\r\n'
        "Connection: close\r\n"
        "\r\n"
    ).encode("utf-8")
    writer.write(headers)
    writer.write(body)
    await writer.drain()


def _filename_part(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "-", value).strip("-")
    return cleaned or "emulator"
