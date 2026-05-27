"""Shared browser-backed emulator viewer contracts."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable, Sequence

from emulator_qa_logcat_input import ViewerInput
from emulator_qa_logcat_screen import ScreenStream
from emulator_qa_logcat_static import ViewerStaticConfig
from emulator_qa_logcat_transport import open_process_stream
from emulator_qa_scrcpy import prepare_scrcpy_server

RunAdb = Callable[[Sequence[str]], Awaitable[tuple[int, str]]]
RunRaw = Callable[[Sequence[str]], Awaitable[tuple[int, bytes]]]

LOGCAT_SERVER_DEFAULT_PORT = 0
LOGCAT_MAX_BUFFER_LINES_DEFAULT = 20000


class ScrcpyState:
    def __init__(
        self, session, adb_path: str, container_name: str | None, scrcpy_server_path: Path | None
    ) -> None:
        self.session = session
        self.adb_path = adb_path
        self.container_name = container_name
        self.scrcpy_server_path = scrcpy_server_path
        self.available = scrcpy_server_path is not None
        self.prepared = False
        self._lock = asyncio.Lock()

    async def ensure_prepared(self) -> bool:
        if not self.available:
            return False
        if self.prepared:
            return True
        async with self._lock:
            if self.prepared:
                return True
            self.prepared = await prepare_scrcpy_server(
                self.session,
                adb_path=self.adb_path,
                container_name=self.container_name,
                scrcpy_server_path=self.scrcpy_server_path,
            )
            return self.prepared


@dataclass
class ViewerBackend:
    session: object | None
    adb_path: str
    container_name: str | None
    screen_size: tuple[int, int]
    screen_backend: str
    scrcpy_server_path: Path | None
    scrcpy_version: str
    run_adb: RunAdb
    run_raw: RunRaw
    viewer_theme: str = "system"
    viewer_logcat_open: bool = False
    viewer_viewstream_open: bool = True

    def input(self) -> ViewerInput:
        return ViewerInput(self.run_adb)

    def screen(self) -> ScreenStream:
        scrcpy_state = ScrcpyState(
            self.session,
            self.adb_path,
            self.container_name,
            self.scrcpy_server_path if self.screen_backend == "scrcpy" else None,
        )
        return ScreenStream(
            self.session,
            self.adb_path,
            self.screen_size,
            self.screen_backend,
            scrcpy_state,
            self.scrcpy_version,
            self.container_name,
            self.run_raw,
        )

    def static_config(self, screen: ScreenStream) -> ViewerStaticConfig:
        return ViewerStaticConfig(
            self.screen_size,
            self.screen_backend,
            screen.scrcpy_available,
            self.viewer_theme,
            self.viewer_logcat_open,
            self.viewer_viewstream_open,
        )

    def open_logcat_stream(self):
        return open_process_stream(
            self.session, [self.adb_path, "logcat", "-v", "threadtime"], self.container_name
        )


async def start_logcat_viewer(
    *, backend: ViewerBackend, host: str, port: int, max_buffer_lines: int
):
    from emulator_qa_logcat import start_logcat_viewer as start

    return await start(backend=backend, host=host, port=port, max_buffer_lines=max_buffer_lines)


async def close_logcat_viewer_server(server: asyncio.Server) -> None:
    from emulator_qa_logcat_server import close_logcat_viewer_server as close

    await close(server)
