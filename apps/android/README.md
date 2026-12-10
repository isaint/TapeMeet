# TapeMeet for Android (MVP)

Native Android client for **TapeMeet** (Kotlin 2.0 + Jetpack Compose + Material 3, minSdk 29 / targetSdk 35).

See [docs/ANDROID_DESIGN.md](../../docs/ANDROID_DESIGN.md) for the full architecture, industry benchmark, and phased roadmap.

## Product Identity

| Property | Value |
|---|---|
| Product Name | **TapeMeet** |
| Application ID | `com.tapemeet.app` |
| Min / Target SDK | Android 10 (API 29, required for `AudioPlaybackCapture`) / Android 15 (API 35) |
| Language & UI | Kotlin 2.0 + Jetpack Compose (Material 3) |
| Icon Source | `assets/logo/TapeMeet-full.svg` (Adaptive Icon foreground + Royal Violet `#553399` → `#1E1145` background) |
| Accent Palette | Light `#5B3DB8` (`primary`) / `#EEE9FC` (`primaryContainer`); Dark `#A78BFA` (`primary`) / `#35206E` (`primaryContainer`) |

## What's in Phase 1 MVP (Implemented)

- **Material 3 TapeMeet design system**: royal-violet + teal + amber palette derived from the cassette speech-bubble logo, adaptive light & OLED-friendly dark themes, adaptive vector launcher icon (`ic_launcher_foreground.xml` / `ic_launcher_background.xml`).
- **Offline-first background recording**: Android 14/15-compliant `RecordingForegroundService` (`foregroundServiceType="microphone"`), 16 kHz mono AAC-LC (`.m4a`), live waveform, 20-second silence alert, one-tap haptic **Highlight** bookmarking, confirmation-guarded stop.
- **Audio import**: pick local recordings or share `audio/*` from other apps directly into TapeMeet (`ACTION_SEND`).
- **Same cloud model contract as Windows/macOS**:
  - OpenAI-compatible API gateway (`/v1/models` 4-bucket classification matching desktop, `/v1/audio/fast-transcriptions`, `/v1/audio/transcriptions`, `/v1/chat/completions`, `/v1/messages` for Claude, omitting `temperature` on reasoning models).
  - Direct Azure Speech (`MAI-Transcribe-2.5` Enhanced Mode with automatic language detection + speaker diarization).
  - Credentials encrypted in Android Keystore (`EncryptedSharedPreferences`), never logged or written to meeting notes.
- **Compatible local outputs**: `<stem>_companion.json` (`aimeetings-companion/1`) + `<stem>_summary.md` (`generated_by: TapeMeet`) with Overview (interactive todos), Timeline, Transcript tabs and Markdown share sheet.

## Build & Test

Requires JDK 17 and Android SDK (platform 35, build-tools 35.0.0).

```powershell
cd apps\android
.\gradlew.bat testDebugUnitTest assembleDebug
```

Output APK: `apps\android\app\build\outputs\apk\debug\app-debug.apk`.

## Cross-Platform Parity Contracts & Next Phases

Every Android phase stays contract-compatible with macOS (`apps/recorder`) and Windows (`apps/windows`):

| Capability | macOS (`apps/recorder`) | Windows (`apps/windows`) | Android (`apps/android`) |
|---|---|---|---|
| Audio Capture | CoreAudio Process Tap + WebRTC AEC3 | WASAPI Loopback + Capture | Mic `MediaRecorder` / `AudioRecord` + audio import (MVP); optional `MediaProjection` + `AudioPlaybackCapture` for eligible media only in Phase 3 (Android 10+ OS blocks VoIP `USAGE_VOICE_COMMUNICATION`) |
| Background Execution | `NSStatusItem` menu bar | System Tray + Supervisor | `RecordingForegroundService` (`microphone`) + WorkManager |
| Secret Storage | macOS Keychain | Windows Credential Manager | Android Keystore (`EncryptedSharedPreferences`) |
| Post-Transcription | Fast Transcription (`MAI-Transcribe-2.5`) / AOAI Whisper | Python `transcription-runtime` | Direct Fast Transcription (`MAI-Transcribe-2.5`) / Gateway |
| Live Captions & Vision | Azure Speech WS / MAI / Realtime + Screen | Azure Speech WS + ScreenWatch | Phase 2: Azure Speech WS + CameraX whiteboard/slide vision |
| Entra ID Auth | Azure CLI | Azure CLI | Phase 2: MSAL for Android + `tests/fixtures/azure_discovery_parity.json` |
| Meeting Companion & Export | SwiftUI Companion Panel + `<stem>_summary.md` | WinForms Meeting Board + `<stem>_summary.md` | Compose Overview/Timeline/Transcript + `<stem>_summary.md` share |
