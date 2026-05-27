#!/usr/bin/env python3
"""Manage a disposable local Android emulator for QA automation."""
# ruff: noqa: E402

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

SCRIPT_DIR = Path(__file__).resolve().parent
SKILLS_DIR = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(SKILLS_DIR / "android-emulator-manager" / "scripts"))

from avd_metadata import (
    AvdMetadataError,
    avd_metadata_exists,
    default_avd_dir_path,
    read_properties,
)
from avd_metadata import (
    avd_ini_path as metadata_avd_ini_path,
)
from avd_metadata import (
    clone_avd as metadata_clone_avd,
)
from avd_metadata import (
    delete_avd as metadata_delete_avd,
)
from emulator_qa_args import (
    boolean,
    display_size,
    non_negative_int,
    port,
    positive_float,
    screen_backend,
)
from emulator_qa_session import (
    ViewerOptions,
    adb_checked,
    default_sdk_root,
    prepare_interactive_device,
    sdk_tool_default,
    start_shared_viewer,
)
from emulator_qa_viewer import (
    LOGCAT_MAX_BUFFER_LINES_DEFAULT,
    LOGCAT_SERVER_DEFAULT_PORT,
    ViewerBackend,
    close_logcat_viewer_server,
)

DEFAULT_NAME_PREFIX = "codex_android_emulator"
DEFAULT_WIDTH = 720
DEFAULT_HEIGHT = 1280
DEFAULT_DENSITY = 210
DEFAULT_SYSTEM_IMAGE = "system-images;android-36.1;google_apis_playstore;arm64-v8a"
SCRCPY_VERSION_DEFAULT = "3.3.4"
SCRCPY_SERVER_CANDIDATES = [
    Path("/opt/homebrew/share/scrcpy/scrcpy-server"),
    Path("/usr/local/share/scrcpy/scrcpy-server"),
    Path("/usr/share/scrcpy/scrcpy-server"),
]


@dataclass(frozen=True)
class SystemImage:
    package: str
    api: tuple[int, ...]


def _default_scrcpy_server_path() -> str:
    for path in SCRCPY_SERVER_CANDIDATES:
        if path.exists():
            return str(path)
    return str(SCRCPY_SERVER_CANDIDATES[0])


def _sdk_root() -> Path:
    return default_sdk_root()


def _avd_home() -> Path:
    return Path(os.environ.get("ANDROID_AVD_HOME", "~/.android/avd")).expanduser()


def _adb_default() -> str:
    return str(
        Path(os.environ.get("ANDROID_ADB_BIN", _sdk_root() / "platform-tools" / "adb")).expanduser()
    )


def _emulator_default() -> str:
    return str(
        Path(
            os.environ.get("ANDROID_EMULATOR_BIN", _sdk_root() / "emulator" / "emulator")
        ).expanduser()
    )


def _avdmanager_default() -> str:
    return _sdk_tool_default("ANDROID_AVDMANAGER_BIN", "avdmanager")


def _sdkmanager_default() -> str:
    return _sdk_tool_default("ANDROID_SDKMANAGER_BIN", "sdkmanager")


def _sdk_tool_default(env_var: str, name: str) -> str:
    return sdk_tool_default(env_var, name)


async def _run_text(command: Sequence[str], *, timeout: int = 60) -> tuple[int, str]:
    status, data = await _run_raw(command, timeout=timeout)
    return status, data.decode("utf-8", errors="replace")


async def _run_raw(command: Sequence[str], *, timeout: int = 60) -> tuple[int, bytes]:
    process = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout)
    except asyncio.TimeoutError:
        process.kill()
        with contextlib.suppress(Exception):
            await process.wait()
        return 124, b""
    except asyncio.CancelledError:
        process.kill()
        with contextlib.suppress(Exception):
            await process.wait()
        raise
    return process.returncode or 0, output


def _require_file(path: str, label: str) -> None:
    if not Path(path).is_file():
        raise FileNotFoundError(f"missing {label}: {path}")


def _require_executable(path: str, label: str) -> None:
    if not os.access(path, os.X_OK):
        raise FileNotFoundError(f"missing executable {label}: {path}")


def _avd_ini(name: str) -> Path:
    return metadata_avd_ini_path(_avd_home(), name)


def _avd_dir(name: str) -> Path:
    return default_avd_dir_path(_avd_home(), name)


def _avd_exists(name: str) -> bool:
    return avd_metadata_exists(_avd_home(), name)


def _unique_name(prefix: str) -> str:
    stamp = time.strftime("%Y%m%d_%H%M%S")
    base = f"{prefix}_{stamp}_{os.getpid()}"
    name = base
    i = 2
    while _avd_exists(name):
        name = f"{base}_{i}"
        i += 1
    return name


def _pick_system_image(preferred: str) -> str | None:
    if preferred != "auto":
        return preferred if _system_image_installed(preferred) else None

    sdk = _sdk_root()
    priorities = (
        ("google_apis_playstore", "arm64-v8a"),
        ("google_apis", "arm64-v8a"),
        ("google_apis_playstore", "x86_64"),
        ("google_apis", "x86_64"),
    )
    for tag, abi in priorities:
        candidates = [
            image
            for props in (sdk / "system-images").glob(f"android-*/{tag}/{abi}/source.properties")
            if (image := _system_image_from_props(props)) is not None
        ]
        if candidates:
            return max(candidates, key=lambda image: image.api).package
    return None


def _system_image_installed(package: str) -> bool:
    parts = package.split(";")
    if len(parts) != 4 or parts[0] != "system-images":
        return False
    _, api_name, tag, abi = parts
    return (_sdk_root() / "system-images" / api_name / tag / abi / "source.properties").is_file()


def _system_image_from_props(props: Path) -> SystemImage | None:
    api_name = props.parents[2].name
    match = re.fullmatch(r"android-(\d+(?:\.\d+)*)", api_name)
    if not match:
        return None
    tag = props.parents[1].name
    abi = props.parent.name
    api = tuple(int(part) for part in match.group(1).split("."))
    return SystemImage(package=f"system-images;{api_name};{tag};{abi}", api=api)


def _scrcpy_server_version(path: Path | None) -> str | None:
    if path is None:
        return None
    match = re.search(r"scrcpy-server-v([0-9][A-Za-z0-9._-]*)$", path.name)
    if match:
        return match.group(1)
    cli_version = _scrcpy_cli_version()
    if cli_version and _looks_like_scrcpy_server(path):
        return cli_version
    return None


def _looks_like_scrcpy_server(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        with zipfile.ZipFile(path) as archive:
            return "classes.dex" in archive.namelist()
    except zipfile.BadZipFile:
        return False


def _scrcpy_cli_version() -> str | None:
    binary = shutil.which("scrcpy")
    if not binary:
        return None
    try:
        output = subprocess.run(
            [binary, "--version"], capture_output=True, text=True, timeout=5, check=False
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"^scrcpy\s+([0-9][A-Za-z0-9._-]*)", output)
    return match.group(1) if match else None


async def _create_with_avdmanager(
    name: str, avdmanager_path: str, system_image: str
) -> tuple[bool, str]:
    if not os.access(avdmanager_path, os.X_OK):
        return False, _command_line_tools_message(
            argparse.Namespace(avdmanager_path=avdmanager_path)
        )
    process = await asyncio.create_subprocess_exec(
        avdmanager_path,
        "create",
        "avd",
        "--force",
        "--name",
        name,
        "--package",
        system_image,
        "--device",
        "medium_phone",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await process.communicate(b"no\n")
    error = stderr.decode("utf-8", errors="replace").strip()
    if process.returncode == 0:
        return True, ""
    return False, error or f"avdmanager create avd failed with exit code {process.returncode}"


def _command_line_tools_message(args) -> str:
    return "\n".join(
        (
            f"Android SDK Command-line Tools are required to create a disposable AVD, but avdmanager was not found at {args.avdmanager_path}.",
            "",
            "Install them from Android Studio:",
            "  Settings > Languages & Frameworks > Android SDK > SDK Tools > Android SDK Command-line Tools",
            "",
            "Or install them with sdkmanager if available:",
            '  sdkmanager --install "cmdline-tools;latest"',
            "",
            "Then rerun this command.",
        )
    )


async def _prompt_for_command_line_tools(args) -> None:
    if os.access(args.avdmanager_path, os.X_OK):
        return
    print(_command_line_tools_message(args), file=sys.stderr)

    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        return

    sdkmanager_available = os.access(args.sdkmanager_path, os.X_OK)
    if sdkmanager_available:
        print(f"\nFound sdkmanager at {args.sdkmanager_path}.", file=sys.stderr)
        answer = input('Install "cmdline-tools;latest" now? [y/N] ')
        if answer.strip().lower() in {"y", "yes"}:
            process = await asyncio.create_subprocess_exec(
                args.sdkmanager_path, "--install", "cmdline-tools;latest"
            )
            code = await process.wait()
            if code == 0:
                return
            raise RuntimeError(
                f"sdkmanager failed while installing cmdline-tools;latest (exit {code})"
            )

    if sys.platform == "darwin":
        answer = input(
            "Open Android Studio so you can install Command-line Tools from SDK Manager? [y/N] "
        )
        if answer.strip().lower() in {"y", "yes"}:
            subprocess.Popen(["open", "-a", "Android Studio"])


def _write_ini(name: str, target: str) -> None:
    _avd_home().mkdir(parents=True, exist_ok=True)
    _avd_ini(name).write_text(
        "\n".join(
            (
                "avd.ini.encoding=UTF-8",
                f"path={_avd_dir(name)}",
                f"path.rel=avd/{name}.avd",
                f"target={target}",
                "",
            )
        ),
        encoding="utf-8",
    )


def _configure_avd(name: str, width: int, height: int, density: int) -> None:
    config = _avd_dir(name) / "config.ini"
    if not config.is_file():
        raise FileNotFoundError(f"missing AVD config: {config}")
    values = {
        "AvdId": name,
        "avd.ini.displayname": name,
        "hw.lcd.width": str(width),
        "hw.lcd.height": str(height),
        "hw.lcd.density": str(density),
        "showDeviceFrame": "no",
        "skin.dynamic": "no",
        "skin.name": f"{width}x{height}",
        "skin.path": "_no_skin",
    }
    lines = config.read_text(encoding="utf-8").splitlines()
    seen = set()
    out = []
    for line in lines:
        key = line.split("=", 1)[0]
        if key in values:
            out.append(f"{key}={values[key]}")
            seen.add(key)
        else:
            out.append(line)
    for key, value in values.items():
        if key not in seen:
            out.append(f"{key}={value}")
    config.write_text("\n".join(out) + "\n", encoding="utf-8")


async def _create_avd(args) -> str:
    name = args.avd or _unique_name(args.avd_prefix)
    if _avd_exists(name):
        raise RuntimeError(f"AVD already exists: {name}")

    if args.clone_avd:
        running_source = await _running_source_avd(args.adb_path, args.clone_avd)
        if running_source:
            raise RuntimeError(
                f"Source AVD {args.clone_avd} is running as {running_source}. Stop it before cloning so the copied "
                "emulator data is consistent."
            )
        _clone_avd(args.clone_avd, name)
        return name

    await _prompt_for_command_line_tools(args)
    system_image = _pick_system_image(args.system_image)
    if not system_image:
        raise RuntimeError(
            f"Android system image is not installed: {args.system_image}. Install that image for deterministic "
            'local QA, or pass "--system-image auto" to use the newest compatible installed image as a fallback.'
        )

    created, create_error = await _create_with_avdmanager(name, args.avdmanager_path, system_image)
    if created:
        target = system_image.split(";")[1]
        _write_ini(name, target)
    else:
        raise RuntimeError(create_error)

    width, height = args.avd_display_size
    _configure_avd(name, width, height, args.avd_density)
    return name


def _clone_avd(source_name: str, target_name: str) -> None:
    try:
        metadata_clone_avd(_avd_home(), source_name, target_name)
    except AvdMetadataError as exc:
        raise RuntimeError(str(exc)) from exc


def _configured_display_size(name: str) -> tuple[int, int] | None:
    properties, _ = read_properties(_avd_dir(name) / "config.ini")
    try:
        width = int(properties.get("hw.lcd.width", ""))
        height = int(properties.get("hw.lcd.height", ""))
    except ValueError:
        return None
    if width <= 0 or height <= 0:
        return None
    return width, height


def _viewer_display_size(args, name: str) -> tuple[int, int]:
    return args.display_size or _configured_display_size(name) or args.avd_display_size


def _command_mentions_avd(command: str, name: str) -> bool:
    escaped = re.escape(name)
    return (
        re.search(rf"(^|\s)-avd\s+{escaped}(\s|$)", command) is not None
        or re.search(
            rf"(^|\s)@{escaped}(\s|$)",
            command,
        )
        is not None
    )


async def _running_avd_process(name: str) -> str | None:
    status, text = await _run_text(["ps", "-axo", "pid=,command="], timeout=10)
    if status != 0:
        status, text = await _run_text(["ps", "-eo", "pid=,args="], timeout=10)
    if status != 0:
        return None
    for line in text.splitlines():
        clean = line.strip()
        if not clean:
            continue
        pid, _, command = clean.partition(" ")
        if _command_mentions_avd(command, name):
            return f"process {pid}"
    return None


async def _running_source_avd(adb_path: str, name: str) -> str | None:
    serial = await _serial_for_avd(adb_path, name)
    if serial:
        return serial
    return await _running_avd_process(name)


async def _adb(
    adb_path: str, serial: str | None, args: Sequence[str], *, timeout: int = 60
) -> tuple[int, str]:
    command = [adb_path]
    if serial:
        command += ["-s", serial]
    command += list(args)
    return await _run_text(command, timeout=timeout)


async def _adb_checked(
    adb_path: str, serial: str, args: Sequence[str], *, timeout: int = 120
) -> str:
    return await adb_checked(
        lambda adb_args, adb_timeout: _adb(adb_path, serial, adb_args, timeout=adb_timeout),
        args,
        timeout=timeout,
    )


async def _serial_for_avd(adb_path: str, name: str) -> str | None:
    status, text = await _adb(adb_path, None, ["devices"], timeout=20)
    if status != 0:
        return None
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 2 or parts[1] != "device":
            continue
        serial = parts[0]
        _, avd_name = await _adb(adb_path, serial, ["emu", "avd", "name"], timeout=10)
        if avd_name.strip().splitlines()[:1] == [name]:
            return serial
    return None


async def _wait_for_boot(adb_path: str, name: str, timeout_s: int) -> str:
    deadline = time.monotonic() + timeout_s
    print(f"Waiting for {name}", end="", flush=True)
    while time.monotonic() < deadline:
        print(".", end="", flush=True)
        serial = await _serial_for_avd(adb_path, name)
        if serial:
            _, booted = await _adb(
                adb_path, serial, ["shell", "getprop", "sys.boot_completed"], timeout=10
            )
            if booted.strip() == "1":
                print("Connected", flush=True)
                return serial
        await asyncio.sleep(3)
    print("Timed out", flush=True)
    raise RuntimeError("local emulator did not boot")


def _adb_wrapper(adb_path: str, serial: str) -> Path:
    directory = Path(tempfile.mkdtemp(prefix="codex-local-adb-"))
    wrapper = directory / "adb"
    wrapper.write_text(
        f'#!/bin/sh\nexec {shlex_quote(adb_path)} -s {shlex_quote(serial)} "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    return wrapper


def shlex_quote(value: str) -> str:
    return "'" + value.replace("'", "'\"'\"'") + "'"


async def _prepare_device(args, serial: str) -> None:
    async def run_adb(adb_args: Sequence[str], timeout: int) -> tuple[int, str]:
        return await _adb(args.adb_path, serial, adb_args, timeout=timeout)

    async def install_apk(apk_path: Path) -> None:
        _require_file(str(apk_path), "APK")
        await adb_checked(run_adb, ["install", "-r", "-t", str(apk_path)], timeout=300)

    await prepare_interactive_device(
        run_adb=run_adb,
        display_size=args.display_size,
        display_density_scale=args.display_density_scale,
        apk=args.apk,
        package=args.package,
        activity=args.activity,
        install_apk=install_apk,
    )


async def _start_viewer(args, serial: str, adb_wrapper: Path, screen_size: tuple[int, int]):
    if args.no_logcat_server:
        return None, None, None

    scrcpy_server = (
        Path(args.scrcpy_server).expanduser() if args.screen_backend == "scrcpy" else None
    )
    scrcpy_version = (
        args.scrcpy_version or _scrcpy_server_version(scrcpy_server) or SCRCPY_VERSION_DEFAULT
    )
    return await start_shared_viewer(
        ViewerOptions(
            host=args.logcat_server_host,
            port=args.logcat_server_port,
            max_buffer_lines=args.logcat_max_buffer_lines,
            backend=ViewerBackend(
                session=None,
                adb_path=str(adb_wrapper),
                container_name=None,
                screen_size=screen_size,
                screen_backend=args.screen_backend,
                scrcpy_server_path=scrcpy_server,
                scrcpy_version=scrcpy_version,
                run_adb=lambda adb_args: _adb(args.adb_path, serial, adb_args, timeout=20),
                run_raw=lambda command: _run_raw(command, timeout=90),
                viewer_theme=args.viewer_theme,
                viewer_logcat_open=args.viewer_logcat_open,
                viewer_viewstream_open=args.viewer_viewstream_open,
            ),
        )
    )


async def _close_local_viewer(
    logcat_task: asyncio.Task | None, logcat_server: asyncio.Server | None
) -> None:
    if logcat_task is not None:
        logcat_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await logcat_task
    if logcat_server is not None:
        await close_logcat_viewer_server(logcat_server)


@contextlib.asynccontextmanager
async def _local_viewer_session(
    args,
    *,
    backend: str,
    serial: str,
    screen_size: tuple[int, int],
    avd: str | None = None,
):
    adb_wrapper = _adb_wrapper(args.adb_path, serial)
    logcat_server = None
    logcat_task = None
    try:
        logcat_server, logcat_task, viewer_url = await _start_viewer(
            args, serial, adb_wrapper, screen_size
        )
        _print_local_session(backend=backend, avd=avd, serial=serial, viewer_url=viewer_url)
        _write_session_file(args, backend=backend, avd=avd, serial=serial, viewer_url=viewer_url)
        yield adb_wrapper
    finally:
        try:
            await _close_local_viewer(logcat_task, logcat_server)
        finally:
            shutil.rmtree(adb_wrapper.parent, ignore_errors=True)


def _print_local_session(
    *, backend: str, serial: str, viewer_url: str | None, avd: str | None = None
) -> None:
    if avd is not None:
        print(f"Local AVD: {avd}")
    else:
        print(f"Connected serial: {serial}")
    print(f"ADB serial: {serial}")
    print(f"ANDROID_VIEWER_BACKEND={backend}")
    if avd is not None:
        print(f"ANDROID_VIEWER_AVD={avd}")
    print(f"ANDROID_VIEWER_SERIAL={serial}")
    if viewer_url is not None:
        print(f"ANDROID_VIEWER_URL={viewer_url}")


def _write_session_file(
    args, *, backend: str, serial: str, viewer_url: str | None, avd: str | None = None
) -> None:
    if not getattr(args, "session_file", None):
        return
    session_file = Path(args.session_file).expanduser()
    session_file.parent.mkdir(parents=True, exist_ok=True)
    session_file.write_text(
        json.dumps(
            {
                "backend": backend,
                "avd": avd,
                "serial": serial,
                "viewer_url": viewer_url,
                "pid": os.getpid(),
                "ready": True,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


async def _wait_for_stop() -> None:
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    await stop.wait()


async def _run_interactive_tail(adb_wrapper: Path) -> int:
    print("Starting interactive adb shell. Press Ctrl-D to exit and delete the emulator.")
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, lambda: subprocess.call([str(adb_wrapper), "shell"]))


async def _run_serve_tail(_adb_wrapper: Path) -> int:
    print(f"ANDROID_VIEWER_PID={os.getpid()}")
    print("Viewer running without adb shell. Stop this process to delete the emulator.")
    await _wait_for_stop()
    return 0


async def _run_owned_local_session(args, tail) -> int:
    _require_executable(args.adb_path, "adb")
    _require_executable(args.emulator_path, "emulator")
    name = await _create_avd(args)
    viewer_display_size = _viewer_display_size(args, name)
    emulator = None
    emulator_log = None
    serial = None
    try:
        log_path = Path(tempfile.gettempdir()) / f"{name}.log"
        emulator_log = log_path.open("ab")
        emulator_args = [
            args.emulator_path,
            "-avd",
            name,
            "-no-boot-anim",
            "-no-snapshot-load",
            "-no-snapshot-save",
            "-camera-back",
            args.camera_back,
        ]
        if args.no_window:
            emulator_args.append("-no-window")
        emulator = await asyncio.create_subprocess_exec(
            *emulator_args,
            stdout=emulator_log,
            stderr=asyncio.subprocess.STDOUT,
        )
        serial = await _wait_for_boot(args.adb_path, name, args.boot_timeout)
        await _prepare_device(args, serial)

        if args.clone_avd:
            print(f"Cloned source AVD: {args.clone_avd}")
        async with _local_viewer_session(
            args,
            backend="local",
            avd=name,
            serial=serial,
            screen_size=viewer_display_size,
        ) as wrapper:
            return await tail(wrapper)
    finally:
        if serial is not None:
            with contextlib.suppress(Exception):
                await _adb(args.adb_path, serial, ["emu", "kill"], timeout=10)
        if emulator is not None:
            if emulator.returncode is None:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(emulator.wait(), timeout=5)
            if emulator.returncode is None:
                emulator.terminate()
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(emulator.wait(), timeout=5)
            if emulator.returncode is None:
                emulator.kill()
            with contextlib.suppress(Exception):
                await emulator.wait()
        if emulator_log is not None:
            emulator_log.close()
        _delete_avd(name)
        print(f"\nDeleted local AVD: {name}")


async def cmd_interactive(args) -> int:
    return await _run_owned_local_session(args, _run_interactive_tail)


async def cmd_serve(args) -> int:
    return await _run_owned_local_session(args, _run_serve_tail)


async def cmd_connect(args) -> int:
    _require_executable(args.adb_path, "adb")
    await _adb_checked(args.adb_path, args.serial, ["get-state"], timeout=20)
    async with _local_viewer_session(
        args,
        backend="connect",
        serial=args.serial,
        screen_size=args.display_size or (DEFAULT_WIDTH, DEFAULT_HEIGHT),
    ):
        print(f"ANDROID_VIEWER_PID={os.getpid()}")
        print("Viewer connected to existing device. Press Ctrl-C to stop the viewer.")
        await _wait_for_stop()
        return 0


def _delete_avd(name: str) -> None:
    metadata_delete_avd(_avd_home(), name)


def _add_session_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument("--adb-path", default=_adb_default())
    command.add_argument("--emulator-path", default=_emulator_default())
    command.add_argument("--avdmanager-path", default=_avdmanager_default())
    command.add_argument("--sdkmanager-path", default=_sdkmanager_default())
    command.add_argument("--avd")
    command.add_argument("--avd-prefix", default=DEFAULT_NAME_PREFIX)
    command.add_argument(
        "--clone-avd",
        help="Clone this stopped source AVD instead of creating a clean AVD from --system-image.",
    )
    command.add_argument("--system-image", default=DEFAULT_SYSTEM_IMAGE)
    command.add_argument(
        "--avd-display-size", type=display_size, default=(DEFAULT_WIDTH, DEFAULT_HEIGHT)
    )
    command.add_argument("--avd-density", type=int, default=DEFAULT_DENSITY)
    command.add_argument("--boot-timeout", type=int, default=180)
    command.add_argument("--no-window", dest="no_window", action="store_true", default=True)
    command.add_argument("--window", dest="no_window", action="store_false")
    command.add_argument("--camera-back", default="virtualscene")
    command.add_argument("--apk")
    command.add_argument("--package")
    command.add_argument("--activity")
    command.add_argument("--display-size", type=display_size)
    command.add_argument("--display-density-scale", type=positive_float, default=1)
    command.add_argument("--no-logcat-server", action="store_true")
    command.add_argument("--logcat-server-host", default="127.0.0.1")
    command.add_argument("--logcat-server-port", type=port, default=LOGCAT_SERVER_DEFAULT_PORT)
    command.add_argument(
        "--logcat-max-buffer-lines", type=non_negative_int, default=LOGCAT_MAX_BUFFER_LINES_DEFAULT
    )
    command.add_argument("--screen-backend", type=screen_backend, default="scrcpy")
    command.add_argument("--scrcpy-server", default=_default_scrcpy_server_path())
    command.add_argument("--scrcpy-version")


def _add_viewer_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--display-size", type=display_size)
    parser.add_argument("--display-density-scale", type=positive_float, default=1)
    parser.add_argument("--no-logcat-server", action="store_true")
    parser.add_argument("--logcat-server-host", default="127.0.0.1")
    parser.add_argument("--logcat-server-port", type=port, default=LOGCAT_SERVER_DEFAULT_PORT)
    parser.add_argument(
        "--logcat-max-buffer-lines", type=non_negative_int, default=LOGCAT_MAX_BUFFER_LINES_DEFAULT
    )
    parser.add_argument("--screen-backend", type=screen_backend, default="scrcpy")
    parser.add_argument("--scrcpy-server", default=_default_scrcpy_server_path())
    parser.add_argument("--scrcpy-version")
    parser.add_argument("--viewer-theme", choices=("system", "light", "dark"), default="system")
    parser.add_argument("--viewer-logcat-open", type=boolean, default=False)
    parser.add_argument("--viewer-viewstream-open", type=boolean, default=True)


def _add_prepare_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--apk")
    parser.add_argument("--package")
    parser.add_argument("--activity")


def _add_local_start_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--adb-path", default=_adb_default())
    parser.add_argument("--emulator-path", default=_emulator_default())
    parser.add_argument("--avdmanager-path", default=_avdmanager_default())
    parser.add_argument("--sdkmanager-path", default=_sdkmanager_default())
    parser.add_argument("--avd")
    parser.add_argument("--avd-prefix", default=DEFAULT_NAME_PREFIX)
    parser.add_argument(
        "--clone",
        "--clone-avd",
        dest="clone_avd",
        help="clone a stopped source AVD for this disposable session",
    )
    parser.add_argument("--system-image", default=DEFAULT_SYSTEM_IMAGE)
    parser.add_argument(
        "--avd-display-size", type=display_size, default=(DEFAULT_WIDTH, DEFAULT_HEIGHT)
    )
    parser.add_argument("--avd-density", type=int, default=DEFAULT_DENSITY)
    parser.add_argument("--boot-timeout", type=int, default=180)
    parser.add_argument("--no-window", dest="no_window", action="store_true", default=True)
    parser.add_argument("--window", dest="no_window", action="store_false")
    parser.add_argument("--camera-back", default="virtualscene")
    _add_prepare_options(parser)
    _add_viewer_options(parser)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Disposable local Android emulator helper")
    sub = parser.add_subparsers(dest="command", required=True)

    interactive = sub.add_parser(
        "interactive", help="create a local emulator, open adb shell, then delete it on exit"
    )
    _add_local_start_options(interactive)
    interactive.add_argument("--session-file")

    serve = sub.add_parser(
        "serve", help="create a local emulator and viewer without opening adb shell"
    )
    _add_local_start_options(serve)
    serve.add_argument("--session-file")

    connect = sub.add_parser("connect", help="open a viewer for an existing adb serial")
    connect.add_argument("serial")
    connect.add_argument("--adb-path", default=_adb_default())
    connect.add_argument("--session-file")
    _add_viewer_options(connect)
    return parser


async def _amain() -> int:
    args = build_parser().parse_args()
    if args.command == "interactive":
        return await cmd_interactive(args)
    if args.command == "serve":
        return await cmd_serve(args)
    if args.command == "connect":
        return await cmd_connect(args)
    raise AssertionError("unreachable")


def main() -> None:
    try:
        code = asyncio.run(_amain())
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except Exception as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    raise SystemExit(code)


if __name__ == "__main__":
    main()
