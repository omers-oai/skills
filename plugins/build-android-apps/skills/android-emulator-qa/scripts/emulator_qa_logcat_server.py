"""HTTP server and route dispatch for the emulator QA viewer."""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

from emulator_qa_logcat_http import http_response
from emulator_qa_logcat_input import ViewerInput, handle_input_route
from emulator_qa_logcat_screen import ScreenStream, handle_screen_route
from emulator_qa_logcat_static import ViewerStaticConfig, handle_static_route

REQUEST_TASKS_ATTR = "_codex_request_tasks"
REQUEST_LINE_TIMEOUT_SECONDS = 5
HEADER_TIMEOUT_SECONDS = 5
MAX_REQUEST_LINE_BYTES = 8 * 1024
MAX_HEADER_LINE_BYTES = 8 * 1024
MAX_HEADER_BYTES = 32 * 1024
MAX_HEADER_LINES = 100


@dataclass
class LogcatViewerContext:
    static: ViewerStaticConfig
    screen: ScreenStream
    input: ViewerInput


@dataclass
class _HttpRequest:
    method: str
    target: str


class _BadHttpRequest(Exception):
    pass


class _HttpRequestTimeout(Exception):
    pass


async def bind_logcat_server(
    host: str,
    port: int,
    store,
    context: LogcatViewerContext,
):
    request_tasks: set[asyncio.Task] = set()
    try:
        server = await asyncio.start_server(
            lambda reader, writer: _track_logcat_request(
                request_tasks,
                reader,
                writer,
                store,
                context,
            ),
            host,
            port,
        )
        setattr(server, REQUEST_TASKS_ATTR, request_tasks)
        return server
    except OSError:
        if port == 0:
            raise
        print(f"Viewer port {port} is busy; using an available port instead.")
        server = await asyncio.start_server(
            lambda reader, writer: _track_logcat_request(
                request_tasks,
                reader,
                writer,
                store,
                context,
            ),
            host,
            0,
        )
        setattr(server, REQUEST_TASKS_ATTR, request_tasks)
        return server


def _track_logcat_request(request_tasks: set[asyncio.Task], *args) -> None:
    task = asyncio.create_task(_handle_logcat_request(*args))
    request_tasks.add(task)
    task.add_done_callback(request_tasks.discard)


async def close_logcat_viewer_server(server: asyncio.Server) -> None:
    server.close()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await asyncio.wait_for(server.wait_closed(), timeout=2)
    request_tasks = getattr(server, REQUEST_TASKS_ATTR, set())
    for task in list(request_tasks):
        task.cancel()
    if request_tasks:
        await asyncio.gather(*request_tasks, return_exceptions=True)


async def _handle_logcat_request(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    store,
    context: LogcatViewerContext,
) -> None:
    try:
        request = await _read_http_request(reader)
        if request is None:
            return

        if request.method != "GET":
            await http_response(
                writer, "405 Method Not Allowed", "text/plain; charset=utf-8", b"method not allowed"
            )
            return

        url = urlsplit(request.target)
        await _dispatch_logcat_request(writer, store, context, url.path, parse_qs(url.query))
    except _BadHttpRequest:
        await _safe_http_response(writer, "400 Bad Request", b"bad request")
    except _HttpRequestTimeout:
        await _safe_http_response(writer, "408 Request Timeout", b"request timeout")
    except (ConnectionError, asyncio.IncompleteReadError, BrokenPipeError):
        pass
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(writer.wait_closed(), timeout=1)


async def _read_http_request(reader: asyncio.StreamReader) -> _HttpRequest | None:
    line = await _read_http_line(
        reader,
        limit=MAX_REQUEST_LINE_BYTES,
        timeout=REQUEST_LINE_TIMEOUT_SECONDS,
        allow_empty=True,
    )
    if not line:
        return None

    request = _parse_request_line(line)
    await _read_headers(reader)
    return request


async def _read_http_line(
    reader: asyncio.StreamReader,
    *,
    limit: int,
    timeout: float,
    allow_empty: bool = False,
) -> bytes:
    try:
        line = await asyncio.wait_for(reader.readline(), timeout=timeout)
    except asyncio.TimeoutError as exc:
        raise _HttpRequestTimeout from exc
    except ValueError as exc:
        raise _BadHttpRequest from exc

    if not line and allow_empty:
        return line
    if not line or len(line) > limit or not line.endswith(b"\n"):
        raise _BadHttpRequest
    return line


def _parse_request_line(line: bytes) -> _HttpRequest:
    try:
        text = line.decode("ascii").rstrip("\r\n")
    except UnicodeDecodeError as exc:
        raise _BadHttpRequest from exc

    parts = text.split()
    if len(parts) != 3:
        raise _BadHttpRequest

    method, target, version = parts
    if not _is_http_token(method) or not target or not version.startswith("HTTP/"):
        raise _BadHttpRequest
    return _HttpRequest(method=method, target=target)


async def _read_headers(reader: asyncio.StreamReader) -> None:
    header_bytes = 0
    header_lines = 0
    deadline = asyncio.get_running_loop().time() + HEADER_TIMEOUT_SECONDS

    while True:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise _HttpRequestTimeout

        line = await _read_http_line(reader, limit=MAX_HEADER_LINE_BYTES, timeout=remaining)
        if line in (b"\r\n", b"\n"):
            return

        header_lines += 1
        header_bytes += len(line)
        if header_lines > MAX_HEADER_LINES or header_bytes > MAX_HEADER_BYTES:
            raise _BadHttpRequest
        if b":" not in line.rstrip(b"\r\n"):
            raise _BadHttpRequest


def _is_http_token(value: str) -> bool:
    separators = set('()<>@,;:\\"/[]?={} \t')
    return bool(value) and all(32 < ord(char) < 127 and char not in separators for char in value)


async def _safe_http_response(writer: asyncio.StreamWriter, status: str, body: bytes) -> None:
    with contextlib.suppress(ConnectionError, asyncio.IncompleteReadError, BrokenPipeError):
        await http_response(writer, status, "text/plain; charset=utf-8", body)


async def _dispatch_logcat_request(
    writer: asyncio.StreamWriter,
    store,
    context: LogcatViewerContext,
    path: str,
    query: dict[str, list[str]],
) -> None:
    if await handle_static_route(writer, store, context.static, path, query):
        return
    if await handle_screen_route(writer, context.screen, path):
        return
    if await handle_input_route(writer, context.input, path, query):
        return
    await http_response(writer, "404 Not Found", "text/plain; charset=utf-8", b"not found")
