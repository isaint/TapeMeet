# Changelog

All notable changes to **TapeMeet** across macOS, Windows, and Android are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and TapeMeet adheres to [Semantic Versioning](https://semver.org/) driven from the single root `VERSION` file (`MAJOR.MINOR.PATCH`, with platform build codes computed automatically as `MAJOR * 10000 + MINOR * 100 + PATCH`).

---

## [3.0.2] - 2026-12-12

### Realtime & Local Speech Reliability, Cross-Platform Subtitle Exports & Clean Builds

- **macOS Realtime & On-Device Speech Reliability (`apps/recorder`)**:
  - `AzureResourceDiscovery` (macOS + Windows Python): stop synthesizing deployment-free `MAI-Transcribe-2-Streaming` entries from ARM `properties.endpoints` alone (live audio commit probing proved Azure AI Foundry `/mai/v1/realtime` requires a real deployment and otherwise returns `DeploymentNotFound`), cleanly falling back to native `Azure Speech Universal v2`.
  - `RealtimeCaptioner`: gracefully flush trailing audio and commit (`input_audio_buffer.append` + `commit` + 1.5s drain with 2.5s watchdog) on stop instead of immediately cancelling the loop and dropping the last utterance.
  - `RealtimeCaptioner`: negotiate PCM16 input sample rate (`16000` / `24000`) dynamically from `session.created` and trigger immediate failover on fatal deployment/auth codes (`DeploymentNotFound`, `InvalidDeployment`, `model_not_found`, `invalid_model`, `authentication_error`, `unauthorized`, `forbidden`).
  - `LiveCaptioner` (macOS 26 `SpeechAnalyzer`): auto-prepare missing locale assets with `en-US` fallback, surface explicit `CaptionError.connect` instead of silently starting with zero lanes, and drain trailing final results briefly before cancelling tasks on stop.
  - Eliminate Swift 6 `@Sendable` compiler warnings in `ab-probe` and `screen-probe`.
- **Cross-Platform Subtitle Export (`.srt` / `.vtt`) & One-Click Markdown Copy**:
  - **macOS**: add `MeetingSummary.srt()`, `MeetingSummary.vtt()` (standards-compliant WebVTT with `<v Speaker>` voice spans and HTML entity escaping), `MeetingSummary.recapBody()`, one-click **Copy Markdown** in both the Recap panel and Overview window, and **Export Subtitles (.srt / .vtt)** in the Overview window.
  - **Windows / Python (`packages/transcription-runtime`)**: add `vtt_from_segments()` alongside `srt_from_segments()` with full HTML/arrow escaping and invalid-span filtering.
  - **Android (`apps/android`)**: add `MarkdownSummaryFormatter.renderSrt()` and `MarkdownSummaryFormatter.renderVtt()` with unit tests matching desktop conventions.

---

## [3.0.1] - 2026-12-11

### MAI, Screen-Share, Live Captions & Cross-Platform Parity Fixes

- **Azure ARM Discovery & MAI Integration (macOS, Windows, Android)**:
  - Follow ARM `nextLink` pagination (strictly scoped to `management.azure.com`) so multi-page Azure subscriptions surface all deployed `MAI-Transcribe-2-Streaming`, `MAI-Thinking-1`, OpenAI realtime STT, and audio transcription models.
  - Negotiate live PCM sample rate from `session.created` (`24kHz` on Azure AI Foundry MAI) and send a 120ms silent PCM16 + `commit` audio probe during Settings verification so missing deployments (`DeploymentNotFound`) are caught upfront instead of false-passing on `session.updated`.
  - Fail over immediately in `RealtimeCaptioner` on `DeploymentNotFound` instead of leaving captions silent, and expose an always-available Apple on-device offline speech fallback on macOS.
  - Normalize OpenAI Audio transcription parameters across all three platforms (`response_format=json` for `gpt-*-transcribe`; `diarized_json` + `chunking_strategy=auto` + no `prompt` for `*-diarize`).
- **Screen-Share Capture & Vision (macOS + Windows)**:
  - Elevate dedicated screen-share / presentation windows (`sharing` / `screen share` / `共享` / `投屏` / `演示`) to top priority on both macOS (`MeetingWindowPicker`) and Windows (`Win32MeetingWindowLocator`).
  - macOS: distinguish Screen Recording TCC denial (`-3801`) from minimized windows with a direct System Settings link, auto-target active meeting apps, and align `SCStreamConfiguration` dimensions to even pixels.
  - Windows: locate screen-share stages across multi-process meeting apps (Teams WebView2, Zoom, Feishu, TencentMeeting), fall back to `CopyFromScreen` when `PrintWindow` returns an all-black DirectComposition buffer, capture an initial slide 5s after recording starts, and auto-enable Live Board when toggling Screen Watch on.
- **Model Display & Live Captions UX (macOS + Windows)**:
  - macOS: fix grouped Form Picker dropdown selection, stop flashing `az login` banner while CLI check is running, and inline Gateway key save before testing.
  - Windows: auto-discover Azure resources on opening Settings → Connection, match and display active live models (`MAI-Transcribe-2.5`, active AI model, Speech resource), verify realtime Speech token minting during Apply & Test, dynamically resize the captions overlay for 1–8 lines with inline error status, and add a 1-click live caption connection test + 4s overlay preview.
- **Repo Privacy, License & Docs**:
  - Normalize root `LICENSE` to standard MIT (moving upstream attribution to `docs/DEPENDENCIES_LICENSES.md`), harden `scan_public_source.py` with generic structural rules + `TAPEMEET_PRIVATE_PATTERNS` override, and add [`docs/CROSS_PLATFORM_PARITY_GUIDE.md`](docs/CROSS_PLATFORM_PARITY_GUIDE.md).

---

## [3.0.0] - 2026-12-10

### Unified Multi-Platform Release (TapeMeet v3)

Unifies the previously separate client version trains (macOS `2.57.0` and Windows/Android `1.4.0`) onto a single monotonic **v3.0.0** (`buildCode = 30000`) across all three clients and establishes automated 3-platform CI & Release workflows.

### Added
- **Unified TapeMeet v3 Brand & Design System** ([`docs/DESIGN_SYSTEM.md`](docs/DESIGN_SYSTEM.md), [`packages/contracts/design-tokens-v1.json`](packages/contracts/design-tokens-v1.json)):
  - Cassette speech-bubble app icon (`#553399` → `#1E1145` royal-violet squircle, `#2DD4BF`/`#7AA8FF`/`#FFB020` speaker timeline) and transparent monochrome template menu bar/tray icon.
  - Synchronized Light & Dark color tokens (`#5B3DB8` / `#A78BFA` primary, `#14B8A6` / `#2DD4BF` secondary, WCAG AA contrast floor) and 6-slot speaker palette across macOS, Windows, and Android.
- **macOS (`apps/recorder`)**:
  - 7-state menu bar cassette icon with Light/Dark appearance awareness (`MenuHeaderView` live dot resolution).
  - Visual Caption Design Bar (live typography/theme preview) and per-bucket live capability probes with stale-probe guards.
  - Live macOS permission diagnostics (Screen Recording, Microphone, Calendar, Speech) and Swift 6.1.2 (`macos-15`) + Swift 6.4+ compatibility.
  - Automatic `CFBundleShortVersionString` & `CFBundleVersion` stamping from root `VERSION` in `package.sh`.
- **Windows (`apps/windows`)**:
  - TapeMeet v3 Fluent UI branding (`BrandTheme.cs`), unified Azure CLI (Entra ID) + API Gateway connection hub, embedded Python 3.12 transcription runtime + LGPL FFmpeg installer & portable ZIP packaging.
- **Android (`apps/android`) — Phase 1 MVP**:
  - Kotlin 2.0 + Jetpack Compose + Material 3 client (`minSdk 29 / targetSdk 35`) with offline-first `RecordingForegroundService`, live waveform, 20s silence alert, haptic Highlight bookmarks, audio import/share intent, EncryptedSharedPreferences Keystore storage, and compatible `<stem>_companion.json` + `<stem>_summary.md` outputs.
  - Dynamic `versionCode` calculation from root `VERSION` (`30000`).
- **CI, Release & Governance**:
  - 5-job GitHub Actions CI (`.github/workflows/ci.yml`): Privacy + Version + Design-Token Scan, Python Contracts & Runtime, macOS Swift, Windows .NET 9, and Android Gradle (with non-cached unit-test assertion).
  - 3-platform automated GitHub Release pipeline (`.github/workflows/release.yml`) producing macOS DMG, Windows Installer & Portable ZIP, Android Preview APK, and unified `SHA256SUMS.txt`.
  - Cross-platform Speaker Diarization & Optional Local Voiceprint architecture specification ([`docs/SPEAKER_AND_VOICEPRINT.md`](docs/SPEAKER_AND_VOICEPRINT.md)).
  - Security & responsible disclosure policy ([`SECURITY.md`](SECURITY.md)).

### Security & Privacy
- Hardened `apps/windows/scripts/scan_public_source.py` to cover Android Kotlin/Gradle/ProGuard/plist files (`.kt`, `.kts`, `.gradle`, `.properties`, `.plist`, `.pro`) and added `--check-head-email` corporate-domain commit guard in CI.
- Removed residual internal tool naming from macOS companion prompts and tooltips.

### Migration Notes
- **macOS upgrades from `2.57.0` (AIME / AIMeet)**: `3.0.0` (`Build 30000`) upgrades monotonically over `2.57.0` (`Build 2570`) while preserving legacy Keychain and `UserDefaults` migration fallbacks.
- **Windows upgrades from `1.4.0` (AIMeet / AIMeetings)**: Inno Setup preserves `AppId`, Credential Manager keys, and `%LOCALAPPDATA%\AIMeetings` data while upgrading in place to `TapeMeet 3.0.0`.
- **Android upgrades from `1.4.0`**: `versionCode 30000` upgrades monotonically over `140`.
