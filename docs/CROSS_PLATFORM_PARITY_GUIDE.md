# TapeMeet 跨平台能力对齐与踩坑避雷指南（macOS / Windows / Android / Cloud PC）

> 本文档系统总结 TapeMeet 在真实 Azure AI Foundry / Cognitive Services / OpenAI / Speech / 本机离线模型全链路实测中踩过的所有协议坑、分类坑、权限坑与交互优化，作为 **Windows（.NET + Python）**、**Android（Kotlin）** 以及 **Cloud PC / 新仓库重建** 的统一工程参考。
>
> 配套机器可读基准：`tests/fixtures/azure_discovery_parity.json`（三端模型分类器对齐单测共同消费）。

---

## 一、三端能力对齐现状矩阵

| 能力域 | macOS（Swift） | Windows（.NET + Python） | Android（Kotlin） | Cloud PC / 新版建议 |
| :--- | :---: | :---: | :---: | :--- |
| ARM `nextLink` 分页发现（订阅 > 1 页资源/部署） | ✅ 已落地并实测 | ✅ Python 运行时已落地 | ⬜ 仅网关/直连模式 | 必做：所有 ARM 列表接口必须跟 `nextLink` |
| MAI 全家桶（`MAI-Transcribe-2-Streaming` / `2.5` / `MAI-Thinking-1` / 过滤 `MAI-Image-*`） | ✅ 已落地并实测 | ✅ Python 发现与 2.5 已落地；C# 实时字幕待接 MAI Realtime 24kHz | ✅ 分类器与 2.5 已落地；实时流待补 | 必做：统一复用四门四桶规则 |
| OpenAI Audio 差异（`verbose_json` / `json` / `diarized_json` / `diarize` 禁 `prompt` + `chunking_strategy=auto`） | ✅ 已落地并实测 | ✅ Python `core.py` 已落地 | ✅ `TapeMeetApiClient.kt` 已落地 | 必做：严格按模型类型构造 multipart |
| ARM `audioTranscriptions=true` + `realtime=true` 双标志消歧 | ✅ 已落地 | ✅ Python 已落地 | ✅ `ModelClassifier.kt` 已落地 | 必做：先匹配音频转写，再过滤对话 Realtime |
| Azure Speech 区域直连 WS + `aad#<resourceId>#<token>` | ✅ 已落地 | ✅ 区域 WS 已支持 | ⬜ 仅会后转写 | 必做：避免自定义域名 WS 404 |
| 单能力桶独立实测 + 4 桶并发验证 + 详细错误诊断 | ✅ 已落地 | 🔶 仅整套「应用并测试」 | 🔶 仅网关发现 | 建议：给每个能力桶加独立「实测」按钮 |
| 本机离线兜底（`$0` Local AI + 离线语音切换） | ✅ 已落地（含 `SpeechAnalyzer` 语言包自动准备与 `en-US` 回退） | 🔶 Python 可配，C# 连接页待加 Local AI 选项卡 | ✅ Local AI 模式已落地 | 必做：OpenAI-only 订阅也应能选本机离线字幕 |
| 屏幕共享识别（窗口打分 + 录屏权限拒绝对话引导） | ✅ 已落地 | ✅ `ScreenWatch.cs`（多进程共享窗优先打分 + DirectComposition 防黑屏回退 + 5s 首帧抓拍） | ⬜ 移动端聚焦线下录音 | — |
| 通用字幕与纪要导出（`.srt` / `.vtt` WebVTT + 一键复制 Markdown） | ✅ 已落地（`MeetingSummary.srt/vtt` + 一图流/总结面板一键操作） | ✅ Python `srt_from_segments` + `vtt_from_segments` 已落地 | ✅ `MarkdownSummaryFormatter.renderSrt/renderVtt` 已落地 | 必做：统一保留 `<v Speaker>` 与 HTML 实体转义 |
| 隐私门禁（零 PII / 零真实订阅名 / 密钥仅存系统凭据库） | ✅ CI 强制扫描 | ✅ CI 强制扫描 | ✅ CI 强制扫描 | 必做：新仓库第一天接入 `scan_public_source.py` |

---

## 二、真实踩坑清单与根因修复（按模块）

### 坑 1：Azure ARM 列表接口静默分页（漏掉 80%+ 资源与 MAI 部署）

- **现象**：订阅下实际有 20+ 个 Cognitive Services / AI Foundry 资源和 200+ 个部署，但客户端只拉到 4 个资源，刚部署的 `MAI-Transcribe-2-Streaming`、`MAI-Thinking-1` 完全“消失”。
- **根因**：ARM `GET .../providers/Microsoft.CognitiveServices/accounts` 和 `.../deployments` 默认分页并在响应体返回 `nextLink`；只读第一页会直接丢失后续所有资源。
- **修复规范**：
  1. 封装统一分页函数（参考 Swift `AzureResourceDiscovery.listAccounts/listDeployments` 与 Python `azure_discovery._fetch_arm_pages`）。
  2. **安全校验**：只允许跟随 `https://management.azure.com/` 开头的 `nextLink`（防 SSRF / 凭证泄漏），并设置硬上限（如最多 50 页）。
  3. 仅向 `management.azure.com` 发送 ARM scope token；不要把 ARM token 发到任意外部 URL。

---

### 坑 2：MAI 模型家族的 4 个协议与分类坑

1. **`MAI-Transcribe-2-Streaming` 必须依赖真实模型部署（严禁按端点合成「免部署」）**
   - **坑 A（合成免部署触发 `DeploymentNotFound`）**：部分 `AIServices` 资源在 `properties.endpoints` 里暴露了 `"Azure MAI Realtime API v1.0"`（即使同时具备 Speech STT 端点），WebSocket 握手和 `session.update` 甚至也会返回 `session.updated`；但只要资源下**没有真实部署** `MAI-Transcribe-2-Streaming`，发送音频 + `input_audio_buffer.commit` 时会立即返回 `DeploymentNotFound`。
   - **修复**：**绝不合成免部署 MAI Realtime 选项**；仅当 ARM `/deployments` 列表中真实存在 `MAI-*-Streaming`（或 `capabilities.realtimeTranscription=true` 的 MAI 部署）时才暴露 `.maiRealtime`（优先级 `8`）。未部署该模型的资源自动回落到真正免部署的 `Azure Speech Universal v2`（`101` 实测通过）与 `MAI-Transcribe-2.5` 增强快转（`200` 实测通过）。
   - **坑 B（采样率协商与收尾丢句）**：MAI Realtime WebSocket（`wss://<subdomain>.services.ai.azure.com/mai/v1/realtime?intent=transcription`，最长 1 小时会话）支持 16 kHz / 24 kHz 单声道 PCM16。客户端必须在收到 `session.created` 后读取服务端协商采样率再发 `session.update`；停录时先关闭音频流、追加剩余 buffer、发送 `input_audio_buffer.commit` 并短暂等待（1.5s）刷出尾句，再取消后台任务（避免直接 `cancel()` 丢掉最后一句）。遇到 `DeploymentNotFound` / `InvalidDeployment` / `model_not_found` / `authentication_error` / `unauthorized` / `forbidden` 等不可恢复错误码时立即触发兜底切换。
   - **坑 C（已部署 vs 免部署重复）**：同一账号既有已部署的 `MAI-Transcribe-2-Streaming`（`capabilities.realtimeTranscription=true`，优先级 `8`），又可由资源原生免部署合成（优先级 `12`）。必须在同资源内去重，**保留已部署项**（支持配额与自定义部署别名）。

2. **`MAI-Transcribe-2.5`（Fast Transcription Enhanced Mode）**
   - **Azure 直连**：`POST /speechtotext/transcriptions:transcribe?api-version=2025-10-15`，multipart 字段为 `definition` + `audio`（不是 `file`）。
     - `definition.enhancedMode = { enabled: true, model: "MAI-Transcribe-2.5", modelOptions: { timestamps: "segment", transcribeStyle: "clean" } }`
     - **不要传 `locales`**（传多语言数组在某些区域会导致 HTTP 200 但返回空结果；留空即可自动识别中英混说 code-switching）。
     - 增强模式下**不要强传 `maxSpeakers`**。
   - **网关模式**：`POST /v1/audio/fast-transcriptions`，`model` 放单独表单字段，`definition` 内**不能**再写 `enhancedMode.model`。
   - **音频格式**：优先传 `FLAC` 或 `WAV`（部分网关对 `m4a` 返回 400）。长会议如需保持全局说话人一致，可将单声道 16kHz 压成 12kbps AAC 控制在 8 MiB 内整场一次送，超长按重叠窗对齐说话人编号。

3. **`MAI-Thinking-1`（微软自研推理聊天模型）**
   - ARM 上 `model.format = "Microsoft"`，`capabilities.chatCompletion = "true"`。
   - 分类器 `chatFormats` 必须包含 `"microsoft"`，避免只靠名字前缀匹配；实测走 `/openai/v1/chat/completions`，token 上限字段使用 `max_completion_tokens`（不要传旧 `max_tokens`）。

4. **`MAI-Image-*`（生图/修图模型）**
   - 必须在 Gate 2 排除列表显式包含 `mai-image`（与 `gpt-image`、`dall-e`、`flux`、`sora` 同列），防止误入 `aiText` / `aiVision`。

---

### 坑 3：OpenAI Audio `/audio/transcriptions` 的 4 个 400/404 陷阱

| 模型 | 必须使用的 `response_format` | `prompt` 参数 | `chunking_strategy` | 踩坑后果 |
| :--- | :--- | :--- | :--- | :--- |
| `whisper` / `whisper-1` | `verbose_json` | ✅ 支持（热词） | 不传 | — |
| `gpt-4o-transcribe` / `gpt-4o-mini-transcribe` / `gpt-transcribe` | **`json`**（不可用 `verbose_json`） | ✅ 支持 | 不传 | 传 `verbose_json` → **HTTP 400 `unsupported_value`** |
| `gpt-4o-transcribe-diarize` | **`diarized_json`** | ❌ **必须省略** | **`auto`**（>30s 必填） | 传 `prompt` → **HTTP 400 `invalid_value: Prompt is not supported for diarization models`**；不传 `chunking_strategy` → 长音频 400 |

- **ARM 双能力标志坑**：在 Azure ARM 中，`gpt-4o-transcribe` / `gpt-4o-mini-transcribe` / `gpt-transcribe` 会同时携带 `audioTranscriptions: "true"` **和** `realtime: "true"`。
  - **正确门控顺序**：
    1. 先匹配 `realtimeTranscription=true` / `MAI-*-Streaming` / `gpt-live-transcribe` / `gpt-realtime-whisper` → `speechStreaming`。
    2. 再匹配 `audioTranscriptions=true`（且非 stream/realtime/live-transcribe）→ `fastTranscription`。
    3. 最后才将剩余 `realtime=true` / `realtimeLive=true`（`gpt-live-1` / `1.1`） / `realtimeTranslation=true`（`gpt-realtime-translate`）过滤为 `conversationalRealtime`。
- **Azure OpenAI Audio URL 坑**：
  - 必须走部署级路径：`/openai/deployments/<deployment>/audio/transcriptions?api-version=2024-06-01`。
  - 走 `/openai/v1/audio/transcriptions` 会返回 **HTTP 404 `DeploymentNotFound`**。
  - 表单音频字段名必须是 **`file`**（而 Azure Speech Fast Transcription 用的是 **`audio`**）。

---

### 坑 4：Azure Speech Universal v2 实时流与永久网络错误

- **区域直连 WebSocket**：自定义子域 `AIServices` / `SpeechServices` 使用 Entra ID 时，实时流 WebSocket 优先连区域主机：
  `wss://<region>.stt.speech.microsoft.com/speech/universal/v2`
  鉴权头使用 `Authorization: Bearer aad#<armResourceId>#<cognitiveservicesToken>`（或先用 `/sts/v1.0/issueToken` 换 10 分钟短期 token，再作为 `Authorization: Bearer <token>`）。
- **永久性 DNS / 不可达错误快速熔断**：遇到 `NXDOMAIN` / `CannotFindHost` 时**不要无限退避重连**（会持续消耗电量并不断弹出错误提示），应立即标记为不可用并引导用户一键切换本机离线语音或更换公网资源。
- **OpenAI Realtime STT（`gpt-live-transcribe` / `gpt-realtime-whisper`）**：
  - 走 `wss://<subdomain>.openai.azure.com/openai/v1/realtime?intent=transcription`（HTTP/1.1 Upgrade，**不可走 HTTP/2**），音频采样率 **24,000 Hz PCM16**。

---

### 坑 5：大模型推理与 Vision 探测坑

1. **Reasoning 模型参数限制**：
   - `o1` / `o3` / `o4` / `gpt-5*` / `gpt-6*` 不支持自定义 `temperature`，必须省略。
   - `gpt-6.2*`（如 `gpt-6.2-astra`、`gpt-6.2-sol`）拒绝 `reasoning_effort: "none"`，最低必须传 `"low"`；其余 `gpt-5.5` / `gpt-6-luna` 可用 `"none"` 提速翻译与点名提醒。
   - `claude-*` 走 Anthropic Messages 协议（`/anthropic/v1/messages` + `anthropic-version: 2023-06-01`），不要硬塞到 OpenAI `/chat/completions`。
2. **Vision 探测图尺寸坑**：
   - 端到端实测视觉模型时，**禁止用 1×1 PNG**——xAI `grok-4.x` 等模型要求图像像素面积 ≥ 512 px，会直接返回 HTTP 400。统一使用 **32×32 PNG**（1024 px，Base64 仅 ~100 字节）。
3. **仅内网资源（`publicNetworkAccess = Disabled`）**：
   - 不要静默丢弃（企业 VPN 用户可能专门要用它），但应在排序中降权到公网资源之后，并在 UI 打上 `仅内网` 标签，避免外网自动选到它导致开会失败。

---

### 坑 6：原生交互、权限与稳定性的细节优化

1. **macOS SwiftUI 分组表单下拉菜单**：在 `.formStyle(.grouped)` 中，`Picker` 内嵌 `Section` 在部分 macOS 版本会导致菜单项无法点选；统一显式 `.pickerStyle(.menu)` + 扁平 `Divider()`。
2. **连接页状态闪烁**：检查 `az login` 状态进行中时（`cliChecking == true`），**不要**提前渲染「未登录 / 复制 `az login`」提示条；仅在明确返回未安装/未登录后显示。
3. **保存并测试竞态**：用户粘贴 Gateway API Key 后直接点「测试连接并加载模型」（未先点「保存」）时，应在同一个 async 流程中同步保存 Key 并继续测试，避免再派发嵌套异步任务导致 loading 状态提前复位。
4. **OpenAI-only 订阅的兜底**：即使用户的 Azure 订阅里没有任何 Speech 资源（`speechStreaming` 列表为空），连接页也应提供本机离线语音兜底选项，并在云端实测失败时给出一键切换按钮。
5. **共享屏幕与录屏权限**：
   - 窗口选择器对正在共享/演示的窗口提高优先级（`tier = 3`），并过滤无音频的静音窗口，避免把编辑器/文档页当成会议。
   - 明确区分「未找到共享画面」和「系统录屏权限被拒（TCC）」，权限被拒时直接展示带系统设置跳转的提示条。

---

## 三、分平台落地指导清单

### A. Windows 版（`apps/windows/` + `packages/transcription-runtime/`）

- **已同步完成**：
  - `azure_discovery.py`：ARM `nextLink` 分页、`_supports_mai_realtime` 区域 Speech 校验、已部署/原生 MAI 去重、`realtimeTranscription` 与 `audioTranscriptions` 优先匹配、`MAI-Thinking-1` 优先级、`privateOnly` 排序。
  - `core.py`：`openai_transcription_fields()` 自动为 `gpt-*-transcribe` 选用 `json`（拦截 `verbose_json` 400），为 `*-diarize` 剔除 `prompt` 并默认补齐 `chunking_strategy="auto"`。
  - `ScreenWatch.cs`：多进程会议窗口（Teams WebView2 / Zoom / 飞书 / 腾讯会议）共享/演示专窗优先打分、DirectComposition 黑屏帧自动回退 `CopyFromScreen`、录音 5s 首帧抓拍与开关自动联动。
- **建议 Windows C# 侧接下来完成**：
  1. **`AIMeetings.Captions` 增加 24 kHz MAI Realtime / OpenAI Realtime STT 传输层**：当前 `WebSocketRealtimeTransport` 仅支持 `Speech Universal v2`（16 kHz），`supportedOnWindows` 对 `maiRealtime` 标了 `false`。补齐 16 kHz → 24 kHz 实时重采样与 `/mai/realtime` WS 后即可与 macOS 同步启用 `MAI-Transcribe-2-Streaming`。
  2. **`ConnectionPage.cs` 补齐 3 项交互**：
     - 增加第 3 种模式选项卡 **「本机离线模型（$0）」**（对接 `whisper.cpp` / `faster-whisper-server` + `Ollama` / `LM Studio`）。
     - 将「AI 文本」与「屏幕看图（AI Vision）」拆成独立第 4 行选择器（对齐 macOS 4 桶）。
     - 为每个能力桶增加独立 **「▶ 实测」** 按钮与逐桶结果徽章（当前仅有底部整套「应用并测试」）。

### B. Android 版（`apps/android/`）

- **已同步完成**：
  - `ModelClassifier.kt`：补齐 `"microsoft"` 格式、`realtimeTranscription=true`、`audioTranscriptions=true` 先于 `realtime=true`、`realtimeLive`/`realtimeTranslation` 过滤、`MAI-Thinking-1` 优先级 `23`。
  - `TapeMeetApiClient.kt`：补齐 `openAIAudioResponseFormat()`（`gpt-*-transcribe` → `json`、`*-diarize` → `diarized_json` + `chunking_strategy="auto"`、`whisper` → `verbose_json`）。
- **建议 Android 侧接下来完成**：
  1. **会中实时字幕（Live Captions）**：接入 Android `AudioRecord`（16 kHz / 24 kHz）→ Azure Speech Universal v2 / MAI Realtime WebSocket，并在断网或无 Key 时降级到系统 `SpeechRecognizer` 本机离线字幕。
  2. **ConnectionScreen 单桶独立探测**：在 `ConnectionScreen.kt` 为转写模型与 AI 总结模型增加轻量级端到端实测按钮（发送 0.25s 静音 WAV / 最小 JSON Chat 请求）并直接展示 HTTP 状态码与原因。
  3. **长录音分段与说话人对齐**：在 `TapeMeetApiClient.transcribe()` 中对超过 8 MiB / 80 分钟的录音做重叠分段（或先压 12 kbps AAC），避免移动网络单次大文件上传超时。

### C. Cloud PC / 新版独立仓库重建建议

1. **把规则做成共享数据契约，不要在每个端各自重写一遍正则**：
   - 把四门四桶分类测试夹具（`tests/fixtures/azure_discovery_parity.json`）作为 CI 强制门禁，Swift / Python / Kotlin / TypeScript 任意实现改动都必须 100% 过同一份夹具。
2. **第一天就接上公开仓库脱敏门禁**：
   - 把 `apps/windows/scripts/scan_public_source.py` 扩展到全仓（含 docs、tests、fixtures、scripts）并作为 GitHub Actions 的首个阻塞 job，禁止任何真实订阅 GUID、个人邮箱、本机用户路径、私域域名进入 git 历史。
3. **凭据零落地**：
   - Azure 模式只走 Entra ID 短期令牌（`az account get-access-token` / MSAL），API Key 仅存操作系统凭据库（macOS Keychain / Windows Credential Manager / Android EncryptedSharedPreferences），绝不写入 JSON 配置文件或日志。
4. **可重复的 UI 视觉回归与真实 E2E 探针**：
   - 保留无侵入的合成截图模式（不依赖真实订阅、全脱敏虚拟数据，一键输出浅色/深色全页面 PNG）+ 环境变量门控的真实端到端测试（仅输出通过数与状态码，绝不打印账号/订阅/资源名）。
