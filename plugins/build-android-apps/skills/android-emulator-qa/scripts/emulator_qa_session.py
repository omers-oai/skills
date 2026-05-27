"""Shared interactive emulator QA session helpers."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable, Sequence

from emulator_qa_viewer import ViewerBackend, start_logcat_viewer

RunAdb = Callable[[Sequence[str], int], Awaitable[tuple[int, str]]]
InstallApk = Callable[[Path], Awaitable[None]]
RunRaw = Callable[[Sequence[str]], Awaitable[tuple[int, bytes]]]


@dataclass(frozen=True)
class ViewerOptions:
    host: str
    port: int
    max_buffer_lines: int
    backend: ViewerBackend


def default_sdk_root() -> Path:
    for env_var in ("ANDROID_SDK_ROOT", "ANDROID_HOME"):
        if os.environ.get(env_var):
            return Path(os.environ[env_var]).expanduser()

    candidates = []
    if os.environ.get("LOCALAPPDATA"):
        candidates.append(Path(os.environ["LOCALAPPDATA"]) / "Android" / "Sdk")
    if os.environ.get("XDG_DATA_HOME"):
        candidates.append(Path(os.environ["XDG_DATA_HOME"]) / "Android" / "Sdk")

    candidates.extend(
        [
            Path("~/Library/Android/sdk"),
            Path("~/Android/Sdk"),
            Path("/opt/android-sdk"),
            Path("/opt/android/sdk"),
            Path("/usr/lib/android-sdk"),
        ]
    )

    for candidate in candidates:
        expanded = candidate.expanduser()
        if expanded.exists():
            return expanded
    return candidates[0].expanduser()


def sdk_tool_default(env_var: str, name: str) -> str:
    if os.environ.get(env_var):
        return str(Path(os.environ[env_var]).expanduser())

    sdk = default_sdk_root()
    candidates = [
        sdk / "cmdline-tools" / "latest" / "bin" / name,
        sdk / "tools" / "bin" / name,
        *sorted((sdk / "cmdline-tools").glob(f"*/bin/{name}"), reverse=True),
    ]
    for candidate in candidates:
        if os.access(candidate, os.X_OK):
            return str(candidate)
    return str(candidates[0])


async def adb_checked(run_adb: RunAdb, args: Sequence[str], *, timeout: int = 120) -> str:
    status, text = await run_adb(args, timeout)
    if text.strip():
        print(text)
    if status != 0:
        raise RuntimeError(f"adb command failed ({status}): {' '.join(args)}")
    return text


async def resolve_launcher_component(run_adb: RunAdb, package: str) -> str:
    output = await adb_checked(
        run_adb, ["shell", "cmd", "package", "resolve-activity", "--brief", package], timeout=60
    )
    candidates = [line.strip() for line in output.splitlines() if "/" in line]
    if not candidates:
        raise RuntimeError(
            f"unable to resolve launcher activity for package {package}: {output.strip()}"
        )
    return candidates[-1]


async def apply_display_settings(
    run_adb: RunAdb,
    display_size: tuple[int, int] | None,
    display_density_scale: float,
) -> None:
    if display_size is not None:
        width, height = display_size
        await adb_checked(run_adb, ["shell", "wm", "size", f"{width}x{height}"], timeout=30)

    if display_density_scale == 1:
        return

    density_output = await adb_checked(run_adb, ["shell", "wm", "density"], timeout=30)
    density_match = re.search(r"Physical density:\s*(\d+)", density_output)
    if density_match:
        density = max(1, round(int(density_match.group(1)) * display_density_scale))
        await adb_checked(run_adb, ["shell", "wm", "density", str(density)], timeout=30)


async def prepare_interactive_device(
    *,
    run_adb: RunAdb,
    display_size: tuple[int, int] | None,
    display_density_scale: float,
    apk: str | None,
    package: str | None,
    activity: str | None,
    install_apk: InstallApk,
) -> None:
    await apply_display_settings(run_adb, display_size, display_density_scale)
    await adb_checked(
        run_adb, ["shell", "settings", "put", "system", "show_touches", "1"], timeout=30
    )
    await adb_checked(
        run_adb,
        ["shell", "settings", "put", "secure", "stylus_handwriting_enabled", "0"],
        timeout=30,
    )

    if apk:
        apk_path = Path(apk).expanduser().resolve()
        if not apk_path.is_file():
            raise FileNotFoundError(f"APK not found: {apk_path}")
        await install_apk(apk_path)

    if activity and not package:
        raise ValueError("provide --package when using --activity")
    if package:
        component = (
            f"{package}/{activity}"
            if activity
            else await resolve_launcher_component(run_adb, package)
        )
        output = await adb_checked(
            run_adb, ["shell", "am", "start", "-W", "-n", component], timeout=120
        )
        if "Error type" in output or "does not exist" in output:
            raise RuntimeError(f"activity launch failed: {output.strip()}")


async def start_shared_viewer(options: ViewerOptions):
    return await start_logcat_viewer(
        backend=options.backend,
        host=options.host,
        port=options.port,
        max_buffer_lines=options.max_buffer_lines,
    )
