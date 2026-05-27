#!/usr/bin/env python3
"""Local logcat and emulator viewer for Android QA sessions."""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
import traceback
from collections import deque

from emulator_qa_logcat_server import LogcatViewerContext, bind_logcat_server
from emulator_qa_logcat_transport import PipeClosedError
from emulator_qa_viewer import (
    LOGCAT_MAX_BUFFER_LINES_DEFAULT,
    LOGCAT_SERVER_DEFAULT_PORT,
    RunAdb,
    ViewerBackend,
)

__all__ = [
    "LOGCAT_MAX_BUFFER_LINES_DEFAULT",
    "LOGCAT_SERVER_DEFAULT_PORT",
    "ViewerBackend",
    "start_logcat_viewer",
]
LOGCAT_LINE_RE = re.compile(
    r"^(\d\d-\d\d\s+\d\d:\d\d:\d\d\.\d+)\s+(\d+)\s+(\d+)\s+([VDIWEAF])\s+([^:]+):\s?(.*)$"
)


class LogcatStore:
    def __init__(self, max_buffer_lines: int, device: str) -> None:
        self.max_buffer_lines = max_buffer_lines
        self._lines = deque(maxlen=max_buffer_lines)
        self._queues: set[asyncio.Queue] = set()
        self._partial = ""
        self._seq = 0
        self._process_names: dict[str, str] = {}
        self.device = device

    def append_bytes(self, data: bytes) -> None:
        text = self._partial + data.decode("utf-8", errors="replace")
        lines = text.splitlines(keepends=True)
        self._partial = ""

        for line in lines:
            if line.endswith(("\n", "\r")):
                self.append_line(line.rstrip("\r\n"))
            else:
                self._partial = line

    def append_line(self, text: str) -> None:
        self._seq += 1
        parts = _logcat_parts(text)
        item = {
            "seq": self._seq,
            "text": text,
            **parts,
        }
        if item.get("pid"):
            item["package"] = self._process_names.get(item["pid"], "")
        self._lines.append(item)
        for queue in list(self._queues):
            try:
                queue.put_nowait(item)
            except asyncio.QueueFull:
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
                with contextlib.suppress(asyncio.QueueFull):
                    queue.put_nowait(item)

    def snapshot(self, limit: int) -> list[dict]:
        if limit <= 0:
            return []
        return list(self._lines)[-limit:]

    def subscribe(self) -> asyncio.Queue:
        queue = asyncio.Queue(maxsize=2000)
        self._queues.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._queues.discard(queue)

    def set_process_names(self, process_names: dict[str, str]) -> None:
        self._process_names = process_names


def _logcat_parts(text: str) -> dict[str, str]:
    match = LOGCAT_LINE_RE.match(text)
    if not match:
        return {"level": "I"}
    year = time.localtime().tm_year
    return {
        "time": f"{year}-{match.group(1)}",
        "pid": match.group(2),
        "tid": match.group(3),
        "level": match.group(4),
        "tag": match.group(5).strip(),
        "message": match.group(6),
    }


async def _stream_logcat(backend: ViewerBackend, store: LogcatStore) -> None:
    while True:
        try:
            async with backend.open_logcat_stream() as pipe:
                while True:
                    try:
                        data = await pipe.read(timeout=None)
                    except PipeClosedError:
                        break
                    if data:
                        store.append_bytes(data)
        except Exception as exc:
            if not _is_expected_logcat_startup_error(exc):
                store.append_line(
                    f"emulator_qa_logcat: failed to stream logcat: {type(exc).__name__}: {exc}"
                )
                traceback.print_exception(exc)
                raise
        await asyncio.sleep(1)


def _is_expected_logcat_startup_error(exc: Exception) -> bool:
    text = f"{type(exc).__name__}: {exc}".lower()
    return any(
        marker in text
        for marker in (
            "closed",
            "connect",
            "device",
            "offline",
            "pipe",
            "transport",
        )
    )


async def _refresh_logcat_process_names(run_adb: RunAdb, store: LogcatStore) -> None:
    while True:
        with contextlib.suppress(Exception):
            status, text = await run_adb(["shell", "ps", "-A", "-o", "PID,NAME"])
            if status != 0:
                status, text = await run_adb(["shell", "ps", "-A"])
            if status == 0:
                store.set_process_names(_parse_ps_process_names(text))
        await asyncio.sleep(3)


def _parse_ps_process_names(text: str) -> dict[str, str]:
    process_names: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.split()
        if not parts or "PID" in parts:
            continue
        if parts[0].isdigit():
            process_names[parts[0]] = parts[-1]
        elif len(parts) > 1 and parts[1].isdigit():
            process_names[parts[1]] = parts[-1]
    return process_names


async def start_logcat_viewer(
    *,
    backend: ViewerBackend,
    host: str,
    port: int,
    max_buffer_lines: int,
):
    screen = backend.screen()
    store = LogcatStore(max_buffer_lines, await _active_adb_device(backend.run_adb))
    context = LogcatViewerContext(
        static=backend.static_config(screen),
        screen=screen,
        input=backend.input(),
    )
    server = await bind_logcat_server(
        host,
        port,
        store,
        context,
    )
    bound_port = server.sockets[0].getsockname()[1]
    url = f"http://{host}:{bound_port}"
    task = asyncio.gather(
        _stream_logcat(backend, store),
        _refresh_logcat_process_names(backend.run_adb, store),
    )
    print(f"See your device at: {url}")
    return server, task, url


async def _active_adb_device(run_adb: RunAdb) -> str:
    with contextlib.suppress(Exception):
        status, text = await run_adb(["devices"])
        if status == 0:
            for line in text.splitlines()[1:]:
                parts = line.split()
                if len(parts) >= 2 and parts[1] == "device":
                    return parts[0]
    return "emulator"
