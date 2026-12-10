# TapeMeet Android 架构与 UX 设计方案

> 本文档结合 2025–2026 行业主流移动端 AI 会议助手（Plaud、Otter.ai、Notta、Granola、通义听悟、飞书妙记、Pixel Recorder）的产品模式与 Android 14/15 平台约束，为 **TapeMeet 公开版**设计原生 Android 客户端（`apps/android`），与 macOS（`apps/recorder`）和 Windows（`apps/windows`）共用品牌视觉、能力模型与数据协议（`packages/contracts`）。

---

## 1. 为什么要做 Android 版：与桌面端的场景互补

桌面端（macOS / Windows）擅长**线上视频会议**（自动检测 Teams / Zoom / 飞书 / 腾讯会议、录系统音 + 麦克风、抓取会议窗口共享屏幕）。但真实工作中有大量关键对话发生在离开电脑之后：

| 场景 | 桌面端痛点 | Android 版核心价值 |
|---|---|---|
| **线下会议室 / 客户拜访 / 差旅访谈** | 不方便架笔记本、开会前临时开录慢 | 掏出手机 1 秒开录（锁屏快捷磁贴 / 桌面微件 / 音量键或悬浮球），本地 FLAC/M4A 离线落盘，不丢一段录音 |
| **会中随手拍白板 / PPT** | 桌面端只能截软件窗口 | 录音页内置**「拍 PPT / 白板」相机按钮**，照片自动带时间戳绑定当前会议，交由视觉模型解读并融入一图流画板 |
| **通勤 / 会后复盘与分享** | 离开工位看不到纪要和待办 | 手机随时看**一图流画板 / 时间线 / 脑图 / Markdown 纪要**、点句子回听原声、勾选待办、一键分享到微信/飞书/Teams |
| **零订阅费、自带云模型（BYOK / Entra ID）** | 市面主流产品（Plaud/Otter/Notta）均按月收 $8–$30 且数据上传厂商云 | 沿用 TapeMeet 公开版核心定位：**数据 100% 存本机**，用户直连自己的 **Azure（Entra ID 免 Key）** 或 **OpenAI 兼容 API 网关** |

---

## 2. 行业方案调研与关键洞察（2026）

横向对比 Plaud、Otter.ai、Notta、Granola、通义听悟、飞书妙记与 Pixel Recorder：

1. **离线可靠优先（Plaud / Pixel Recorder）**：会议录音最致命的事故是杀后台或断网丢录音。必须采用**本地分段安全写盘 + 崩溃自动恢复**，断网只暂停实时字幕，录音零中断，恢复网络后自动补跑会后转写与总结。
2. **「边录边标重点」微交互（Plaud Highlight / 飞书妙记 / 通义听悟）**：长会议回看成本高。录音界面提供**一键「标重点」+「拍板书」+「记一笔」**三个低认知操作，点击瞬间打时间戳锚点并触发轻触觉反馈（Haptic），会后总结优先围绕这些锚点展开。
3. **会后交付不只是逐字稿（通义听悟 / 飞书妙记 / TapeMeet 桌面版）**：用户需要 30 秒内扫完结论。采用 **一图流概览 → 决策/待办/风险卡片 → 章节时间轴（点字听原声） → 脑图 → 完整逐字稿 + 问 AI** 的渐进信息层级。
4. **中文与中英混说精准度 + 说话人分离**：国内职场高频中英混说，直接复用 TapeMeet 已验证的 **Azure Speech `MAI-Transcribe-2.5`（Enhanced Mode，自动语言识别 + `clean` 风格 + 说话人分离）** 作为默认首选，弱网或非 Azure 用户回退网关 `/v1/audio/fast-transcriptions` 或 `/v1/audio/transcriptions`。
5. **Android 平台真实边界（必须诚实面对，不做伪需求）**：
   - **电话录音 / VoIP 双向内录**：Android 10+ 的 `AudioPlaybackCapture` 出于系统安全策略**明确禁止捕获 `USAGE_VOICE_COMMUNICATION`（普通蜂窝通话、微信/Teams/Zoom 通话对方人声）**，且部分应用可通过 `allowAudioPlaybackCapture="false"` 拒绝内录。
   - **因此 Android 版的定位必须清晰**：
     - **一级场景（100% 原生可靠）**：现场面对面会议 / 课堂 / 访谈麦克风录音 + 实时字幕 + 拍白板/PPT + 导入外部音频（含手机自带通话录音目录、Plaud/录音笔导出文件、微信语音转发）。
     - **二级场景（按需授权）**：使用 `MediaProjection` + `AudioPlaybackCapture` 捕获支持内录的**网课 / 播客 / 线上直播 / 部分允许捕获的媒体音**（Android 14+ 每次启动需系统单次弹窗授权）。
     - **三级联动**：可选的**本地局域网 / 文件夹同步**（如 Syncthing / OneDrive / 局域网直传到 TapeMeet Windows/Mac 的 `intake/mobile` 目录），桌面端自动接管重度处理与归档。

---

## 3. 品牌视觉与 Material 3 设计系统（与桌面端同源）

沿用 TapeMeet v3 磁带气泡 Logo（`assets/logo/TapeMeet-full.svg`，小尺寸版 `TapeMeet-small.svg`，单色通知栏 `TapeMeet-mono.svg`；模块与跨端契约规范见 `apps/android/README.md`）与紫色视觉基因，全面遵循 **Material 3** 与 `ui-ux-pro-max` 移动端设计规范（支持浅色/深色双主题，且录音沉浸态支持 OLED 友好深紫暗色）：

### 3.1 色彩 Token（Material 3 `ColorScheme`）
| 语义角色 | Light Mode | Dark Mode（OLED 友好，避免纯 `#000000` 拖影） | 用途 |
|---|---|---|---|
| `primary` | `#5B3DB8`（皇家紫） | `#A78BFA`（柔紫） | 主 CTA、选中导航、进度条 |
| `onPrimary` | `#FFFFFF` | `#1E1145` | 主按钮文字 |
| `primaryContainer` | `#EEE9FC` | `#35206E` | 选中胶囊、高亮标签底色 |
| `secondary` | `#14B8A6`（青绿，取自磁带时间轴） | `#2DD4BF` | 说话人 A、成功状态、AI 识图标签 |
| `tertiary` | `#F59E0B`（琥珀，取自磁带播放指针） | `#FBBF24` | 重点标记（Highlight）、时间轴指针 |
| `background` | `#F7F6FA` | `#120E21` | 页面底布 |
| `surface` | `#FFFFFF` | `#1B1530` | 卡片底色 |
| `surfaceVariant` | `#F1EEF8` | `#261F40` | 次级容器、输入框底色 |
| `onSurface` | `#19142B` | `#F4F2FA` | 主文字（对比度 ≥ 10:1） |
| `onSurfaceVariant` | `#5B556E` | `#B5AEC9` | 辅助文字（对比度 ≥ 4.5:1） |
| `error` | `#DC2626` | `#F87171` | 录音中红点、停止按钮、报错 |

### 3.2 字体与层级规范（Material 3 `Typography`，严格禁止硬编码 `sp`）
- 字体族：系统无衬线（中文 Noto Sans CJK / 系统默认 + 英文数字 `Inter` 或 `Roboto`，计时器与时间戳启用 `fontFeatureSettings = "tnum"` 等宽数字避免跳动）。
- 8dp 间距网格（组件内边距 12/16dp、卡片间距 12dp、区块间距 24dp），所有可点击目标 **≥ 48×48dp**，顶部与底部严格遵循 `WindowInsets.safeDrawing`（状态栏、刘海、手势导航条留白）。
- 图标统一使用 **Material Symbols Rounded**（24dp，1.5–2dp 一致描边），**禁用 Emoji 作为结构图标**。

---

## 4. 核心信息架构与 5 大页面交互设计

底部导航严格控制在 **3 个顶层 Tab + 居中悬浮录音 FAB**（不堆砌菜单，遵循移动端单手拇指可达区原则）：

```
[ 会议 (列表/搜索) ]      ( ● 一键录音 FAB )      [ 连接与设置 ]
```

### 页面 1：首页「会议」
- **顶部**：TapeMeet 标志 + 全局搜索框（支持跨会议搜逐字稿/待办/人名）+ 右上角「导入音频」按钮（支持系统文件选择器与从其他 App「分享到 TapeMeet」）。
- **状态条**：有后台转写任务时，顶部展示细长进度卡片（如「正在用 MAI-Transcribe-2.5 转写 · 68%」），可随时点进查看。
- **会议卡片列表**：按今天 / 本周 / 更早分组；每张卡片展示：标题、时间与时长、来源徽章（现场 / 音频导入 / 桌面同步）、发言人数、1 行 AI 核心结论预览、待办计数（如 `3 待办`）与「一图流缩略角标」。
- **空状态**：引导卡 + 1 键连接入口 + 示例会议卡片，新用户 10 秒理解价值。

### 页面 2：沉浸式「录音中」界面（全屏 Sheet，支持最小化为顶部/底部迷你条）
- **顶部**：会议标题（点击可改）、录制状态绿/红呼吸点、等宽数字计时器（`00:14:28`）、当前音源徽章（`麦克风` / `系统音 + 麦克风`）与音量波形实时跳动条（静音超 20 秒橙色提示「未检测到声音」，对齐 Mac `RecorderIcon` 状态机）。
- **中部主区（可左右切换两页）**：
  1. **实时字幕流**：Azure Speech Universal v2 WebSocket 流式输出，灰色 interim 实时跳字 → 白色 final 定稿，带时间戳；底部支持一键开启「实时双语翻译」。
  2. **会中画板 & 拍照流**：每 4 分钟自动增量刷新要点，穿插用户刚拍的 PPT/白板照片缩略图与 AI 识图摘要。
- **底部拇指操作区（高对比度，单手盲操）**：
  - 左侧：**「标重点」**（琥珀色星标，短震动，记录时间戳）
  - 中间：**暂停 / 继续** + **长按或二次确认结束**（防误触中断长会议）
  - 右侧：**「拍板书/PPT」**（直呼 CameraX 拍照，不中断录音，拍完后台压缩直传视觉模型）
- **系统级保活与通知栏**：常驻前台服务通知直接显示计时、实时电平状态与「标重点 / 暂停 / 停止」快捷操作按钮；锁屏界面不熄灭录音。

### 页面 3：会议详情（复盘与交付）
顶部固定 **吸顶音频播放器**（带磁带时间轴配色分段，拖动指针同步滚动逐字稿），下方 4 个分段 Tab：
1. **一图流（概览）**：原生 Compose 绘制的响应式长图卡片（主题色 Banner → 章节卡片 → 已定/未定/待办可勾选清单 → 发言占比条），右上角一键「保存长图 PNG」或「导出 Markdown」。
2. **时间线 / 脑图**：竖向时间轴章节 + 可双指缩放的脑图画布（直接复用桌面版 `_companion.json` 数据结构）。
3. **逐字稿**：按说话人着色气泡（支持点击「说话人1」一键批量改名），点任意一句即跳转到对应音频秒数播放；长按可高亮或复制引用。
4. **问 AI**：针对本场会议自然语言追问（如「客户对价格有什么顾虑？」），附带时间戳溯源引用，点击直达原句。

### 页面 4：连接与模型配置（与 Mac / Windows「设置 → 连接」同一套心智）
支持两种一等连接方式，零明文密钥落盘（凭据存于 **Android Keystore + EncryptedSharedPreferences**）：
1. **Microsoft Entra ID（免 API Key，推荐企业/开发者用户）**：
   - 使用官方 **MSAL for Android**（`com.microsoft.identity.client:msal`）单点登录（支持 Authenticator Broker / 系统浏览器），申请 `https://management.azure.com/.default` 与 `https://cognitiveservices.azure.com/.default` 令牌。
   - **完全复用 Mac/Windows 相同的 ARM 4 桶发现逻辑**（选订阅 → 列 Cognitive Services 资源与部署 → 分类为 `实时字幕` / `会后转写 MAI-Transcribe-2.5` / `AI 文本` / `AI 视觉`）+ 一键「验证所选连接」实时延迟与报错诊断。
   - 相比桌面端无需安装 `az` CLI，手机上点「登录 Microsoft 账号」一步完成。
2. **API 网关（Key）**：
   - 填 OpenAI 兼容网关地址 + Bearer Key（支持扫码从桌面版导入配置，省去手机手打长 Key），读取 `/v1/models` 自动分桶。

### 页面 5：设置与数据管理
- 录音质量（16 kHz 单声道语音优化 AAC/FLAC，80 分钟仅 ~7 MB）、长会议自动分段重叠说话人对齐开关、后台转写仅 Wi-Fi 开关、本地存储占用与清理、自定义热词表、会议模板选择（通用 / 站会 / 销售拜访 / 访谈）、桌面端目录/局域网同步配置。

---

## 5. 技术架构设计（`apps/android`）

### 5.1 技术栈选型
| 层 | 选型 | 理由 |
|---|---|---|
| 语言与 UI | **Kotlin 2.1 + Jetpack Compose + Material 3** | 官方现代栈，声明式 UI 易实现 TapeMeet 紫色设计系统、流畅波形与自适应暗色模式 |
| 最低版本 / 目标版本 | **minSdk 29 (Android 10) / targetSdk 35 (Android 15)** | 覆盖 `AudioPlaybackCapture`（API 29+）并完整适配 Android 14/15 前台服务类型权限 |
| 架构模式 | **MVVM + UDF（单向数据流）** + Hilt DI | `StateFlow` 管页面状态，`Channel` 管一次性导航/Snackbar 事件（避免配置变更重放） |
| 音频采集与编码 | `AudioRecord`（16 kHz PCM）+ `MediaCodec`（AAC-LC `.m4a`）+ 分段环形落盘 | 无需打包几十 MB 的 FFmpeg SO 库，APK 体积可控制在 **15–20 MB** 内；断电/强杀最多丢 2 秒缓冲 |
| 前台服务与后台任务 | `RecordingForegroundService`（`foregroundServiceType="microphone"`，按需追加 `mediaProjection`）+ **WorkManager**（转写/AI 总结/失败指数退避重试） | 严格遵循 Android 14/15 FGS 规范：由用户点击前台启动（不从 `BOOT_COMPLETED` 启动），长转写交给 WorkManager 避开 `mediaProcessing` 6 小时配额坑 |
| 本地持久化 | **Room (SQLite)** + **FTS4/FTS5 全文索引** + 文件系统（`<stem>_summary.md` / `<stem>_companion.json` / `<stem>_overview.png`） | 100% 本地优先，离线可读可搜；导出文件格式与 Windows/Mac 完全兼容 |
| 网络与认证 | **OkHttp 4**（HTTP/2 + WebSocket 实时字幕）+ **Kotlinx Serialization** + **MSAL Android** + **Android Keystore** | 轻量、无 Python 运行时开销；同一套 HTTP/WebSocket 协议直连 Azure Speech / Foundry / 网关 |
| 拍照与看图 | **CameraX** + 内存缩放 JPEG（最长边 1280px，质量 75） | 录音期间拍照不抢占音频焦点 |

### 5.2 跨端共享数据协议（与 `packages/contracts` 对齐）
Android 端直接产出与桌面端同构的文件集合，做到「手机录、电脑看」或「电脑录、手机看」无缝互通：
- `<stem>_meta.json`（v2 元数据：title、appName、startedAt、stoppedAt、highlights 时间戳列表）
- `<stem>.m4a`（16 kHz 语音优化音频；超过 80 分钟按 80 min + 180s 重叠切段并做跨段说话人对齐）
- `<stem>_companion.json`（`aimeetings-companion/1` schema：topic、brief、keywords、chapters、decisions、todos、points、speakers、screenNotes）
- `<stem>_summary.md`（标准 Markdown 纪要，含 YAML frontmatter `generated_by: TapeMeet`）
- `<stem>_overview.png`（一图流长图，Canvas 离线导出）

### 5.3 Android 14 / 15 关键工程约束与规避方案
1. **前台服务声明**：`AndroidManifest.xml` 声明 `FOREGROUND_SERVICE` + `FOREGROUND_SERVICE_MICROPHONE`（以及可选内录用的 `FOREGROUND_SERVICE_MEDIA_PROJECTION`）；仅在用户显式点击「开始录音」时调用 `startForeground()`。
2. **Android 14+ 单次 `MediaProjection` 令牌**：每次开启系统内录必须重新走 `createScreenCaptureIntent()` 授权，先启动 `mediaProjection` FGS 再调 `getMediaProjection()`；若目标 App 拒绝内录或处于 VoIP 通话，自动平滑降级为麦克风录制并在顶部明确提示，不静默录出静音文件。
3. **国产 ROM 后台保活（小米/华为/vivo/OPPO）**：首次录音后引导一次「忽略电池优化（`REQUEST_IGNORE_BATTERY_OPTIMIZATIONS`）」，并在设置页提供厂商保活指引；同时每 5 秒 flush 音频段到磁盘，即便被系统强杀也能在下次打开时通过崩溃恢复拼出完整录音。
4. **隐私与安全**：`FLAG_SECURE` 可选开关；API Key 与 MSAL token 仅存 Keystore；公开版仓库源码零硬编码 tenant/clientId（由用户在设置或自定义 `auth_config` 注入，或提供公开多租户客户端配置指引）。

---

## 6. 分阶段落地路线图（建议）

| 阶段 | 交付内容 | 验证标准 |
|---|---|---|
| **Phase 1：录音 + 连接 + 会后闭环 MVP（2–3 周）** | Jetpack Compose 骨架 + TapeMeet 紫色主题 + 稳定后台麦克风录音（崩溃恢复）+ MSAL Entra ID / 网关 Key 连接页（4 桶发现）+ `MAI-Transcribe-2.5` 转写 + AI 纪要/一图流详情页 + 导入外部音频 | 1 小时连续锁屏录音 0 断录；真实 Azure AAD 跑通转写→总结→一图流 PNG 导出；Room FTS 搜索可用 |
| **Phase 2：会中实时能力（2 周）** | Azure Speech Universal v2 WebSocket 实时字幕 + 实时翻译 + 录音中「标重点」与 CameraX「拍白板/PPT」视觉理解 + 桌面微件 / 快捷磁贴 1 秒开录 | 弱网断连自动重连；拍 PPT 10 秒内出识图摘要并融合进会中画板 |
| **Phase 3：跨端协同与高级能力（2 周）** | 局域网/扫码配对桌面版（一键导入网关配置 + 录音推送至桌面 `intake/mobile`）+ 80 分钟超长录音跨段说话人对齐 + 可选 `AudioPlaybackCapture` 媒体内录 + 会议追问「问 AI」 | 手机录完自动出现在 TapeMeet Windows/Mac 的「最近会议」中 |
