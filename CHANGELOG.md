# Changelog

All notable changes to **TapeMeet** across macOS, Windows, and Android are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and TapeMeet adheres to [Semantic Versioning](https://semver.org/) driven from the single root `VERSION` file (`MAJOR.MINOR.PATCH`, with platform build codes computed automatically as `MAJOR * 10000 + MINOR * 100 + PATCH`).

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
- Removed residual internal tool naming (`WorkIQ`) from macOS companion prompts and tooltips.

### Migration Notes
- **macOS upgrades from `2.57.0` (AIME / AIMeet)**: `3.0.0` (`Build 30000`) upgrades monotonically over `2.57.0` (`Build 2570`) while preserving legacy Keychain and `UserDefaults` migration fallbacks.
- **Windows upgrades from `1.4.0` (AIMeet / AIMeetings)**: Inno Setup preserves `AppId`, Credential Manager keys, and `%LOCALAPPDATA%\AIMeetings` data while upgrading in place to `TapeMeet 3.0.0`.
- **Android upgrades from `1.4.0`**: `versionCode 30000` upgrades monotonically over `140`.
