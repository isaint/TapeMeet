# TapeMeet Architecture & Multi-Platform Management

TapeMeet is a local-first, cross-platform meeting recorder, live captioner, bilingual translator, screen reader, and AI meeting companion. This repository is managed as a single **multi-platform monorepo** serving macOS, Windows, and Android from shared schemas, unified design tokens, parity fixtures, and brand assets.

---

## 1. Monorepo Layout

```text
.
├── VERSION                          # Single source of truth for release version (3.0.0)
├── apps/
│   ├── recorder/                    # macOS native app (Swift 6 toolchain, Swift 5 language mode / SwiftUI / ScreenCaptureKit / WebRTC AEC3)
│   ├── windows/                     # Windows native app (.NET 9 WinForms / WASAPI / Installer scripts)
│   └── android/                     # Android Phase 1 MVP (Kotlin 2.0 / Jetpack Compose / Material 3; UX spec in docs/ANDROID_DESIGN.md)
├── packages/
│   ├── contracts/                   # Cross-platform JSON Schemas, design-tokens-v1.json & contract test suite
│   └── transcription-runtime/       # Shared Python 3.12 transcription, diarization & local summary engine
├── scripts/
│   └── check_release_consistency.py # CI gate verifying VERSION & TapeMeet v3 design-token parity
├── tests/
│   └── fixtures/
│       └── azure_discovery_parity.json  # Canonical cross-platform Azure 4-gate + 4-bucket parity suite
├── assets/
│   └── logo/                        # TapeMeet v3 brand SVG, PNG, ICO, menu bar template & preview
├── docs/                            # Design System, Diarization/Voiceprint, Android UX, License audit & Workstreams
└── .github/                         # 5-job CI (ci.yml), 3-platform Release (release.yml), PR/Issue templates & CODEOWNERS
```

### Ownership Boundaries

- **`packages/contracts/`** is authoritative for file formats (`<stem>_meta.json`, `<stem>_summary.md`, control API payloads). Never fork a schema inside `apps/*`.
- **`tests/fixtures/azure_discovery_parity.json`** is authoritative for Azure ARM discovery filtering and model bucketing. Every platform implementation (Swift in `apps/recorder`, Python in `packages/transcription-runtime`, future Kotlin in `apps/android`) tests against this exact fixture.
- **`packages/transcription-runtime/`** is the single Python runtime packaged into Windows builds; do not duplicate Python code under `apps/windows/`.
- **`assets/logo/`** is the single source of truth for TapeMeet v3 icons and brand visuals. Platform binaries (`AppIcon.icns`, `MenuBarIcon.png`, `tapemeet.ico`, future Android mipmaps/drawables) are derived from `assets/logo/`.

---

## 2. Unified Brand & UI Design System (TapeMeet v3)

All platforms share the same visual identity so macOS, Windows, and Android feel like one product:

- **App Icon**: Deep royal-to-midnight violet squircle (`#553399` → `#1E1145`), white cassette speech-bubble body, dark tape bay (`#241446`) with warm-ivory spoked reels (`#F6F1E7`), and a 3-segment speaker timeline bar (teal `#2DD4BF`, sky `#7AA8FF`, amber `#FFB020`).
- **Menu Bar / Tray Icon**: Monochrome cassette speech-bubble outline (`TapeMeet-mono.svg` / `MenuBarIcon.png` template image on macOS; `tapemeet.ico` on Windows).
- **Color Tokens** (canonical source: `packages/contracts/design-tokens-v1.json` & [`docs/DESIGN_SYSTEM.md`](docs/DESIGN_SYSTEM.md), enforced in CI across `SettingsWindow.swift`, `BrandTheme.cs`, and `Theme.kt`):

| Token | Light Mode | Dark Mode | Usage |
|---|---|---|---|
| `BrandPrimary` | `#5B3DB8` (hover `#4C30A3`) | `#A78BFA` | Active navigation, primary actions, active chapter dot, radio/checkbox tint |
| `BrandSoftTint` | `#EEE9FC` | `#35206E` / `#7C5CFF` @ 20% | Selected sidebar pill, subtle badges, recap card surfaces |
| `BrandSecondary` | `#14B8A6` | `#2DD4BF` | Positive audio/speaker bar accents, Speaker 1 slot |
| `StatusSuccess` | `#10B981` | `#34D399` | Verified models, connected status, completed decisions |
| `StatusWarning` | `#D97706` | `#FBBF24` | Pending todos, silence warnings, fallback alerts |
| `StatusDanger` | `#DC2626` | `#F87171` | Recording indicator, stop action, hard failures |

---

## 3. Connection & Model Discovery Architecture

TapeMeet supports three first-class connection modes across the unified 4-capability-bucket architecture:

1. **Azure CLI / Entra ID (AAD — Zero API Key)**:
   - Desktop uses local `az` CLI (`az account get-access-token`); Android will use MSAL Entra ID.
   - ARM read-only discovery enumerates subscriptions, Cognitive Services / OpenAI / AI Services / Speech accounts, and model deployments.
   - **4 Admission Gates**: `provisioningState == Succeeded` → active capacity (`sku.capacity > 0` where present) → exclude Batch SKUs & non-conversational/embedding/image-gen/audio-only-TTS models → wire-format verification (`anthropic-messages` vs `openai-chat` vs `azure-speech-ws`).
   - **4 Capability Buckets** (canonical discovery model shared by Swift & Python; Windows UI exposes 3 pickers where a vision-capable AI Text model automatically fills `aiVision`, and live captions currently require Azure Speech Universal v2):
     1. **Speech Streaming (Live Captions)**: `MAI-Transcribe-2-Streaming`, `gpt-realtime` / `gpt-audio`, and native Azure Speech Universal v2 endpoints (verified via ARM `endpoints`).
     2. **Fast Transcription / Diarization (Post-Meeting)**: `MAI-Transcribe-2.5` (`2025-10-15` enhanced mode), Azure Speech Standard Fast (`2024-11-15`), and Azure OpenAI `whisper` / `gpt-4o-transcribe` (deployment-scoped multipart endpoint).
     3. **AI Text & Reasoning (Translation Refine & Companion)**: Claude (`/anthropic/v1/messages` routed via ARM `model.format`) and OpenAI / Foundry Partner models (`/openai/v1/chat/completions`).
     4. **AI Vision (Screen Reader)**: Multimodal models verified with a 32×32 PNG probe (every deployment retains its owning resource endpoint).
   - **Translator Auto-Discovery**: Custom-domain Azure Translator or Cognitive Services resources exposing `TextTranslation` endpoints are discovered automatically for fast bilingual captions.
2. **API Gateway (Bearer Key)**:
   - Any OpenAI-compatible gateway exposing `/v1/models`.
   - Keys are stored exclusively in OS secret vaults (macOS Keychain, Windows Credential Manager, Android Keystore).
3. **Local AI Mode (`本机离线模型` — Zero API Key, $0, 100% Offline)**:
   - Connects directly to local loopback ASR servers (`mlx-audio`, `faster-whisper-server / Speaches`, `whisper.cpp`, `Qwen-ASR`, `SenseVoice`) via `POST /v1/audio/transcriptions` and local LLM/VLM servers (`Ollama`, `LM Studio`, `mlx-lm`) via `POST /v1/chat/completions`, omitting the `Authorization` header on loopback hosts.
   - Maps into the exact same 4 capability buckets (on-device Apple Speech live captions, local ASR post-transcript with dual-track `"Me"` attribution, local LLM text/translation/companion, local VLM screen reader) while disabling outbound web search automatically. See [`docs/LOCAL_MODELS.md`](docs/LOCAL_MODELS.md).

---

## 4. End-to-End Meeting Pipeline

```text
System Audio + Mic
   │  (macOS: ScreenCaptureKit + WebRTC AEC3 | Windows: WASAPI | Android: AudioPlaybackCapture)
   ▼
16 kHz Mono Dual-Track Recorder ──► <stem>_app.flac, <stem>_mic.flac, <stem>_mix.flac, <stem>_meta.json
   │
   ├──► Live Captions (Azure Speech Universal v2 / MAI Streaming / OpenAI Realtime / Local fallback)
   │       └──► Bilingual Translation (Azure Translator fast pass + LLM contextual refine)
   │
   ├──► Screen Reader (Periodic window/screen diff → Vision LLM → structured ScreenPage JSON)
   │
   ├──► Meeting Companion (Rolling recap, chapters, decisions, todos, mindmap, timestamped Q&A)
   │
   └──► Post-Meeting Pipeline (Fast Transcription with diarization → <stem>_summary.md)
```

---

## 5. Legacy Upgrade Compatibility Guarantees

TapeMeet was renamed from **AIME / AIMeet / AIMeetings**. All user-facing product surfaces, icons, installers, and documentation use **TapeMeet**, while selected internal persistence identifiers are intentionally preserved so existing users never lose settings, credentials, or recordings during upgrades:

- **macOS**: Reads legacy `UserDefaults` / Keychain service fallbacks when migrating into `com.tapemeet.app` (`tapemeet.recorder.gateway`), and keeps `~/Documents/TapeMeet` as the default output directory.
- **Windows**: Keeps `%LOCALAPPDATA%\AIMeetings` data layout, Inno Setup `AppId`, and Credential Manager compatibility lookups while shipping `TapeMeet.exe`, `TapeMeet-Setup-<version>-x64.exe`, and `Documents\TapeMeet` for fresh installs.
- **Public-Repo Privacy Invariant**: Zero personal subscription IDs, endpoints, API keys, vault paths, or private service hooks may ever enter git history. Enforced locally and in CI via `apps/windows/scripts/scan_public_source.py .`.
