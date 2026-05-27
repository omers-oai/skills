#!/usr/bin/env python3
"""Shared helpers for Android AVD clone metadata."""

from __future__ import annotations

import shutil
from pathlib import Path


class AvdMetadataError(RuntimeError):
    pass


def read_properties(path: Path) -> tuple[dict[str, str], list[str]]:
    if not path.exists():
        return {}, []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    props: dict[str, str] = {}
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        props[key.strip()] = value.strip()
    return props, lines


def write_properties(path: Path, updates: dict[str, str]) -> None:
    _, lines = read_properties(path)
    seen: set[str] = set()
    output: list[str] = []

    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            output.append(line)
            continue
        key, _ = line.split("=", 1)
        clean_key = key.strip()
        if clean_key in updates:
            output.append(f"{clean_key}={updates[clean_key]}")
            seen.add(clean_key)
        else:
            output.append(line)

    for key, value in updates.items():
        if key not in seen:
            output.append(f"{key}={value}")

    path.write_text("\n".join(output) + "\n", encoding="utf-8")


def avd_ini_path(avd_home: Path, avd_name: str) -> Path:
    return avd_home / f"{avd_name}.ini"


def default_avd_dir_path(avd_home: Path, avd_name: str) -> Path:
    return avd_home / f"{avd_name}.avd"


def avd_dir_path(avd_home: Path, avd_name: str) -> Path:
    ini_path = avd_ini_path(avd_home, avd_name)
    props, _ = read_properties(ini_path)
    raw_path = props.get("path")
    if raw_path:
        return Path(raw_path).expanduser()
    return default_avd_dir_path(avd_home, avd_name)


def avd_exists(avd_home: Path, avd_name: str) -> bool:
    return avd_ini_path(avd_home, avd_name).exists() and avd_dir_path(avd_home, avd_name).exists()


def avd_metadata_exists(avd_home: Path, avd_name: str) -> bool:
    return avd_ini_path(avd_home, avd_name).exists() or avd_dir_path(avd_home, avd_name).exists()


def remove_stale_clone_locks(clone_dir: Path) -> None:
    if not clone_dir.exists():
        return
    for path in clone_dir.rglob("*"):
        if path.name.endswith(".lock") or path.name == "multiinstance.lock":
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)


def clone_avd(avd_home: Path, source_name: str, target_name: str) -> None:
    source_ini = avd_ini_path(avd_home, source_name)
    if not source_ini.exists():
        raise AvdMetadataError(f"Source AVD ini not found: {source_ini}")

    source_props, _ = read_properties(source_ini)
    source_dir = Path(
        source_props.get("path", str(default_avd_dir_path(avd_home, source_name)))
    ).expanduser()
    if not source_dir.exists():
        raise AvdMetadataError(f"Source AVD directory not found: {source_dir}")

    target_ini = avd_ini_path(avd_home, target_name)
    target_dir = default_avd_dir_path(avd_home, target_name)
    if target_ini.exists() or target_dir.exists():
        raise AvdMetadataError(f"AVD already exists: {target_name}")

    avd_home.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source_dir, target_dir, symlinks=True)
    remove_stale_clone_locks(target_dir)

    ini_updates = dict(source_props)
    ini_updates["path"] = str(target_dir)
    if avd_home.name == "avd":
        ini_updates["path.rel"] = f"avd/{target_name}.avd"
    else:
        ini_updates.pop("path.rel", None)
    ini_updates.setdefault("avd.ini.encoding", "UTF-8")
    write_properties(target_ini, ini_updates)

    write_properties(
        target_dir / "config.ini",
        {
            "AvdId": target_name,
            "avd.ini.displayname": target_name,
        },
    )


def delete_avd(avd_home: Path, avd_name: str, *, managed_prefix: str | None = None) -> None:
    if managed_prefix and not avd_name.startswith(managed_prefix + "_"):
        raise AvdMetadataError(f"Refusing to delete unmanaged AVD: {avd_name}")
    avd_ini = avd_ini_path(avd_home, avd_name)
    avd_dir = avd_dir_path(avd_home, avd_name)
    if avd_dir.exists():
        shutil.rmtree(avd_dir)
    avd_ini.unlink(missing_ok=True)
