# Shared Controls And Artifacts

Use this file for commands that apply across local and Robo-backed targets.

## Control Prefixes

- Local prefix: `adb -s <serial>`
- Robo prefix: plain `adb` after selecting `backing_source=robo`

## Common Commands

Assume commands are run from this skill directory, or replace `scripts/`, `ui_pick.py`, and `ui_tree_summarize.py` with absolute paths to this skill.

- Prefer the app's semantic automation bridge when one exists.
- If using a bridge, inspect navigation or screen state before and after critical actions so route drift is caught immediately.
- Prove target uniqueness before click or type actions. Reject selector results with `count != 1` unless you intentionally choose an index.
- Inspect bounds before coordinate-based actions. Zero-area nodes are often stale or belong to a background or previously selected stack.
- For idempotent text entry, inspect existing text first; skip typing if it already matches.
- The app process must be responsive. If it is suspended by JDWP, app-level QA requests cannot complete until execution resumes.
- For breakpoint-, exception-, or watchpoint-driven investigation, switch to Android Debugger after build/install/launch when that skill is available.
- Tap: `<prefix> shell input tap x y`
- Long press: `<prefix> shell input swipe x y x y 650`
- Swipe: `<prefix> shell input swipe x1 y1 x2 y2`
  - Avoid left and right edge starts; aim about `150-200px` in to avoid the back gesture.
- Text: `<prefix> shell input text "hello"`
  - Android's shell input parser expects `%s` for spaces, not `%20`.
- Back: `<prefix> shell input keyevent 4`

## UI Tree Helpers

- Dump UI tree:
  - Local: `adb -s <serial> exec-out uiautomator dump /dev/tty > /tmp/ui.xml`
  - Robo: `adb exec-out uiautomator dump /dev/tty > /tmp/ui.xml`
- Pick coordinates from XML, not screenshots, only when a semantics bridge is unavailable or insufficient:

```bash
python ui_pick.py /tmp/ui.xml "Settings"
```

- Summarize a tree:

```bash
python ui_tree_summarize.py /tmp/ui.xml /tmp/ui-summary.txt
```

If the target is missing and the screen is scrollable, swipe, re-dump, and re-search before concluding it is absent.

## Logs

- Clear: `<prefix> logcat -c`
- PID lookup: `<prefix> shell pidof -s <package>`
- PID stream: `<prefix> logcat --pid <pid>`
- Crash buffer: `<prefix> logcat -b crash`
- Save full logcat:
  - Local: `adb -s <serial> logcat -d > /tmp/logcat.txt`
  - Robo: `adb logcat -d > /tmp/logcat.txt`
