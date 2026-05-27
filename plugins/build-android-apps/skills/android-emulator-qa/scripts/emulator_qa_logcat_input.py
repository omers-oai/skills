"""Input request handling for the emulator QA viewer."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Awaitable, Callable, Sequence

from emulator_qa_logcat_http import http_response

RunAdb = Callable[[Sequence[str]], Awaitable[tuple[int, str]]]

KEYBOARD_KEY_EVENTS = {
    "Enter": "KEYCODE_ENTER",
    "Backspace": "KEYCODE_DEL",
    "Delete": "KEYCODE_FORWARD_DEL",
    "Tab": "KEYCODE_TAB",
    "Escape": "KEYCODE_ESCAPE",
    "ArrowUp": "KEYCODE_DPAD_UP",
    "ArrowDown": "KEYCODE_DPAD_DOWN",
    "ArrowLeft": "KEYCODE_DPAD_LEFT",
    "ArrowRight": "KEYCODE_DPAD_RIGHT",
}
DEVICE_BUTTON_KEY_EVENTS = {
    "KEYCODE_POWER",
    "KEYCODE_VOLUME_UP",
    "KEYCODE_VOLUME_DOWN",
    "KEYCODE_BACK",
    "KEYCODE_HOME",
    "KEYCODE_APP_SWITCH",
}
ALLOWED_KEY_EVENTS = set(KEYBOARD_KEY_EVENTS.values()) | DEVICE_BUTTON_KEY_EVENTS
TOUCH_ACTIONS = {"DOWN", "MOVE", "UP"}


@dataclass
class ViewerInput:
    run_adb: RunAdb


async def handle_input_route(
    writer: asyncio.StreamWriter,
    viewer_input: ViewerInput,
    path: str,
    query: dict[str, list[str]],
) -> bool:
    if path == "/tap":
        await _tap_response(writer, query, viewer_input.run_adb)
    elif path == "/longpress":
        await _longpress_response(writer, query, viewer_input.run_adb)
    elif path == "/swipe":
        await _swipe_response(writer, query, viewer_input.run_adb)
    elif path == "/touch":
        await _touch_response(writer, query, viewer_input.run_adb)
    elif path == "/keyevent":
        await _keyevent_response(writer, query, viewer_input.run_adb)
    elif path == "/text":
        await _text_response(writer, query, viewer_input.run_adb)
    elif path == "/rotate":
        await _rotate_response(writer, query, viewer_input.run_adb)
    else:
        return False
    return True


async def _tap_response(
    writer: asyncio.StreamWriter, query: dict[str, list[str]], run_adb: RunAdb
) -> None:
    try:
        x = _pixel_query(query, "x")
        y = _pixel_query(query, "y")
    except (TypeError, ValueError):
        await http_response(
            writer, "400 Bad Request", "text/plain; charset=utf-8", b"bad tap coordinates"
        )
        return

    status, text = await run_adb(["shell", "input", "tap", x, y])
    await _adb_status_response(writer, status, text, "tap failed")


async def _longpress_response(
    writer: asyncio.StreamWriter, query: dict[str, list[str]], run_adb: RunAdb
) -> None:
    try:
        x = _pixel_query(query, "x")
        y = _pixel_query(query, "y")
        duration = str(max(500, min(3000, int(float(query.get("duration", ["650"])[0])))))
    except (TypeError, ValueError):
        await http_response(
            writer, "400 Bad Request", "text/plain; charset=utf-8", b"bad long press"
        )
        return

    status, text = await run_adb(["shell", "input", "swipe", x, y, x, y, duration])
    await _adb_status_response(writer, status, text, "long press failed")


async def _swipe_response(
    writer: asyncio.StreamWriter, query: dict[str, list[str]], run_adb: RunAdb
) -> None:
    try:
        x1 = _pixel_query(query, "x1")
        y1 = _pixel_query(query, "y1")
        x2 = _pixel_query(query, "x2")
        y2 = _pixel_query(query, "y2")
        duration = str(max(50, min(3000, int(float(query.get("duration", ["300"])[0])))))
    except (TypeError, ValueError):
        await http_response(
            writer, "400 Bad Request", "text/plain; charset=utf-8", b"bad swipe coordinates"
        )
        return

    status, text = await run_adb(["shell", "input", "swipe", x1, y1, x2, y2, duration])
    await _adb_status_response(writer, status, text, "swipe failed")


async def _touch_response(
    writer: asyncio.StreamWriter, query: dict[str, list[str]], run_adb: RunAdb
) -> None:
    action = query.get("action", [""])[0].upper()
    if action not in TOUCH_ACTIONS:
        await http_response(
            writer, "400 Bad Request", "text/plain; charset=utf-8", b"bad touch action"
        )
        return

    try:
        x = _pixel_query(query, "x")
        y = _pixel_query(query, "y")
    except (TypeError, ValueError):
        await http_response(
            writer, "400 Bad Request", "text/plain; charset=utf-8", b"bad touch coordinates"
        )
        return

    status, text = await run_adb(["shell", "input", "touchscreen", "motionevent", action, x, y])
    await _adb_status_response(writer, status, text, "touch failed")


async def _keyevent_response(
    writer: asyncio.StreamWriter, query: dict[str, list[str]], run_adb: RunAdb
) -> None:
    key = query.get("key", [""])[0]
    if key not in ALLOWED_KEY_EVENTS:
        await http_response(writer, "400 Bad Request", "text/plain; charset=utf-8", b"bad keyevent")
        return

    status, text = await run_adb(["shell", "input", "keyevent", key])
    await _adb_status_response(writer, status, text, "keyevent failed")


async def _text_response(
    writer: asyncio.StreamWriter, query: dict[str, list[str]], run_adb: RunAdb
) -> None:
    text = _normalize_adb_text(query.get("text", [""])[0])
    if not text or len(text) > 64 or any(ord(char) < 32 for char in text):
        await http_response(writer, "400 Bad Request", "text/plain; charset=utf-8", b"bad text")
        return

    status = 0
    output = ""
    for chunk in _adb_input_text_chunks(text):
        status, output = await run_adb(["shell", "input", "text", chunk])
        if status != 0:
            break
    await _adb_status_response(writer, status, output, "text input failed")


async def _rotate_response(
    writer: asyncio.StreamWriter, query: dict[str, list[str]], run_adb: RunAdb
) -> None:
    direction = query.get("direction", ["right"])[0]
    if direction not in {"left", "right"}:
        await http_response(writer, "400 Bad Request", "text/plain; charset=utf-8", b"bad rotation")
        return

    status, text = await run_adb(["shell", "settings", "get", "system", "user_rotation"])
    current = int(text.strip()) if status == 0 and text.strip().isdigit() else 0
    rotation = (current + (1 if direction == "right" else -1)) % 4
    commands = [
        ["shell", "settings", "put", "system", "accelerometer_rotation", "0"],
        ["shell", "settings", "put", "system", "user_rotation", str(rotation)],
    ]
    for command in commands:
        status, text = await run_adb(command)
        if status != 0:
            body = (text or "rotate failed").encode("utf-8", errors="replace")
            await http_response(
                writer, "500 Internal Server Error", "text/plain; charset=utf-8", body
            )
            return
    await http_response(writer, "200 OK", "text/plain; charset=utf-8", b"ok")


async def _adb_status_response(
    writer: asyncio.StreamWriter, status: int, text: str, failure: str
) -> None:
    body = (text or ("ok" if status == 0 else failure)).encode("utf-8", errors="replace")
    await http_response(
        writer,
        "200 OK" if status == 0 else "500 Internal Server Error",
        "text/plain; charset=utf-8",
        body,
    )


def _pixel_query(query: dict[str, list[str]], name: str) -> str:
    return str(int(float(query.get(name, [""])[0])))


def _adb_input_text_chunks(text: str) -> list[str]:
    chunks = []
    safe = []
    for index, char in enumerate(text):
        if char == " ":
            safe.append("%s")
        elif char in {
            "\\",
            "'",
            '"',
            "`",
            "$",
            "&",
            "|",
            ";",
            "<",
            ">",
            "(",
            ")",
            "*",
            "?",
            "[",
            "]",
            "{",
            "}",
            "!",
            "#",
            "~",
        }:
            safe.append("\\" + char)
        else:
            safe.append(char)
        if char == "%" and index + 1 < len(text) and text[index + 1] == "s":
            chunks.append("".join(safe))
            safe = []
    if safe:
        chunks.append("".join(safe))
    return chunks


def _normalize_adb_text(text: str) -> str:
    return "".join(" " if ord(char) < 32 or ord(char) == 127 else char for char in text)
