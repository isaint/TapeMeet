# TapeMeet Unified Design System (v3)

This document defines the canonical visual, typographic, color, icon, and interaction standards shared across all three TapeMeet clients:

- **macOS** (`apps/recorder/Sources/SantRecorder/SettingsWindow.swift`, `CompanionPanel.swift`, `CaptionOverlay.swift`, `RecorderIcon.swift`)
- **Windows** (`apps/windows/src/App/BrandTheme.cs`)
- **Android** (`apps/android/app/src/main/java/com/tapemeet/app/ui/theme/Theme.kt`)

Machine-readable tokens live in [`packages/contracts/design-tokens-v1.json`](../packages/contracts/design-tokens-v1.json) and are verified in CI by `scripts/check_release_consistency.py`.

---

## 1. Brand Identity & Iconography

All icons derive from `assets/logo/` — never draw ad-hoc substitutes in platform code:

| Asset | Source | Usage |
|---|---|---|
| Full App Icon | `assets/logo/TapeMeet-full.svg` (`128`–`1024px`) | macOS `AppIcon.icns`, Windows `tapemeet.ico` / installer, Android adaptive launcher foreground |
| Small App Icon | `assets/logo/TapeMeet-small.svg` (`16`–`64px`) | Small taskbar/list icons where simplified reel geometry preserves crispness |
| Menu Bar / Tray / Notification | `assets/logo/TapeMeet-mono.svg` (`menubar_mono_72.png`) | Transparent-alpha monochrome template icon; platform tints for Light/Dark and overlays semantic status indicator |

**Icon Construction**: Deep royal-to-midnight violet squircle (`#553399` → `#1E1145`), white cassette speech-bubble silhouette, `#241446` tape bay with `#F6F1E7` spoked reels, and a 3-segment speaker bar (`#2DD4BF` teal, `#7AA8FF` sky, `#FFB020` amber).

---

## 2. Canonical Color Palette

Every surface must maintain **≥ 4.5:1** contrast for body text and **≥ 3:1** for UI controls in both Light and Dark themes. Never use pure `#000000` on Dark backgrounds (prevents OLED smear and matches macOS/Android dark elevation).

| Semantic Role | Light Mode | Dark Mode | Usage |
|---|---|---|---|
| **Brand Primary** | `#5B3DB8` | `#A78BFA` | Primary buttons, active tab/sidebar icon, toggle/radio tint, focus ring |
| **Brand Primary Hover** | `#4C30A3` | `#C4B5FD` | Desktop hover / pressed primary CTA |
| **Brand Deep** | `#21124A` / `#1E1145` | `#1E1145` | Dark ink on light-violet badges, squircle base |
| **Brand Soft / Container** | `#EEE9FC` | `#35206E` (or `#7C5CFF` @ 20%) | Active nav pill fill, recap cards, subtle status chips |
| **Accent Teal** | `#14B8A6` | `#2DD4BF` | Audio level accent, Speaker 1, positive/verified badges |
| **Accent Amber** | `#F59E0B` | `#FBBF24` | Highlight bookmark star, playhead cursor, pending cautions |
| **Canvas / Background** | `#F7F6FA` | `#120E21` | Window / screen backdrop |
| **Surface / Card** | `#FFFFFF` | `#1B1530` | Elevated cards, settings groups, modal sheets |
| **Surface Alt** | `#F1EEF8` | `#261F40` | Secondary containers, input fields, code/transcript blocks |
| **Border / Outline** | `#E4E0EE` | `#3B3259` | 1px/1dp structural dividers and card strokes |
| **Text Primary** | `#19142B` | `#F4F2FA` | Headings, transcript copy, primary labels |
| **Text Secondary** | `#5B556E` | `#B5AEC9` | Subtitles, metadata, timestamps |
| **Status Success** | `#10B981` | `#34D399` | Connected, model probe passed, completed decisions |
| **Status Warning** | `#D97706` | `#FBBF24` | Silence >20s warning, fallback active, unverified config |
| **Status Danger** | `#DC2626` | `#F87171` | Recording active dot, stop button, hard connection failure |

### Speaker Palette (Diarization & Voiceprint Chips)

Derived directly from the logo's speaker timeline bar so Speaker 1–6 look identical across macOS, Windows, and Android:

| Speaker Slot | Light | Dark | Role |
|---|---|---|---|
| **Me (Local Mic)** | `#5B3DB8` | `#A78BFA` | Always brand violet with subtle `我 / Me` badge |
| **Speaker 1** | `#14B8A6` | `#2DD4BF` | Teal |
| **Speaker 2** | `#3B82F6` | `#7AA8FF` | Sky |
| **Speaker 3** | `#D97706` | `#FFB020` | Amber |
| **Speaker 4** | `#7C3AED` | `#C4B5FD` | Violet |
| **Speaker 5** | `#E11D48` | `#FB7185` | Rose |
| **Speaker 6** | `#059669` | `#34D399` | Mint |

---

## 3. Typography & Spacing

- **Font Stack**:
  - **macOS**: San Francisco (`SF Pro` + `PingFang SC`) with `.monospacedDigit()` on all timers/timestamps.
  - **Windows**: `Microsoft YaHei UI` → `Segoe UI` fallback, DPI-scaled via `BrandTheme.ScaleFactor(control)`.
  - **Android**: System sans-serif (`Noto Sans CJK` + `Roboto`), `fontFeatureSettings = "tnum"` on timers/timestamps.
- **Readability Floor**: Never ship sub-12px body text on Windows (`9pt` = `12px` at 96 DPI) or Android (`12sp` minimum), and keep macOS CJK footnotes ≥ `11.5pt`.
- **Spacing Grid**: 4px base unit (`8 / 12 / 16 / 20 / 24px`). Card radius `12px`, control radius `8px`, pill badges `999px`. Android touch targets strictly `≥ 48×48dp`.
- **No Emoji as Structural UI Icons**: Use `SF Symbols` (macOS), vector/Fluent glyphs (Windows), and `Material Symbols Rounded` (Android).

---

## 4. Unified State & Interaction Vocabulary

### 7 Recording & Connection States (Menu Bar / Tray / Notification)
1. **Idle** — Neutral monochrome cassette outline; ready for auto-detect or manual start.
2. **Recording** — Active crimson dot (`#DC2626` / `#F87171`) + live timer (`tnum`).
3. **Paused** — Amber pause badge; audio muted and excluded from captions/transcript.
4. **Silent Warning (>20s)** — Amber warning pulse prompting user to check audio source / mic permission.
5. **Transcribing / Post-Processing** — Brand violet progress indicator (never blocks starting the next action).
6. **Disconnected / Unconfigured** — Muted badge + one-click link to Connection settings.
7. **Error** — Red indicator with actionable diagnostic copy (never silent green).

### Unified Connection Mental Model (All 3 Platforms)
- **Two first-class modes**:
  1. **Microsoft Entra ID (Zero API Key)** — `az` CLI on macOS & Windows; MSAL on Android (Phase 2).
  2. **OpenAI-Compatible API Gateway (Bearer Key)** — OS secret vault only (Keychain / Credential Manager / Keystore).
- **Four Capability Buckets** (canonical names across UI & docs):
  1. **Live Speech (Streaming Captions)**
  2. **Fast Transcription & Diarization (Post-Meeting)**
  3. **AI Text & Reasoning (Summary, Refine, Q&A)**
  4. **AI Vision (Screen Reader / Whiteboard Photo)**
- **Honest Capability Probes**: Selecting a model never fakes "green" — every platform either probes the actual wire protocol (`anthropic-messages`, `openai-chat`, `azure-speech-ws`, 32×32 PNG vision probe) or clearly labels the item `Configured · Unverified`.

---

## 5. Content & Copywriting Standards

- **User-Centric Naming**: Use **TapeMeet** across all visible UI, window titles, notifications, installers, and documentation. Never expose internal codenames or private tools (`WorkIQ`, personal vault paths, internal hosts).
- **Bilingual Clarity**: Default product documentation ships in **English (`README.md`)** and **Simplified Chinese (`README.zh-CN.md`)** with identical structure and feature matrices.
- **Honest Platform Differences**: Document real OS boundaries openly (e.g., Android 10+ OS blocking VoIP `USAGE_VOICE_COMMUNICATION` playback capture, Windows currently using Azure Speech for live captions) rather than hiding them.
