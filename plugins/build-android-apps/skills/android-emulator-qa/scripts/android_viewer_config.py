"""User configuration for android-viewer."""

from __future__ import annotations

import configparser
import os
import shlex
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable

CONFIG_PATH = Path("~/.android_viewer").expanduser()

DEFAULT_CONFIG: dict[str, Any] = {
    "default_backend": "local",
    "local": {
        "clone": None,
        "avd_prefix": "android_viewer",
        "system_image": "system-images;android-36.1;google_apis_playstore;arm64-v8a",
        "avd_display_size": "720x1280",
        "avd_density": 210,
        "boot_timeout": 180,
    },
    "viewer": {
        "theme": "system",
        "logcat_open": False,
        "viewstream_open": True,
    },
}

ConfigCoercer = Callable[[Path, str, str, str], Any]
FILE_SCHEMA: dict[str, dict[str, ConfigCoercer]] = {
    "android_viewer": {
        "default_backend": lambda path, section, key, value: _backend(path, section, key, value),
    },
    "local": {
        "clone": lambda _path, _section, _key, value: _optional_string(value),
        "avd_prefix": lambda _path, _section, _key, value: value.strip(),
        "system_image": lambda _path, _section, _key, value: value.strip(),
        "avd_display_size": lambda _path, _section, _key, value: value.strip(),
        "avd_density": lambda path, section, key, value: _integer(path, section, key, value),
        "boot_timeout": lambda path, section, key, value: _integer(path, section, key, value),
    },
    "viewer": {
        "theme": lambda path, section, key, value: _theme(path, section, key, value),
        "logcat_open": lambda path, section, key, value: _boolean(path, section, key, value),
        "viewstream_open": lambda path, section, key, value: _boolean(path, section, key, value),
    },
}


def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    if not path.exists():
        return _deep_copy(DEFAULT_CONFIG)

    return _load_file_config(path, path.read_text(encoding="utf-8"))


def ensure_config(path: Path = CONFIG_PATH) -> Path:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(format_config(DEFAULT_CONFIG), encoding="utf-8")
    return path


def format_config(config: dict[str, Any]) -> str:
    return "\n".join(
        [
            "# ~/.android_viewer",
            "# Stable defaults only. Use flags for per-run lifecycle options like --interactive=false.",
            "# Runtime values such as --logcat-server-port also stay as command flags.",
            "",
            "[android_viewer]",
            f"default_backend = {_format_value(config.get('default_backend'))}",
            "",
            "[local]",
            "# Set clone to an AVD name such as <avd_name>, or leave blank for a fresh disposable AVD.",
            f"clone = {_format_value(_section(config, 'local').get('clone'))}",
            f"avd_prefix = {_format_value(_section(config, 'local').get('avd_prefix'))}",
            f"system_image = {_format_value(_section(config, 'local').get('system_image'))}",
            f"avd_display_size = {_format_value(_section(config, 'local').get('avd_display_size'))}",
            f"avd_density = {_format_value(_section(config, 'local').get('avd_density'))}",
            f"boot_timeout = {_format_value(_section(config, 'local').get('boot_timeout'))}",
            "",
            "[viewer]",
            "# Stable viewer preferences only.",
            f"theme = {_format_value(_section(config, 'viewer').get('theme'))}",
            f"logcat_open = {_format_value(_section(config, 'viewer').get('logcat_open'))}",
            f"viewstream_open = {_format_value(_section(config, 'viewer').get('viewstream_open'))}",
            "",
        ]
    )


def open_editor(path: Path = CONFIG_PATH) -> int:
    ensure_config(path)
    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR")
    if editor:
        return subprocess.call([*shlex.split(editor), str(path)])
    if sys.platform == "darwin":
        return subprocess.call(["open", "-W", "-t", str(path)])
    return subprocess.call(["vi", str(path)])


def _load_file_config(path: Path, text: str) -> dict[str, Any]:
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    try:
        parser.read_string(text)
    except configparser.Error as exc:
        raise ValueError(
            f"invalid config in {path}: {exc}\n"
            "Expected file style sections like [android_viewer], [local], and [viewer]."
        ) from exc

    config = _deep_copy(DEFAULT_CONFIG)
    for section in parser.sections():
        if section == "remote":
            # Older configs may contain backend defaults that this package no
            # longer supports. Keep local startup tolerant of them.
            continue
        if section not in FILE_SCHEMA:
            allowed = ", ".join(sorted(FILE_SCHEMA))
            hint = _unsupported_section_hint(section)
            raise ValueError(
                f"unsupported config section in {path}: [{section}]\nAllowed sections: {allowed}{hint}"
            )
        target = config if section == "android_viewer" else config[section]
        schema = FILE_SCHEMA[section]
        for key, value in parser.items(section):
            if key not in schema:
                allowed = ", ".join(sorted(schema))
                hint = _unsupported_key_hint(f"{section}.{key}")
                raise ValueError(
                    f"unsupported config key in {path}: {section}.{key}\nAllowed keys here: {allowed}{hint}"
                )
            target[key] = schema[key](path, section, key, value)
    return config


def _section(config: dict[str, Any], name: str) -> dict[str, Any]:
    value = config.get(name)
    return value if isinstance(value, dict) else {}


def _format_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value).lower()
    return str(value)


def _optional_string(value: str) -> str | None:
    clean = value.strip()
    if not clean or clean.lower() in {"null", "none"}:
        return None
    return clean


def _integer(path: Path, section: str, key: str, value: str) -> int:
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(
            f"invalid config value in {path}: {section}.{key} must be an integer, got {value!r}"
        ) from exc


def _boolean(path: Path, section: str, key: str, value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"1", "true", "t", "yes", "y", "on"}:
        return True
    if normalized in {"0", "false", "f", "no", "n", "off"}:
        return False
    raise ValueError(
        f"invalid config value in {path}: {section}.{key} must be true or false, got {value!r}"
    )


def _backend(path: Path, section: str, key: str, value: str) -> str:
    backend = value.strip()
    if backend:
        return backend
    raise ValueError(f"invalid config value in {path}: {section}.{key} must not be blank.")


def _theme(path: Path, section: str, key: str, value: str) -> str:
    theme = value.strip()
    if theme in {"system", "light", "dark"}:
        return theme
    raise ValueError(
        f"invalid config value in {path}: {section}.{key} must be system, light, or dark, got {value!r}"
    )


def _deep_copy(value: dict[str, Any]) -> dict[str, Any]:
    return deepcopy(value)


def _unsupported_section_hint(section: str) -> str:
    if section == "start":
        return "\nUse explicit command flags like --interactive=false for lifecycle behavior."
    return ""


def _unsupported_key_hint(key: str) -> str:
    if key == "start" or key.startswith("start.") or key == "android_viewer.interactive":
        return "\nUse explicit command flags like --interactive=false for lifecycle behavior."
    if key.endswith(".logcat_server_port"):
        return "\nUse --logcat-server-port for per-run viewer ports."
    if key.endswith(".no_logcat_server"):
        return "\nUse --no-logcat-server for one-off server-disable behavior."
    return ""
