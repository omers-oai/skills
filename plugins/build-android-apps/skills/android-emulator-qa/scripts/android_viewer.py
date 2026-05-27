#!/usr/bin/env python3
"""Stable entrypoint for browser-backed Android viewer sessions."""

from __future__ import annotations

import argparse
import contextlib
import importlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from android_viewer_config import (  # noqa: E402
    CONFIG_PATH,
    ensure_config,
    format_config,
    load_config,
    open_editor,
)
from emulator_qa_session import default_sdk_root, sdk_tool_default  # noqa: E402


@dataclass(frozen=True)
class BackendAdapter:
    module_name: str
    missing_dependency_hints: dict[str, str] | None = None

    def run(self, backend: str, args: list[str], *, argv0: str | None = None) -> None:
        try:
            module = importlib.import_module(self.module_name)
        except ModuleNotFoundError as exc:
            hint = (self.missing_dependency_hints or {}).get(exc.name or "")
            if hint is not None:
                raise SystemExit(
                    f"ERROR: backend '{backend}' requires Python package '{exc.name}'.\n{hint}"
                ) from exc
            raise
        original_argv = sys.argv
        try:
            sys.argv = [argv0 or f"{_prog()} --backend {backend}", *args]
            module.main()
        finally:
            sys.argv = original_argv


BACKENDS: dict[str, BackendAdapter] = {
    "local": BackendAdapter("local_emu"),
}


def _prog() -> str:
    return os.environ.get("ANDROID_VIEWER_PROG", "android_viewer")


def _parse_bool(value: str | bool) -> bool:
    if isinstance(value, bool):
        return value
    normalized = value.strip().lower()
    if normalized in {"1", "true", "t", "yes", "y", "on"}:
        return True
    if normalized in {"0", "false", "f", "no", "n", "off"}:
        return False
    raise argparse.ArgumentTypeError(f"expected true or false, got {value!r}")


def _setting(config: dict, *keys, default=None):
    current = config
    for key in keys:
        if not isinstance(current, dict) or key not in current:
            return default
        current = current[key]
    return current


def _sdk_path(*parts: str) -> str:
    return str(default_sdk_root().joinpath(*parts))


def _adb_default() -> str:
    return str(
        Path(os.environ.get("ANDROID_ADB_BIN", _sdk_path("platform-tools", "adb"))).expanduser()
    )


def _emulator_default() -> str:
    return str(
        Path(os.environ.get("ANDROID_EMULATOR_BIN", _sdk_path("emulator", "emulator"))).expanduser()
    )


def _check_executable(label: str, value: str, hint: str) -> bool:
    path = Path(value).expanduser()
    resolved = shutil.which(value) if "/" not in value else None
    if resolved is not None:
        print(f"OK {label}: {resolved}")
        return True
    if path.is_file() and os.access(path, os.X_OK):
        print(f"OK {label}: {path}")
        return True
    print(f"ERROR {label}: not executable at {path}")
    print(f"  {hint}")
    return False


def _check_local_backend() -> bool:
    sdk_root = default_sdk_root()
    ok = True
    if sdk_root.exists():
        print(f"OK android sdk: {sdk_root}")
    else:
        print(f"ERROR android sdk: not found at {sdk_root}")
        print("  Set ANDROID_SDK_ROOT or ANDROID_HOME to an installed Android SDK.")
        ok = False

    ok = (
        _check_executable(
            "adb", _adb_default(), "Set ANDROID_ADB_BIN or install Android platform-tools."
        )
        and ok
    )
    ok = (
        _check_executable(
            "emulator",
            _emulator_default(),
            "Set ANDROID_EMULATOR_BIN or install the Android emulator.",
        )
        and ok
    )
    ok = (
        _check_executable(
            "avdmanager",
            sdk_tool_default("ANDROID_AVDMANAGER_BIN", "avdmanager"),
            "Set ANDROID_AVDMANAGER_BIN or install Android command-line tools.",
        )
        and ok
    )
    ok = (
        _check_executable(
            "sdkmanager",
            sdk_tool_default("ANDROID_SDKMANAGER_BIN", "sdkmanager"),
            "Set ANDROID_SDKMANAGER_BIN or install Android command-line tools.",
        )
        and ok
    )
    return ok


def _run_doctor(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog=f"{_prog()} doctor",
        description="Check whether android_viewer can start the requested backend",
    )
    parser.add_argument(
        "--backend",
        choices=("local", "all"),
        default="local",
        help="backend prerequisites to check",
    )
    args = parser.parse_args(argv)

    print(f"{_prog()} doctor")
    print(f"OK package: {Path(__file__).resolve().parent}")
    ok = True
    if args.backend in ("local", "all"):
        ok = _check_local_backend() and ok
    return 0 if ok else 1


def _add_start_options(parser: argparse.ArgumentParser) -> None:
    backend = parser.add_mutually_exclusive_group()
    backend.add_argument("--local", action="store_true", help="start a local Android emulator")
    parser.add_argument(
        "--interactive",
        nargs="?",
        const=True,
        default=None,
        type=_parse_bool,
        help="open adb shell and tie cleanup to this command; accepts --interactive=false",
    )
    parser.add_argument("--clone", help="clone an existing local AVD, for example <avd_name>")
    parser.add_argument("--session-file", help="write session details to this file")
    parser.add_argument("--boot-timeout", type=int)
    parser.add_argument("--logcat-server-port", type=int)
    parser.add_argument("--avd-prefix")
    parser.add_argument("--avd-display-size")
    parser.add_argument("--avd-density", type=int)
    parser.add_argument("--system-image")
    parser.add_argument("--window", action="store_true")
    parser.add_argument("--no-window", action="store_true")


def _add_connect_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("serial", help="existing adb serial to connect to")
    parser.add_argument("--session-file")
    parser.add_argument("--logcat-server-port", type=int)


def _modern_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=_prog(),
        description="Start a browser-backed Android viewer for a local emulator",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"""examples:
  {_prog()} connect emulator-5554
  {_prog()} start --local
  {_prog()} start --local --clone <avd_name>
  {_prog()} start --interactive=false
  {_prog()} config""",
    )
    sub = parser.add_subparsers(dest="command")

    start = sub.add_parser("start", help="start a local emulator viewer")
    _add_start_options(start)

    connect = sub.add_parser("connect", help="connect the viewer to an existing adb serial")
    _add_connect_options(connect)

    config = sub.add_parser("config", help="edit ~/.android_viewer defaults")
    config.add_argument(
        "--print", dest="print_config", action="store_true", help="print the effective config"
    )
    config.add_argument("--path", action="store_true", help="print the config path")

    doctor = sub.add_parser("doctor", help="check local prerequisites")
    doctor.add_argument("--backend", choices=("local", "all"), default="local")
    return parser


def _legacy_parser(default_backend: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=_prog(),
        description="Compatibility wrapper for backend-specific android_viewer commands",
    )
    parser.add_argument(
        "--backend",
        choices=tuple(BACKENDS),
        default=default_backend,
        help="viewer backend to launch",
    )
    parser.add_argument(
        "args", nargs=argparse.REMAINDER, help="arguments forwarded to the selected backend"
    )
    return parser


def _strip_remainder(args: list[str]) -> list[str]:
    if args and args[0] == "--":
        return args[1:]
    return args


def _load_config_or_exit() -> dict:
    try:
        return load_config()
    except ValueError as exc:
        raise SystemExit(f"ERROR: {exc}") from exc


def _viewer_args(config: dict, logcat_server_port: int | None) -> list[str]:
    viewer = _setting(config, "viewer", default={})
    args = [
        "--viewer-theme",
        str(viewer.get("theme", "system")),
        "--viewer-logcat-open",
        str(viewer.get("logcat_open", False)).lower(),
        "--viewer-viewstream-open",
        str(viewer.get("viewstream_open", True)).lower(),
    ]
    if logcat_server_port is not None:
        args += ["--logcat-server-port", str(logcat_server_port)]
    return args


def _local_start_args(args: argparse.Namespace, config: dict, command: str) -> list[str]:
    local = _setting(config, "local", default={})
    forwarded = [command]
    clone = args.clone if args.clone is not None else local.get("clone")
    if clone:
        forwarded += ["--clone", str(clone)]
    forwarded += [
        "--avd-prefix",
        str(args.avd_prefix or local.get("avd_prefix") or "android_viewer"),
    ]
    forwarded += ["--system-image", str(args.system_image or local.get("system_image"))]
    forwarded += [
        "--avd-display-size",
        str(args.avd_display_size or local.get("avd_display_size") or "720x1280"),
    ]
    forwarded += ["--avd-density", str(args.avd_density or local.get("avd_density") or 210)]
    forwarded += ["--boot-timeout", str(args.boot_timeout or local.get("boot_timeout") or 180)]
    if args.window:
        forwarded.append("--window")
    if args.no_window:
        forwarded.append("--no-window")
    if command == "serve":
        session_file = args.session_file or str(
            Path(tempfile.gettempdir()) / f"android-viewer-local-{os.getpid()}.json"
        )
        forwarded += ["--session-file", session_file]
    elif args.session_file:
        forwarded += ["--session-file", args.session_file]
    forwarded += _viewer_args(config, args.logcat_server_port)
    return forwarded + _strip_remainder(args.extra)


def _run_detached_local(args: argparse.Namespace, config: dict) -> int:
    forwarded = _local_start_args(args, config, "serve")
    session_file = Path(forwarded[forwarded.index("--session-file") + 1]).expanduser()
    log_file = (
        Path(tempfile.gettempdir()) / f"android-viewer-local-{int(time.time())}-{os.getpid()}.log"
    )
    command = [sys.executable, str(Path(__file__).resolve()), "--backend", "local", *forwarded]
    env = os.environ.copy()
    package_root = str(SCRIPT_DIR)
    env["PYTHONPATH"] = (
        f"{package_root}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else package_root
    )
    with contextlib.suppress(FileNotFoundError):
        session_file.unlink()
    with log_file.open("ab") as log:
        process = subprocess.Popen(
            command,
            stdout=log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            env=env,
        )

    deadline = (
        time.monotonic()
        + int(args.boot_timeout or _setting(config, "local", "boot_timeout", default=180))
        + 60
    )
    while time.monotonic() < deadline:
        session = _read_ready_session(session_file, process.pid)
        if session is not None:
            print(f"Detached android_viewer process: {process.pid}")
            print(f"Log file: {log_file}")
            _print_session(session)
            print(f"Stop with: kill {process.pid}")
            return 0
        if process.poll() is not None:
            print(
                f"ERROR: detached local start exited early with code {process.returncode}",
                file=sys.stderr,
            )
            _print_log_tail(log_file)
            return process.returncode or 1
        time.sleep(0.5)

    print("ERROR: timed out waiting for detached local emulator to become ready", file=sys.stderr)
    print(f"Log file: {log_file}", file=sys.stderr)
    _terminate_detached_process(process, log_file)
    return 1


def _read_ready_session(session_file: Path, pid: int) -> dict | None:
    if not session_file.is_file():
        return None
    try:
        session = json.loads(session_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if session.get("ready") and session.get("pid") == pid:
        return session
    return None


def _terminate_detached_process(process: subprocess.Popen, log_file: Path) -> None:
    if process.poll() is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=5)
    _print_log_tail(log_file)


def _print_session(session: dict) -> None:
    if session.get("viewer_url"):
        print(f"See your device at: {session['viewer_url']}")
    if session.get("avd"):
        print(f"Local AVD: {session['avd']}")
    if session.get("serial"):
        print(f"ADB serial: {session['serial']}")
    if session.get("backend"):
        print(f"ANDROID_VIEWER_BACKEND={session['backend']}")
    if session.get("avd"):
        print(f"ANDROID_VIEWER_AVD={session['avd']}")
    if session.get("serial"):
        print(f"ANDROID_VIEWER_SERIAL={session['serial']}")
    if session.get("viewer_url"):
        print(f"ANDROID_VIEWER_URL={session['viewer_url']}")
    if session.get("pid"):
        print(f"ANDROID_VIEWER_PID={session['pid']}")


def _print_log_tail(log_file: Path) -> None:
    if not log_file.is_file():
        return
    lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-40:]
    for line in lines:
        print(line, file=sys.stderr)


def _default_start_namespace() -> argparse.Namespace:
    return argparse.Namespace(
        local=False,
        interactive=None,
        clone=None,
        session_file=None,
        boot_timeout=None,
        logcat_server_port=None,
        avd_prefix=None,
        avd_display_size=None,
        avd_density=None,
        system_image=None,
        window=False,
        no_window=False,
        extra=[],
    )


def _print_config_defaults(config: dict) -> None:
    backend = _setting(config, "default_backend", default="local")
    parts = [
        f"default_backend={backend}",
        f"local.clone={_setting(config, 'local', 'clone')}",
        f"local.avd_prefix={_setting(config, 'local', 'avd_prefix')}",
        f"local.avd_display_size={_setting(config, 'local', 'avd_display_size')}",
        f"local.avd_density={_setting(config, 'local', 'avd_density')}",
        f"local.boot_timeout={_setting(config, 'local', 'boot_timeout')}",
        f"viewer.theme={_setting(config, 'viewer', 'theme')}",
        f"viewer.logcat_open={_setting(config, 'viewer', 'logcat_open')}",
        f"viewer.viewstream_open={_setting(config, 'viewer', 'viewstream_open')}",
    ]
    print(f"Using {CONFIG_PATH} defaults: " + ", ".join(str(part) for part in parts))


def _run_start(parsed: argparse.Namespace, config: dict) -> int:
    _print_config_defaults(config)
    backend = "local" if parsed.local else _setting(config, "default_backend", default="local")
    if backend not in BACKENDS:
        allowed = ", ".join(BACKENDS)
        raise SystemExit(
            f"ERROR: unsupported default_backend {backend!r}. Expected one of: {allowed}"
        )
    interactive = parsed.interactive
    if interactive is None:
        interactive = True
    if interactive:
        BACKENDS["local"].run(
            "local", _local_start_args(parsed, config, "interactive"), argv0=_prog()
        )
        return 0
    return _run_detached_local(parsed, config)


def _run_modern(argv: list[str]) -> int:
    parser = _modern_parser()
    if not argv:
        if CONFIG_PATH.exists():
            return _run_start(_default_start_namespace(), _load_config_or_exit())
        parser.print_help()
        return 0
    parsed, unknown = parser.parse_known_args(argv)
    if parsed.command is None:
        parser.print_help()
        return 0
    if parsed.command in {"start", "connect"}:
        parsed.extra = unknown
    elif unknown:
        parser.error(f"unrecognized arguments: {' '.join(unknown)}")
    if parsed.command == "doctor":
        return _run_doctor(["--backend", parsed.backend])
    if parsed.command == "config":
        if parsed.path:
            print(CONFIG_PATH)
            return 0
        if parsed.print_config:
            print(format_config(_load_config_or_exit()), end="")
            return 0
        return open_editor(ensure_config())

    config = _load_config_or_exit()
    if parsed.command == "connect":
        forwarded = [
            "connect",
            parsed.serial,
            *_viewer_args(config, parsed.logcat_server_port),
        ]
        if parsed.session_file:
            forwarded += ["--session-file", parsed.session_file]
        forwarded += _strip_remainder(parsed.extra)
        BACKENDS["local"].run("local", forwarded, argv0=_prog())
        return 0
    if parsed.command == "start":
        return _run_start(parsed, config)
    raise AssertionError("unreachable")


def _run_legacy(argv: list[str], default_backend: str) -> int:
    parser = _legacy_parser(default_backend)
    args = parser.parse_args(argv)

    forwarded = args.args or ["interactive"]
    forwarded = _strip_remainder(forwarded)
    BACKENDS[args.backend].run(args.backend, forwarded)
    return 0


def main(default_backend: str = "local") -> None:
    argv = sys.argv[1:]
    modern_commands = {"start", "connect", "config", "doctor"}
    if default_backend != "local":
        raise SystemExit(_run_legacy(argv, default_backend))
    if not argv or argv[0] in {"-h", "--help"} or argv[0] in modern_commands:
        raise SystemExit(_run_modern(argv))
    raise SystemExit(_run_legacy(argv, default_backend))


if __name__ == "__main__":
    main()
