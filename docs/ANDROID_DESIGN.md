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

---

## 7. v3.1 个人工作流升级设计：速记 + 长录音 + 系统录音自动提取 + OneDrive 同步 + 日程管理

结合 2026 移动端标杆产品（**Voicenotes / AudioPen / Plaud / Granola / 飞书妙记 / 通义听悟**）与硬件形态实践验证（**S1 端侧能力沉淀**），TapeMeet Android 从「单纯会议录音工具」升级为**全天候个人语音与日程工作台**，围绕 **4 Tab + 双态录控** 构建清晰低负担的信息架构：

```
[ 会议 ]   [ 速记 ]   ( ● 录音 / 速记 )   [ 日程 ]   [ 连接与同步 ]
```

### 7.1 速记（Quick Note）与长录音双模式分离
行业痛点：传统会议 App 启动重、不适合 10 秒灵感/待办；纯备忘录 App 扛不住 2 小时会议。
- **速记模式（5 秒～5 分钟，参考 Voicenotes + AudioPen + S1 `NoteEndpointer`/`NoteCleaner`/`NoteTidier`）**：
  - **一键速记**：点击即录、说完静默 3 秒自动结束（或手动提前停止；< 0.3s 咳嗽/误触自动丢弃；最长 5 分钟）。
  - **两阶段整理（离线可用 + 联网精修）**：
    1. 本地零延迟 `NoteCleaner` 去除口语语气词（嗯/呃/那个/就是说/结巴重复，保留数字与「研究研究」等叠词）。
    2. 联网调用 AI 生成结构化 JSON：`title`（≤16 字）、`text`（保留全部事实/人名/日期的干净书面语）、`kind`（`笔记` / `待办` / `想法`）、`due`（`yyyy-MM-dd`）、`time`（`HH:mm`）、`tags`（优先复用已有标签）、`summary`（超过 120 字附 1–3 条要点）。
  - **待办自动联动日程**：若速记识别出 `kind == TODO` 且包含日期/时间，自动汇入「日程 → 待办」并可一键建本机闹钟提醒。
- **长录音模式（10 分钟～4 小时，会议 / 讲座 / 客户拜访）**：
  - 独立前台服务 `RecordingForegroundService`（16 kHz AAC-LC `.m4a`，带 `WAKE_LOCK`、通知栏常驻计时与暂停/标重点/停止）。
  - 会中支持一键标重点、长按确认停录防误触；会后走 `MeetingProcessWorker` 自动转写 → 说话人占比 → 一图流 / 时间线 / 逐字稿 + 自动产出 `.md` / `.srt` / `.vtt`。

### 7.2 手机自带录音自动文件夹监听与提取转录
国产手机与原生 Android 的系统录音机、通话录音路径碎片化严重，必须兼顾**合规零敏感权限**与**厂商真实路径**：
1. **双通道自动发现**：
   - **SAF 持久化目录授权（主力，Android 10–15 全兼容）**：用户通过系统目录选择器（`ACTION_OPEN_DOCUMENT_TREE` + `takePersistableUriPermission`）选定本机录音文件夹（支持同时绑定多个目录，如「通话录音」+「系统录音机」+「录音笔导出目录」）。
   - **MediaStore 公开目录预设向导**：内置主流厂商路径提示卡（vivo `Recordings/Record/Call` & `vivo/Recorder`、小米 `MIUI/sound_recorder/call_rec`、华为/荣耀 `Sounds/CallRecord`、OPPO/一加 `Recordings` / `Record/Call`、三星 `Recordings/Call`、原生 Android `Recordings/`），对 Android 11+ 受限私有目录（如新版 HyperOS `Android/data/com.android.soundrecorder/files`、HarmonyOS 5+）诚实提示用户用系统「分享 → TapeMeet」一键导入，不诱导无意义权限。
2. **三层防重复与稳态防截断（借鉴 S1 `ImportLedger` + `RecorderLocations`）**：
   - 扫描过滤音频后缀（`m4a/mp3/wav/aac/amr/ogg/flac/3gp`）与最小体积/稳定修改时间（跳过正在写入中的文件，修改时间距当前 < 10 秒暂缓）。
   - **廉价前置去重**：先按 `saf:<uri>:<size>:<lastModified>` 查持久化 `ImportLedger`，避免周期扫描重复拷贝大文件；入库后再写 `sha256:<hash>` 内容指纹永久去重。
   - **文件名语义解析**：自动从厂商常见文件名（如 `13800138000_20261212103000.m4a`、`2026-12-12 10-30-00.m4a`）提取真实录音开始时间（而非文件关闭时间）与通话标识，用于准确匹配同期日程标题。
3. **周期后台任务**：`WorkManager` 周期扫描（可配 15/30/60 分钟或手动一键扫描），可选仅 Wi-Fi / 仅充电时自动触发云端转写。

### 7.3 OneDrive 绑定与可配置同步规则
面向公开版用户的通用云端互通方案，**严格遵循最小权限与不硬编码私密信息**：
1. **零 Azure 资源门槛的个人 Microsoft 账号绑定（OAuth 2.0 Device Code Flow）**：
   - 沿用 Microsoft Graph 公共客户端 Device Code 授权（默认只申请 `Files.ReadWrite.AppFolder offline_access`，可选按需扩展到指定文件夹），用户点击「绑定 OneDrive」获得短码 → 手机浏览器打开 `https://microsoft.com/devicelogin` 输入短码即可完成授权；Refresh Token 仅加密存入 **Android Keystore**，Access Token 仅驻内存自动轮换。
   - 支持用户自定义 Client ID（面向企业 Entra ID / 自建应用注册场景）。
2. **Microsoft Graph 分片断点续传**：
   - 小文件（`< 4 MB`，如 `_summary.md`、`_companion.json`、`.srt`、`.vtt`、速记 JSON）走 `PUT /me/drive/special/approot:/<path>:/content` 直传；
   - 大音频（`≥ 4 MB`）自动走 `createUploadSession` 5 MiB 分片断点续传（严格剥离分片 PUT 上的 `Authorization` 头，遵循 Graph 安全规范）。
3. **可配置同步规则（Sync Rules）**：
   - **同步范围**：独立开关控制「会议纪要与画板（Markdown + JSON）」「字幕文件（SRT/VTT）」「速记笔记（Markdown）」「原始音频（M4A，默认仅 Wi-Fi）」。
   - **网络与电量条件**：仅 Wi-Fi（默认开启）/ 允许移动网络；仅充电时上传大音频；同步周期（手动 / 每 30 分钟 / 录音完成后即时）。
   - **冲突与目录布局**：远端统一落盘 `TapeMeet/meetings/<stem>/` 与 `TapeMeet/quick-notes/YYYY-MM/`，按 `lastModified` / 内容哈希增量跳过已同步文件，与 Windows/macOS 桌面端目录命名 100% 互通。

### 7.4 日程管理与会前/会后闭环
结合 **Granola 会前上下文 + S1 日程工作台** 理念，让录音不再是孤岛：
- **双源日程聚合**：
  1. **系统日历只读同步**（可选授权 `READ_CALENDAR` 读取 Android `CalendarContract.Instances`，自动聚合手机上的 Outlook / Google / 飞书 / 本地日历）。
  2. **本机日程与自定义提醒**（零权限离线可用，支持语音速记自动提取待办截止时间、一键添加提醒、勾选完成）。
- **今天 / 明天 / 7 天视图 + 空档计算 + 下一场倒计时**：
  - 顶部突出「下一场会议」倒计时卡片，带**「一键带标题开录」**按钮（自动把日程标题带入新录音，不再出现一堆「现场会议 12-12 10:00」）。
  - 自动统计今日空闲时段，并把「会议待办 + 速记待办 + 本机提醒」汇总为统一待办清单，逾期自动置顶。
- **录音 ↔ 日程自动关联评分**：
  - 导入手机自带录音或手动录音后，按时间重叠度自动匹配同期日程（参考 S1 `AssociationScoring`，重叠度 ≥ 0.50 自动采用日程标题，否则保留原名待确认）。

### 7.5 面向智能手机的音质、可信度与恢复设计（区别于 S1 专用硬件）
智能手机（1–3 颗常规麦克风 + 系统音频 HAL）与 S1 8 麦阵列录音笔的硬件前提不同，本方案**只吸收 S1 经过实测验证、与硬件解耦的软件工程模式**，并结合 Plaud / Granola / Otter / 通义听悟的成熟手机端体验：
1. **手机端原声优先采集**：优先使用 Android `AudioSource.VOICE_RECOGNITION`（绕过厂商激进通话降噪/AGC，保留清晰语音供云端 `MAI-Transcribe-2.5` 识别；S1 与 Plaud 实测均证明把降噪音频送识别会使字错率上升 4–6%），设备不支持时自动回退 `AudioSource.MIC`。
2. **纪要原话核验与多模板（Plaud / Granola / S1 `MinutesEvidence`）**：
   - 内置 6 套数据化纪要模板（通用 / 客户沟通 / 团队例会 / 1:1 / 访谈面试 / 课堂分享），按标题自动推荐、录音页支持随时切换。
   - 会后先经确定性 `TranscriptHygiene` 清洗 Whisper/ASR 常见幻觉套话与重复循环；总结提示词强制「先摘原话 `quote` 再写待办，长文截断诚实告知模型」，会后零成本本地核验数字与原话锚点并在详情页展示「原话核验 %」徽章，同时为每条待办提供一键「× 不是待办」误报剔除。
3. **会中随手记一笔 + 详情页吸顶播放器点字回听（Granola / Otter / 飞书妙记）**：
   - 录音页除了「一键标重点（3 秒防误触去抖）」，还提供**「随手记一笔」**输入框，用户的只言片语带时间戳融入会后 AI 纪要。
   - 会议详情页顶部内置吸顶音频播放器（播放/暂停、进度条拖动、`1.0x / 1.25x / 1.5x / 2.0x` 倍速），点击逐字稿任意一句即可跳转回听原声。
4. **原子会话落盘与崩溃自动恢复（S1 `MeetingLog` + `RecordingRecovery` 手机化改造）**：
   - 开录、切换模板、每次打重点标记时，原子写入 `_active_session.json`；若录音中途被系统低内存强杀或意外崩溃，下次打开 App 自动检测并抢救完整音频（含双轨 WAV 原地 O(1) 修头）与已打标记，不丢会议。

### 7.6 手机端系统音频与微信 / 飞书语音捕获的三层真实方案
针对「抓系统声音（网课 / 线上会议 / 微信 / 飞书语音）」的需求，明确区分 Android OS 安全边界并给出完整闭环：
1. **第一层：Android 10–15 官方 `AudioPlaybackCapture` 双轨内录（已落地 `DualSourceAudioRecorder`）**
   - 首页顶部「内录+麦」按钮触发系统 `MediaProjection` 单次授权 → 严格遵循 Android 14+ 顺序（先启动 `microphone|mediaProjection` 前台服务，再调用 `getMediaProjection()`）→ 并行采集麦克风原声与系统音频（`USAGE_MEDIA` / `USAGE_GAME` / `USAGE_UNKNOWN`）实时软限幅混音并每 10 秒 `fsync` 落盘 WAV。
   - 若用户从快捷开关撤销令牌，自动无缝降级为麦克风继续录，绝不崩盘；若检测到「麦克风有声但系统音轨持续数字静音」，实时弹出温和提示卡片说明原因与对策。
2. **第二层：微信 / 飞书 / 蜂窝双向通话的最佳落地路径——厂商「应用通话录音」+ SAF 自动提取（已落地 `SafRecordingImporter`）**
   - **OS 硬限制（必须坦诚）**：Android 10+ 内核级禁止非系统应用通过 `AudioPlaybackCapture` 捕获 `USAGE_VOICE_COMMUNICATION`（电话、微信/飞书听筒语音），且应用可通过 `allowAudioPlaybackCapture="false"` 拒绝内录——任何无 Root 第三方 App 都无法绕过。
   - **真机零门槛解法**：vivo OriginOS（`Recordings/Record/App` + `Call`）、小米（`MIUI/sound_recorder/app_rec` + `call_rec`）、OPPO ColorOS（`Recordings/Call`）等主流国产系统自带**系统级「应用通话录音」**（拥有特权签名，能无损双端录制微信/飞书/Teams 语音）。在 TapeMeet「同步」页用 SAF 绑定该目录后，`FolderImportWorker` 自动去重提取、匹配日程标题并云端转写总结。
3. **第三层：通用手机免提兜底**
   - 在不支持系统应用通话录音的机型上（如 Pixel / 国际版三星），通话切免提时使用 `VOICE_RECOGNITION` 原声录制 + 云端说话人分离，同样可产出清晰双人纪要。



