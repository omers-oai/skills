#!/usr/bin/env python3
"""scrcpy-backed screen streaming for the emulator viewer."""

from __future__ import annotations

import asyncio
import contextlib
import random
import shutil
from pathlib import Path
from typing import Sequence

from emulator_qa_logcat_transport import PipeClosedError

HOST_SCRCPY_SERVER_PATH = "/tmp/android-viewer-scrcpy-server.jar"
DEVICE_SCRCPY_SERVER_PATH = "/data/local/tmp/android-viewer-scrcpy-server.jar"


async def prepare_scrcpy_server(
    session,
    *,
    adb_path: str,
    container_name: str | None,
    scrcpy_server_path: Path | None,
) -> bool:
    if scrcpy_server_path is None:
        return False
    if not scrcpy_server_path.exists():
        print(
            f"WARNING: scrcpy server not found at {scrcpy_server_path}; falling back to screenrecord."
        )
        return False
    if session is None:
        Path(HOST_SCRCPY_SERVER_PATH).write_bytes(scrcpy_server_path.read_bytes())
        return await _push_scrcpy_server_to_device(session, adb_path, container_name)
    print("WARNING: remote scrcpy setup is not supported by this package.")
    return False


async def stream_scrcpy_mp4_response(
    writer: asyncio.StreamWriter,
    session,
    *,
    adb_path: str,
    scrcpy_version: str,
    container_name: str | None,
) -> bool:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        print("WARNING: ffmpeg not found; falling back to screenrecord.")
        return False

    ffmpeg_process = await _start_ffmpeg_mp4_process(ffmpeg)
    headers_sent = [False]

    try:
        return await _stream_scrcpy_mp4_through_ffmpeg(
            writer,
            session,
            adb_path=adb_path,
            scrcpy_version=scrcpy_version,
            container_name=container_name,
            ffmpeg_process=ffmpeg_process,
            headers_sent=headers_sent,
        )
    except (ConnectionError, BrokenPipeError, asyncio.IncompleteReadError, PipeClosedError):
        return headers_sent[0]
    except Exception as exc:
        print(f"WARNING: scrcpy live stream failed; falling back to screenrecord: {exc}")
        return headers_sent[0]
    finally:
        await _close_process(ffmpeg_process)


async def stream_scrcpy_h264_response(
    writer: asyncio.StreamWriter,
    session,
    *,
    adb_path: str,
    scrcpy_version: str,
    container_name: str | None,
) -> bool:
    headers_sent = False
    try:
        async with _open_scrcpy_stream(
            session,
            adb_path=adb_path,
            scrcpy_version=scrcpy_version,
            container_name=container_name,
        ) as stream:
            async for data in _read_stream(stream):
                if not headers_sent:
                    await _write_stream_headers(writer, b"video/H264")
                    headers_sent = True
                writer.write(data)
                await writer.drain()
        return headers_sent
    except (ConnectionError, BrokenPipeError, asyncio.IncompleteReadError, PipeClosedError):
        return headers_sent
    except Exception as exc:
        print(f"WARNING: scrcpy raw H264 stream failed; falling back to MP4 path: {exc}")
        return headers_sent


async def _start_ffmpeg_mp4_process(ffmpeg: str) -> asyncio.subprocess.Process:
    process = await asyncio.create_subprocess_exec(
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "h264",
        "-i",
        "pipe:0",
        "-an",
        "-c:v",
        "copy",
        "-movflags",
        "frag_keyframe+empty_moov+default_base_moof",
        "-flush_packets",
        "1",
        "-f",
        "mp4",
        "pipe:1",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    asyncio.create_task(_log_stderr(process.stderr, "scrcpy ffmpeg"))
    return process


async def _stream_scrcpy_mp4_through_ffmpeg(
    writer: asyncio.StreamWriter,
    session,
    *,
    adb_path: str,
    scrcpy_version: str,
    container_name: str | None,
    ffmpeg_process: asyncio.subprocess.Process,
    headers_sent: list[bool],
) -> bool:
    async with _open_scrcpy_stream(
        session,
        adb_path=adb_path,
        scrcpy_version=scrcpy_version,
        container_name=container_name,
    ) as stream:
        return await _run_scrcpy_ffmpeg_pumps(stream, ffmpeg_process, writer, headers_sent)


async def _run_scrcpy_ffmpeg_pumps(
    stream,
    ffmpeg_process: asyncio.subprocess.Process,
    writer: asyncio.StreamWriter,
    headers_sent: list[bool],
) -> bool:
    pump_input = asyncio.create_task(_pump_scrcpy_to_ffmpeg(stream, ffmpeg_process))
    pump_output = asyncio.create_task(
        _pump_ffmpeg_to_http(ffmpeg_process, writer, b"video/mp4", headers_sent)
    )
    done, pending = await asyncio.wait(
        {pump_input, pump_output}, return_when=asyncio.FIRST_COMPLETED
    )
    try:
        if pump_output in done:
            return pump_output.result()
        pump_input.result()
        return await pump_output
    finally:
        for task in pending:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


async def _write_stream_headers(writer: asyncio.StreamWriter, content_type: bytes) -> None:
    writer.write(
        b"HTTP/1.1 200 OK\r\n"
        b"Content-Type: " + content_type + b"\r\n"
        b"X-Screen-Backend: scrcpy\r\n"
        b"Cache-Control: no-store\r\n"
        b"Connection: close\r\n"
        b"\r\n"
    )
    await writer.drain()


async def _read_stream(stream):
    while True:
        try:
            data = await stream.read(timeout=None)
        except PipeClosedError:
            break
        if data:
            yield data


async def _pump_scrcpy_to_ffmpeg(stream, ffmpeg_process: asyncio.subprocess.Process) -> None:
    assert ffmpeg_process.stdin is not None
    try:
        async for data in _read_stream(stream):
            ffmpeg_process.stdin.write(data)
            await ffmpeg_process.stdin.drain()
    except PipeClosedError:
        pass
    finally:
        if not ffmpeg_process.stdin.is_closing():
            ffmpeg_process.stdin.close()
            with contextlib.suppress(Exception):
                await ffmpeg_process.stdin.wait_closed()


async def _pump_ffmpeg_to_http(
    ffmpeg_process: asyncio.subprocess.Process,
    writer: asyncio.StreamWriter,
    content_type: bytes,
    headers_sent: list[bool],
) -> bool:
    assert ffmpeg_process.stdout is not None
    try:
        while True:
            data = await ffmpeg_process.stdout.read(64 * 1024)
            if not data:
                break
            if not headers_sent[0]:
                await _write_stream_headers(writer, content_type)
                headers_sent[0] = True
            writer.write(data)
            await writer.drain()
    except (ConnectionError, BrokenPipeError, asyncio.IncompleteReadError):
        return headers_sent[0]
    return headers_sent[0]


async def _log_stderr(stderr: asyncio.StreamReader | None, label: str) -> None:
    if stderr is None:
        return
    detail = bytearray()
    while True:
        data = await stderr.read(4096)
        if not data:
            break
        detail.extend(data)
        if len(detail) > 16 * 1024:
            del detail[: len(detail) - 16 * 1024]
    text = detail.decode("utf-8", errors="replace").strip()
    if text:
        print(f"WARNING: {label}: {text}")


async def _close_process(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        process.terminate()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(process.wait(), timeout=1)
    if process.returncode is None:
        process.kill()
        with contextlib.suppress(Exception):
            await process.wait()


async def _push_scrcpy_server_to_device(session, adb_path: str, container_name: str | None) -> bool:
    if session is None:
        if await _run_silent_process(
            [adb_path, "push", HOST_SCRCPY_SERVER_PATH, DEVICE_SCRCPY_SERVER_PATH], timeout=30
        ):
            return True
        print("WARNING: failed to push scrcpy server to device; falling back to screenrecord.")
        return False
    print("WARNING: remote scrcpy setup is not supported by this package.")
    return False


async def _run_silent_process(command: Sequence[str], *, timeout: float) -> bool:
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return False
    try:
        await asyncio.wait_for(process.wait(), timeout)
    except asyncio.TimeoutError:
        process.kill()
        with contextlib.suppress(Exception):
            await process.wait()
        return False
    return process.returncode == 0


def _scrcpy_server_command(adb_path: str, scrcpy_version: str) -> list[str]:
    return [
        adb_path,
        "shell",
        f"CLASSPATH={DEVICE_SCRCPY_SERVER_PATH}",
        "app_process",
        "/",
        "com.genymobile.scrcpy.Server",
        scrcpy_version,
        "tunnel_forward=true",
        "audio=false",
        "control=false",
        "cleanup=false",
        "raw_stream=true",
        "max_fps=30",
        "video_bit_rate=4000000",
    ]


async def _launch_scrcpy_server(adb_path: str, scrcpy_version: str) -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec(
        *_scrcpy_server_command(adb_path, scrcpy_version),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )


async def _remove_scrcpy_forward(adb_path: str, port: int) -> None:
    await _run_silent_process([adb_path, "forward", "--remove", f"tcp:{port}"], timeout=5)


async def _create_scrcpy_forward(adb_path: str, port: int) -> bool:
    return await _run_silent_process(
        [adb_path, "forward", f"tcp:{port}", "localabstract:scrcpy"], timeout=5
    )


async def _wake_device(adb_path: str) -> None:
    await asyncio.sleep(0.4)
    await _run_silent_process([adb_path, "shell", "input", "keyevent", "224"], timeout=5)


async def _close_socket_writer(writer: asyncio.StreamWriter) -> None:
    writer.close()
    with contextlib.suppress(Exception):
        await writer.wait_closed()


async def _finish_wake_task(task: asyncio.Task[None]) -> None:
    if not task.done():
        task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


class _LocalScrcpySocketStream:
    def __init__(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, first_byte: bytes
    ) -> None:
        self.reader = reader
        self.writer = writer
        self._pending = bytearray(first_byte)

    async def read(self, *, timeout):
        if self._pending:
            data = bytes(self._pending)
            self._pending.clear()
            return data
        try:
            data = await asyncio.wait_for(self.reader.read(64 * 1024), timeout)
        except asyncio.TimeoutError:
            return b""
        if data:
            return data
        raise PipeClosedError()

    async def close(self) -> None:
        await _close_socket_writer(self.writer)


async def _connect_scrcpy_socket(adb_path: str, port: int) -> _LocalScrcpySocketStream:
    for _ in range(100):
        wake_task = asyncio.create_task(_wake_device(adb_path))
        writer = None
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            first_byte = await asyncio.wait_for(reader.readexactly(1), timeout=15)
            return _LocalScrcpySocketStream(reader, writer, first_byte)
        except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError):
            if writer is not None:
                await _close_socket_writer(writer)
            await asyncio.sleep(0.05)
        finally:
            await _finish_wake_task(wake_task)
    raise RuntimeError("scrcpy socket did not become ready")


@contextlib.asynccontextmanager
async def _open_scrcpy_stream(
    session, *, adb_path: str, scrcpy_version: str, container_name: str | None
):
    if session is not None:
        raise RuntimeError("remote scrcpy streams are not supported by this package")

    port = random.randint(20000, 50000)
    process = None
    stream = None
    await _remove_scrcpy_forward(adb_path, port)
    try:
        if not await _create_scrcpy_forward(adb_path, port):
            raise RuntimeError("failed to forward local scrcpy socket")
        process = await _launch_scrcpy_server(adb_path, scrcpy_version)
        stream = await _connect_scrcpy_socket(adb_path, port)
        yield stream
    finally:
        if stream is not None:
            await stream.close()
        await _remove_scrcpy_forward(adb_path, port)
        if process is not None:
            await _close_process(process)
