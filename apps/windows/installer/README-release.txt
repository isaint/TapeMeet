TapeMeet {VERSION} for Windows (x64)
==================================

本目录按用途分类，选一个即可：

1. Windows-x64-Installer\TapeMeet-Setup-{VERSION}-x64.exe   （推荐）
   标准安装版。默认装到当前用户（%LOCALAPPDATA%\Programs），不需要管理员；
   安装向导里可改为「为所有用户安装」。带开始菜单、开机自启（可选）、卸载入口。
   从旧版 AIMeet / AIMeetings 升级时直接覆盖安装：设置、录音、凭据管理器里的 Key 都会保留。

2. Windows-x64-Portable\TapeMeet-{VERSION}-x64-Portable.zip
   免安装便携版。解压到任意有写权限的目录，运行 TapeMeet\app\TapeMeet.exe。
   不写开始菜单、不注册卸载项；设置与录音同样保存在 %LOCALAPPDATA%\AIMeetings。
   适合试用或不能运行安装程序的电脑。不要和安装版同时运行。

两种包内容相同：TapeMeet 应用 + 内嵌 Python 3.12 转写引擎 + LGPL FFmpeg。
系统要求：Windows 10 1809 / Windows 11，x64。

首次使用：主窗口 →「连接 Azure / 网关」
  - Azure CLI（推荐，免 Key）：先 winget install Microsoft.AzureCLI，再点「一键连接 Azure」；
  - 或 API 网关：填网关地址和 Key，点「测试连接并加载模型」。

校验：SHA256SUMS.txt 列出了每个文件的 SHA-256，可用
  Get-FileHash <文件> -Algorithm SHA256
核对。
