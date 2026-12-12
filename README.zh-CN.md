<p align="center">
  <img src="assets/logo/tapemeet-brand-preview.png" alt="TapeMeet — 本地优先、跨平台 AI 会议助手" width="760" />
</p>

<h1 align="center">TapeMeet</h1>

<p align="center">
  <strong>开源、本地优先、跨平台（macOS / Windows / Android）的 AI 会议录音、实时双语字幕、共享屏幕解读与会议纪要助手。</strong>
</p>

<p align="center">
  <a href="https://github.com/isaint/TapeMeet/actions/workflows/ci.yml"><img src="https://github.com/isaint/TapeMeet/actions/workflows/ci.yml/badge.svg" alt="CI Status" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-5B3DB8.svg" alt="MIT License" /></a>
  <img src="https://img.shields.io/badge/version-3.0.2-14B8A6.svg" alt="Version 3.0.2" />
  <img src="https://img.shields.io/badge/platforms-macOS%20%7C%20Windows%20%7C%20Android-21124A.svg" alt="Platforms" />
</p>

<p align="center">
  <a href="README.md">English</a> · <strong>简体中文</strong> · <a href="ARCHITECTURE.md">架构文档</a> · <a href="docs/DESIGN_SYSTEM.md">统一视觉规范</a> · <a href="docs/LOCAL_MODELS.md">本机离线模型指南</a> · <a href="docs/CROSS_PLATFORM_PARITY_GUIDE.md">跨端对齐与踩坑指南</a> · <a href="docs/SPEAKER_AND_VOICEPRINT.md">说话人分离与声纹架构</a> · <a href="RELEASE.md">发布指南</a>
</p>

---

## 为什么做 TapeMeet？

市面上大多数 AI 会议工具（Plaud、Otter、Notta 等）按月收取高额订阅费，并默认把你的全部会议音频上传至厂商云端。**TapeMeet**（原名 AIME / AIMeet）提供完全相反的开源范式：

- **100% 本地优先与数据主权**：双轨录音（`.flac` / `.m4a`）、共享屏幕截图、逐字稿与结构化 Markdown 会议纪要（`<录音名>_summary.md`）全部保存在你的本地目录（默认 `~/Documents/TapeMeet`）。零遥测、零厂商绑定。
- **自带云模型，也支持 100% 本机离线运行（$0 成本）**：原生支持 **Microsoft Entra ID（Azure CLI / AAD，免 API Key）**、任意 **OpenAI 兼容 API 网关**，以及 **本机离线模型模式**（直连本机 Whisper / Qwen-ASR / SenseVoice 与 Ollama / LM Studio / mlx-lm，音频与纪要绝不出本机，详见 [`docs/LOCAL_MODELS.md`](docs/LOCAL_MODELS.md)）。
- **三端统一标准**：macOS、Windows、Android 共用 TapeMeet v3 品牌色系与字体阶梯（[`docs/DESIGN_SYSTEM.md`](docs/DESIGN_SYSTEM.md)）、共用 JSON Schema 契约（[`packages/contracts`](packages/contracts)）、共用 Azure 4 闸门 / 4 能力桶测试基线，并由根目录单一 `VERSION`（`3.0.2`）统一发版。

---

## 三端能力矩阵

| 能力维度 | macOS (`apps/recorder`) | Windows (`apps/windows`) | Android (`apps/android`) |
|---|---|---|---|
| **当前阶段** | 正式版 (`3.0.2`) | 正式版 (`3.0.2`) | Phase 1 MVP (`3.0.2`) |
| **技术栈** | Swift 6 / SwiftUI / ScreenCaptureKit / WebRTC AEC3 | .NET 9 WinForms / WASAPI / 内嵌 Python 3.12 + LGPL FFmpeg | Kotlin 2.0 / Jetpack Compose / Material 3 (`minSdk 29 / targetSdk 35`) |
| **音频采集** | 系统音 + 麦克风双轨录制 + 自动会议检测 | WASAPI 环回 + 麦克风双轨录制 + 自动检测 | 前台服务麦克风录制（16 kHz AAC）+ 外部音频导入 / 分享接收 |
| **实时字幕与双语翻译** | Azure Speech Universal v2、MAI Streaming、OpenAI Realtime、本机兜底 + 大模型精译 + 字幕设计栏 | Azure Speech Universal v2 + 悬浮双语字幕 | Phase 2（Azure Speech WS + CameraX 拍白板/PPT 识图） |
| **会中助手与看屏幕** | 悬浮会中助手（实时速览、看共享屏幕、Mermaid 画板、时间戳追问） | 会议看板 + 看屏幕 + 本地总结 | 概览（可勾选待办）、时间轴、逐字稿 + 震动标重点 |
| **会后说话人分离与纪要** | `MAI-Transcribe-2.5` 增强模式 / Azure Speech Fast / AOAI Whisper + Markdown 纪要 | 内嵌 `transcription-runtime` + `MAI-Transcribe-2.5` + Markdown 纪要 | 直连 `MAI-Transcribe-2.5` / 网关 + 兼容 `_companion.json` 与 `_summary.md` |
| **连接与密钥安全** | Azure CLI (Entra ID) + API 网关（钥匙串）+ **本机离线模型（Whisper / Qwen / Ollama）** | Azure CLI (Entra ID) + API 网关（凭据管理器）；本机模型 UI 同步演进中 | API 网关 + Azure Speech + **局域网离线模型（Whisper / Ollama）**（Android Keystore）；Phase 2 接入 MSAL |

> 诚实说明平台边界：Android 10+ 系统出于安全策略禁止 `AudioPlaybackCapture` 捕获电话/VoIP 通话（`USAGE_VOICE_COMMUNICATION`），因此 Android 端聚焦于现场面对面会议、课堂/访谈录制、随手拍白板/PPT 以及外部录音导入，与桌面端线上会议场景形成互补。

---

## 仓库结构（Monorepo）

```text
.
├── VERSION                              # 三端唯一版本号源（3.0.2）
├── apps/
│   ├── recorder/                        # macOS 菜单栏原生应用（Swift / SwiftUI）
│   ├── windows/                         # Windows 原生应用与安装包脚本（.NET 9 + Inno Setup）
│   └── android/                         # Android 原生应用（Kotlin / Jetpack Compose M3）
├── packages/
│   ├── contracts/                       # 跨端 JSON Schema 与统一视觉 Token（design-tokens-v1.json）
│   └── transcription-runtime/           # 跨平台 Python 3.12 转写、说话人分离与本地纪要运行时
├── tests/fixtures/                      # 跨端 Azure 资源发现 4 闸门 + 4 能力桶一致性测试基线
├── assets/logo/                         # TapeMeet v3 矢量/位图图标与菜单栏模板图
├── scripts/                             # 跨端版本与视觉 Token 一致性自动校验脚本
├── docs/                                # 视觉规范、说话人分离与声纹架构、Android 设计、并行工作流契约
└── .github/workflows/                   # 5 任务 CI（ci.yml）+ 三端自动发版（release.yml）
```

---

## 快速开始

### 1. macOS（Apple Silicon / macOS 14.2+）

从 [GitHub Releases](https://github.com/isaint/TapeMeet/releases) 下载 `TapeMeet-3.0.2-macOS-arm64.dmg`，或源码构建：

```bash
cd apps/recorder
swift test
./package.sh              # 自动同步根 VERSION，产出 dist/TapeMeet-3.0.2.dmg + .sha256
```

### 2. Windows（Windows 10/11 x64）

从 [GitHub Releases](https://github.com/isaint/TapeMeet/releases) 下载：
- **标准安装包（推荐）**：`TapeMeet-Setup-3.0.2-x64.exe`（默认当前用户安装，无需管理员权限；支持从旧版 AIMeet / AIMeetings 无缝覆盖升级并保留录音与凭据）。
- **便携版**：`TapeMeet-3.0.2-x64-Portable.zip`（解压即运行 `TapeMeet\app\TapeMeet.exe`）。

源码构建说明见 [BUILD-WINDOWS.md](BUILD-WINDOWS.md)：
```powershell
powershell -ExecutionPolicy Bypass -File apps\windows\scripts\build_installer.ps1
```

### 3. Android（Android 10+ / API 29–35）

从 [GitHub Releases](https://github.com/isaint/TapeMeet/releases) 下载 `TapeMeet-3.0.2-android-preview.apk`，或本地用 JDK 17 + Android SDK 35 构建：

```bash
cd apps/android
./gradlew testDebugUnitTest assembleDebug
```

---

## 连接你的 AI 模型（免 Key 或自有网关）

打开任意桌面端的 **设置 → 连接**：

1. **Azure CLI（Microsoft Entra ID，推荐，零 API Key）**
   ```bash
   # macOS: brew install azure-cli && az login
   # Windows: winget install Microsoft.AzureCLI && az login
   ```
   选择目标订阅并点击 **「加载 / 刷新 Azure 资源」**，TapeMeet 会通过 ARM 只读接口自动发现资源与部署，经过 4 道准入闸门归类到 **实时字幕 / 快速转录（说话人分离） / AI 文本与推理 / AI 视觉** 四个能力桶，并提供真实协议探测验证。
   *所需 RBAC 角色*：`Reader` + 对应资源上的 `Cognitive Services User` / `Cognitive Services OpenAI User` / `Cognitive Services Speech User`。

2. **OpenAI 兼容 API 网关（Bearer Key）**
   填写网关地址（如 `https://your-gateway.example.com`）与 Key（仅存入系统安全凭据库），自动读取 `/v1/models` 并归类到同一套 4 能力桶。

3. **本机离线模型（Local AI，零 API Key、成本 $0、完全离线）**
   一键选择预设（如 `mlx-audio + Ollama`、`whisper.cpp + LM Studio`），自动探测本机 Whisper / Qwen-ASR / SenseVoice 与 Qwen3 / Qwen2.5-VL / DeepSeek / Llama 模型并按同一套 4 能力桶分配；实时字幕走 Apple 本机离线语音，联网搜索自动关闭，支持端到端一键实测。完整搭建步骤见 [`docs/LOCAL_MODELS.md`](docs/LOCAL_MODELS.md)。

---

## 说话人分离与可选本地声纹架构

TapeMeet 坚持**「证据优先、人工确认、生物特征绝不离机」**的设计原则（详见 [`docs/SPEAKER_AND_VOICEPRINT.md`](docs/SPEAKER_AND_VOICEPRINT.md) 与 [`packages/contracts/schemas/speaker-identity-evidence-v1.schema.json`](packages/contracts/schemas/speaker-identity-evidence-v1.schema.json)）：

- **开箱即用（v3.0）**：桌面端基于双轨录音自动确定「我」（麦克风轨 vs 系统音轨），结合云端 `MAI-Transcribe-2.5` / Azure Speech 说话人分离与一键改名，零额外依赖。
- **可选本地声纹插件（v3.1 路线图）**：以独立、可选的本地 sidecar / ONNX 引擎（如 CAM++ / sherpa-onnx）运行，声纹向量只存本机、绝不上传云端，输出**候选中置信度建议**，仅在用户确认后才升级为长期人物身份。

---

## 隐私与安全

- 源码与发版产物严禁包含任何个人密钥、私有域名、知识库路径或企业邮箱，CI 通过 `apps/windows/scripts/scan_public_source.py . --check-head-email` 全量门禁守护。
- 安全策略与漏洞反馈通道见 [`SECURITY.md`](SECURITY.md)。

## 许可证

MIT License（见 [`LICENSE`](LICENSE) 与 [`docs/DEPENDENCIES_LICENSES.md`](docs/DEPENDENCIES_LICENSES.md)；macOS 录音核心基础曾借鉴 `pasrom/meeting-transcriber`）。
