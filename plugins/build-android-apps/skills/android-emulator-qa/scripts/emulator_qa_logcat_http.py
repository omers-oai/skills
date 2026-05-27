"""HTTP response helpers for the emulator QA viewer."""

from __future__ import annotations

import asyncio


async def http_response(
    writer: asyncio.StreamWriter, status: str, content_type: str, body: bytes
) -> None:
    headers = (
        f"HTTP/1.1 {status}\r\n"
        f"Content-Type: {content_type}\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Cache-Control: no-store\r\n"
        "Connection: close\r\n"
        "\r\n"
    ).encode("utf-8")
    writer.write(headers)
    writer.write(body)
    await writer.drain()
