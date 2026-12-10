# 在 Windows 上编译 AIME（公开版）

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

输出：`apps\windows\dist\AIMeetings-Setup-<版本>-x64.exe`（版本号来自根目录 `VERSION`）。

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

## 3. 装好后第一次配置（用你自己的网关 Key）

托盘图标 → 设置 → **AI & Keys**：

1. 选中 `azure_speech`（会后转写，带说话人分离）：
   - Endpoint：你的网关根地址，例如 `https://your-gateway.example.com`
   - Model：`mai-transcribe-2.5`
   - Authentication：`API key`
   - **Save**，再点 **Set key…** 填 Key（存进 Windows 凭据管理器，不落在配置文件里），最后点 **Test connection**。
2. 想要 AI 会议总结：选中 `ai_draft`，Endpoint 填 `https://your-gateway.example.com/v1/chat/completions`，Model 选 `gpt-5.6` 或 `claude-sonnet-5`，同样 Set key。

转写走网关的 `POST /v1/audio/fast-transcriptions`（Azure Fast Transcription 格式：`model` + `definition` + `audio`，`Authorization: Bearer <Key>`）。只要配置里填了 `model`，runtime 就按网关方式发请求：用 Bearer、不发 `maxSpeakers`（网关会拒）。不填 `model`，就按原来的方式直连 Azure Speech。

如果直连你自己的 Azure Speech 资源，Endpoint 填 `https://<资源名>.cognitiveservices.azure.com`，Model 留空，api_path 改回 `/speechtotext/transcriptions:transcribe`。

语言：模板默认是 `locales: ["zh-CN"]`。中英混说也能识别。**不要同时填两个 locale**，网关会返回 503，直连 Azure 会返回空结果。

## 4. 会议文件存在哪

- 录音：`%LOCALAPPDATA%\AIMeetings\recordings`
- 转写稿 / 总结（markdown）：`文档\AIME`（`%USERPROFILE%\Documents\AIME`），可以在设置里改。用不用 Obsidian 都行，就是普通 md 文件夹。

## 5. 和 Mac 公开版的差别

Windows 版是另一套代码（`apps/windows`），目前**有**：

- 自动发现 Teams / Zoom / 飞书 / 钉钉 / 腾讯会议等会议
- 录系统声音 + 麦克风
- 会后转写，带说话人分离（Speaker 1/2…）
- 可选 AI 总结
- 本地 markdown

**还没有**（只有 Mac 版有）：

- 会中 AI 画板 / 会议助手
- 看屏幕
- 会中联网搜索
- 超长会议跨段说话人对齐（2 小时以内整段上传，说话人一致；超过 2 小时会切段，各段的说话人编号各自独立）

实时字幕（`realtime_captions`）在 Windows 上走 Azure Speech 的令牌接口，用网关 Key 连不上，模板里默认关闭。
