# TapeMeet for Android (Architecture & Contract Spec)

> Status: **Architecture & Contract Spec Only** (no Kotlin/Gradle source files yet) — this directory defines the module boundaries, shared contracts, brand tokens, and Azure AAD / API Gateway parity rules so the upcoming Kotlin + Jetpack Compose Android client plugs directly into the TapeMeet monorepo.

## Product Identity

| Property | Value |
|---|---|
| Product Name | **TapeMeet** |
| Application ID | `com.tapemeet.android` (debug: `com.tapemeet.android.debug`) |
| Min / Target SDK | Android 10 (API 29, required for `AudioPlaybackCapture`) / Android 15 (API 35) |
| Language & UI | Kotlin 2.x + Jetpack Compose (Material 3) |
| Icon Source | `assets/logo/TapeMeet-full.svg` (Adaptive Icon foreground + Royal Violet `#553399` → `#1E1145` background) |
| Accent Palette | Light `#5B3DB8` (`primary`) / `#EEE9FC` (`primaryContainer`); Dark `#A78BFA` (`primary`) / `#2C1F58` (`primaryContainer`) |

## Planned Gradle Module Layout

```text
apps/android/
├── app/                 # Application entry, Foreground Recording Service, Navigation, Settings
├── core-audio/          # AudioRecord (mic) + MediaProjection/AudioPlaybackCapture (app audio) + 16 kHz mono FLAC/WAV writer
├── core-azure/          # MSAL Entra ID (AAD) auth, ARM discovery + 4-gate/4-bucket classifier, API Gateway client
├── core-captions/       # Azure Speech Universal v2 WebSocket, MAI-Transcribe Streaming, OpenAI Realtime STT, Translator + LLM refine
├── core-companion/      # Live Meeting Companion (chapters, decisions, todos, mindmap, Q&A) & Markdown summary export
└── core-ui/             # TapeMeet v3 Royal Violet Material 3 theme, cassette icon components, floating caption overlay
```

## Mandatory Cross-Platform Parity Contracts

Every Android implementation **must** stay contract-compatible with macOS (`apps/recorder`) and Windows (`apps/windows`):

1. **Recording & Sidecar Schema (`packages/contracts/`)**:
   - Audio output: `<stem>_mix.flac` (and optional `<stem>_mic.flac` / `<stem>_app.flac`), 16 kHz mono.
   - Sidecar metadata: `<stem>_meta.json` (schema version 2, alphabetically sorted keys, ISO-8601 UTC timestamps).
   - Local Markdown summary: `<stem>_summary.md` (YAML frontmatter → speaker share → AI summary / decisions / todos / chapters → full transcript).
2. **Azure AAD & API Gateway Discovery Parity (`tests/fixtures/azure_discovery_parity.json`)**:
   - `core-azure` unit tests **must** load `../../tests/fixtures/azure_discovery_parity.json` and pass every case (4 admission gates + 4 capability buckets: `speechStreaming`, `speechFast`, `aiText`, `aiVision`, plus custom-domain Translator discovery).
   - Entra ID auth uses **MSAL for Android** (`com.microsoft.identity.client:msal`) acquiring tokens for `https://management.azure.com/.default` and `https://cognitiveservices.azure.com/.default` (zero stored API keys).
   - API Gateway keys are stored exclusively in **Android Keystore** (`EncryptedSharedPreferences` / Tink AEAD), never in plain preferences or logs.
3. **Platform Capability Mapping**:

| Capability | macOS (`apps/recorder`) | Windows (`apps/windows`) | Android (`apps/android`) |
|---|---|---|---|
| System / Call Audio | CoreAudio Process Tap | WASAPI Loopback | `MediaProjection` + `AudioPlaybackCapture` (fallback: mic-only) |
| Microphone Audio | `AVAudioEngine` + WebRTC AEC3 | WASAPI Capture | `AudioRecord` (`VOICE_COMMUNICATION` + hardware `AcousticEchoCanceler`) |
| Background Execution | `NSStatusItem` menu bar | System Tray + Supervisor | `ForegroundService` (`microphone` + `mediaProjection`) |
| Secret Storage | macOS Keychain | Windows Credential Manager | Android Keystore (Hardware-backed) |
| Live Captions | Azure Speech WS / MAI / Realtime | Azure Speech WS | Azure Speech WS / MAI / Realtime (`OkHttp` WebSocket) |
| Post-Transcription | Fast Transcription (`MAI-Transcribe-2.5`) / AOAI Whisper | Python `transcription-runtime` | Direct Fast Transcription (`MAI-Transcribe-2.5`) / AOAI Whisper |
| Meeting Companion & Export | SwiftUI Companion Panel + `<stem>_summary.md` | WinForms Meeting Board + `<stem>_summary.md` | Compose Bottom Sheet / Split Pane + SAF / Documents `<stem>_summary.md` |

## Adding Android to CI

Once the initial Gradle wrapper (`apps/android/gradlew`) is committed, enable the `android` job in `.github/workflows/ci.yml`:

```yaml
  android:
    name: Android App & Shared Parity Tests (Gradle)
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-java@v4
        with:
          distribution: temurin
          java-version: "17"
      - name: Run Android unit & parity tests
        working-directory: apps/android
        run: ./gradlew testDebugUnitTest lintDebug
```
