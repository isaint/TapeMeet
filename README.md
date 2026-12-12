<p align="center">
  <img src="assets/logo/tapemeet-brand-preview.png" alt="TapeMeet — Local-First Cross-Platform AI Meeting Recorder" width="760" />
</p>

<h1 align="center">TapeMeet</h1>

<p align="center">
  <strong>Local-first, open-source AI meeting recorder, live bilingual captioner, screen reader, and meeting companion for macOS, Windows, and Android.</strong>
</p>

<p align="center">
  <a href="https://github.com/isaint/TapeMeet/actions/workflows/ci.yml"><img src="https://github.com/isaint/TapeMeet/actions/workflows/ci.yml/badge.svg" alt="CI Status" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-5B3DB8.svg" alt="MIT License" /></a>
  <img src="https://img.shields.io/badge/version-3.0.2-14B8A6.svg" alt="Version 3.0.2" />
  <img src="https://img.shields.io/badge/platforms-macOS%20%7C%20Windows%20%7C%20Android-21124A.svg" alt="Platforms" />
</p>

<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a> · <a href="ARCHITECTURE.md">Architecture</a> · <a href="docs/DESIGN_SYSTEM.md">Design System</a> · <a href="docs/LOCAL_MODELS.md">Local AI Models</a> · <a href="docs/CROSS_PLATFORM_PARITY_GUIDE.md">Cross-Platform Parity & Pitfalls</a> · <a href="docs/SPEAKER_AND_VOICEPRINT.md">Diarization & Voiceprint</a> · <a href="RELEASE.md">Release Guide</a>
</p>

---

## Why TapeMeet?

Most AI meeting assistants lock your recordings behind $15–$30/month subscriptions and upload every meeting to a vendor cloud. **TapeMeet** flips that model:

- **100% Local-First Data Ownership**: Dual-track audio (`.flac` / `.m4a`), screen notes, transcripts, and structured Markdown minutes (`<stem>_summary.md`) stay in your own folder (`~/Documents/TapeMeet` by default). Zero telemetry, zero vendor lock-in.
- **Bring Your Own Cloud — or Run 100% Offline Locally**: First-class **Microsoft Entra ID (Azure CLI / AAD)** support (zero API keys), any **OpenAI-compatible API gateway** (keys isolated in your OS secret vault), or **Local AI Mode (`$0`, fully offline)** connecting local Whisper / Qwen-ASR / SenseVoice + Ollama / LM Studio / mlx-lm servers ([`docs/LOCAL_MODELS.md`](docs/LOCAL_MODELS.md)).
- **One Product Across Every Device**: Shared TapeMeet v3 brand system ([`docs/DESIGN_SYSTEM.md`](docs/DESIGN_SYSTEM.md)), shared JSON Schemas ([`packages/contracts`](packages/contracts)), shared Azure 4-gate / 4-bucket parity tests ([`tests/fixtures/azure_discovery_parity.json`](tests/fixtures/azure_discovery_parity.json)), and a single unified version (`VERSION = 3.0.2`).

---

## Platform Matrix

| Capability | macOS (`apps/recorder`) | Windows (`apps/windows`) | Android (`apps/android`) |
|---|---|---|---|
| **Status** | Production (`3.0.2`) | Production (`3.0.2`) | Phase 1 MVP (`3.0.2`) |
| **Stack** | Swift 6 / SwiftUI / ScreenCaptureKit / WebRTC AEC3 | .NET 9 WinForms / WASAPI / Embedded Python 3.12 + LGPL FFmpeg | Kotlin 2.0 / Jetpack Compose / Material 3 (`minSdk 29 / targetSdk 35`) |
| **Audio Capture** | System audio + Mic dual-track + Auto meeting detection | WASAPI Loopback + Mic dual-track + Auto detection | Foreground Mic recording (16 kHz AAC) + Audio import / Share intent |
| **Live Captions & Translation** | Azure Speech Universal v2, MAI-Transcribe Streaming, OpenAI Realtime, local fallback + LLM refine + Visual Caption Design Bar | Azure Speech Universal v2 + bilingual translation overlay | Phase 2 (Azure Speech WS + CameraX whiteboard/slide vision) |
| **In-Meeting Companion & Screen Reader** | Floating Companion Panel (Rolling Recap, Screen Reader, Mermaid Whiteboard, Timestamped Q&A) | Meeting Board + Screen Watch + Local Summary | Overview (interactive todos), Timeline, Transcript + Haptic Highlights |
| **Post-Meeting Diarization & Summary** | `MAI-Transcribe-2.5` Enhanced / Azure Speech Fast / AOAI Whisper + Markdown summary | Embedded `transcription-runtime` + `MAI-Transcribe-2.5` + Markdown summary | Direct `MAI-Transcribe-2.5` / Gateway + compatible `_companion.json` & `_summary.md` |
| **Connection Modes** | Azure CLI (Entra ID) + API Gateway (Keychain) + **Local AI (Whisper / Qwen / Ollama)** | Azure CLI (Entra ID) + API Gateway (Credential Manager); Local AI UI on roadmap | API Gateway + Azure Speech + **Local AI (LAN Whisper / Ollama)** (Android Keystore); MSAL in Phase 2 |

> Honest platform note: Android 10+ blocks `AudioPlaybackCapture` for VoIP/telephony (`USAGE_VOICE_COMMUNICATION`) at the OS level, so Android focuses on in-person meetings, classroom/interview recording, whiteboard capture, and importing external audio.

---

## Monorepo Layout

```text
.
├── VERSION                              # Single version source of truth (3.0.2)
├── apps/
│   ├── recorder/                        # macOS native menu-bar app (Swift / SwiftUI)
│   ├── windows/                         # Windows native tray & board app (.NET 9 + Inno Setup)
│   └── android/                         # Android native client (Kotlin / Jetpack Compose M3)
├── packages/
│   ├── contracts/                       # Canonical JSON Schemas & design-tokens-v1.json
│   └── transcription-runtime/           # Shared Python 3.12 diarization & summary engine
├── tests/fixtures/                      # Cross-platform Azure discovery 4-gate/4-bucket fixtures
├── assets/logo/                         # TapeMeet v3 vector & raster brand assets
├── scripts/                             # Cross-platform version & design-token consistency checks
├── docs/                                # Design System, Diarization/Voiceprint, Android UX, Workstreams
└── .github/workflows/                   # 5-job CI (ci.yml) + 3-platform Release (release.yml)
```

---

## Quick Start

### 1. macOS (Apple Silicon / macOS 14.2+)

Download `TapeMeet-3.0.2-macOS-arm64.dmg` from [GitHub Releases](https://github.com/isaint/TapeMeet/releases), or build from source:

```bash
cd apps/recorder
swift test
./package.sh              # Produces dist/TapeMeet-3.0.2.dmg + .sha256
```

### 2. Windows (Windows 10/11 x64)

Download from [GitHub Releases](https://github.com/isaint/TapeMeet/releases):
- **Installer (recommended)**: `TapeMeet-Setup-3.0.2-x64.exe` (per-user by default, no admin required; upgrades legacy AIMeet/AIMeetings in place while keeping settings, recordings, and keys).
- **Portable**: `TapeMeet-3.0.2-x64-Portable.zip` (extract and run `TapeMeet\app\TapeMeet.exe`).

Or build locally (see [BUILD-WINDOWS.md](BUILD-WINDOWS.md)):
```powershell
powershell -ExecutionPolicy Bypass -File apps\windows\scripts\build_installer.ps1
```

### 3. Android (Android 10+ / API 29–35)

Download `TapeMeet-3.0.2-android-preview.apk` from [GitHub Releases](https://github.com/isaint/TapeMeet/releases), or build with JDK 17 + Android SDK 35:

```bash
cd apps/android
./gradlew testDebugUnitTest assembleDebug
```

---

## Connecting Your AI Models (Zero API Key or BYOK)

Open **Settings → Connection** on any desktop client:

1. **Azure CLI (Microsoft Entra ID — Recommended, Zero API Key)**
   ```bash
   # macOS: brew install azure-cli && az login
   # Windows: winget install Microsoft.AzureCLI && az login
   ```
   Pick your Azure subscription and click **Load / Refresh Azure Resources**. TapeMeet queries ARM read-only APIs, applies 4 admission gates, and classifies deployments into 4 capability buckets (**Live Speech**, **Fast Transcription / Diarization**, **AI Text & Reasoning**, **AI Vision**) with live protocol verification.
   *Required RBAC*: `Reader` (for discovery) + `Cognitive Services User` / `Cognitive Services OpenAI User` / `Cognitive Services Speech User`.

2. **OpenAI-Compatible API Gateway (Bearer Key)**
   Enter your gateway base URL (e.g. `https://your-gateway.example.com`) and API key (saved exclusively in Keychain / Credential Manager / Keystore). TapeMeet fetches `/v1/models` and classifies models into the same 4 buckets.

3. **Local AI Mode (`本机离线模型` — Zero API Key, $0, 100% Offline)**
   Point TapeMeet at your local ASR server (`http://127.0.0.1:8000` for `mlx-audio` / `Speaches` / `Qwen-ASR` / `SenseVoice` or `:8080` for `whisper.cpp`) and local LLM/VLM server (`http://127.0.0.1:11434` for `Ollama` or `:1234` for `LM Studio`). Live captions use on-device Apple Speech, post-meeting transcription runs locally with dual-track `"Me"` attribution, and web search is disabled automatically. See [`docs/LOCAL_MODELS.md`](docs/LOCAL_MODELS.md) for one-command recipes.

---

## Speaker Diarization & Optional Local Voiceprint

TapeMeet treats speaker identity with a strict **evidence-first** architecture (see [`docs/SPEAKER_AND_VOICEPRINT.md`](docs/SPEAKER_AND_VOICEPRINT.md) and [`packages/contracts/schemas/speaker-identity-evidence-v1.schema.json`](packages/contracts/schemas/speaker-identity-evidence-v1.schema.json)):

- **Out of the box (v3.0)**: Deterministic dual-track `"Me"` attribution (local mic vs. system audio) + cloud diarization (`MAI-Transcribe-2.5` Enhanced / Azure Speech Fast) + interactive speaker renaming.
- **Opt-in Local Voiceprint Sidecar (v3.1 roadmap)**: Privacy-preserving local speaker embeddings (ONNX / CAM++), never uploaded to any cloud, producing *proposals* that only become durable identities after human confirmation.

---

## Privacy & Security

- Zero hardcoded keys, private hosts, vault paths, or personal identifiers in git — enforced by `apps/windows/scripts/scan_public_source.py . --check-head-email` in CI.
- See [`SECURITY.md`](SECURITY.md) for our threat model and responsible disclosure process.

## License

MIT License — see [`LICENSE`](LICENSE) and [`docs/DEPENDENCIES_LICENSES.md`](docs/DEPENDENCIES_LICENSES.md). macOS core recording foundations originally drew inspiration from `pasrom/meeting-transcriber`.
