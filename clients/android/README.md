# Freefall ATLAS — Android Companion App (Scaffold)

> **Status:** Source scaffold only (**not yet compiled or tested** — Android SDK, `adb`, and Gradle are not configured on this machine yet). Do **not** claim Android features work until built and verified on a real Android device or emulator.

## Planned Setup (Use `D:` Drive)
1. Install Android Studio or Android Command-Line Tools with SDK root at `D:\dev\android`.
2. Set User environment variables:
   - `ANDROID_HOME=D:\dev\android`
   - `ANDROID_SDK_ROOT=D:\dev\android`
   - `GRADLE_USER_HOME=D:\dev\gradle`
3. Open `clients/android/` in Android Studio (or run `gradle assembleDebug` once Gradle wrapper is generated).

## Design Principles
- Native **Kotlin + Jetpack Compose (Material 3, dark default)** — not a shrunken desktop UI.
- Explicitly distinguishes three modes in the header and controls:
  - `LOCAL_PHONE` — supported on-device intents (launch apps, open URLs, notifications, timers).
  - `REMOTE_WINDOWS` — authenticated LAN `wss://` companion talking to the paired Windows Freefall brain (`src/freefall/server/pairing.py`).
  - `DISCONNECTED` — offline / awaiting pairing or reconnect.
- Respects Android privacy limits:
  - Requests only `INTERNET`, `RECORD_AUDIO`, and `POST_NOTIFICATIONS`.
  - No forced continuous background microphone recording.
  - No Accessibility Service abuse.
- Paired device tokens must be stored in **Android Keystore** when wiring network auth in Phase 5.
