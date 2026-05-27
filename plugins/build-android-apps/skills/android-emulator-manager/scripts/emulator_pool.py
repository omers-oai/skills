#!/usr/bin/env python3
# ruff: noqa: E402
from __future__ import annotations

import argparse
import contextlib
import dataclasses
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from avd_metadata import (
    AvdMetadataError,
)
from avd_metadata import (
    avd_dir_path as metadata_avd_dir_path,
)
from avd_metadata import (
    avd_exists as metadata_complete_avd_exists,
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

DEFAULT_MIN_COUNT = 3
DEFAULT_MAX_COUNT = 5
STATE_VERSION = 1
BASE_ENV_NAME = "ANDROID_EMULATOR_BASE_ID"
STATE_AVAILABLE = "available"
STATE_CREATING = "creating"
STATE_DELETING = "deleting"
STATE_FAILED = "failed"
STATE_LEASED = "leased"
STATE_RELEASING = "releasing"
COUNTED_POOL_STATES = {
    STATE_AVAILABLE,
    STATE_CREATING,
    STATE_LEASED,
    STATE_RELEASING,
}
CREATING_GRACE_SECONDS = 300
TRANSIENT_STATE_TTL_SECONDS = 1800
LEASE_TTL_SECONDS = 6 * 60 * 60


class PoolError(RuntimeError):
    pass


@dataclasses.dataclass(frozen=True)
class PoolConfig:
    base_id: str
    min_count: int
    max_count: int
    pool_dir: Path
    avd_home: Path
    adb_path: str
    emulator_path: str
    pool_key: str
    clone_prefix: str
    explicit_min_count: bool
    explicit_max_count: bool

    @property
    def state_dir(self) -> Path:
        return self.pool_dir / self.pool_key

    @property
    def lock_path(self) -> Path:
        return self.state_dir / "pool.lock"

    @property
    def state_path(self) -> Path:
        return self.state_dir / "state.json"

    @property
    def logs_dir(self) -> Path:
        return self.state_dir / "logs"


@dataclasses.dataclass(frozen=True)
class LeaseReservation:
    clone_name: str
    lease_id: str
    created: bool


def eprint(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def now() -> float:
    return time.time()


def expand_path(value: str | None, default: Path) -> Path:
    if not value:
        return default
    return Path(value).expanduser().resolve()


def avd_home_from_env() -> Path:
    if os.environ.get("ANDROID_AVD_HOME"):
        return Path(os.environ["ANDROID_AVD_HOME"]).expanduser().resolve()
    if os.environ.get("ANDROID_USER_HOME"):
        return (Path(os.environ["ANDROID_USER_HOME"]).expanduser() / "avd").resolve()
    if os.environ.get("ANDROID_SDK_HOME"):
        return (Path(os.environ["ANDROID_SDK_HOME"]).expanduser() / ".android" / "avd").resolve()
    return (Path.home() / ".android" / "avd").resolve()


def find_android_tool(tool_name: str, sdk_subpath: str, override: str | None = None) -> str:
    if override:
        return override

    for env_name in ("ANDROID_SDK_ROOT", "ANDROID_HOME"):
        sdk_root = os.environ.get(env_name)
        if sdk_root:
            candidate = Path(sdk_root).expanduser() / sdk_subpath
            if candidate.exists():
                return str(candidate)

    found = shutil.which(tool_name)
    if found:
        return found

    raise PoolError(
        f"Could not find {tool_name}. Set ANDROID_SDK_ROOT, ANDROID_HOME, or pass --{tool_name}-path."
    )


def resolve_base(raw_base: str | None, required: bool = True, use_env: bool = True) -> str | None:
    if raw_base:
        return raw_base
    if use_env:
        value = os.environ.get(BASE_ENV_NAME)
        if value:
            return value
    if required:
        raise PoolError(f"Missing base emulator id. Pass --base or set {BASE_ENV_NAME}.")
    return None


def validate_counts(min_count: int, max_count: int) -> None:
    if min_count < 0:
        raise PoolError("--min must be >= 0")
    if max_count < 1:
        raise PoolError("--max must be >= 1")
    if min_count > max_count:
        raise PoolError(f"--min ({min_count}) cannot be greater than --max ({max_count})")


def make_pool_names(base_id: str, avd_home: Path) -> tuple[str, str]:
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", base_id).strip("_") or "base"
    slug = slug[:32]
    identity = json.dumps(
        {
            "avd_home": str(avd_home),
            "base_id": base_id,
        },
        sort_keys=True,
    )
    digest = hashlib.sha1(identity.encode("utf-8")).hexdigest()[:8]
    pool_key = f"{slug}-{digest}"
    clone_prefix = f"codex_{slug}_{digest}"
    return pool_key, clone_prefix


def resolve_config(
    args: argparse.Namespace,
    required_base: bool = True,
    *,
    use_env_base: bool = True,
    resolve_tools: bool = True,
) -> PoolConfig | None:
    base_id = resolve_base(
        getattr(args, "base", None), required=required_base, use_env=use_env_base
    )
    if base_id is None:
        return None

    min_count = getattr(args, "min_count", None)
    explicit_min_count = min_count is not None
    if min_count is None:
        min_count = DEFAULT_MIN_COUNT

    max_count = getattr(args, "max_count", None)
    explicit_max_count = max_count is not None
    if max_count is None:
        max_count = DEFAULT_MAX_COUNT

    validate_counts(min_count, max_count)

    default_pool = Path.home() / ".codex" / "android-emulator-manager"
    pool_dir = expand_path(getattr(args, "pool_dir", None), default_pool)
    avd_home = expand_path(getattr(args, "avd_home", None), avd_home_from_env())
    if resolve_tools:
        adb_path = find_android_tool("adb", "platform-tools/adb", getattr(args, "adb_path", None))
        emulator_path = find_android_tool(
            "emulator",
            "emulator/emulator",
            getattr(args, "emulator_path", None),
        )
    else:
        adb_path = getattr(args, "adb_path", None) or "adb"
        emulator_path = getattr(args, "emulator_path", None) or "emulator"
    pool_key, clone_prefix = make_pool_names(base_id, avd_home)

    return PoolConfig(
        base_id=base_id,
        min_count=min_count,
        max_count=max_count,
        pool_dir=pool_dir,
        avd_home=avd_home,
        adb_path=adb_path,
        emulator_path=emulator_path,
        pool_key=pool_key,
        clone_prefix=clone_prefix,
        explicit_min_count=explicit_min_count,
        explicit_max_count=explicit_max_count,
    )


def run_command(
    command: list[str],
    *,
    check: bool = True,
    timeout: int | float | None = None,
) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            command,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        joined = " ".join(shlex.quote(part) for part in command)
        raise PoolError(f"Command timed out after {timeout}s: {joined}") from exc
    except OSError as exc:
        joined = " ".join(shlex.quote(part) for part in command)
        raise PoolError(f"Command could not start: {joined}: {exc}") from exc
    if check and result.returncode != 0:
        joined = " ".join(shlex.quote(part) for part in command)
        raise PoolError(
            f"Command failed ({result.returncode}): {joined}\n"
            f"stdout: {result.stdout.strip()}\n"
            f"stderr: {result.stderr.strip()}"
        )
    return result


def avd_ini_path(cfg: PoolConfig, avd_name: str) -> Path:
    return metadata_avd_ini_path(cfg.avd_home, avd_name)


def avd_dir_path(cfg: PoolConfig, avd_name: str) -> Path:
    return metadata_avd_dir_path(cfg.avd_home, avd_name)


def avd_exists(cfg: PoolConfig, avd_name: str) -> bool:
    return metadata_complete_avd_exists(cfg.avd_home, avd_name)


def default_state(cfg: PoolConfig) -> dict[str, Any]:
    return {
        "version": STATE_VERSION,
        "base_id": cfg.base_id,
        "avd_home": str(cfg.avd_home),
        "clone_prefix": cfg.clone_prefix,
        "min_count": cfg.min_count,
        "max_count": cfg.max_count,
        "clones": {},
    }


def apply_pool_limits(cfg: PoolConfig, state: dict[str, Any]) -> None:
    state.setdefault("min_count", cfg.min_count)
    state.setdefault("max_count", cfg.max_count)
    state_min = int(state["min_count"])
    state_max = int(state["max_count"])
    validate_counts(state_min, state_max)

    if cfg.explicit_min_count and cfg.min_count != state_min:
        raise PoolError(
            f"Pool already uses --min {state_min}; refusing conflicting --min {cfg.min_count}"
        )
    if cfg.explicit_max_count and cfg.max_count != state_max:
        raise PoolError(
            f"Pool already uses --max {state_max}; refusing conflicting --max {cfg.max_count}"
        )


def pool_min_count(state: dict[str, Any]) -> int:
    return int(state.get("min_count", DEFAULT_MIN_COUNT))


def pool_max_count(state: dict[str, Any]) -> int:
    return int(state.get("max_count", DEFAULT_MAX_COUNT))


def normalize_loaded_state(
    cfg: PoolConfig,
    state: dict[str, Any],
    *,
    enforce_limits: bool,
) -> dict[str, Any]:
    if state.get("base_id") != cfg.base_id:
        raise PoolError(
            f"State file {cfg.state_path} belongs to {state.get('base_id')!r}, not {cfg.base_id!r}"
        )
    state_avd_home = state.get("avd_home")
    if state_avd_home and Path(state_avd_home).expanduser().resolve() != cfg.avd_home:
        raise PoolError(
            f"State file {cfg.state_path} belongs to AVD home "
            f"{state_avd_home!r}, not {str(cfg.avd_home)!r}"
        )
    state.setdefault("version", STATE_VERSION)
    state.setdefault("clone_prefix", cfg.clone_prefix)
    state.setdefault("clones", {})
    state["avd_home"] = str(cfg.avd_home)
    if enforce_limits:
        apply_pool_limits(cfg, state)
    else:
        state.setdefault("min_count", cfg.min_count)
        state.setdefault("max_count", cfg.max_count)
    return state


def load_existing_state(cfg: PoolConfig, *, enforce_limits: bool) -> dict[str, Any] | None:
    if not cfg.state_path.exists():
        return None
    with cfg.state_path.open("r", encoding="utf-8") as handle:
        state = json.load(handle)
    return normalize_loaded_state(cfg, state, enforce_limits=enforce_limits)


def load_state(cfg: PoolConfig) -> dict[str, Any]:
    state = load_existing_state(cfg, enforce_limits=True)
    if state is not None:
        return state
    state = default_state(cfg)
    apply_pool_limits(cfg, state)
    return state


def save_state(cfg: PoolConfig, state: dict[str, Any]) -> None:
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = cfg.state_path.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp_path, cfg.state_path)


@contextlib.contextmanager
def locked_state(cfg: PoolConfig) -> Iterator[dict[str, Any]]:
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    with cfg.lock_path.open("a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        state = load_state(cfg)
        try:
            yield state
        except Exception:
            raise
        else:
            save_state(cfg, state)
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def managed_clone_count(state: dict[str, Any]) -> int:
    return sum(
        1 for entry in state.get("clones", {}).values() if entry.get("state") in COUNTED_POOL_STATES
    )


def clone_count_after_committed_deletes(state: dict[str, Any]) -> int:
    return sum(
        1 for entry in state.get("clones", {}).values() if entry.get("state") in COUNTED_POOL_STATES
    )


def mark_entry_available(
    entry: dict[str, Any], timestamp: float, *, last_error: str | None = None
) -> None:
    entry.update(
        {
            "state": STATE_AVAILABLE,
            "lease_id": None,
            "lease_pid": None,
            "serial": None,
            "pid": None,
            "updated_at": timestamp,
        }
    )
    if last_error is not None:
        entry["last_error"] = last_error


def clone_sort_key(item: tuple[str, dict[str, Any]]) -> tuple[int, str]:
    name, entry = item
    index = entry.get("index")
    if not isinstance(index, int):
        match = re.search(r"_(\d+)$", name)
        index = int(match.group(1)) if match else 9999
    return index, name


def next_clone_name(cfg: PoolConfig, state: dict[str, Any]) -> tuple[str, int]:
    used_indices = {
        entry.get("index")
        for entry in state.get("clones", {}).values()
        if isinstance(entry.get("index"), int)
    }
    for index in range(1, max(pool_max_count(state), DEFAULT_MAX_COUNT) + 1000):
        if index not in used_indices:
            return f"{cfg.clone_prefix}_{index:02d}", index
    raise PoolError("Could not allocate a clone index")


def clone_avd(cfg: PoolConfig, clone_name: str) -> None:
    try:
        metadata_clone_avd(cfg.avd_home, cfg.base_id, clone_name)
    except AvdMetadataError as exc:
        raise PoolError(str(exc)) from exc


def delete_avd(cfg: PoolConfig, clone_name: str) -> None:
    try:
        metadata_delete_avd(cfg.avd_home, clone_name, managed_prefix=cfg.clone_prefix)
    except AvdMetadataError as exc:
        raise PoolError(str(exc)) from exc


def reconcile_state(cfg: PoolConfig, state: dict[str, Any]) -> None:
    clones = state.setdefault("clones", {})
    current_time = now()

    for name in list(clones):
        entry = clones[name]
        entry_state = entry.get("state")
        exists = avd_exists(cfg, name)
        age = current_time - float(
            entry.get("updated_at") or entry.get("created_at") or current_time
        )

        if entry_state == STATE_CREATING:
            if not exists and age >= CREATING_GRACE_SECONDS:
                del clones[name]
                continue
            if exists and age >= TRANSIENT_STATE_TTL_SECONDS:
                mark_entry_available(
                    entry, current_time, last_error="Recovered stale creating clone"
                )
            continue

        if entry_state == STATE_DELETING:
            if not exists:
                del clones[name]
                continue
            if age >= TRANSIENT_STATE_TTL_SECONDS:
                mark_entry_available(
                    entry, current_time, last_error="Recovered stale deleting clone"
                )
            continue

        if entry_state == STATE_FAILED:
            if not exists:
                del clones[name]
            continue

        if entry_state in {STATE_LEASED, STATE_RELEASING}:
            if not exists:
                del clones[name]
                continue
            if age >= LEASE_TTL_SECONDS:
                try:
                    stop_emulator(cfg, name, entry.get("serial"), timeout_seconds=60)
                except PoolError as exc:
                    entry["last_error"] = f"Failed to reclaim stale lease: {exc}"
                    entry["updated_at"] = current_time
                    continue
                mark_entry_available(entry, current_time, last_error="Reclaimed stale lease")
            continue

        if not exists:
            del clones[name]
            continue

    for ini_path in sorted(cfg.avd_home.glob(f"{cfg.clone_prefix}_*.ini")):
        clone_name = ini_path.stem
        if clone_name in clones or not avd_exists(cfg, clone_name):
            continue
        _, index = parse_clone_index(cfg, clone_name)
        clones[clone_name] = {
            "index": index,
            "state": STATE_AVAILABLE,
            "created_at": current_time,
            "updated_at": current_time,
            "adopted": True,
        }


def parse_clone_index(cfg: PoolConfig, clone_name: str) -> tuple[str, int]:
    match = re.match(re.escape(cfg.clone_prefix) + r"_(\d+)$", clone_name)
    if not match:
        raise PoolError(f"Clone name does not match pool prefix: {clone_name}")
    return clone_name, int(match.group(1))


def adb_devices(cfg: PoolConfig) -> dict[str, str]:
    result = run_command([cfg.adb_path, "devices"], timeout=15)
    devices: dict[str, str] = {}
    for line in result.stdout.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2:
            devices[parts[0]] = parts[1]
    return devices


def avd_name_for_serial(cfg: PoolConfig, serial: str) -> str | None:
    result = run_command(
        [cfg.adb_path, "-s", serial, "emu", "avd", "name"], check=False, timeout=10
    )
    if result.returncode != 0:
        return None
    for line in result.stdout.splitlines():
        clean = line.strip()
        if clean and clean != "OK":
            return clean
    return None


def serial_for_avd(cfg: PoolConfig, avd_name: str) -> str | None:
    for serial, status in adb_devices(cfg).items():
        if not serial.startswith("emulator-") or status not in {"device", "offline"}:
            continue
        if avd_name_for_serial(cfg, serial) == avd_name:
            return serial
    return None


def is_booted(cfg: PoolConfig, serial: str) -> bool:
    result = run_command(
        [cfg.adb_path, "-s", serial, "shell", "getprop", "sys.boot_completed"],
        check=False,
        timeout=10,
    )
    return result.returncode == 0 and result.stdout.strip() == "1"


def wait_for_started_serial(
    cfg: PoolConfig,
    avd_name: str,
    *,
    process: subprocess.Popen[Any] | None,
    timeout_seconds: int,
) -> str:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        serial = serial_for_avd(cfg, avd_name)
        if serial and is_booted(cfg, serial):
            return serial
        if process is not None and process.poll() is not None and not serial:
            raise PoolError(f"Emulator process exited before {avd_name} appeared in adb")
        time.sleep(2)
    raise PoolError(f"Timed out waiting for {avd_name} to boot")


def start_emulator(cfg: PoolConfig, avd_name: str, args: argparse.Namespace) -> dict[str, Any]:
    existing_serial = serial_for_avd(cfg, avd_name)
    if existing_serial:
        serial = wait_for_started_serial(
            cfg,
            avd_name,
            process=None,
            timeout_seconds=args.boot_timeout,
        )
        return {"serial": serial, "pid": None, "log_path": None, "already_running": True}

    cfg.logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = cfg.logs_dir / f"{avd_name}-{int(now())}.log"

    command = [cfg.emulator_path, "-avd", avd_name]
    if not args.window:
        command.append("-no-window")
    if not args.audio:
        command.append("-no-audio")
    if not args.boot_anim:
        command.append("-no-boot-anim")
    command.extend(args.emulator_arg or [])

    log_file = log_path.open("ab")
    try:
        process = subprocess.Popen(
            command,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except Exception:
        log_file.close()
        raise

    try:
        serial = wait_for_started_serial(
            cfg,
            avd_name,
            process=process,
            timeout_seconds=args.boot_timeout,
        )
        return {
            "serial": serial,
            "pid": process.pid,
            "log_path": str(log_path),
            "already_running": False,
        }
    except Exception:
        if process.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
        raise
    finally:
        log_file.close()


def wait_for_avd_gone(cfg: PoolConfig, avd_name: str, timeout_seconds: int) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if serial_for_avd(cfg, avd_name) is None:
            return True
        time.sleep(2)
    return False


def serial_matches_avd(cfg: PoolConfig, serial: str, avd_name: str) -> bool:
    devices = adb_devices(cfg)
    if serial not in devices:
        return False
    return avd_name_for_serial(cfg, serial) == avd_name


def stop_emulator(cfg: PoolConfig, avd_name: str, serial: str | None, timeout_seconds: int) -> str:
    resolved_serial = serial if serial and serial_matches_avd(cfg, serial, avd_name) else None
    if not resolved_serial:
        resolved_serial = serial_for_avd(cfg, avd_name)
    if not resolved_serial:
        return "not_running"

    run_command([cfg.adb_path, "-s", resolved_serial, "emu", "kill"], check=False, timeout=15)
    if wait_for_avd_gone(cfg, avd_name, timeout_seconds):
        return "stopped"
    raise PoolError(f"Timed out waiting for {avd_name} ({resolved_serial}) to stop")


def choose_available_clone(
    state: dict[str, Any],
    preferred_clone_name: str | None = None,
) -> tuple[str, dict[str, Any]] | None:
    available = [
        (name, entry)
        for name, entry in state.get("clones", {}).items()
        if entry.get("state") == STATE_AVAILABLE
    ]
    if not available:
        return None
    if preferred_clone_name:
        for name, entry in available:
            if name == preferred_clone_name:
                return name, entry
    return min(available, key=clone_sort_key)


def mark_clone_leased(cfg: PoolConfig, clone_name: str, lease_id: str) -> None:
    with locked_state(cfg) as state:
        entry = state["clones"].setdefault(clone_name, {})
        _, index = parse_clone_index(cfg, clone_name)
        entry.update(
            {
                "index": entry.get("index", index),
                "state": STATE_LEASED,
                "lease_id": lease_id,
                "lease_pid": os.getpid(),
                "leased_at": now(),
                "updated_at": now(),
                "serial": None,
                "last_error": None,
            }
        )


def record_start_result(
    cfg: PoolConfig, clone_name: str, lease_id: str, start_result: dict[str, Any]
) -> None:
    with locked_state(cfg) as state:
        entry = state["clones"].get(clone_name)
        if not entry:
            raise PoolError(f"Clone disappeared from state during start: {clone_name}")
        if entry.get("lease_id") != lease_id:
            raise PoolError(f"Lease changed during start for {clone_name}")
        entry.update(
            {
                "state": STATE_LEASED,
                "serial": start_result.get("serial"),
                "pid": start_result.get("pid"),
                "emulator_log": start_result.get("log_path"),
                "started_at": now(),
                "updated_at": now(),
            }
        )


def quarantine_failed_acquire(
    cfg: PoolConfig, clone_name: str, lease_id: str, error: Exception
) -> bool:
    with locked_state(cfg) as state:
        entry = state.get("clones", {}).get(clone_name)
        if not entry or entry.get("lease_id") != lease_id:
            return False
        entry.update(
            {
                "state": STATE_FAILED,
                "lease_id": None,
                "serial": None,
                "pid": None,
                "last_error": str(error),
                "failed_at": now(),
                "updated_at": now(),
            }
        )
        return True


def delete_quarantined_clone(cfg: PoolConfig, clone_name: str, original_error: Exception) -> None:
    try:
        stop_emulator(cfg, clone_name, None, timeout_seconds=60)
        delete_avd(cfg, clone_name)
    except Exception as cleanup_error:
        with locked_state(cfg) as state:
            entry = state.get("clones", {}).get(clone_name)
            if entry and entry.get("state") == STATE_FAILED:
                entry["last_error"] = (
                    f"Acquire failed: {original_error}; cleanup failed: {cleanup_error}"
                )
                entry["updated_at"] = now()
        return

    with locked_state(cfg) as state:
        entry = state.get("clones", {}).get(clone_name)
        if entry and entry.get("state") == STATE_FAILED:
            del state["clones"][clone_name]


class LeaseLifecycle:
    def __init__(self, cfg: PoolConfig):
        self.cfg = cfg

    def reserve(
        self,
        wait_timeout: int | None,
        poll_interval: int,
        preferred_clone_name: str | None,
    ) -> LeaseReservation:
        wait_deadline = None if wait_timeout is None else time.monotonic() + wait_timeout

        while True:
            with locked_state(self.cfg) as state:
                reconcile_state(self.cfg, state)
                available = choose_available_clone(state, preferred_clone_name)
                if available:
                    clone_name, entry = available
                    lease_id = uuid.uuid4().hex
                    entry.update(
                        {
                            "state": STATE_LEASED,
                            "lease_id": lease_id,
                            "lease_pid": os.getpid(),
                            "leased_at": now(),
                            "updated_at": now(),
                            "last_error": None,
                        }
                    )
                    return LeaseReservation(clone_name=clone_name, lease_id=lease_id, created=False)

                if managed_clone_count(state) < pool_max_count(state):
                    clone_name, index = next_clone_name(self.cfg, state)
                    lease_id = uuid.uuid4().hex
                    state["clones"][clone_name] = {
                        "index": index,
                        "state": STATE_CREATING,
                        "created_at": now(),
                        "updated_at": now(),
                        "lease_id": lease_id,
                    }
                    return LeaseReservation(clone_name=clone_name, lease_id=lease_id, created=True)

                leased = sum(
                    1 for entry in state["clones"].values() if entry.get("state") == STATE_LEASED
                )
                eprint(
                    f"All emulator clones are busy for base {self.cfg.base_id} "
                    f"({leased}/{managed_clone_count(state)} leased, max {pool_max_count(state)}); waiting."
                )

            if wait_deadline is not None and time.monotonic() >= wait_deadline:
                raise PoolError("Timed out waiting for an emulator clone")
            time.sleep(poll_interval)

    def start(self, reservation: LeaseReservation, args: argparse.Namespace) -> dict[str, Any]:
        if reservation.created:
            eprint(f"Cloning base AVD {self.cfg.base_id} -> {reservation.clone_name}")
            clone_avd(self.cfg, reservation.clone_name)
            mark_clone_leased(self.cfg, reservation.clone_name, reservation.lease_id)

        eprint(f"Starting emulator clone {reservation.clone_name}")
        start_result = start_emulator(self.cfg, reservation.clone_name, args)
        record_start_result(self.cfg, reservation.clone_name, reservation.lease_id, start_result)
        return start_result

    def rollback_acquire(self, reservation: LeaseReservation, error: Exception) -> None:
        if quarantine_failed_acquire(self.cfg, reservation.clone_name, reservation.lease_id, error):
            delete_quarantined_clone(self.cfg, reservation.clone_name, error)

    def begin_release(
        self,
        *,
        lease_id: str | None,
        avd_name: str | None,
        serial_override: str | None,
        force: bool,
    ) -> tuple[str, str | None]:
        with locked_state(self.cfg) as state:
            reconcile_state(self.cfg, state)
            clone_name, entry = find_clone_for_release(
                state,
                lease_id=lease_id,
                avd_name=avd_name,
                force=force,
            )
            if lease_id and entry.get("lease_id") != lease_id and not force:
                raise PoolError(f"Lease id does not match active lease for {clone_name}")
            serial = serial_override or entry.get("serial")
            entry["state"] = STATE_RELEASING
            entry["updated_at"] = now()
            return clone_name, serial

    def restore_failed_release(
        self, clone_name: str, lease_id: str | None, force: bool, error: Exception
    ) -> None:
        with locked_state(self.cfg) as state:
            entry = state.get("clones", {}).get(clone_name)
            if entry and (not lease_id or entry.get("lease_id") == lease_id or force):
                entry["state"] = STATE_LEASED
                entry["last_error"] = str(error)
                entry["updated_at"] = now()

    def complete_release(self, clone_name: str) -> bool | None:
        with locked_state(self.cfg) as state:
            reconcile_state(self.cfg, state)
            entry = state["clones"].get(clone_name)
            if not entry:
                return None
            if clone_count_after_committed_deletes(state) > pool_min_count(state):
                entry["state"] = STATE_DELETING
                entry["updated_at"] = now()
                return True
            entry.update(
                {
                    "state": STATE_AVAILABLE,
                    "lease_id": None,
                    "lease_pid": None,
                    "serial": None,
                    "pid": None,
                    "released_at": now(),
                    "updated_at": now(),
                }
            )
            return False

    def forget_deleted_clone(self, clone_name: str) -> None:
        with locked_state(self.cfg) as state:
            state["clones"].pop(clone_name, None)


def acquire(args: argparse.Namespace) -> int:
    cfg = require_config(resolve_config(args))
    lifecycle = LeaseLifecycle(cfg)
    preferred_clone_name = args.prefer_avd or os.environ.get("ANDROID_EMULATOR_AVD")
    reservation = lifecycle.reserve(args.wait_timeout, args.poll_interval, preferred_clone_name)

    try:
        start_result = lifecycle.start(reservation, args)
    except Exception as exc:
        lifecycle.rollback_acquire(reservation, exc)
        raise

    emit_acquire_result(
        cfg, reservation.clone_name, reservation.lease_id, start_result, args.format
    )
    return 0


def emit_acquire_result(
    cfg: PoolConfig,
    clone_name: str,
    lease_id: str,
    start_result: dict[str, Any],
    output_format: str,
) -> None:
    script_path = Path(__file__).resolve()
    release_cmd = [
        sys.executable,
        str(script_path),
        "release",
        "--base",
        cfg.base_id,
        "--pool-dir",
        str(cfg.pool_dir),
        "--avd-home",
        str(cfg.avd_home),
        "--adb-path",
        cfg.adb_path,
        "--emulator-path",
        cfg.emulator_path,
        "--lease-id",
        lease_id,
    ]
    payload = {
        "base_id": cfg.base_id,
        "avd": clone_name,
        "lease_id": lease_id,
        "serial": start_result["serial"],
        "pool_dir": str(cfg.pool_dir),
        "release_command": release_cmd,
        "emulator_log": start_result.get("log_path"),
    }

    if output_format == "json":
        print(json.dumps(payload, indent=2, sort_keys=True))
        return

    release_shell = " ".join(shlex.quote(part) for part in release_cmd)
    exports = {
        "ANDROID_EMULATOR_BASE_ID": cfg.base_id,
        "ANDROID_EMULATOR_AVD": clone_name,
        "ANDROID_EMULATOR_LEASE_ID": lease_id,
        "ANDROID_SERIAL": start_result["serial"],
        "ANDROID_EMULATOR_POOL_DIR": str(cfg.pool_dir),
        "ANDROID_EMULATOR_RELEASE_CMD": release_shell,
    }
    if start_result.get("log_path"):
        exports["ANDROID_EMULATOR_LOG"] = start_result["log_path"]
    for key, value in exports.items():
        print(f"export {key}={shlex.quote(str(value))}")


def find_clone_for_release(
    state: dict[str, Any],
    *,
    lease_id: str | None,
    avd_name: str | None,
    force: bool,
) -> tuple[str, dict[str, Any]]:
    clones = state.get("clones", {})

    if lease_id:
        matches = [
            (name, entry) for name, entry in clones.items() if entry.get("lease_id") == lease_id
        ]
        if len(matches) > 1:
            raise PoolError("Release target matched multiple clones")
        if matches:
            clone_name, entry = matches[0]
            if avd_name and clone_name != avd_name:
                if not force:
                    raise PoolError(
                        f"Lease id belongs to {clone_name}, not requested AVD {avd_name}"
                    )
            else:
                return clone_name, entry

    if avd_name:
        if not force:
            raise PoolError("Releasing by AVD name requires --force or a matching --lease-id")
        entry = clones.get(avd_name)
        if entry:
            return avd_name, entry

    target = lease_id or avd_name
    raise PoolError(f"No clone lease found for {target!r}")


def release(args: argparse.Namespace) -> int:
    cfg = require_config(resolve_config(args))
    lifecycle = LeaseLifecycle(cfg)
    force_by_explicit_avd = args.force and args.avd and not args.lease_id
    lease_id = args.lease_id or (
        None if force_by_explicit_avd else os.environ.get("ANDROID_EMULATOR_LEASE_ID")
    )
    avd_name = args.avd if args.lease_id else args.avd or os.environ.get("ANDROID_EMULATOR_AVD")
    if not lease_id and not avd_name:
        raise PoolError("release requires --lease-id, --avd, or ANDROID_EMULATOR_LEASE_ID")

    clone_name, serial = lifecycle.begin_release(
        lease_id=lease_id,
        avd_name=avd_name,
        serial_override=args.serial,
        force=args.force,
    )

    try:
        stop_result = stop_emulator(cfg, clone_name, serial, args.stop_timeout)
    except PoolError as exc:
        lifecycle.restore_failed_release(clone_name, lease_id, args.force, exc)
        raise

    if stop_result == "not_running":
        eprint(f"No running emulator found for {clone_name}, or it already stopped.")

    should_delete = lifecycle.complete_release(clone_name)
    if should_delete is None:
        return 0

    if should_delete:
        delete_avd(cfg, clone_name)
        lifecycle.forget_deleted_clone(clone_name)
        result = {"released": clone_name, "removed": True}
    else:
        result = {"released": clone_name, "removed": False}

    if args.format == "json":
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        action = "removed" if result["removed"] else "kept"
        print(f"Released {clone_name}; clone {action}.")
    return 0


def ensure_min(args: argparse.Namespace) -> int:
    cfg = require_config(resolve_config(args))
    created: list[str] = []

    while True:
        with locked_state(cfg) as state:
            reconcile_state(cfg, state)
            if managed_clone_count(state) >= pool_min_count(state):
                break
            if managed_clone_count(state) >= pool_max_count(state):
                raise PoolError("Cannot ensure min because pool is already at max capacity")
            clone_name, index = next_clone_name(cfg, state)
            state["clones"][clone_name] = {
                "index": index,
                "state": STATE_CREATING,
                "created_at": now(),
                "updated_at": now(),
            }

        eprint(f"Creating warm clone {clone_name}")
        try:
            clone_avd(cfg, clone_name)
        except Exception:
            with locked_state(cfg) as state:
                state["clones"].pop(clone_name, None)
            raise

        with locked_state(cfg) as state:
            entry = state["clones"][clone_name]
            entry["state"] = STATE_AVAILABLE
            entry["updated_at"] = now()
        created.append(clone_name)

    with locked_state(cfg) as state:
        min_count = pool_min_count(state)
    print(json.dumps({"created": created, "min": min_count}, indent=2, sort_keys=True))
    return 0


def prune(args: argparse.Namespace) -> int:
    cfg = require_config(resolve_config(args))
    removed: list[str] = []

    while True:
        with locked_state(cfg) as state:
            reconcile_state(cfg, state)
            if managed_clone_count(state) <= pool_min_count(state):
                break
            available = sorted(
                [
                    (name, entry)
                    for name, entry in state.get("clones", {}).items()
                    if entry.get("state") == STATE_AVAILABLE
                ],
                key=clone_sort_key,
                reverse=True,
            )
            if not available:
                break
            clone_name, entry = available[0]
            entry["state"] = STATE_DELETING
            entry["updated_at"] = now()

        delete_avd(cfg, clone_name)
        with locked_state(cfg) as state:
            state["clones"].pop(clone_name, None)
        removed.append(clone_name)

    with locked_state(cfg) as state:
        min_count = pool_min_count(state)
    print(json.dumps({"removed": removed, "min": min_count}, indent=2, sort_keys=True))
    return 0


def list_pool(args: argparse.Namespace) -> int:
    if not args.base:
        return list_all_pools(args)

    cfg = resolve_config(
        args,
        required_base=True,
        use_env_base=False,
        resolve_tools=False,
    )
    if cfg is None:
        return list_all_pools(args)

    state = load_existing_state(cfg, enforce_limits=False)
    state_copy = json.loads(json.dumps(state or default_state(cfg)))

    if args.format == "json":
        print(json.dumps(state_copy, indent=2, sort_keys=True))
        return 0

    print(f"Base: {cfg.base_id}")
    print(f"Pool: {cfg.state_dir}")
    print(f"AVD home: {cfg.avd_home}")
    print(f"Limits: min={pool_min_count(state_copy)} max={pool_max_count(state_copy)}")
    print()
    print(f"{'AVD':44} {'STATE':12} {'SERIAL':16} {'LEASE'}")
    for name, entry in sorted(state_copy.get("clones", {}).items(), key=clone_sort_key):
        print(
            f"{name[:44]:44} "
            f"{str(entry.get('state', 'unknown'))[:12]:12} "
            f"{str(entry.get('serial') or '-')[:16]:16} "
            f"{entry.get('lease_id') or '-'}"
        )
    return 0


def list_all_pools(args: argparse.Namespace) -> int:
    pool_dir = expand_path(
        getattr(args, "pool_dir", None), Path.home() / ".codex" / "android-emulator-manager"
    )
    states: list[dict[str, Any]] = []
    for state_path in sorted(pool_dir.glob("*/state.json")):
        with state_path.open("r", encoding="utf-8") as handle:
            states.append(json.load(handle))

    if args.format == "json":
        print(json.dumps(states, indent=2, sort_keys=True))
        return 0

    if not states:
        print(f"No emulator pools found in {pool_dir}")
        return 0
    for state in states:
        print(f"{state.get('base_id')} ({len(state.get('clones', {}))} clones)")
    return 0


def doctor(args: argparse.Namespace) -> int:
    cfg = require_config(resolve_config(args))
    base_ini = avd_ini_path(cfg, cfg.base_id)
    base_dir = avd_dir_path(cfg, cfg.base_id)
    if cfg.state_path.exists():
        with locked_state(cfg) as state:
            min_count = pool_min_count(state)
            max_count = pool_max_count(state)
    else:
        min_count = cfg.min_count
        max_count = cfg.max_count
    details = {
        "base_id": cfg.base_id,
        "base_ini_exists": base_ini.exists(),
        "base_ini": str(base_ini),
        "base_dir_exists": base_dir.exists(),
        "base_dir": str(base_dir),
        "adb_path": cfg.adb_path,
        "emulator_path": cfg.emulator_path,
        "pool_dir": str(cfg.pool_dir),
        "avd_home": str(cfg.avd_home),
        "min": min_count,
        "max": max_count,
    }
    print(json.dumps(details, indent=2, sort_keys=True))
    if not base_ini.exists() or not base_dir.exists():
        return 1
    return 0


def require_config(cfg: PoolConfig | None) -> PoolConfig:
    if cfg is None:
        raise PoolError("This command requires --base or ANDROID_EMULATOR_BASE_ID")
    return cfg


def add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--base", help="Base AVD id to clone. Defaults to ANDROID_EMULATOR_BASE_ID."
    )
    parser.add_argument(
        "--min", dest="min_count", type=int, help="Minimum clones to keep. Default: 3."
    )
    parser.add_argument(
        "--max", dest="max_count", type=int, help="Maximum clones allowed. Default: 5."
    )
    parser.add_argument(
        "--pool-dir", help="Pool metadata directory. Default: ~/.codex/android-emulator-manager."
    )
    parser.add_argument(
        "--avd-home",
        help="AVD home directory. Default follows ANDROID_AVD_HOME, then ~/.android/avd.",
    )
    parser.add_argument("--adb-path", help="Path to adb.")
    parser.add_argument("--emulator-path", help="Path to Android emulator binary.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Lease and recycle cloned Android emulator AVDs.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    acquire_parser = subparsers.add_parser(
        "acquire", help="Lease, start, and print one emulator clone."
    )
    add_common_args(acquire_parser)
    acquire_parser.add_argument("--format", choices=("env", "json"), default="env")
    acquire_parser.add_argument(
        "--wait-timeout", type=int, help="Seconds to wait for a free clone. Default: wait forever."
    )
    acquire_parser.add_argument(
        "--poll-interval", type=int, default=5, help="Seconds between availability checks."
    )
    acquire_parser.add_argument(
        "--boot-timeout", type=int, default=300, help="Seconds to wait for the emulator to boot."
    )
    acquire_parser.add_argument(
        "--window", action="store_true", help="Show the emulator window. Default is headless."
    )
    acquire_parser.add_argument(
        "--audio", action="store_true", help="Enable emulator audio. Default passes -no-audio."
    )
    acquire_parser.add_argument(
        "--boot-anim",
        action="store_true",
        help="Keep boot animation. Default passes -no-boot-anim.",
    )
    acquire_parser.add_argument(
        "--prefer-avd",
        help="Prefer this stopped clone if it is available. Defaults to ANDROID_EMULATOR_AVD.",
    )
    acquire_parser.add_argument(
        "--emulator-arg",
        action="append",
        default=[],
        help="Extra emulator argument. Repeat for multiple args; use --emulator-arg=-grpc for values starting with '-'.",
    )
    acquire_parser.set_defaults(func=acquire)

    release_parser = subparsers.add_parser(
        "release", help="Stop and release a leased emulator clone."
    )
    add_common_args(release_parser)
    release_parser.add_argument(
        "--lease-id", help="Lease id from acquire. Defaults to ANDROID_EMULATOR_LEASE_ID."
    )
    release_parser.add_argument("--avd", help="AVD clone name. Defaults to ANDROID_EMULATOR_AVD.")
    release_parser.add_argument(
        "--serial",
        help="Explicit adb serial override. Defaults to the serial recorded on the lease.",
    )
    release_parser.add_argument(
        "--force", action="store_true", help="Release by AVD name even without a matching lease id."
    )
    release_parser.add_argument(
        "--stop-timeout", type=int, default=120, help="Seconds to wait for emulator shutdown."
    )
    release_parser.add_argument("--format", choices=("text", "json"), default="text")
    release_parser.set_defaults(func=release)

    ensure_parser = subparsers.add_parser(
        "ensure-min", help="Create stopped clones until the pool reaches --min."
    )
    add_common_args(ensure_parser)
    ensure_parser.set_defaults(func=ensure_min)

    prune_parser = subparsers.add_parser(
        "prune", help="Remove available stopped clones above --min."
    )
    add_common_args(prune_parser)
    prune_parser.set_defaults(func=prune)

    list_parser = subparsers.add_parser(
        "list", help="List one pool, or all pools if --base is omitted."
    )
    add_common_args(list_parser)
    list_parser.add_argument("--format", choices=("text", "json"), default="text")
    list_parser.set_defaults(func=list_pool)

    doctor_parser = subparsers.add_parser("doctor", help="Check tool paths and base AVD files.")
    add_common_args(doctor_parser)
    doctor_parser.set_defaults(func=doctor)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        eprint("Interrupted.")
        return 130
    except PoolError as exc:
        eprint(f"error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
