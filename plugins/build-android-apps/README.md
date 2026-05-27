# Build Android Apps

Build Android Apps packages reusable Android app development and QA workflows for Codex.

## Included

- `android-emulator-qa`: package-neutral local Android emulator QA with disposable emulator startup, local clone support, browser-backed screen/logcat viewing, adb interaction, screenshots, UI tree helpers, and local logcat inspection.
- `android-emulator-manager`: the local AVD clone leasing layer required by `android-emulator-qa` for reusable clone pools.

The bundled skill intentionally excludes app-specific build targets, login flows, feature flag helpers, package-name shortcuts, and OpenAI-internal remote CaaS setup. Those belong in app- or company-specific companion skills.

## Good Next Candidates

These `openai-android` repo skills are close to general Android app development workflows and could be detached into this plugin after their OpenAI-specific assumptions are isolated:

- `android-device-mute`: generic adb volume control around QA, benchmarking, voice, and physical-device runs.
- `android-screenrecord-with-audio`: reusable scrcpy-based screen recording, especially for PR evidence and user-visible regression proof.
- `android-emulator-audio`: emulator microphone injection for text or WAV input; move OpenAI TTS defaults and CaaS notes behind optional provider guidance.
- `android-debugger`: JDWP logging, interactive debugging, and heap probes; split out ChatGPT route/random-walk guidance and keep the generic Android runtime tools.
- `compose-preview`: Jetpack Compose preview launch/inspection through Android test APKs; verify it does not depend on `openai-android` Gradle naming before moving.
- `android-performance`: Simpleperf, Perfetto, Macrobenchmark, gfxinfo, dumpsys, and memory profiling; factor app-specific metric names into companion docs.
- `android-robo-qa`: promising for adb-shaped synthetic QA, but only after Robo provider setup and registry assumptions are made portable.

Not good first moves: `openai-android-emulator-qa`, `android-qa-and-pr`, `android-oncall`, `android-pr-assets`, and release/cherry-pick skills. They depend on OpenAI repo conventions, internal CaaS, ChatGPT APK resolution, GitHub PR evidence workflows, release branches, or on-call ownership.
