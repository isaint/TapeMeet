# 在 Windows 上编译 TapeMeet（公开版）

## 1. 准备环境（Windows 10/11 x64）

| 需要 | 版本 | 说明 |
|---|---|---|
| .NET SDK | 9.x | https://dotnet.microsoft.com/download/dotnet/9.0 （装 SDK，不是 Runtime） |
| Python | 3.12（加进 PATH） | 编译时跑 runtime 测试、下载依赖 wheel 用；装好的程序自带嵌入式 Python，用户机器不用装 |
| Inno Setup | 6.x | https://jrsoftware.org/isdl.php ，用来生成安装包 exe |
| 网络 | — | 第一次编译会下载 Python 3.12.8 嵌入版、pip、FFmpeg（LGPL，校验过 SHA-256），之后缓存在 `apps\windows\build\vendor` |

不需要 git：脚本发现没有 `.git` 时，会直接复制 `packages\transcription-runtime` 文件夹（跳过 `__pycache__`）。

## 2. 一条命令出安装包

在解压后的源码根目录打开 PowerShell：

```powershell
powershell -ExecutionPolicy Bypass -File apps\windows\scripts\build_installer.ps1
```

输出按用途分类（版本号来自根目录 `VERSION`）：

```
apps\windows\dist\TapeMeet-<版本>\
  Windows-x64-Installer\TapeMeet-Setup-<版本>-x64.exe     标准安装版（推荐）
  Windows-x64-Portable\TapeMeet-<版本>-x64-Portable.zip    免安装便携版
  SHA256SUMS.txt
  README.txt                                             选哪个包的说明
```

只重新分类 / 打便携包（已有 `build\` 和安装包时）：`powershell -ExecutionPolicy Bypass -File apps\windows\scripts\package_release.ps1`。

常用参数：

- `-SkipTests`：跳过 `dotnet test` 和 Python 单测（第一次建议别跳）。
- `-SkipInstaller`：只发布程序、不跑 Inno Setup（调试用）。
- `-RefreshPython` / `-RefreshFFmpeg`：强制重新下载这两个依赖。

只想先编译看看：

```powershell
dotnet build apps\windows\src\AIMeetings.Win.sln -c Release
dotnet test  apps\windows\src\AIMeetings.Win.sln -c Release
cd packages\transcription-runtime; python -m unittest discover -s tests
```

## 3. 装好后第一次配置：连接 Azure 或网关

安装完成后会自动打开 **TapeMeet 主窗口**（关闭主窗口会收进右下角系统托盘，单击托盘图标或再次运行即可唤出）。

点左侧 **连接 Azure / 网关**（或顶部引导条的 **立即配置**），和 Mac 版「设置 → 连接」是同一套逻辑：

### 方式 A：Azure CLI（Entra ID，免 API Key，推荐）

1. 没装 Azure CLI 先装：`winget install Microsoft.AzureCLI`。
2. 点 **一键连接 Azure**：没登录会自动打开浏览器 `az login`；登录后校验能签发 Cognitive Services 令牌。
3. 在 **订阅** 下拉框选订阅（切换即 `az account set`），程序通过 ARM 只读接口（api-version 2024-10-01）列出订阅下的 Cognitive Services / AI Foundry / OpenAI / Speech 资源与模型部署，并归类：
   - **实时字幕**：Azure Speech 资源（Universal v2 WebSocket，自动带上资源区域）
   - **会后转写**：Azure Speech Fast Transcription（说话人分离），或 `gpt-4o-transcribe-diarize` 等部署（走 Azure OpenAI）
   - **AI 文本**（总结 / 问 AI / 会中画板 / 看屏幕）：Claude 自动走 `<资源>/anthropic/v1/messages`，GPT / DeepSeek 等走 `<资源>/openai/v1/chat/completions`；标注「可看屏幕」的模型支持看图
4. 推荐项已自动选中，点 **应用并测试**：一次写入配置（全部 `auth_mode: aad`），并立即测试当前启用的服务。

所需 RBAC：订阅或资源组 `Reader`（列资源）+ 资源上的 `Cognitive Services User`（或 `Cognitive Services OpenAI User` / `Cognitive Services Speech User`）。Windows 上会自动找到 `az.cmd`，不需要写完整路径。

### 方式 B：API 网关（Key）

1. 切到 **API 网关（Key）**，填网关地址（例如 `https://your-gateway.example.com`）和 Key。
2. 点 **测试连接并加载模型**：读取 `GET /v1/models`，按同样规则归类（`mai-transcribe-2.5` → 会后转写走 `/v1/audio/fast-transcriptions`；`whisper` / `*-transcribe-diarize` → `/v1/audio/transcriptions`；Claude → `/v1/messages`；其余文本模型 → `/v1/chat/completions`）。
3. 点 **应用并测试**：Key 写入 Windows 凭据管理器中每个用到网关的服务，不落在配置文件里。

逐个服务查看或手改地址、模型、认证方式，在 **设置 → 服务详情（高级）**。

转写走网关的 `POST /v1/audio/fast-transcriptions`（Azure Fast Transcription 格式：`model` + `definition` + `audio`，`Authorization: Bearer <Key>`）。只要配置里填了 `model`，runtime 就按网关方式发请求：用 Bearer、不发 `maxSpeakers`（网关会拒）。不填 `model`，就按原来的方式直连 Azure Speech。

语言：模板默认是 `locales: ["zh-CN"]`。中英混说也能识别。**不要同时填两个 locale**，网关会返回 503，直连 Azure 会返回空结果。

## 4. 会议文件存在哪

- 录音：`%LOCALAPPDATA%\AIMeetings\recordings`
- 转写稿 / 总结（markdown）：`文档\TapeMeet`（`%USERPROFILE%\Documents\TapeMeet`；从旧版升级、已有 `文档\AIMeet` 或 `文档\AIME` 时继续用它），可以在设置里改。用不用 Obsidian 都行，就是普通 md 文件夹。

## 5. 和 Mac 公开版的差别

Windows 版是另一套代码（`apps/windows`），目前**有**：

- 自动发现 Teams / Zoom / 飞书 / 钉钉 / 腾讯会议等会议
- 录系统声音 + 麦克风
- 会后转写，带说话人分离（Speaker 1/2…）
- 可选 AI 总结
- 本地 markdown
- 本地会议总结 `<录音名>_summary.md`（输出文件夹，默认 `文档\TapeMeet`）：一图流 → 谁说了多少 → AI 总结 / 待办 / 章节 → 全文；说话人记作「说话人1/2…」，能从麦克风那一路分辨出来的记作「我」
- 会后 AI 画板：开了 AI 总结（`ai_draft`）就会在会后生成 `<录音名>_companion.json` 和一图流 `<录音名>_overview.png`（嵌进 summary.md）；托盘「打开最近会议画板」可以看 画板 / 时间线 / 脑图 三种视图，并导出 PNG
- 会中 AI 画板（设置里打开，默认关）：每隔几分钟把最近的录音发到转写网关，增量更新画板。额外费用约等于再转写一遍（每小时约 15 次文字模型调用）
- 看屏幕（设置里打开，默认关，要先开会中画板）：定时截取会议窗口，只在内存里，不存盘，发给视觉模型，结果记进画板。需要 `ai_draft` 的模型能看图
- 超长会议跨段说话人对齐：超过网关上限（2 小时）的录音切成最长 80 分钟、相邻重叠 180 秒的段，按重叠部分里谁和谁同时在说把说话人对上，和 Mac 版做法一样

**还没有**（只有 Mac 版有）：

- 会中联网搜索
- 会中画板里的「我」（会中只区分说话人1/2…，「我」在会后总结里才区分）

实时字幕（`realtime_captions`）在 Windows 上走 Azure Speech 的令牌接口：用「连接」里的 Azure CLI 方式选一个 Speech 资源即可（自动写入区域）；只用网关 Key 时连不上，模板里默认关闭。

内部标识（数据目录 `%LOCALAPPDATA%\AIMeetings`、凭据管理器里的 `aimeetings-*`、开机自启项名）保留旧名，保证从 AIMeet / AIMeetings 升级到 TapeMeet 时设置、录音和 Key 不丢。
