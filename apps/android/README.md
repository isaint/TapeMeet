# TapeMeet for Android (MVP)

Native Android client for **TapeMeet** (Kotlin 2.0 + Jetpack Compose + Material 3, minSdk 29 / targetSdk 35).

See [docs/ANDROID_DESIGN.md](../../docs/ANDROID_DESIGN.md) for the full architecture, industry benchmark, and phased roadmap.

## What's in this MVP

- **Material 3 TapeMeet design system**: royal-violet + teal + amber palette derived from the cassette speech-bubble logo, adaptive light & OLED-friendly dark themes, adaptive vector launcher icon (`ic_launcher_foreground.xml` / `ic_launcher_background.xml`).
- **Offline-first background recording**: Android 14/15-compliant `RecordingForegroundService` (`foregroundServiceType="microphone"`), 16 kHz mono AAC-LC (`.m4a`), live waveform, 20-second silence alert, one-tap haptic **Highlight** bookmarking, confirmation-guarded stop.
- **Audio import**: pick local recordings or share `audio/*` from other apps directly into TapeMeet.
- **Same cloud model contract as Windows/macOS**:
  - OpenAI-compatible API gateway (`/v1/models` 4-bucket classification, `/v1/audio/fast-transcriptions`, `/v1/audio/transcriptions`, `/v1/chat/completions`, `/v1/messages` for Claude).
  - Direct Azure Speech (`MAI-Transcribe-2.5` Enhanced Mode with automatic language detection + speaker diarization).
  - Credentials encrypted in Android Keystore (`EncryptedSharedPreferences`), never logged or written to meeting notes.
- **Compatible local outputs**: `<stem>_companion.json` (`aimeetings-companion/1`) + `<stem>_summary.md` (`generated_by: TapeMeet`) with interactive Todo checkboxes, Overview / Timeline / Transcript tabs, and Markdown share sheet.

## Build & Test

Requires JDK 17 and Android SDK (platform 35, build-tools 35.0.0).

```powershell
cd apps\android
.\gradlew.bat testDebugUnitTest assembleDebug
```

Output APK: `apps\android\app\build\outputs\apk\debug\app-debug.apk`.
