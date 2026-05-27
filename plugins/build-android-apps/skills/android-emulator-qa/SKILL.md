---
name: android-emulator-qa
description: "Canonical package-neutral Android emulator QA skill. Use for disposable local emulator sessions, local emulator clone sessions, optional Robo-backed adb-shaped sessions, browser-backed screen/logcat viewing, UI interaction, screenshots, UI trees, and local logcat inspection."
---

# Android Emulator QA

Use this as the package-neutral Android QA entrypoint for:
- fresh local emulators and local AVD clones
- optional Robo-backed sessions exposed through an `adb` command surface when the Robo companion is installed
- browser viewing, controls, screenshots, UI trees, and logcat

It intentionally stays package-neutral. App-specific build targets, login workflows, feature-flag CLIs, and package-name shortcuts are out of scope.

## Plugin-Local Scripts

This skill is bundled in the Build Android Apps plugin. Resolve command paths relative to this skill directory; from this directory the viewer entrypoint is `scripts/android_viewer` and the compatibility wrapper is `scripts/emulator_qa.py`. If your shell is in the app repository, use the absolute path to this skill's `scripts/` directory.

## Backing Sources

Choose one backing source:
- `backing_source=local` (default): fresh disposable emulator via `scripts/android_viewer start --local`
- `backing_source=local-clone`: lease a clone through Android Emulator Manager when that skill is available, then use its `ANDROID_SERIAL`
- `backing_source=robo`: route normal `adb` commands into Robo when an `android-robo-qa` sibling skill is bundled or installed
- `backing_source=existing-local`: attach to an existing serial only when the user asks

Defaults:
- Create a fresh emulator unless the user explicitly asks for an existing device.
- `interactive` opens `adb shell`; shell exit or helper death deletes the temporary AVD.
- Always show the printed `See your device at` HTML URL to the user as a plain clickable URL.
- Render the actual viewer address as a plain clickable URL, for example http://127.0.0.1:12345. Do not wrap the URL value in backticks or inline code because that can prevent the client from turning it into a link.
- If the user is using the in-app browser, navigate or point them to the plain clickable viewer URL.
- Prefer parseable `ANDROID_VIEWER_URL`, `ANDROID_VIEWER_SERIAL`, `ANDROID_VIEWER_AVD`, and `ANDROID_VIEWER_SESSION_ID` lines for scripts and AI parsing.
- If startup fails before a viewer URL is printed, run `scripts/android_viewer doctor --backend local` and include its `OK`/`WARN`/`ERROR` output in the blocker summary.
- After the local helper prints the temporary emulator serial, probe `adb` with `adb -s <serial> get-state`. If that fails with the smartsocket or daemon-bootstrap error, request one narrow escalation for `adb start-server`, then retry the intended command.

## Reference Files

Open only the file needed for the chosen target and task:

- Local adb workflows, viewer startup, install/launch shape, screenshots, and logcat: [references/local.md](references/local.md)
- Robo-backed adb workflows and Robo-specific notes: [references/robo.md](references/robo.md)
- Shared controls, UI tree helpers, logcat patterns, and generic commands: [references/common.md](references/common.md)

## Common Commands

Fresh local emulator with interactive `adb shell`; Ctrl-D deletes the temporary AVD:

```bash
python3 scripts/emulator_qa.py --backend local interactive --boot-timeout 180 --logcat-server-port 0
```

Browser-held local emulator; Ctrl-C or process exit deletes the temporary AVD:

```bash
python3 scripts/emulator_qa.py --backend local serve --boot-timeout 180 --logcat-server-port 0
```

Clone a stopped local AVD and preserve its physical display size:

```bash
python3 scripts/emulator_qa.py --backend local interactive --clone-avd <source-avd-name> --boot-timeout 240 --logcat-server-port 0
```

Keep a cloned AVD available through the browser viewer until interrupted:

```bash
python3 scripts/emulator_qa.py --backend local serve --clone-avd <source-avd-name> --boot-timeout 240 --logcat-server-port 0
```

Install an APK and launch its package during startup:

```bash
python3 scripts/emulator_qa.py --backend local interactive --apk /path/to/app.apk --package <package.name> --logcat-server-port 0
```

## Browser-Backed Emulator Checklist

When manually verifying `android_viewer start --local`, prove:
- Startup: local, clone, and browser-held modes start from repo root, print a URL, preserve `interactive` shell semantics, and clean up only their temporary AVD.
- Viewer: logcat defaults to `Warn+`; filtering, counts, download, columns, theme, pane visibility, responsive layouts, toolbar controls, streaming fallbacks, and input forwarding work.
- Endpoints: `/health`, `/events`, `/dump`, `/screen.h264`, `/screen.png`, `/tap`, `/longpress`, `/swipe`, `/keyevent`, `/text`, `/rotate`, and `/screenshot.png` return useful success or clear non-2xx errors.
- Failures: startup, boot, scrcpy, adb, and logcat failures are actionable and do not leak viewer processes.

## When To Escalate

- If Robo setup fails before app QA begins, stop and treat that as a Robo runtime problem before continuing the app flow.
- If the task needs direct Robo session details rather than adb-shaped commands, switch to Android Robo QA when that skill is available.
- If the task needs deterministic microphone input, compose with Android Emulator Audio when that skill is available.
