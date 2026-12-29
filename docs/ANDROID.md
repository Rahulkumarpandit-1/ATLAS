# Android Implementation Plan (Phase 4–5)

## Current State
**Source scaffold created (`clients/android/`) — NOT yet compiled or tested.** Android SDK, `adb`, and Gradle are not installed/configured on this machine yet. Do not claim Android features work until built and verified on a real Android device or emulator.

## Scaffold Files Added
- `clients/android/README.md`, `settings.gradle.kts`, `build.gradle.kts`, `app/build.gradle.kts`, `app/src/main/AndroidManifest.xml`
- `clients/android/app/src/main/java/run/freefall/atlas/MainActivity.kt`
- `clients/android/app/src/main/java/run/freefall/atlas/model/AtlasModels.kt` (`ConnectionMode`, 8-state `TaskState`, `ChatEntry`, `TaskItem`, `PairedHostConfig`)
- `clients/android/app/src/main/java/run/freefall/atlas/ui/AtlasApp.kt` (Material 3 dark-first Compose UI clearly distinguishing `Local Phone` / `Remote Windows` / `Disconnected`)

## Local Environment Status
- Java 21 (`javac`/`java` 21.0.8) is installed.
- Android SDK (`ANDROID_HOME`, `ANDROID_SDK_ROOT`), `adb`, and `gradle` are **not configured** on this machine yet.
- Android features must be tested on a real Android device or emulator before being claimed working.

## Planned Architecture (`clients/android/`)
- **Stack**: Native Kotlin + Jetpack Compose (Material 3, dark theme default, matching Windows visual language without shrinking desktop UI).
- **Shared contract**: Implements `protocol/freefall-protocol.v1.json` (plus additive v1.x pairing/task-state/memory events).
- **Modes explicitly shown in UI**:
  - `Local Phone` — on-device intents & commands.
  - `Remote Windows` — authenticated LAN `wss://` companion connected to the paired Windows brain.
  - `Disconnected` — offline / awaiting pairing or reconnect.

## Planned Capabilities (Respecting Android Restrictions)
- Voice input (Android `SpeechRecognizer` or brain STT) & spoken output (Android `TextToSpeech`).
- Push-to-talk / click-to-talk; no forced continuous background recording.
- Any background microphone operation strictly uses a user-started foreground service with `microphone` type and persistent notification.
- Supported local actions via Android Intents (launch apps, open URLs, timers/alarms, notifications) — **no promise of unrestricted cross-app UI control**.
- Remote task dispatch, live progress steps, approval prompts, and cancellation against paired Windows host.
- Android Keystore for paired device tokens & API keys.
