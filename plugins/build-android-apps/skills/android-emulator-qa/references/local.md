# Local ADB Workflows

Use this file when `backing_source=local` or when attaching to an explicitly requested existing local adb serial.

Unless the user asks to attach to an existing device, `backing_source=local` means creating a fresh disposable emulator with the local helper. Do not reuse an already-running emulator or physical device by default.

## Quick Start

For a fresh disposable local emulator with an interactive `adb shell`:

```bash
scripts/android_viewer doctor --backend local
scripts/android_viewer start --local
```

For a fresh disposable local emulator that keeps the browser viewer running until interrupted:

```bash
scripts/android_viewer start --local --interactive=false --logcat-server-port 0
```

For a disposable clone of an existing AVD, stop the source emulator first and pass its AVD name:

```bash
scripts/android_viewer start --local --clone <source-avd-name>
```

The local backend creates a unique AVD, waits for boot, prints a `See your device at` URL like http://127.0.0.1:12345, then kills and deletes that AVD when the interactive shell exits, the detached process is interrupted, or the helper is killed. It also prints parseable `ANDROID_VIEWER_URL`, `ANDROID_VIEWER_SERIAL`, and `ANDROID_VIEWER_AVD` lines for scripts and AI agents.

Always show the printed `See your device at` HTML URL to the user so they can follow along in the browser. Do not wrap the actual URL in backticks or inline code; leave it as a plain clickable URL.

## ADB Preflight

After startup, probe `adb` in the sandbox before higher-level wrappers:

```bash
adb -s <serial> get-state
```

- If that fails with the smartsocket or daemon-bootstrap error, request one narrow escalation for `adb start-server`, then retry the intended command in the sandbox.
- Do not escalate higher-level app wrappers just to bootstrap `adb`.
- Direct `adb` commands and Python wrappers that spawn `adb` can take different approval paths in this Codex environment.

## Generic Build, Install, Launch

Build with the project command appropriate for the app under test, then install and launch through `adb`:

```bash
adb -s <serial> install -r -t /path/to/app.apk
COMPONENT="$(adb -s <serial> shell cmd package resolve-activity --brief <package.name> | tail -n 1 | tr -d '\r')"
adb -s <serial> shell am start -W -n "$COMPONENT"
```

Use `adb install -r -t` when the APK is marked test-only. Preserve app data by default; only clear data or uninstall when the task requires a clean state.

## Inspect And Capture

```bash
adb -s <serial> devices -l
adb -s <serial> logcat -c
adb -s <serial> logcat -d > /tmp/logcat.txt
adb -s <serial> exec-out screencap -p > /tmp/emu.png
adb -s <serial> exec-out uiautomator dump /dev/tty > /tmp/ui.xml
```

Prefer app-provided semantic or test-tag automation when it exists. If the app has no bridge, use `uiautomator dump` and direct `adb shell input ...`.

## Notes

- `am start -W -n <resolved-component>` is preferred over `monkey` because it waits for activity launch and surfaces launch failures directly.
- If using raw `adb shell input text`, encode spaces as `%s`, not `%20`.
- Re-read UI bounds immediately before raw coordinate taps because layouts can shift after scrolling, transitions, or keyboard appearance.
