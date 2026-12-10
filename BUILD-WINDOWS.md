# 在 Windows 上编译 TapeMeet（公开版）

## 1. 准备环境（Windows 10/11 x64）

| 需要 | 版本 | 说明 |
|---|---|---|
| .NET SDK | 9.x | https://dotnet.microsoft.com/download/dotnet/9.0 （装 SDK，不是 Runtime） |
| Python | 3.12（加进 PATH） | 编译时跑 runtime 测试、下载依赖 wheel 用；装好的程序自带嵌入式 Python，用户机器不用装 |
| Inno Setup | 6.x | https://jrsoftware.org/isdl.php ，用来生成安装包 exe |
| Azure CLI（可选） | 最新版 | 若使用 **Azure CLI (Entra ID / AAD)** 免密钥模式，请安装 `az` 并执行 `az login` |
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

## 3. 装好后第一次配置（与 macOS 一致的双模式）

打开系统托盘图标 → **Settings...** → **Connection & AI**：

### 方式一：Azure CLI（Entra ID / AAD，免 API Key）

1. 在终端运行 `az login`。
2. 切到 **Azure CLI (Entra ID / AAD)** 子页，点击 **Check az CLI**，选择目标订阅。
3. 点击 **Discover Resources**，Windows 端内置的 Python 运行时会通过 ARM 只读接口并行列出该订阅下的资源与模型部署，并归类为 4 个能力桶：
   - **Live Speech Streaming**
   - **Fast Transcription (Diarization)**
   - **AI Text & Reasoning**
   - **AI Vision**
4. 为需要的桶选定部署后点击 **Apply Azure Roles**，运行时配置立即热更新生效。

### 方式二：API Gateway（Key）

1. 切到 **API Gateway (Key)** 子页，填写网关根地址（例如 `https://your-gateway.example.com`）和 API Key（仅存进 Windows 凭据管理器，不落入明文配置）。
2. 点击 **Test & Load Models**，自动从 `/v1/models` 归类 4 桶模型。
3. 选择对应模型并点击 **Apply Gateway Roles**。

### 高级模式：Advanced Providers

如需对 `azure_speech`、`ai_draft` 等单个 Provider 精细调整 Endpoint、API Path 或单独测试连接，可切到 **Advanced Providers** 子页。

语言：模板默认是 `locales: ["zh-CN"]`。中英混说也能识别。**不要同时填两个 locale**，网关会返回 503，直连 Azure 会返回空结果。

## 4. 会议文件存在哪

- 录音：`%LOCALAPPDATA%\AIMeetings\recordings`
- 转写稿 / 总结（markdown）：`文档\TapeMeet`（`%USERPROFILE%\Documents\TapeMeet`），可以在设置里改。用不用 Obsidian 都行，就是普通 md 文件夹。

## 5. 和 Mac 公开版的差别

Windows 版是另一套代码（`apps/windows`），目前已对齐：

- 自动发现 Teams / Zoom / 飞书 / 钉钉 / 腾讯会议等会议
- 录系统声音 + 麦克风
- **Azure CLI (Entra ID / AAD) & API Gateway 4 桶资源发现与一键绑定**
- 会后转写，带说话人分离（Speaker 1/2…）
- 可选 AI 总结与本地 markdown

**仅 Mac 版独有**：

- 会中 AI 画板 / 会议助手
- 看屏幕（多模态视觉分页归档）
- 会中联网搜索
- 超长会议跨段说话人对齐（2 小时以内整段上传，说话人一致；超过 2 小时会切段，各段的说话人编号各自独立）
