# Robo-Backed Workflows

Use this file when `backing_source=robo`.

## Quick Start

Select Robo mode and use this skill's `adb` shim:

```bash
export PATH="<absolute-path-to-this-skill>/scripts:$PATH"
export ANDROID_EMULATOR_QA_BACKING_SOURCE=robo
```

Keep using normal `adb` commands. The first one will acquire or reuse a Robo-backed target automatically when an `android-robo-qa` sibling skill is bundled or installed:

```bash
adb devices
adb shell cmd package resolve-activity --brief <package.name>
adb shell am start -W -n <package.name>/<activity.name>
adb exec-out screencap -p > /tmp/robo.png
adb exec-out uiautomator dump /dev/tty > /tmp/robo-ui.xml
adb logcat -d > /tmp/robo-logcat.txt
```

## Notes

- Keep using plain `adb`; the backend acquires what it needs automatically.
- In the normal single-device Robo flow, prefer plain `adb` over `adb -s <serial>` so callers do not need to know the acquired serial.
- `adb -s "$ANDROID_SERIAL" ...` still works for the current shell-owned device when a parent workflow wants to preserve the normal adb shape explicitly.
- Only reach for `get_emulator` or broker admin commands when you are debugging the Robo infrastructure itself or intentionally preallocating multiple Robo-backed devices.
- `adb install` and `adb uninstall` are metadata operations in Robo mode. They keep QA scripts honest about expected package state, but they do not push an APK to a device.
- `exec-out uiautomator dump /dev/tty` is synthetic XML generated from Robo semantics data so `ui_pick.py` and `ui_tree_summarize.py` keep working.
- `adb shell input swipe ...` is supported and maps to a synthetic gesture in the Robo harness.
- To inspect every live Robo-backed device instead of just the current workspace target, set `ANDROID_ROBO_QA_ADB_SHOW_ALL_DEVICES=1` before `adb devices`.
