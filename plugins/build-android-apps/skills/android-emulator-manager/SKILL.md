---
name: android-emulator-manager
description: Low-level leasing layer for the `android-emulator-qa` local-clone backing source. Manage bounded pools of local Android emulator clones by cloning a user-provided base AVD, leasing reusable clones with an atomic lockfile, waiting when the pool is at max capacity, and releasing clones by stopping them with saved state. Use when `android-emulator-qa` needs an isolated local emulator clone for QA, screenshots, logcat, or parallel app testing.
---

# Android Emulator Manager

Use this as the low-level leasing layer behind [$android-emulator-qa](../android-emulator-qa/SKILL.md) when that skill needs `backing_source=local-clone`.

Do not treat this as a separate app-QA entrypoint. Use it to acquire `ANDROID_SERIAL`, then continue normal local-device QA through [$android-emulator-qa](../android-emulator-qa/SKILL.md).

The bundled script owns the concurrency protocol:

- Base AVD comes from `--base` or the single skill-specific input env var: `ANDROID_EMULATOR_BASE_ID`
- Default pool limits are `--min 3` and `--max 5`; the first command for a base AVD persists those limits for that pool
- Pool metadata lives under `~/.codex/android-emulator-manager` unless `--pool-dir` is set
- Pools are keyed by base AVD plus resolved AVD home
- AVD files live under `ANDROID_AVD_HOME`, `ANDROID_USER_HOME/avd`, or `~/.android/avd`
- `flock` protects each base AVD pool while clones are reserved, leased, released, or deleted

Resolve commands relative to this skill directory. From this directory, use `scripts/emulator_pool.py`; if your shell is in the app repository, use the absolute path to this skill's `scripts/` directory.

## Acquire

Prefer the environment-output flow so later commands automatically target the leased emulator:

```bash
export ANDROID_EMULATOR_BASE_ID=<base-avd-id>
eval "$(python3 scripts/emulator_pool.py acquire --format env)"
trap "$ANDROID_EMULATOR_RELEASE_CMD" EXIT
```

After acquire succeeds:

- Use `ANDROID_SERIAL` with `adb`, app-provided QA tooling, or [$android-emulator-qa](../android-emulator-qa/SKILL.md)
- Use `ANDROID_EMULATOR_AVD` for the clone AVD name
- Use `ANDROID_EMULATOR_LEASE_ID` to release the exact lease
- Use `ANDROID_EMULATOR_RELEASE_CMD` in `trap`, `finally`, or explicit cleanup

If all `--max` clones are leased, let `acquire` wait. Add `--wait-timeout <seconds>` only when the user gave a time bound or the surrounding workflow needs fail-fast behavior.

If `ANDROID_EMULATOR_AVD` is still set from an earlier release in the same shell, `acquire` prefers that stopped clone when it is available.
Use `--prefer-avd <clone>` only when a workflow has a more explicit same-session preference.

Do not pass conflicting `--min` or `--max` values for an existing pool. Pool sizing is persisted as pool metadata so parallel agents cannot resize the shared pool underneath each other.

Useful acquire options:

```bash
python3 scripts/emulator_pool.py acquire \
  --base "$ANDROID_EMULATOR_BASE_ID" \
  --min 3 \
  --max 5 \
  --boot-timeout 300 \
  --format env
```

The script starts emulators headless by default with `-no-window`, `-no-audio`, and `-no-boot-anim`. Pass `--window` when the user needs to inspect the emulator UI directly. Pass repeated `--emulator-arg=<value>` for extra emulator flags.

After acquisition, switch back to [$android-emulator-qa](../android-emulator-qa/SKILL.md) and run the app workflow as `backing_source=local` with `ANDROID_SERIAL` set to the leased clone.

## Release

Always release a lease when the emulator is no longer needed:

```bash
$ANDROID_EMULATOR_RELEASE_CMD
```

or:

```bash
python3 scripts/emulator_pool.py release \
  --base "$ANDROID_EMULATOR_BASE_ID" \
  --lease-id "$ANDROID_EMULATOR_LEASE_ID"
```

Release behavior:

- Stops the emulator with `adb emu kill`, allowing normal snapshot/state saving
- Requires the matching lease id unless `--force` is explicitly used for AVD-name release
- Keeps the clone stopped and reusable when the pool has `--min` or fewer clones
- Deletes the stopped clone when the pool has more than `--min` clones
- Never marks a clone available until the release path has handled shutdown
- Restores the lease to `leased` if shutdown fails, so a failed release cannot silently make a still-running clone reusable

Do not start the base AVD directly for QA after using this skill. Treat the base as the template only.

## Pool Commands

Create stopped warm clones up to the minimum:

```bash
python3 scripts/emulator_pool.py ensure-min \
  --base "$ANDROID_EMULATOR_BASE_ID"
```

Inspect pool state:

```bash
python3 scripts/emulator_pool.py list \
  --base "$ANDROID_EMULATOR_BASE_ID"
```

Remove available stopped clones above the minimum:

```bash
python3 scripts/emulator_pool.py prune \
  --base "$ANDROID_EMULATOR_BASE_ID"
```

Check the base AVD and tool paths:

```bash
python3 scripts/emulator_pool.py doctor \
  --base "$ANDROID_EMULATOR_BASE_ID"
```

## Guardrails

- If the base AVD is not supplied, ask the user for it or have them set `ANDROID_EMULATOR_BASE_ID`; do not introduce alternate base env vars
- If sandboxing blocks writes to `~/.android/avd` or `~/.codex/android-emulator-manager`, request approval for the exact pool command
- Run local QA through [$android-emulator-qa](../android-emulator-qa/SKILL.md) after acquiring a clone; this skill only owns target leasing
- Do not pass emulator flags that disable snapshot saving unless the user explicitly wants disposable state
- Keep release in a `trap` or `finally` block for long QA scripts, including when using [$android-emulator-qa](../android-emulator-qa/SKILL.md)
- If a lease is stranded, inspect with `list`; use `release --avd <clone> --force` only after verifying that no active task owns it
