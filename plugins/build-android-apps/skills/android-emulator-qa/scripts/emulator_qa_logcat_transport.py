"""Local process stream adapters for emulator QA scripts."""

from __future__ import annotations

import asyncio
import contextlib
from typing import Sequence


class PipeClosedError(Exception):
    pass


class _LocalStream:
    def __init__(self, command: Sequence[str]) -> None:
        self.command = list(command)
        self.process: asyncio.subprocess.Process | None = None

    async def __aenter__(self):
        self.process = await asyncio.create_subprocess_exec(
            *self.command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        return self

    async def __aexit__(self, *_exc) -> None:
        if self.process is None:
            return
        if self.process.returncode is None:
            self.process.terminate()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.process.wait(), timeout=1)
        if self.process.returncode is None:
            self.process.kill()
        with contextlib.suppress(Exception):
            await self.process.wait()

    async def read(self, *, timeout):
        assert self.process is not None
        assert self.process.stdout is not None
        try:
            data = await asyncio.wait_for(self.process.stdout.read(64 * 1024), timeout)
        except asyncio.TimeoutError:
            return b""
        if data:
            return data
        raise PipeClosedError()


@contextlib.asynccontextmanager
async def open_process_stream(session, command: Sequence[str], container_name: str | None):
    if session is None:
        async with _LocalStream(command) as stream:
            yield stream
        return
    raise RuntimeError("remote process streams are not supported by this package")


def shell_command(command: str) -> list[str]:
    return ["bash", "-lc", command]
