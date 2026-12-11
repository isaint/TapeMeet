# TapeMeet Local AI Mode (Whisper / Qwen / SenseVoice / Ollama / LM Studio)

TapeMeet supports three first-class connection modes across the unified 4-capability-bucket architecture:

1. **Azure CLI (Microsoft Entra ID / AAD)** — Zero API key, cloud RBAC, best live bilingual captions & multi-speaker diarization.
2. **API Gateway (Key)** — Any OpenAI-compatible gateway (LiteLLM, OneAPI, Azure APIM, etc.) with keys stored in OS Keychain / Credential Manager / Keystore.
3. **Local AI (`本机离线模型`)** — **Zero API key, $0 inference cost, 100% offline**. Connect local speech-to-text servers (Whisper / Qwen-ASR / SenseVoice / FunASR) and local LLM/VLM runtimes (Ollama / LM Studio / mlx-lm) without sending audio, screenshots, or minutes to any cloud.

---

## 1. Why Sidecar Local Servers Instead of Bundling Weights?

- **Thin, clean installer**: TapeMeet's macOS DMG stays ~30 MB instead of shipping 3–10 GB of model weights.
- **Swap models freely**: Upgrade from `whisper-large-v3-turbo` to `Qwen3-ASR`, `SenseVoice`, `Qwen3`, or `Qwen2.5-VL` without waiting for a TapeMeet release.
- **Hardware-optimal engines**: Apple Silicon gets native MLX Metal acceleration (`mlx-audio` / `mlx-lm` / `Ollama`); Windows NVIDIA/AMD/CPU users get `faster-whisper-server (Speaches)` / `whisper.cpp` + `Ollama` / `LM Studio`.
- **Single standard protocol**: Standard OpenAI-compatible HTTP endpoints on `127.0.0.1` (`POST /v1/audio/transcriptions` and `POST /v1/chat/completions`), with **no `Authorization` header required on loopback**.

---

## 2. How the 4 Capability Buckets Map in Local AI Mode

| Capability Bucket | Local AI Default | Protocol | Notes |
|---|---|---|---|
| **1. 实时语音字幕 (Live Captions)** | Apple On-Device Speech (macOS) | On-device OS framework | Completely offline, $0; web search is disabled automatically in Local mode |
| **2. 会后语音转写 (Post-Meeting ASR)** | `mlx-audio` / `Speaches` / `whisper.cpp` / `Qwen-ASR` / `SenseVoice` | `POST /v1/audio/transcriptions` | Dual-track `"Me"` attribution works out of the box (mic track vs system audio track) |
| **3. AI 文本与推理 (Translation / Companion / Summary)** | `Ollama` / `LM Studio` / `mlx-lm` (`qwen3`, `deepseek-r1`, `llama3.3`, `gemma3`) | `POST /v1/chat/completions` | Supports bilingual caption refinement, live Q&A, rolling recap, and `<stem>_summary.md` |
| **4. AI 视觉 (Screen Reader)** | Local VLM (`qwen2.5vl`, `llava`, `minicpm-v`, `gemma3`) | `POST /v1/chat/completions` (image_url) | Reads shared slides/whiteboards completely offline |

---

## 3. Recommended Recipes

### Option A — macOS Apple Silicon (Recommended: `mlx-audio` + `Ollama`)

Best speed and Chinese/English accuracy on M1/M2/M3/M4 Macs:

```bash
# 1) Start local LLM & Vision via Ollama (default port 11434)
brew install ollama
ollama serve
ollama pull qwen3:8b          # Meeting summary, companion Q&A, translation refine
ollama pull qwen2.5vl:7b      # Optional: shared-screen / slide reading

# 2) Start local ASR via mlx-audio (default port 8000)
pipx install mlx-audio        # or uv tool install mlx-audio
mlx_audio.server --host 127.0.0.1 --port 8000
```

Supported ASR models on Apple Silicon MLX:
- `mlx-community/whisper-large-v3-turbo` — fast multilingual (EN + ZH + code-switching)
- `Qwen/Qwen3-ASR-1.7B` / `Qwen/Qwen2-Audio` — strong Mandarin/English tech vocabulary
- `FunAudioLLM/SenseVoiceSmall` — ultra-fast low-RAM Chinese/English/Japanese/Cantonese

In TapeMeet **Settings → Connection → 本机离线模型**:
1. Click preset **`mlx-audio + Ollama`** (`ASR: http://127.0.0.1:8000`, `LLM: http://127.0.0.1:11434`).
2. Click **探测本机服务并加载模型** (auto-probes `/v1/models` and Ollama `/api/tags`).
3. Click **验证所选连接** to run live end-to-end probes (silent WAV transcription + chat completion + 32×32 PNG vision probe).

---

### Option B — Cross-Platform (`faster-whisper-server / Speaches` + `Ollama`)

Works on macOS, Windows (CUDA / CPU), and Linux:

```bash
# Start OpenAI-compatible faster-whisper server on port 8000
docker run --rm -p 127.0.0.1:8000:8000 ghcr.io/speaches-ai/speaches:latest-cpu
# (On NVIDIA GPU: use ghcr.io/speaches-ai/speaches:latest-cuda --gpus all)
```

Then choose preset **`mlx-audio + Ollama`** (`127.0.0.1:8000` + `127.0.0.1:11434`) in TapeMeet.

---

### Option C — Lightweight C++ (`whisper.cpp` + `LM Studio`)

Zero Python required:

```bash
# whisper.cpp server (default port 8080)
brew install whisper-cpp
whisper-server -m ~/.cache/whisper/ggml-large-v3-turbo.bin --host 127.0.0.1 --port 8080 --inference-path /v1/audio/transcriptions
```

Open **LM Studio**, load `Qwen3` (and optionally `Qwen2.5-VL`), and enable the Local Server on port `1234`.
In TapeMeet, click preset **`whisper.cpp + LM Studio`** (`ASR: http://127.0.0.1:8080`, `LLM: http://127.0.0.1:1234`) and fill **自定义转写模型** (e.g. `whisper-large-v3-turbo`) if `whisper-server` does not expose `/v1/models`.

---

## 4. Hardware Sizing Guide

| Machine Memory (Unified / VRAM) | Recommended Local ASR | Recommended Local LLM | Optional Local VLM |
|---|---|---|---|
| **8–16 GB** | `whisper-large-v3-turbo` (4-bit/int8) or `SenseVoiceSmall` | `qwen3:8b` (Q4_K_M) | `qwen2.5vl:3b` or off |
| **24–32 GB** | `whisper-large-v3-turbo` or `Qwen3-ASR-1.7B` | `qwen3:14b` or `deepseek-r1:14b` | `qwen2.5vl:7b` |
| **64 GB+** | `whisper-large-v3` (FP16) + `Qwen3-ASR` | `qwen3:32b` | `qwen2.5vl:7b` / `32b` |

---

## 5. Speaker Diarization & Offline Privacy Boundary

- **Dual-track `"Me"` attribution**: Always active on macOS and Windows even in Local AI Mode (local microphone = `"Me"`, system audio = remote speakers).
- **Multi-remote speaker separation**: Standard OpenAI `/v1/audio/transcriptions` endpoints (`whisper.cpp`, `mlx-audio`) do not always emit multi-speaker clusters on the remote track. For full offline multi-speaker diarization + opt-in local voiceprint recognition, see [`docs/SPEAKER_AND_VOICEPRINT.md`](SPEAKER_AND_VOICEPRINT.md) (Tier 2 optional local sidecar).
- **Zero-outbound guarantee**: When Local AI Mode is active:
  - Live captions use on-device OS speech recognition (no Azure Speech WebSocket).
  - Companion web search (`/v1/search` and Azure Responses search) is automatically disabled.
  - `Authorization` headers are omitted only for Local mode / loopback hosts (`127.0.0.1`, `localhost`, `::1`).
