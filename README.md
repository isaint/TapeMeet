# TapeMeet

<p align="center">
  <img src="assets/logo/tapemeet-brand-preview.png" alt="TapeMeet Brand" width="760" />
</p>

开源、跨平台（macOS + Windows）的本地会议录音、实时双语字幕、共享屏幕解读、说话人分离转写与 AI 会议纪要工具。

源码**不包含**任何个人 API Key、私有 Azure 资源名、声纹服务、个人知识库路径或真实人名。所有录音、字幕与生成的 Markdown 会议总结（`<录音名>_summary.md`）均保存在本机（默认 `~/Documents/TapeMeet`）。

## 仓库结构

| 目录 | 说明 | 构建环境 |
|---|---|---|
| `apps/recorder` | **macOS 菜单栏应用**（Swift / SwiftUI / ScreenCaptureKit / WebRTC AEC3） | macOS（Xcode 16+ / Swift 6） |
| `apps/windows` | **Windows 托盘程序**（.NET 9 WinForms）+ 安装包脚本 | Windows（.NET 9 SDK + Python 3.12） |
| `packages/transcription-runtime` | 转写与纪要运行时（Python 3.12），含 Azure CLI AAD 与 4 桶发现 API | 随 Windows 安装包打包 |
| `packages/contracts` | 跨端共享的数据协议（JSON Schema）与契约测试 | 通用 |
| `assets/logo` | TapeMeet 品牌矢量图（SVG）、应用图标（PNG / `.ico`）与品牌预览图 | 通用 |

---

## 核心能力

- **自动检测与双轨录音**：macOS 通过 ScreenCaptureKit 捕获系统音频与麦克风（内置 WebRTC AEC3 回声消除），Windows 通过 WASAPI Loopback + 麦克风采集，支持自动识别会议开始与结束。
- **实时字幕与双语翻译**：支持 Azure Speech Universal v2、MAI-Transcribe Streaming、OpenAI Realtime 以及本机 Speech 兜底，并支持上下文大模型精译。
- **会中 AI 助手 & 看屏幕（macOS）**：实时「到哪了」速览、自由追问、共享屏幕智能识图与分页归档、会中画板（Mermaid / 架构一图流）与会后全览图导出。
- **会后说话人分离转写与总结**：使用 Fast Transcription（如 MAI-Transcribe-2.5）或 Audio Transcriptions 生成带说话人标签的全文与 Markdown 纪要。
- **跨端统一的两种一等连接方式**（macOS「设置 → 连接」 / Windows「Settings → Connection & AI」）：
  1. **Azure CLI（Entra ID / AAD，零 API Key）**：自动并行发现订阅下全部 Cognitive Services / AI Foundry / OpenAI / Speech 资源与模型部署，按 4 个能力桶分类绑定。
  2. **API 网关（OpenAI 兼容地址 + Bearer Key）**：调用 `/v1/models` 自动归类 4 个能力桶，Key 仅保存在操作系统钥匙串 / 凭据管理器。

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

Windows 版的详细构建、依赖、Azure CLI / API 网关配置与安装包制作步骤见 [BUILD-WINDOWS.md](BUILD-WINDOWS.md)。

Windows 端已同步支持 **Connection & AI** 三标签页：
- **Azure CLI (Entra ID / AAD)**：检测 `az login`、选择订阅、并行发现资源与部署并绑定 4 桶能力。
- **API Gateway (Key)**：配置网关地址与 Key（存进 Windows 凭据管理器），拉取 `/v1/models` 按 4 桶选择。
- **Advanced Providers**：保留单 Provider 精细配置与连通性测试。

---

## 隐私与安全说明

- API Key 仅存储在 macOS Keychain（`tapemeet.recorder.gateway`）或 Windows 凭据管理器中，不写入任何明文配置文件。
- Azure CLI 模式全程使用 Entra ID 短期访问令牌（`az account get-access-token`），不落地保存任何密钥。
- `apps/recorder/package.sh` 内置编译产物泄漏扫描，确保不会打包任何私有地址、密钥片段或多余权限说明，并输出 `.sha256` 校验文件。

## 许可证

MIT License（见 [LICENSE](LICENSE)；macOS 录音核心部分源自 `pasrom/meeting-transcriber`）。
