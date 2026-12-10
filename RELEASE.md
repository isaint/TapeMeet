# TapeMeet 发布标准与校验指南

本文档定义了 TapeMeet 公开版（macOS + Windows，及后续 Android）的标准构建、自检、签名、校验与发布流程。

## 1. 版本号单一事实源

- 根目录 `VERSION`：记录当前发布版本号（例如 `2.57.0`）。
- macOS `apps/recorder/Resources/Info.plist`：`CFBundleShortVersionString` 与 `VERSION` 对齐，`CFBundleVersion` 单调递增。
- Windows `apps/windows/scripts/build_installer.ps1`：自动读取根目录 `VERSION`。
- Android（规划中）：`apps/android/app/build.gradle.kts` 从根目录 `VERSION` 读取 `versionName`。

## 2. 发布前自动检查清单

### 2.1 单元测试
```bash
# macOS (Swift)
cd apps/recorder && swift test

# Python 运行时（Azure CLI AAD 发现 + 4 桶分类 + Control API）
cd packages/transcription-runtime && python3 -m unittest discover -s tests

# Windows (.NET 9)
dotnet test apps/windows/src/AIMeetings.Win.sln -c Release
```

### 2.2 隐私与零泄漏扫描
`apps/recorder/package.sh` 在生成 `.dmg` 前自动执行：
- 检查二进制与资源包中是否包含本机钥匙串里的任何 Key 片段（`tapemeet.recorder.gateway` / 历史服务名）。
- 检查二进制中是否残留未剥离的私域模块字符串（`voice_live` 等，可通过 `AIME_LEAK_PATTERNS` 扩展）。
- 检查 `Info.plist` 权限说明是否最小化（不包含蓝牙 / 本地网络等未使用的权限声明）。
- 验证代码签名完整性（`codesign --verify --strict`）。

## 3. macOS 打包与公证

### 本地测试 / 自签名分发
```bash
cd apps/recorder
./package.sh
# 产物：
#   apps/recorder/dist/TapeMeet-<版本>.dmg
#   apps/recorder/dist/TapeMeet-<版本>.dmg.sha256
```

### Developer ID 正式签名与 Apple Notarization 公证
```bash
cd apps/recorder
DEVELOPER_ID="Developer ID Application: Your Name (TEAMID)" \
NOTARY_PROFILE="your-notary-profile" \
./package.sh
```

验证校验和：
```bash
cd apps/recorder/dist
shasum -a 256 -c TapeMeet-<版本>.dmg.sha256
```

## 4. Windows 打包

详见 [BUILD-WINDOWS.md](BUILD-WINDOWS.md)：
```powershell
powershell -ExecutionPolicy Bypass -File apps\windows\scripts\build_installer.ps1
```

## 5. 数据目录与隔离说明

- macOS 正式版：`com.tapemeet.app`，录音与总结默认保存在 `~/Documents/TapeMeet`，Keychain 服务名 `tapemeet.recorder.gateway`。
- macOS 开发版：`com.tapemeet.app.dev`，录音保存在 `~/Documents/TapeMeet-dev`，默认关闭自动录音、不注册登录项。
- Windows 版：录音在 `%LOCALAPPDATA%\AIMeetings\recordings`，Markdown 总结默认在 `%USERPROFILE%\Documents\TapeMeet`，Key 存入 Windows 凭据管理器。
