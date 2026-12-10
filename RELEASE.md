# TapeMeet 发布标准与三端 Release 流水线指南

本文档定义 TapeMeet 公开版（**macOS + Windows + Android**）的统一版本号规范、质量门禁、签名公证与 GitHub Releases 自动化发版流程。

---

## 1. 单一版本号源与跨端同步规则

仓库根目录 [`VERSION`](VERSION) 是唯一事实源，采用纯 SemVer 格式 `MAJOR.MINOR.PATCH`（当前：`3.0.0`）。

所有端自动推导展示版本与单调递增构建号（公式：`MAJOR * 10000 + MINOR * 100 + PATCH`，例如 `3.0.0` → `30000`）：

| 端 | 消费方式 | 校验方式 |
|---|---|---|
| **macOS** | `apps/recorder/package.sh` 在签名之前读取 `../../VERSION`，自动写入 `CFBundleShortVersionString` 与 `CFBundleVersion`；`Resources/Info.plist` 与 `VERSION` 保持同步 | `scripts/check_release_consistency.py` |
| **Windows** | `apps/windows/src/Directory.Build.props` 与 `apps/windows/scripts/build_installer.ps1` 直接读取根 `VERSION` | `scripts/check_release_consistency.py` |
| **Android** | `apps/android/app/build.gradle.kts` 直接读取 `../../VERSION`，动态计算 `versionCode = major * 10000 + minor * 100 + patch` | `scripts/check_release_consistency.py` |
| **设计 Token** | `packages/contracts/design-tokens-v1.json` 的 `version` 与 `VERSION` 对齐，且三端色值自动受检 | `scripts/check_release_consistency.py` |

### 版本号演进策略
- `MAJOR`：破坏性数据协议变更或跨端大版本重构（如 `3.0.0` 统一三端架构）。
- `MINOR`：向后兼容的新功能（如 `3.1.0` 本地声纹 sidecar、Android Phase 2 实时字幕与 MSAL）。
- `PATCH`：缺陷修复、依赖安全更新与体验打磨（如 `3.0.1`）。
- 预发布标签：`v3.1.0-beta.1` / `v3.1.0-rc.1`（`VERSION` 填 `3.1.0`，`release.yml` 自动将含 `-` 的 Tag 标记为 GitHub **Pre-release**）。

---

## 2. 发布前自动检查清单（5 任务 CI）

每次提交与 PR 都会触发 `.github/workflows/ci.yml` 的 5 个并行门禁：

1. **Privacy, Version & Design Token Scan**：
   ```bash
   python3 apps/windows/scripts/scan_public_source.py . --check-head-email
   python3 scripts/check_release_consistency.py
   ```
2. **Shared Contracts & Transcription Runtime (Python)**：88+ JSON Schema 契约测试 + Azure 发现一致性测试。
3. **macOS App & RecorderCore (Swift)**：`swift test` + `swift build --product SantRecorder`（`macos-15`）。
4. **Windows App & Capture Libraries (.NET 9)**：`dotnet build -c Release` + 4 个测试工程全跑（含 FFmpeg 音频测试）。
5. **Android App & Core Tests (Kotlin / Gradle)**：`./gradlew testDebugUnitTest assembleDebug --rerun-tasks --no-daemon`（强制校验 XML 测试报告数 > 0，防止 Gradle 缓存假绿）。

---

## 3. 自动化三端发版流程（`.github/workflows/release.yml`）

### 方式一：推送版本标签自动发布（推荐）
1. 更新根 `VERSION`、`apps/recorder/Resources/Info.plist`、`packages/contracts/design-tokens-v1.json` 与 `CHANGELOG.md`。
2. 本地运行校验：
   ```bash
   python3 apps/windows/scripts/scan_public_source.py . --check-head-email
   python3 scripts/check_release_consistency.py
   ```
3. 合并到 `main` 且 CI 5/5 全绿后打标签并推送：
   ```bash
   git tag -a v3.0.0 -m "TapeMeet v3.0.0"
   git push origin v3.0.0
   ```
4. GitHub Actions `release.yml` 自动并行构建并发布统一 GitHub Release，附件清单：
   - `TapeMeet-<version>-macOS-arm64.dmg`
   - `TapeMeet-Setup-<version>-x64.exe`
   - `TapeMeet-<version>-x64-Portable.zip`
   - `TapeMeet-<version>-android-preview.apk`（配置正式签名 keystore 后升级为正式签名 release APK）
   - `SHA256SUMS.txt`（覆盖全部 4 个安装包）

### 方式二：手动预演（Draft Release）
在 GitHub Actions 页面运行 **TapeMeet Release → Run workflow**（默认 `draft: true`），可在不公开展示的前提下完整验证三端构建与校验和。

---

## 4. 本地手动打包与签名

### macOS 本地打包 / Developer ID 公证
```bash
cd apps/recorder
./package.sh
# 产物：dist/TapeMeet-3.0.0.dmg + dist/TapeMeet-3.0.0.dmg.sha256

# 正式 Developer ID 签名与 Apple 公证：
DEVELOPER_ID="Developer ID Application: Your Name (TEAMID)" \
NOTARY_PROFILE="your-notary-profile" \
./package.sh
```

### Windows 本地打包
详见 [BUILD-WINDOWS.md](BUILD-WINDOWS.md)：
```powershell
powershell -ExecutionPolicy Bypass -File apps\windows\scripts\build_installer.ps1
```

### Android 本地打包
```bash
cd apps/android
./gradlew testDebugUnitTest assembleDebug
```

---

## 5. 数据目录与旧版兼容保证

- **macOS 正式版**：`com.tapemeet.app`，录音与总结默认 `~/Documents/TapeMeet`，Keychain 服务名 `tapemeet.recorder.gateway`（自动兼容旧版配置迁移）。
- **macOS 开发版**：`com.tapemeet.app.dev`，录音保存在 `~/Documents/TapeMeet-dev`，默认关闭自动录音与登录项。
- **Windows 版**：安装包保留旧版 Inno Setup `AppId`、`%LOCALAPPDATA%\AIMeetings` 内部目录与凭据兼容查找，全新安装默认输出至 `%USERPROFILE%\Documents\TapeMeet`。
- **Android 版**：`com.tapemeet.app`，`allowBackup="false"`、`usesCleartextTraffic="false"`，凭据加密存储于 Android Keystore。
