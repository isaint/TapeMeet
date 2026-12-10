# TapeMeet

<p align="center">
  <img src="assets/logo/tapemeet-brand-preview.png" alt="TapeMeet Brand" width="760" />
</p>

开源、跨平台（macOS + Windows，Android 规划就绪）的本地会议录音、实时双语字幕、共享屏幕解读、说话人分离转写与 AI 会议纪要工具（原名 AIME / AIMeet）。

源码**不包含**任何个人 API Key、私有 Azure 资源名、声纹服务、个人知识库路径或真实人名。所有录音、字幕与生成的 Markdown 会议总结（`<录音名>_summary.md`）均保存在本机（默认 `~/Documents/TapeMeet`）。

> 架构设计、统一视觉规范与跨端契约见 [ARCHITECTURE.md](ARCHITECTURE.md)；贡献与发版流程见 [CONTRIBUTING.md](CONTRIBUTING.md) 和 [RELEASE.md](RELEASE.md)。

## 仓库结构（Monorepo）

| 目录 | 平台 / 职责 | 状态 | 构建环境 |
|---|---|---|---|
| `apps/recorder` | **macOS 菜单栏应用**（Swift 6 工具链 / Swift 5 语言模式 / SwiftUI / ScreenCaptureKit / WebRTC AEC3） | 正式发布 | macOS（Xcode 16+ / Swift 6） |
| `apps/windows` | **Windows 桌面应用**（.NET 9 WinForms，主窗口 + 托盘）+ 安装包 / 便携版脚本 | 正式发布 | Windows（.NET 9 SDK + Python 3.12） |
| `apps/android` | **Android 客户端（Phase 1 MVP）**（Kotlin 2.0 / Jetpack Compose / Material 3，详见 [UX 设计](docs/ANDROID_DESIGN.md)） | Phase 1 MVP | Android SDK 29–35 / Gradle (JDK 17) |
| `packages/transcription-runtime` | 跨平台转写、说话人分离与本地纪要运行时（Python 3.12） | 正式发布 | 随 Windows 安装包打包 |
| `packages/contracts` | 跨端共享的数据协议（JSON Schema）与契约测试 | 正式发布 | 通用 |
| `tests/fixtures` | 跨端 Azure 资源发现 4 闸门 + 4 能力桶一致性测试基线 | 正式发布 | Swift / Python / Kotlin 共享 |
| `assets/logo` | TapeMeet v3 磁带气泡矢量图标（SVG / PNG / `.ico` / 菜单栏模板图） | 正式发布 | 全端统一品牌资产 |
| `.github` | 多端 GitHub Actions CI（隐私扫描 + 契约 + macOS + Windows）、PR/Issue 模板 | 已启用 | GitHub Actions |

---

## 核心能力（macOS 版）

- **自动检测与双轨录音**：通过 ScreenCaptureKit 捕获系统音频与麦克风（内置 WebRTC AEC3 回声消除），支持自动识别会议开始与结束。
- **实时字幕与双语翻译**：支持 Azure Speech Universal v2、MAI-Transcribe Streaming、OpenAI Realtime 以及本机 Speech 兜底，并支持上下文大模型精译。
- **会中 AI 助手 & 看屏幕**：实时「到哪了」速览、自由追问、共享屏幕智能识图与分页归档、会中画板（Mermaid / 架构一图流）。
- **会后说话人分离转写与总结**：使用 Fast Transcription（如 MAI-Transcribe-2.5）或 Audio Transcriptions 生成带说话人标签的全文与 Markdown 纪要。
- **两种一等连接方式**（在「设置 → 连接」自由切换）：
  1. **Azure CLI（Entra ID / AAD，零 API Key）**
  2. **API 网关（OpenAI 兼容地址 + Bearer Key）**

---

## 快速开始：macOS

### 1. 编译与打包

```bash
cd apps/recorder
swift test                 # 运行全部单元测试
./package.sh               # 生成公开版安装包 dist/TapeMeet-<版本>.dmg 及 .sha256
```

> 默认自动签名（优先使用本机证书，否则自动 ad-hoc 签名）；如需正式分发与公证，传入环境变量：
> ```bash
> DEVELOPER_ID="Developer ID Application: Your Name (TEAMID)" \
> NOTARY_PROFILE="your-notary-profile" \
> ./package.sh
> ```

### 2. 方式一：Azure CLI（Entra ID / AAD，免 API Key）

适合已有 Azure 订阅 / Azure AI Foundry 资源的团队与个人，**无需在本地保存任何 API Key**：

1. 安装并登录 Azure CLI：
   ```bash
   brew install azure-cli
   az login
   ```
2. 打开 TapeMeet → **设置 → 连接**，选择 **Azure CLI (Entra ID / AAD)**。
3. 确认已登录账号并选择目标 **Azure 订阅**，点击 **「加载 / 刷新 Azure 资源」**。
4. TapeMeet 会通过 ARM 只读接口并行列出该订阅下的 Cognitive Services / AI Foundry / OpenAI / Speech 资源与模型部署，经 4 道准入闸门自动过滤不可用/非对话/Batch/纯实时对话模型，并归类为 4 个能力桶：
   - **Speech 实时流式**：已部署流式模型（MAI Streaming / OpenAI Realtime STT）与 Azure Speech 原生服务（Universal v2，基于 ARM `endpoints` 精确核验）
   - **快速转录 / 说话人分离**：Azure Speech 增强 `2025-10-15`（MAI-Transcribe-2.5）、标准 `2024-11-15` Fast Transcription、OpenAI Audio（明确标注是否支持说话人分离）
   - **AI 文本与推理**：Claude（含自定义部署别名，按 ARM `model.format` 权威路由至 `/anthropic/v1/messages`）、GPT / DeepSeek / Foundry Partner 等（走 `/openai/v1/chat/completions`）
   - **AI 视觉（看屏幕）**：多模态视觉模型（每个部署自动记住其所属资源 Endpoint）
   - 若订阅中存在已开启自定义域名的 Azure Translator（或含 `TextTranslation` 端点），也会自动发现并用于字幕快译。
5. 为 4 个下拉框选择想要的资源/模型即可立即生效。

> 所需 Azure RBAC 角色：订阅或资源上的 `Reader`（用于只读列出资源与部署）以及对应资源上的 `Cognitive Services User` / `Cognitive Services OpenAI User` / `Cognitive Services Speech User`。

### 3. 方式二：API 网关（Key）

适合使用自建或第三方 OpenAI 兼容网关（如 LiteLLM / OneAPI / Azure APIM）：

1. 打开 TapeMeet → **设置 → 连接**，选择 **API 网关 (Key)**。
2. 填写你的网关地址（例如 `https://your-gateway.example.com`）并输入 Bearer API Key（仅保存在 macOS 系统钥匙串，不写入配置文件）。
3. 点击 **「测试连接并加载模型」**，TapeMeet 会读取 `/v1/models` 并自动将可用模型归类到上述 4 个能力桶中供选择。

---

## 快速开始：Windows

### 1. 下载哪个包

构建产物按用途分类放在 `apps/windows/dist/TapeMeet-<版本>/`：

| 分类 | 文件 | 适合 |
|---|---|---|
| `Windows-x64-Installer` | `TapeMeet-Setup-<版本>-x64.exe` | **推荐**。标准安装：默认装到当前用户、无需管理员（向导里可改为所有用户），带开始菜单、开机自启（可选）、卸载入口；旧版 AIMeet / AIMeetings 直接覆盖升级，设置 / 录音 / Key 保留 |
| `Windows-x64-Portable` | `TapeMeet-<版本>-x64-Portable.zip` | 免安装：解压后运行 `TapeMeet\app\TapeMeet.exe`，适合试用或不能运行安装程序的电脑 |
| — | `SHA256SUMS.txt`、`README.txt` | 校验和与选择说明 |

两种包内容相同：TapeMeet 应用 + 内嵌 Python 3.12 转写引擎 + LGPL FFmpeg。构建步骤见 [BUILD-WINDOWS.md](BUILD-WINDOWS.md)。

### 2. 连接（与 Mac 同一套两种方式）

打开 TapeMeet 主窗口 → **连接 Azure / 网关**（设置 → 连接）：

- **Azure CLI（Entra ID，免 Key，推荐）**：`winget install Microsoft.AzureCLI` 后点 **「一键连接 Azure」**：浏览器登录 → 选订阅 → 通过 ARM 自动发现资源与部署，按能力分为 *实时字幕 / 会后转写 / AI 文本（含看屏幕）* 并预选推荐项 → **「应用并测试」**。
- **API 网关（Key）**：填网关地址与 Key，点 **「测试连接并加载模型」**（读取 `/v1/models` 并归类），再 **「应用并测试」**。Key 只存 Windows 凭据管理器。

Windows 端目前的差异：实时字幕只支持 Azure Speech 资源（网关上的 MAI / OpenAI 流式模型会列出但标注「Windows 暂不支持」）；看屏幕使用 AI 文本模型（选标注「可看屏幕」的模型）。

## 隐私与安全说明

- API Key 仅存储在 macOS Keychain（`tapemeet.recorder.gateway`）或 Windows 凭据管理器中，不写入任何明文配置文件。
- Azure CLI 模式全程使用 Entra ID 短期访问令牌（`az account get-access-token`），不落地保存任何密钥。
- `apps/recorder/package.sh` 内置编译产物泄漏扫描，确保不会打包任何私有地址、密钥片段或多余权限说明。

## 许可证

MIT License（见 [LICENSE](LICENSE)；macOS 录音核心部分源自 `pasrom/meeting-transcriber`）。
