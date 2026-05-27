# Emulator QA Script Requirements

The canonical manual QA checklist lives in [`../SKILL.md`](../SKILL.md#browser-backed-emulator-checklist). Keep this file as a stable pointer from the scripts folder so agents looking beside the emulator helpers land on the single source of truth. New browser-backed local emulator sessions should use the stable plugin-local `scripts/android_viewer` entrypoint. `emulator_qa.py` remains a compatibility wrapper for older skill references.
