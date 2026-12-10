# TapeMeet Speaker Diarization & Optional Local Voiceprint Architecture

This document defines how **TapeMeet** handles speaker separation (**diarization**) and cross-meeting speaker recognition (**optional local voiceprint**) across **macOS**, **Windows**, and **Android** while preserving strict local-first privacy and zero vendor lock-in.

---

## 1. Core Architectural Principle: Evidence, Not Assumptions

TapeMeet builds directly on the existing canonical schema [`packages/contracts/schemas/speaker-identity-evidence-v1.schema.json`](../packages/contracts/schemas/speaker-identity-evidence-v1.schema.json):

1. **Session-local tags ≠ durable identities**: Cloud diarization produces session-local tags (`Speaker_1`, `Speaker_2`). Those tags have no cross-meeting meaning and **may never** set `confirmed_by_human: true`.
2. **Evidence-based promotion**: Linking a `speaker_tag` to a durable `person_id` is always recorded as an explicit evidence claim (`method: "diarization" | "voiceprint" | "manual"`, `confidence ∈ [0, 1]`, `confirmed_by_human: boolean`).
3. **Biometrics never leave the device**: Voiceprint embeddings are sensitive biometric data. Voiceprint matching is **strictly opt-in**, runs **100% locally** (never uploaded to any cloud API), can be wiped in one click, and never silently auto-enrolls without user action.

---

## 2. Layered Design (4 Tiers)

### Tier 0 — Deterministic Dual-Track `"Me"` Attribution (Built-in, Zero ML Cost)
- **Platforms**: macOS (`_mic.flac` + `_app.flac`), Windows (WASAPI mic + loopback).
- **Mechanism**: Voice activity energy on the isolated local microphone channel deterministically marks segments spoken by the local user as `"Me"` (`我`), eliminating the #1 diarization confusion in online meetings before any model runs.
- **UI**: Always rendered with the Brand Primary slot (`#5B3DB8` Light / `#A78BFA` Dark) from [`packages/contracts/design-tokens-v1.json`](../packages/contracts/design-tokens-v1.json).

### Tier 1 — Cloud & Long-Meeting Diarization (Built-in, Default On)
- **Providers**:
  - **Azure Speech Fast Transcription Enhanced (`MAI-Transcribe-2.5`, `2025-10-15`)** — default recommended for Chinese/English mixed meetings with high diarization accuracy.
  - **Azure Speech Fast Transcription Standard (`2024-11-15`)** — broad regional fallback.
  - **Optional Offline Diarization** (via `transcription-runtime` extra) — for air-gapped workflows or non-diarizing Whisper endpoints.
- **Long-Meeting Stitching (>80 min)**: Audio exceeding 80 minutes is segmented into 80-minute chunks with a 180-second overlap; speaker tags are aligned across chunk boundaries by overlap timestamp & text similarity before emitting `<stem>_companion.json` and `<stem>_summary.md`.
- **Interactive 1-Click Batch Rename (All 3 Platforms)**: Clicking any speaker chip (`Speaker 1`, `Speaker 2`, …) lets the user rename that speaker across the entire meeting in one action and writes a `manual` evidence record (`confirmed_by_human: true`).

### Tier 2 — Opt-In Local Voiceprint Sidecar (`v3.1`, Decoupled Add-On)
**Decision**: **Yes, TapeMeet should support local voiceprint recognition — as a strictly opt-in, decoupled local sidecar / add-on**, never bundled inside the core lightweight binaries (`TapeMeet.dmg`, `TapeMeet.exe`, `TapeMeet.apk`) and never enabled by default.

**Why decoupled instead of baked into core apps?**
1. **Binary Size & Stability**: Neural speaker-embedding runtimes (ONNX Runtime + CAM++ / WeSpeaker weights) add 80–250 MB and platform-specific accelerator complexity. Keeping them as an optional add-on keeps core installers lean (~15–35 MB) and reliable.
2. **Privacy & Compliance**: Users who do not want biometric storage never download weights or create a voiceprint database; users who opt in get full local control with explicit consent and one-click deletion.
3. **Clean Provider Contract**: Any local voiceprint engine (the official open-source **TapeMeet Local Voiceprint Add-on** using ONNX `CAM++` / `sherpa-onnx`, or any user-supplied local service) integrates through a single loopback-only contract (`voiceprint-provider-v1`).

---

## 3. Loopback Provider Contract (`voiceprint-provider-v1`)

All clients talk to the optional local voiceprint sidecar exclusively on loopback (`127.0.0.1`, ephemeral or configured port) with a local per-user bearer token stored in the OS secret vault.

| Endpoint | Purpose |
|---|---|
| `GET /v1/health` | Returns `{ "ok": true, "engine": "campp-onnx", "version": "1.0", "enrolled_people": N }` |
| `POST /v1/match` | Accepts `{ "meeting_id", "audio_path", "segments": [{ "speaker_tag", "start_ms", "end_ms" }] }` and returns candidate `speaker-identity-evidence-v1` records (`method: "voiceprint"`, `confirmed_by_human: false`) |
| `POST /v1/enroll` | Explicit user-triggered enrollment from confirmed non-overlapping speech segments (`>= 6s` clean audio, SNR-gated) for a `person_id` + `display_name` |
| `DELETE /v1/people/{person_id}` | Permanently deletes all local embeddings and metadata for that person |

### Confidence Tiers & UX Rules

| Cosine Similarity | UX Presentation | `confirmed_by_human` |
|---|---|---|
| `>= 0.72` (High) | Display suggested name with subtle sparkle/voice badge (`Alice · 声纹匹配 0.84`) + 1-click Confirm / Correct | `false` until user confirms |
| `0.55 – 0.71` (Candidate) | Keep `Speaker 2` + inline pill (`可能是 Alice?`) | `false` |
| `< 0.55` (Unknown) | Keep `Speaker 2`; on manual rename, offer opt-in checkbox *"记住 TA 的本地声纹"* | `true` on manual rename |

### Local Voiceprint Storage Layout (User Data Only — Never in Git)
- Stored strictly outside any repository:
  - **macOS**: `~/Library/Application Support/TapeMeet/voiceprints/`
  - **Windows**: `%LOCALAPPDATA%\TapeMeet\voiceprints\`
  - **Android (Phase 3)**: App-private internal storage (`filesDir/voiceprints/`, excluded from Android Backup)
- Format: Per-device append-only shard ledger + float32 embedding vectors (`sqlite` or compact `.npy`/`.bin`) so multi-device users who choose to sync via their own folder never suffer overwrite conflicts.

---

## 4. Cross-Platform Rollout Plan (Mac × Cloud PC Parallel)

| Phase | Target Version | macOS (Mac Track) | Windows & Runtime (Cloud PC Track W) | Android (Cloud PC Track A) |
|---|---|---|---|---|
| **Phase A** | `3.0.x` | 6-slot Speaker Palette chips + 1-click batch speaker rename emitting `speaker-identity-evidence-v1` | Cross-chunk (>80 min) diarization stitching + Windows Meeting Board 6-slot speaker rename UI | 6-slot Speaker Palette chips + 1-click speaker rename in Transcript tab |
| **Phase B** | `3.1.0` | Optional Settings → *Voiceprint (Local)* loopback client (`voiceprint-provider-v1`) + Confirm/Enroll UI | `packages/contracts/schemas/voiceprint-provider-v1.schema.json` + open-source optional `transcription-runtime[voiceprint]` (`onnxruntime` + CAM++) + Windows client | Paired desktop LAN handoff (optional) or opt-in on-device `sherpa-onnx` int8 embedding download |
| **Phase C** | `3.2.0` | Live speaker-color badges on Companion timeline & Q&A citations | Multi-device shard ledger merge + local speaker management panel (view/delete embeddings) | Full speaker management & local wipe UI |
