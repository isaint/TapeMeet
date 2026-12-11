import AppKit
import AVFoundation
import CoreGraphics
import RecorderCore
import ServiceManagement
import SwiftUI

/// TapeMeet「设置…」窗口：连接 / 实时字幕 / 翻译 / 通用 / 关于。
/// 所有偏好存在本机 UserDefaults（API Key 仅存在系统钥匙串），改了立即生效。
@MainActor
final class SettingsModel: ObservableObject {
    @Published var tab: SettingsView.Tab = .connection
    @Published var captionEngine = UserDefaults.standard.string(forKey: "captionRealtimeBackend") ?? "mai"

    func setCaptionEngine(_ e: String) {
        captionEngine = e
        UserDefaults.standard.set(e, forKey: "captionRealtimeBackend")
        UserDefaults.standard.set(e == "speech" ? "azure" : e == "local" ? "local" : "realtime", forKey: "captionEngine")
    }
}

// MARK: 品牌色彩与共用组件

enum BrandPalette {
    static let primary = Color(red: 0.357, green: 0.239, blue: 0.722)    // #5B3DB8 (synced with Windows & Android)
    /// 自适应青绿强调色：浅色 #14B8A6（保证浅底对比度），深色 #2DD4BF（同步 Android/设计规范）。
    static let secondary = Color(nsColor: NSColor(name: nil) { appearance in
        let isDark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
        return isDark
            ? NSColor(red: 0.176, green: 0.831, blue: 0.749, alpha: 1.0) // #2DD4BF
            : NSColor(red: 0.078, green: 0.722, blue: 0.651, alpha: 1.0) // #14B8A6
    })
    static let deep = Color(red: 0.118, green: 0.067, blue: 0.271)       // #1E1145
    /// 自适应主色：浅色模式下用皇家紫 #5B3DB8，深色模式下提亮为柔和紫罗兰 #A78BFA 以保证 WCAG AA 对比度。
    static let adaptiveAccent = Color(nsColor: NSColor(name: nil) { appearance in
        let isDark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
        return isDark
            ? NSColor(red: 0.655, green: 0.545, blue: 0.980, alpha: 1.0) // #A78BFA
            : NSColor(red: 0.357, green: 0.239, blue: 0.722, alpha: 1.0) // #5B3DB8
    })
    /// 选中态 / 柔底填充色（浅色 #EEE9FC，深色 #7C5CFF @ 20%）。
    static let adaptiveSoftFill = Color(nsColor: NSColor(name: nil) { appearance in
        let isDark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
        return isDark
            ? NSColor(red: 0.486, green: 0.361, blue: 1.000, alpha: 0.20)
            : NSColor(red: 0.933, green: 0.914, blue: 0.988, alpha: 1.0)  // #EEE9FC
    })
    static let adaptiveSoftBorder = Color(nsColor: NSColor(name: nil) { appearance in
        let isDark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
        return isDark
            ? NSColor(red: 0.655, green: 0.545, blue: 0.980, alpha: 0.32)
            : NSColor(red: 0.357, green: 0.239, blue: 0.722, alpha: 0.24)
    })
    static let gradient = LinearGradient(
        colors: [primary, deep],
        startPoint: .topLeading,
        endPoint: .bottomTrailing
    )

    /// 定位应用资源文件：优先读取 `.app` Bundle；开发裸跑（`.build/debug/SantRecorder`）时向上查找 `Resources/` 目录。
    static func resourceURL(name: String, ext: String) -> URL? {
        if let u = Bundle.main.url(forResource: name, withExtension: ext) { return u }
        let fm = FileManager.default
        if let exec = Bundle.main.executableURL?.resolvingSymlinksInPath() {
            var dir = exec.deletingLastPathComponent()
            for _ in 0 ..< 6 {
                let candidate = dir.appendingPathComponent("Resources/\(name).\(ext)")
                if fm.fileExists(atPath: candidate.path) { return candidate }
                let parent = dir.deletingLastPathComponent()
                if parent.path == dir.path { break }
                dir = parent
            }
        }
        return nil
    }
}

/// TapeMeet 统一字号与排版阶梯（中英文混排清晰易读，避免 10pt 挤压感）。
enum BrandType {
    static let pageTitle = Font.system(size: 17, weight: .semibold)
    static let pageSubtitle = Font.system(size: 12, weight: .regular)
    static let sectionTitle = Font.system(size: 13, weight: .semibold)
    static let rowTitle = Font.system(size: 13, weight: .medium)
    static let footnote = Font.system(size: 11.5, weight: .regular)
    static let badge = Font.system(size: 10.5, weight: .semibold)
}

private struct Badge: View {
    let text: String
    var color: Color = BrandPalette.adaptiveAccent
    init(_ text: String, _ color: Color = BrandPalette.adaptiveAccent) { self.text = text; self.color = color }
    var body: some View {
        Text(text)
            .font(BrandType.badge)
            .padding(.horizontal, 7.5)
            .padding(.vertical, 2.5)
            .background(Capsule().fill(color.opacity(0.14)))
            .foregroundStyle(color)
    }
}

private struct StatusPill: View {
    let text: String
    let color: Color
    var body: some View {
        HStack(spacing: 5) {
            Circle().fill(color).frame(width: 6.5, height: 6.5)
            Text(text).font(.system(size: 11.5, weight: .medium)).foregroundStyle(color)
        }
        .padding(.horizontal, 9.5)
        .padding(.vertical, 3.5)
        .background(Capsule().fill(color.opacity(0.13)))
    }
}

private struct SectionHeader: View {
    let title: String
    let icon: String
    init(_ title: String, icon: String) { self.title = title; self.icon = icon }
    var body: some View {
        HStack(spacing: 6) {
            Image(systemName: icon)
                .font(.system(size: 12.5, weight: .semibold))
                .foregroundStyle(BrandPalette.adaptiveAccent)
            Text(title)
                .font(BrandType.sectionTitle)
                .foregroundStyle(.primary)
        }
    }
}

/// 单选的一行：圆点 + 名字 + 徽章 + 说明（整行可点）。
private struct ChoiceRow<Trailing: View>: View {
    let selected: Bool
    let title: String
    var badges: [(String, Color)] = []
    let note: String
    var action: () -> Void
    @ViewBuilder var trailing: () -> Trailing
    var body: some View {
        Button(action: action) {
            HStack(alignment: .top, spacing: 10) {
                Image(systemName: selected ? "largecircle.fill.circle" : "circle")
                    .foregroundStyle(selected ? BrandPalette.adaptiveAccent : Color.secondary)
                    .padding(.top, 1.5)
                VStack(alignment: .leading, spacing: 2.5) {
                    HStack(spacing: 6) {
                        Text(title).fontWeight(selected ? .semibold : .regular)
                        ForEach(badges, id: \.0) { Badge($0.0, $0.1) }
                    }
                    Text(note)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 8)
                trailing()
            }
            .padding(.vertical, 2)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

extension ChoiceRow where Trailing == EmptyView {
    init(selected: Bool, title: String, badges: [(String, Color)] = [], note: String, action: @escaping () -> Void) {
        self.init(selected: selected, title: title, badges: badges, note: note, action: action, trailing: { EmptyView() })
    }
}

/// TapeMeet v3 真实应用图标（优先加载 `AppIcon.icns`，涵盖 `.app` 与开发版 `Resources/`；缺失时绘制 TapeMeet 磁带气泡矢量图标，绝不退回系统文件夹图标）。
struct AppBrandIcon: View {
    var size: CGFloat = 56
    private static let cachedBundleIcon: NSImage? = {
        if let url = BrandPalette.resourceURL(name: "AppIcon", ext: "icns"),
           let img = NSImage(contentsOf: url), img.isValid {
            return img
        }
        if Bundle.main.bundlePath.hasSuffix(".app"),
           let img = NSApp.applicationIconImage, img.isValid {
            return img
        }
        return nil
    }()

    var body: some View {
        Group {
            if let img = Self.cachedBundleIcon {
                Image(nsImage: img)
                    .resizable()
                    .interpolation(.high)
                    .aspectRatio(contentMode: .fit)
            } else {
                // TapeMeet v3 磁带气泡矢量兜底
                ZStack {
                    RoundedRectangle(cornerRadius: size * 0.225, style: .continuous)
                        .fill(BrandPalette.gradient)
                    VStack(spacing: size * 0.08) {
                        RoundedRectangle(cornerRadius: size * 0.12, style: .continuous)
                            .fill(Color.white.opacity(0.95))
                            .frame(width: size * 0.72, height: size * 0.50)
                            .overlay {
                                HStack(spacing: size * 0.14) {
                                    Circle().stroke(BrandPalette.deep, lineWidth: max(2, size * 0.055))
                                        .frame(width: size * 0.18, height: size * 0.18)
                                    Circle().stroke(BrandPalette.deep, lineWidth: max(2, size * 0.055))
                                        .frame(width: size * 0.18, height: size * 0.18)
                                }
                            }
                        HStack(spacing: size * 0.04) {
                            Capsule().fill(BrandPalette.secondary).frame(width: size * 0.18, height: max(2.5, size * 0.06))
                            Capsule().fill(Color(red: 0.478, green: 0.659, blue: 1.0)).frame(width: size * 0.24, height: max(2.5, size * 0.06))
                            Capsule().fill(Color(red: 1.0, green: 0.690, blue: 0.125)).frame(width: size * 0.10, height: max(2.5, size * 0.06))
                        }
                    }
                }
            }
        }
        .frame(width: size, height: size)
        .clipShape(RoundedRectangle(cornerRadius: size * 0.225, style: .continuous))
        .shadow(color: .black.opacity(0.14), radius: 6, y: 3)
    }
}

// MARK: 连接（Azure CLI Entra ID / AAD + API 网关 Key）

/// 三种一等连接方式：
/// 1. Azure CLI（Entra ID / AAD）：免 API Key，经 `az login` 并行发现订阅下的 Cognitive Services / AI Foundry / Speech 资源与部署，按 4 桶归类。
/// 2. API 网关（Key）：填写 OpenAI 兼容地址 + Bearer Key，经 `GET /v1/models` 自动按 4 桶归类。
/// 3. 本机离线模型（Local AI）：免 API Key、完全离线、成本 $0，连接本机 Whisper / Qwen-ASR / SenseVoice 与 Ollama / LM Studio / mlx-lm。
private struct ConnectionTab: View {
    @AppStorage(Connection.modeKey) private var mode = Connection.azInstalled ? Connection.Mode.azure.rawValue : Connection.Mode.key.rawValue
    @AppStorage(Connection.endpointKey) private var endpoint = WebIQ.defaultEndpoint
    @AppStorage(Connection.localASREndpointKey) private var localASREndpoint = Connection.defaultLocalASREndpoint
    @AppStorage(Connection.localLLMEndpointKey) private var localLLMEndpoint = Connection.defaultLocalLLMEndpoint
    @AppStorage(Connection.localCustomASRModelKey) private var localCustomASRModel = ""
    @State private var key = ""
    @State private var saved = WebIQ.loadKey() != nil
    @State private var testing = false
    @State private var gatewayTest: Connection.Test?
    @State private var gatewayCatalog: DiscoveryCatalog = RoleSelectionStore.loadCatalog(scope: .gateway) ?? DiscoveryCatalog()
    @State private var gatewayBindings: [CapabilityBucket: RoleBinding] = Self.loadBindings(scope: .gateway)

    // 本机离线模型（Local AI）状态
    @State private var localTesting = false
    @State private var localASRTest: Connection.Test?
    @State private var localLLMTest: Connection.Test?
    @State private var localCatalog: DiscoveryCatalog = RoleSelectionStore.loadCatalog(scope: .local)
        ?? AzureResourceDiscovery.classifyLocal(asrEndpoint: Connection.defaultLocalASREndpoint, asrModels: [], llmEndpoint: Connection.defaultLocalLLMEndpoint, llmModels: [])
    @State private var localBindings: [CapabilityBucket: RoleBinding] = Self.loadBindings(scope: .local)
    @State private var localReport = AzureResourceDiscovery.LiveVerificationReport()

    // Azure CLI (Entra ID / AAD) 状态
    @State private var cliChecking = false
    @State private var cliStatus: AzureCLIStatus?
    @State private var subscriptions: [AzureSubscription] = []
    @State private var subSearch = ""
    @State private var selectedSubId: String = RoleSelectionStore.subscription()
    @State private var discovering = false
    @State private var discoveryMessage = ""
    @State private var discoveryIsError = false
    @State private var azureCatalog: DiscoveryCatalog = RoleSelectionStore.loadCatalog(scope: .azure) ?? DiscoveryCatalog()
    @State private var azureBindings: [CapabilityBucket: RoleBinding] = Self.loadBindings(scope: .azure)
    @State private var copiedLoginCmd = false
    @State private var showFilteredDetails = false

    // 实时端到端连接验证状态
    @State private var verifying = false
    @State private var verifyingBuckets: Set<CapabilityBucket> = []
    @State private var azureReport = AzureResourceDiscovery.LiveVerificationReport()
    @State private var gatewayReport = AzureResourceDiscovery.LiveVerificationReport()
    @State private var discoveryTask: Task<Void, Never>?
    @State private var verifyTask: Task<Void, Never>?
    @State private var bucketVerifyTasks: [CapabilityBucket: Task<Void, Never>] = [:]

    private var isDemoPreview: Bool {
        BuildFlavor.current.isDev && UserDefaults.standard.bool(forKey: "settingsshotDemo")
    }

    private var activeReport: AzureResourceDiscovery.LiveVerificationReport {
        switch activeMode {
        case .key: return gatewayReport
        case .local: return localReport
        case .azure, .auto: return azureReport
        }
    }

    private func isDifferentFromRecommended(catalog: DiscoveryCatalog, bindings: [CapabilityBucket: RoleBinding]) -> Bool {
        for b in CapabilityBucket.allCases {
            guard let top = catalog.options(for: b).first else { continue }
            guard let cur = bindings[b] else { return true }
            if cur.endpoint != top.endpoint || cur.model != top.model || cur.wireFormat != top.wireFormat {
                return true
            }
        }
        return false
    }

    private var visibleSubscriptions: [AzureSubscription] {
        let q = subSearch.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !q.isEmpty else { return subscriptions }
        var matched = subscriptions.filter {
            $0.name.lowercased().contains(q) || $0.id.lowercased().contains(q)
        }
        if let selected = subscriptions.first(where: { $0.id == selectedSubId }),
           !matched.contains(where: { $0.id == selected.id }) {
            matched.insert(selected, at: 0)
        }
        return matched
    }

    private static func loadBindings(scope: RoleSelectionStore.Scope) -> [CapabilityBucket: RoleBinding] {
        var out: [CapabilityBucket: RoleBinding] = [:]
        for b in CapabilityBucket.allCases {
            if let v = RoleSelectionStore.load(b, scope: scope) { out[b] = v }
        }
        return out
    }

    private var activeMode: Connection.Mode {
        let m = Connection.Mode(rawValue: mode) ?? .azure
        switch m {
        case .key: return .key
        case .local: return .local
        case .azure, .auto: return .azure
        }
    }

    private var activeScope: RoleSelectionStore.Scope {
        switch activeMode {
        case .key: return .gateway
        case .local: return .local
        case .azure, .auto: return .azure
        }
    }

    private var activeBindings: [CapabilityBucket: RoleBinding] {
        switch activeMode {
        case .key: return gatewayBindings
        case .local: return localBindings
        case .azure, .auto: return azureBindings
        }
    }

    private var configuredCount: Int {
        activeBindings.values.filter(\.isConfigured).count
    }

    var body: some View {
        Form {
            Section {
                statusHeroCard
            }

            Section {
                Picker("连接方式", selection: Binding(
                    get: { activeMode.rawValue },
                    set: { mode = $0 }
                )) {
                    Text("Azure CLI (Entra ID)").tag(Connection.Mode.azure.rawValue)
                    Text("API 网关 (Key)").tag(Connection.Mode.key.rawValue)
                    Text("本机离线模型").tag(Connection.Mode.local.rawValue)
                }
                .pickerStyle(.segmented)
                Text({
                    switch activeMode {
                    case .azure, .auto:
                        return "零 API Key：复用本机 Azure CLI（az login）Entra ID 身份，自动列出订阅下的 AI Foundry / OpenAI / Speech 资源与部署。"
                    case .key:
                        return "OpenAI 兼容网关模式：填写网关地址与 Bearer Key（支持 /v1/models、/v1/chat/completions、/v1/messages、/v1/realtime、/v1/audio/fast-transcriptions）。"
                    case .local:
                        return "纯离线零成本（$0）：免 API Key，自动连接本机 Whisper / Qwen-ASR / SenseVoice 转写服务与 Ollama / LM Studio / mlx-lm 大模型，音频与纪要绝不出本机。"
                    }
                }())
                    .settingsFootnote()
            } header: {
                SectionHeader("连接模式", icon: "arrow.triangle.branch")
            }

            if activeMode == .azure {
                azureSection
            } else if activeMode == .key {
                gatewaySection
            } else {
                localSection
            }

            summarySection
        }
        .formStyle(.grouped)
        .task {
            if isDemoPreview {
                applyDemoPreview()
                return
            }
            if activeMode == .azure && cliStatus == nil {
                await checkCLI(autoDiscoverIfEmpty: true)
            }
        }
        .onChange(of: mode) { _, _ in
            guard !isDemoPreview else { return }
            if activeMode == .azure && cliStatus == nil {
                Task { await checkCLI(autoDiscoverIfEmpty: true) }
            }
        }
        .onDisappear {
            discoveryTask?.cancel()
            verifyTask?.cancel()
            for task in bucketVerifyTasks.values { task.cancel() }
            bucketVerifyTasks.removeAll()
            verifying = false
            verifyingBuckets.removeAll()
        }
    }

    // MARK: Hero Status Card

    private var statusHeroCard: some View {
        let report = activeReport
        let (pillText, pillColor, headline, subtitle): (String, Color, String, String) = {
            if activeMode == .local {
                let asrNorm = Connection.normalize(localASREndpoint)
                let llmNorm = Connection.normalize(localLLMEndpoint)
                let sub = "转写：\(asrNorm.isEmpty ? "未填" : asrNorm) · 模型：\(llmNorm.isEmpty ? "未填" : llmNorm)"
                if localTesting {
                    return ("正在探测本机…", .blue, "本机离线模型（Local AI）", sub)
                }
                if verifying || !verifyingBuckets.isEmpty {
                    return ("正在实测…", .blue, "本机离线模型（Local AI）", sub)
                }
                if report.totalCount > 0 {
                    if report.failedCount == 0 {
                        return ("\(report.passedCount)/\(report.totalCount) 实测通过 · $0", .green, "本机离线模型（Local AI）", sub)
                    }
                    return ("\(report.passedCount)/\(report.totalCount) 通过 · \(report.failedCount) 项异常", .orange, "本机离线模型（Local AI）", sub)
                }
                if configuredCount > 0 {
                    return ("已配置 \(configuredCount)/4 · 纯离线", BrandPalette.adaptiveAccent, "本机离线模型（Local AI）", sub)
                }
                return ("待探测", .orange, "本机离线模型（Local AI）", "点击「探测本机服务并加载模型」自动发现 Whisper / Qwen / Ollama")
            } else if activeMode == .key {
                let norm = Connection.normalize(endpoint)
                if saved && !norm.isEmpty {
                    if verifying || !verifyingBuckets.isEmpty {
                        return ("正在实测…", .blue, "API 网关模式已连接", norm)
                    }
                    if report.totalCount > 0 {
                        if report.failedCount == 0 {
                            return ("\(report.passedCount)/\(report.totalCount) 实测通过", .green, "API 网关模式已连接", norm)
                        }
                        return ("\(report.passedCount)/\(report.totalCount) 通过 · \(report.failedCount) 项异常", .orange, "API 网关模式已连接", norm)
                    }
                    let countText = configuredCount > 0 ? "已配置 \(configuredCount)/4 · 待实测" : "已保存 Key"
                    return (countText, configuredCount > 0 ? BrandPalette.adaptiveAccent : .blue, "API 网关模式已连接", norm)
                }
                return ("待配置", .orange, "尚未配置 API 网关", "填写 API 地址并保存 Key 后点击「测试连接并加载模型」")
            } else {
                if case .loggedIn(let current, _) = cliStatus {
                    let subName = subscriptions.first(where: { $0.id == selectedSubId })?.name ?? current.name
                    let userLabel = current.userName.isEmpty ? subName : current.userName
                    let sub = configuredCount > 0
                        ? "Entra ID：\(userLabel) · 订阅：\(subName)"
                        : "已登录 \(userLabel) · 正在或可随时点击「加载 / 刷新 Azure 资源」"
                    if verifying || !verifyingBuckets.isEmpty {
                        return ("正在实测…", .blue, "Azure CLI (Entra ID / AAD)", sub)
                    }
                    if discovering {
                        return ("发现资源中…", .blue, "Azure CLI (Entra ID / AAD)", sub)
                    }
                    if report.totalCount > 0 {
                        if report.failedCount == 0 {
                            return ("\(report.passedCount)/\(report.totalCount) 实测通过", .green, "Azure CLI (Entra ID / AAD)", sub)
                        }
                        return ("\(report.passedCount)/\(report.totalCount) 通过 · \(report.failedCount) 项异常", .orange, "Azure CLI (Entra ID / AAD)", sub)
                    }
                    let pill = configuredCount > 0 ? "已配置 \(configuredCount)/4 · 待实测" : "待加载资源"
                    return (pill, configuredCount > 0 ? BrandPalette.adaptiveAccent : .blue, "Azure CLI (Entra ID / AAD)", sub)
                }
                if case .notInstalled = cliStatus {
                    return ("未安装 az", .orange, "未检测到 Azure CLI", "执行 brew install azure-cli，或切换至 API 网关模式")
                }
                if case .notLoggedIn = cliStatus {
                    return ("未登录", .orange, "Azure CLI 未登录", "在终端运行 az login 后点击「重新检查」")
                }
                return ("检查中", .blue, "Azure CLI (Entra ID / AAD)", "正在检测本机 Azure CLI 登录状态…")
            }
        }()

        return HStack(spacing: 14) {
            AppBrandIcon(size: 46)
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 8) {
                    Text(headline).font(.headline)
                    StatusPill(text: pillText, color: pillColor)
                }
                Text(subtitle)
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
            }
            Spacer(minLength: 0)
        }
        .padding(.vertical, 4)
    }

    // MARK: Azure CLI (Entra ID / AAD) Section

    @ViewBuilder
    private var azureSection: some View {
        Section {
            HStack(spacing: 10) {
                if cliChecking {
                    ProgressView().controlSize(.small)
                    Text("正在检查 Azure CLI 登录状态…").font(.callout).foregroundStyle(.secondary)
                } else {
                    switch cliStatus {
                    case .loggedIn(let current, let subs):
                        Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(current.userName.isEmpty ? "Azure CLI 已登录" : "已登录：\(current.userName)")
                                .font(.callout.weight(.medium))
                            Text("共 \(subs.count) 个可用订阅").font(.caption).foregroundStyle(.secondary)
                        }
                    case .notInstalled:
                        Image(systemName: "xmark.octagon.fill").foregroundStyle(.orange)
                        Text("未安装 Azure CLI（brew install azure-cli）").font(.callout)
                    case .notLoggedIn(let msg):
                        Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange)
                        Text("未登录 Azure：\(msg)").font(.callout).lineLimit(2)
                    case nil:
                        Text("尚未检查 Azure CLI 状态").font(.callout).foregroundStyle(.secondary)
                    }
                }
                Spacer()
                Button("重新检查") { Task { await checkCLI() } }
                    .disabled(cliChecking || discovering)
            }

            if !cliChecking, let st = cliStatus, !st.isLoggedIn {
                HStack(spacing: 8) {
                    Text("az login")
                        .font(.system(.callout, design: .monospaced))
                        .padding(.horizontal, 10).padding(.vertical, 4)
                        .background(RoundedRectangle(cornerRadius: 6).fill(Color(nsColor: .textBackgroundColor)))
                        .overlay(RoundedRectangle(cornerRadius: 6).stroke(Color(nsColor: .separatorColor)))
                        .textSelection(.enabled)
                    Button(copiedLoginCmd ? "已复制 ✓" : "复制命令") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString("az login", forType: .string)
                        copiedLoginCmd = true
                        DispatchQueue.main.asyncAfter(deadline: .now() + 2) { copiedLoginCmd = false }
                    }
                    .controlSize(.small)
                    Spacer()
                }
            }

            if !subscriptions.isEmpty {
                if subscriptions.count > 10 {
                    LabeledContent("筛选订阅") {
                        TextField("", text: $subSearch, prompt: Text("按名称或 ID 过滤（共 \(subscriptions.count) 个）"))
                            .textFieldStyle(.roundedBorder)
                            .frame(maxWidth: 320)
                    }
                }
                Picker("Azure 订阅", selection: Binding(
                    get: { selectedSubId },
                    set: { newVal in
                        guard newVal != selectedSubId else { return }
                        selectedSubId = newVal
                        RoleSelectionStore.setSubscription(newVal)
                        azureReport = AzureResourceDiscovery.LiveVerificationReport()
                        triggerAzureDiscovery()
                    }
                )) {
                    ForEach(visibleSubscriptions) { sub in
                        Text(sub.displayLabel).tag(sub.id)
                    }
                }
            }

            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 10) {
                    Button {
                        triggerAzureDiscovery()
                    } label: {
                        Label(discovering ? "正在发现资源…" : "加载 / 刷新 Azure 资源", systemImage: "arrow.clockwise")
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(discovering || cliChecking || !(cliStatus?.isLoggedIn ?? false) || selectedSubId.isEmpty)

                    Button {
                        triggerVerification()
                    } label: {
                        Label(verifying ? "正在实测连接…" : "验证所选连接", systemImage: "checkmark.shield")
                    }
                    .buttonStyle(.bordered)
                    .disabled(verifying || discovering || cliChecking || !(cliStatus?.isLoggedIn ?? false) || configuredCount == 0)

                    if discovering || verifying { ProgressView().controlSize(.small) }
                    Spacer()
                }
                if !discoveryMessage.isEmpty {
                    Text(discoveryMessage)
                        .font(.caption)
                        .foregroundStyle(discoveryIsError ? Color.red : Color.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        } header: {
            SectionHeader("Azure 身份与订阅", icon: "person.badge.shield.checkmark")
        } footer: {
            Text("通过 ARM 只读接口并行列出该订阅下的 Cognitive Services / AI Foundry / OpenAI / Speech 资源与部署，并按 4 类能力自动归类。访问由当前 Entra ID 账号 RBAC 控制，不在本机保存任何密钥。")
                .settingsFootnote()
        }

        Section {
            ForEach(CapabilityBucket.allCases, id: \.self) { bucket in
                bucketPickerRow(bucket: bucket, scope: .azure, catalog: azureCatalog, bindings: $azureBindings, report: $azureReport)
            }
            if !azureCatalog.rbacWarnings.isEmpty {
                ForEach(azureCatalog.rbacWarnings, id: \.self) { warn in
                    HStack(alignment: .top, spacing: 8) {
                        Image(systemName: "exclamationmark.shield.fill")
                            .foregroundStyle(.orange)
                        Text(warn)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
            }
            if !azureCatalog.filteredDeployments.isEmpty || !azureCatalog.skippedAccounts.isEmpty {
                DisclosureGroup(isExpanded: $showFilteredDetails) {
                    VStack(alignment: .leading, spacing: 6) {
                        ForEach(azureCatalog.skippedAccounts) { acc in
                            HStack(alignment: .firstTextBaseline, spacing: 6) {
                                Badge("跳过资源", .orange)
                                Text("\(acc.name)（\(acc.kind)\(acc.location.isEmpty ? "" : " · \(acc.location)")）")
                                    .font(.caption.weight(.medium))
                                Text("— \(acc.reason)")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            }
                        }
                        ForEach(azureCatalog.filteredDeployments) { item in
                            HStack(alignment: .firstTextBaseline, spacing: 6) {
                                Badge(item.reason.shortLabel, .secondary)
                                Text(item.deploymentName == item.modelName ? item.deploymentName : "\(item.deploymentName) [\(item.modelName)]")
                                    .font(.caption.weight(.medium))
                                if !item.accountName.isEmpty {
                                    Text("(\(item.accountName))")
                                        .font(.caption2)
                                        .foregroundStyle(.tertiary)
                                }
                                Text("— \(item.reasonDetail)")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                                    .lineLimit(1)
                            }
                        }
                    }
                    .padding(.top, 4)
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: "line.3.horizontal.decrease.circle")
                            .foregroundStyle(.secondary)
                        Text("已自动过滤 \(azureCatalog.filteredDeployments.count) 个不适用部署" + (azureCatalog.skippedAccounts.isEmpty ? "" : "、跳过 \(azureCatalog.skippedAccounts.count) 个资源"))
                            .font(.caption.weight(.medium))
                        if !azureCatalog.filteredSummary.isEmpty {
                            Text("(\(azureCatalog.filteredSummary))")
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                        }
                    }
                }
            }
        } header: {
            HStack {
                SectionHeader("Azure 资源与模型分配（4 项能力）", icon: "square.stack.3d.up")
                Spacer()
                if isDifferentFromRecommended(catalog: azureCatalog, bindings: azureBindings) {
                    Button("恢复推荐") { resetToRecommended(scope: .azure) }
                        .buttonStyle(.borderless)
                        .font(.caption)
                        .foregroundStyle(BrandPalette.adaptiveAccent)
                }
            }
        } footer: {
            Text("自动按 ARM endpoints / SKU / capabilities 筛选：排除批处理 SKU、非聊天模型（Codex/OCR/生图/向量/重排）和对话型 Realtime，并保留每个模型的所属 Endpoint 与协议格式（含自定义部署别名）。")
                .settingsFootnote()
        }
    }

    // MARK: Gateway (Key) Section

    @ViewBuilder
    private var gatewaySection: some View {
        Section {
            LabeledContent("API 地址") {
                TextField("", text: $endpoint, prompt: Text(WebIQ.placeholderEndpoint))
                    .textFieldStyle(.roundedBorder)
                    .frame(maxWidth: 340)
                    .onSubmit { endpoint = Connection.normalize(endpoint); gatewayTest = nil }
            }
            LabeledContent("API Key") {
                HStack(spacing: 8) {
                    SecureField("", text: $key, prompt: Text(saved ? "已保存在系统钥匙串（••••）" : "粘贴 Bearer Key，例如 sk-…"))
                        .textFieldStyle(.roundedBorder)
                        .frame(maxWidth: 250)
                        .onSubmit { saveGatewayKey() }
                    if !key.isEmpty {
                        Button("保存") { saveGatewayKey() }.keyboardShortcut(.defaultAction)
                    } else if saved {
                        Button("清除") {
                            WebIQ.saveKey("")
                            saved = false
                            gatewayTest = nil
                        }
                    }
                }
            }
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 10) {
                    Button {
                        Task { await testGateway() }
                    } label: {
                        Label(testing ? "正在测试…" : "测试连接并加载模型", systemImage: "bolt.horizontal.circle")
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(testing || (!saved && key.isEmpty) || Connection.normalize(endpoint).isEmpty)

                    Button {
                        triggerVerification()
                    } label: {
                        Label(verifying ? "正在实测连接…" : "验证所选连接", systemImage: "checkmark.shield")
                    }
                    .buttonStyle(.bordered)
                    .disabled(verifying || testing || !saved || configuredCount == 0)

                    if testing || verifying { ProgressView().controlSize(.small) }
                    Spacer()
                }
                if let r = gatewayTest {
                    HStack(spacing: 6) {
                        Image(systemName: r.ok ? "checkmark.circle.fill" : "xmark.octagon.fill")
                            .foregroundStyle(r.ok ? .green : .red)
                        Text(r.message + (r.ok ? String(format: " · %.1f 秒", r.seconds) : ""))
                            .font(.caption)
                            .foregroundStyle(r.ok ? Color.secondary : Color.red)
                    }
                }
            }
        } header: {
            SectionHeader("API 网关地址与 Key", icon: "key.horizontal")
        } footer: {
            Text("填写 OpenAI 兼容网关地址（例如 \(WebIQ.placeholderEndpoint)）。Key 仅保存在这台 Mac 的系统钥匙串（tapemeet.recorder.gateway），绝不写入明文配置。")
                .settingsFootnote()
        }

        Section {
            ForEach(CapabilityBucket.allCases, id: \.self) { bucket in
                bucketPickerRow(bucket: bucket, scope: .gateway, catalog: gatewayCatalog, bindings: $gatewayBindings, report: $gatewayReport)
            }
        } header: {
            HStack {
                SectionHeader("网关模型分配（4 项能力）", icon: "square.stack.3d.up")
                Spacer()
                if isDifferentFromRecommended(catalog: gatewayCatalog, bindings: gatewayBindings) {
                    Button("恢复推荐") { resetToRecommended(scope: .gateway) }
                        .buttonStyle(.borderless)
                        .font(.caption)
                        .foregroundStyle(BrandPalette.adaptiveAccent)
                }
            }
        } footer: {
            Text("从网关 /v1/models 列表中自动归类。选定后立即生效，下一场会议开始使用。")
                .settingsFootnote()
        }
    }

    // MARK: Local AI (Offline Whisper / Qwen / Ollama / LM Studio) Section

    @ViewBuilder
    private var localSection: some View {
        Section {
            HStack(spacing: 8) {
                Text("快速预设")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                Spacer()
                Button("mlx-audio + Ollama") {
                    localASREndpoint = "http://127.0.0.1:8000"
                    localLLMEndpoint = "http://127.0.0.1:11434"
                    localASRTest = nil; localLLMTest = nil
                }
                .controlSize(.small)
                Button("whisper.cpp + LM Studio") {
                    localASREndpoint = "http://127.0.0.1:8080"
                    localLLMEndpoint = "http://127.0.0.1:1234"
                    if localCustomASRModel.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        localCustomASRModel = "whisper-large-v3-turbo"
                    }
                    localASRTest = nil; localLLMTest = nil
                }
                .controlSize(.small)
                Button("同端口网关 :8000") {
                    localASREndpoint = "http://127.0.0.1:8000"
                    localLLMEndpoint = "http://127.0.0.1:8000"
                    localASRTest = nil; localLLMTest = nil
                }
                .controlSize(.small)
            }

            LabeledContent("语音转写 (ASR)") {
                TextField("", text: $localASREndpoint, prompt: Text("http://127.0.0.1:8000"))
                    .textFieldStyle(.roundedBorder)
                    .frame(maxWidth: 340)
                    .onSubmit {
                        localASREndpoint = Connection.normalize(localASREndpoint)
                        localASRTest = nil
                    }
            }

            LabeledContent("自定义转写模型") {
                TextField("", text: $localCustomASRModel, prompt: Text("可选，例如 whisper-large-v3-turbo / qwen3-asr"))
                    .textFieldStyle(.roundedBorder)
                    .frame(maxWidth: 340)
            }

            LabeledContent("大模型 (LLM / 视觉)") {
                TextField("", text: $localLLMEndpoint, prompt: Text("http://127.0.0.1:11434"))
                    .textFieldStyle(.roundedBorder)
                    .frame(maxWidth: 340)
                    .onSubmit {
                        localLLMEndpoint = Connection.normalize(localLLMEndpoint)
                        localLLMTest = nil
                    }
            }

            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 10) {
                    Button {
                        Task { await testLocal() }
                    } label: {
                        Label(localTesting ? "正在探测本机…" : "探测本机服务并加载模型", systemImage: "desktopcomputer")
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(localTesting || (Connection.normalize(localASREndpoint).isEmpty && Connection.normalize(localLLMEndpoint).isEmpty))

                    Button {
                        triggerVerification()
                    } label: {
                        Label(verifying ? "正在实测连接…" : "验证所选连接", systemImage: "checkmark.shield")
                    }
                    .buttonStyle(.bordered)
                    .disabled(verifying || localTesting || configuredCount == 0)

                    if localTesting || verifying { ProgressView().controlSize(.small) }
                    Spacer()
                }
                if let r = localASRTest {
                    HStack(spacing: 6) {
                        Image(systemName: r.ok ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                            .foregroundStyle(r.ok ? .green : .orange)
                        Text("转写服务：\(r.message)" + (r.ok ? String(format: " · %.1f 秒", r.seconds) : ""))
                            .font(.caption)
                            .foregroundStyle(r.ok ? Color.secondary : Color.orange)
                    }
                }
                if let r = localLLMTest {
                    HStack(spacing: 6) {
                        Image(systemName: r.ok ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                            .foregroundStyle(r.ok ? .green : .orange)
                        Text("大模型服务：\(r.message)" + (r.ok ? String(format: " · %.1f 秒", r.seconds) : ""))
                            .font(.caption)
                            .foregroundStyle(r.ok ? Color.secondary : Color.orange)
                    }
                }
            }
        } header: {
            SectionHeader("本机离线模型服务（免 Key · 成本 $0）", icon: "cpu")
        } footer: {
            Text("兼容 OpenAI Audio（/v1/audio/transcriptions）与 Chat（/v1/chat/completions）的任意本机服务：mlx-audio / faster-whisper-server (Speaches) / whisper.cpp / Qwen-ASR / SenseVoice + Ollama / LM Studio / mlx-lm。若本机 ASR 不暴露 /v1/models，可在「自定义转写模型」手填模型名。")
                .settingsFootnote()
        }

        Section {
            ForEach(CapabilityBucket.allCases, id: \.self) { bucket in
                bucketPickerRow(bucket: bucket, scope: .local, catalog: localCatalog, bindings: $localBindings, report: $localReport)
            }
        } header: {
            HStack {
                SectionHeader("本机模型分配（4 项能力）", icon: "square.stack.3d.up")
                Spacer()
                if isDifferentFromRecommended(catalog: localCatalog, bindings: localBindings) {
                    Button("恢复推荐") { resetToRecommended(scope: .local) }
                        .buttonStyle(.borderless)
                        .font(.caption)
                        .foregroundStyle(BrandPalette.adaptiveAccent)
                }
            }
        } footer: {
            Text("实时字幕默认使用 Apple 本机离线语音；会后高质量转写走本机 Whisper / Qwen-ASR / SenseVoice（双轨自动标「我」）；翻译、伴侣与看屏幕走本机 Qwen3 / Qwen2.5-VL / DeepSeek / Llama。")
                .settingsFootnote()
        }
    }

    // MARK: Shared 4-Bucket Picker Row

    private func bucketIcon(_ bucket: CapabilityBucket) -> String {
        switch bucket {
        case .speechStreaming: return "captions.bubble"
        case .fastTranscription: return "waveform"
        case .aiText: return "sparkles"
        case .aiVision: return "rectangle.on.rectangle"
        }
    }

    private static let appleLocalSpeechFallbackOption = DiscoveredOption(
        bucket: .speechStreaming,
        displayName: "Apple 本机离线语音（$0 兜底）",
        detail: "macOS 本机离线语音识别 · 零网络依赖 · 成本 $0",
        endpoint: "local://apple-speech",
        model: "apple-speech-local",
        modelName: "apple-speech-local",
        wireFormat: .localSpeech,
        accountName: "macOS 本机",
        accountKind: "AppleSpeech",
        location: "local",
        priority: 900,
        group: "本机离线兜底（免网络 · $0）",
        tags: ["本机离线", "成本 $0"],
        supportsDiarization: false
    )

    @ViewBuilder
    private func bucketPickerRow(bucket: CapabilityBucket, scope: RoleSelectionStore.Scope,
                                 catalog: DiscoveryCatalog, bindings: Binding<[CapabilityBucket: RoleBinding]>,
                                 report: Binding<AzureResourceDiscovery.LiveVerificationReport>) -> some View {
        let rawOptions = catalog.options(for: bucket)
        let options: [DiscoveredOption] = {
            if bucket == .speechStreaming,
               !rawOptions.contains(where: { $0.wireFormat == .localSpeech }),
               (scope == .local || !rawOptions.isEmpty || catalog.accountCount > 0 || !catalog.aiText.isEmpty || bindings.wrappedValue[bucket]?.wireFormat == .localSpeech) {
                return rawOptions + [Self.appleLocalSpeechFallbackOption]
            }
            return rawOptions
        }()
        let current = bindings.wrappedValue[bucket]
        let isReady = current?.isConfigured == true
        let probe = report.wrappedValue.buckets[bucket]

        VStack(alignment: .leading, spacing: 5) {
            if options.isEmpty {
                LabeledContent {
                    if let current, current.isConfigured {
                        Text(current.displayName).foregroundStyle(.secondary)
                    } else {
                        Text(scope == .azure ? "未发现可用资源（请先刷新）"
                             : scope == .local ? "未发现可用本机模型（请启动服务并点击探测）"
                             : "未发现可用模型（请先测试连接）")
                            .font(.caption)
                            .foregroundStyle(.tertiary)
                    }
                } label: {
                    HStack(spacing: 7) {
                        bucketStatusIcon(isReady: isReady, isTesting: verifying || verifyingBuckets.contains(bucket), probe: probe)
                        Label(bucket.title, systemImage: bucketIcon(bucket))
                    }
                }
            } else {
                let selectionId = Binding<String>(
                    get: {
                        if let cur = bindings.wrappedValue[bucket],
                           let hit = options.first(where: { $0.endpoint == cur.endpoint && $0.model == cur.model && $0.wireFormat == cur.wireFormat }) {
                            return hit.id
                        }
                        return options.first?.id ?? ""
                    },
                    set: { pickedId in
                        guard let opt = options.first(where: { $0.id == pickedId }) else { return }
                        let b = opt.toBinding()
                        bindings.wrappedValue[bucket] = b
                        report.wrappedValue.buckets.removeValue(forKey: bucket)
                        if !isDemoPreview {
                            RoleSelectionStore.save(b, for: bucket, scope: scope)
                        }
                    }
                )
                let grouped = groupedOptions(options)
                LabeledContent {
                    // macOS grouped Form 下显式使用 .menu + 扁平分隔线（避免嵌套 Section 在部分系统版本导致下拉菜单无法点选）
                    Picker("", selection: selectionId) {
                        ForEach(Array(grouped.enumerated()), id: \.element.title) { idx, section in
                            if idx > 0 { Divider() }
                            ForEach(section.items) { opt in
                                Text(opt.displayName).tag(opt.id)
                            }
                        }
                    }
                    .labelsHidden()
                    .pickerStyle(.menu)
                    .frame(maxWidth: 380, alignment: .trailing)
                } label: {
                    HStack(spacing: 7) {
                        bucketStatusIcon(isReady: true, isTesting: verifying || verifyingBuckets.contains(bucket), probe: probe)
                        Label(bucket.title, systemImage: bucketIcon(bucket))
                    }
                }
                if let cur = bindings.wrappedValue[bucket],
                   let opt = options.first(where: { $0.endpoint == cur.endpoint && $0.model == cur.model && $0.wireFormat == cur.wireFormat }) {
                    let metaText = opt.detail.isEmpty ? bucket.subtitle : "\(bucket.subtitle) · \(opt.detail)"
                    let isTestingThis = verifying || verifyingBuckets.contains(bucket)
                    HStack(alignment: .center, spacing: 6) {
                        if let probe {
                            Badge(probe.ok ? "✓ 实测 \(probe.summary)" : "✗ \(probe.summary)", probe.ok ? .green : .red)
                                .fixedSize()
                                .help(probe.detail)
                        } else {
                            Badge("已配置 · 待实测", BrandPalette.adaptiveAccent)
                                .fixedSize()
                        }
                        if opt.supportsDiarization == true {
                            Badge("说话人分离", .green)
                                .fixedSize()
                        } else if opt.supportsDiarization == false && bucket == .fastTranscription {
                            Badge(scope == .local ? "双轨标「我」" : "无说话人分离", scope == .local ? .blue : .orange)
                                .fixedSize()
                        }
                        if opt.privateOnly {
                            Badge("仅内网", .orange)
                                .fixedSize()
                        }
                        Text(metaText)
                            .lineLimit(1)
                            .truncationMode(.tail)
                            .help(metaText)
                        Spacer(minLength: 4)
                        Button {
                            guard !isDemoPreview else { return }
                            bucketVerifyTasks[bucket]?.cancel()
                            bucketVerifyTasks[bucket] = Task {
                                await verifySingleBucket(bucket, scope: scope)
                            }
                        } label: {
                            if isTestingThis {
                                ProgressView().controlSize(.mini).frame(width: 12, height: 12)
                            } else if let probe, !probe.ok {
                                Label("重试", systemImage: "arrow.clockwise")
                                    .font(.system(size: 10.5, weight: .semibold))
                            } else {
                                Label(probe == nil ? "实测" : "重测", systemImage: "play.fill")
                                    .font(.system(size: 10.5, weight: .medium))
                            }
                        }
                        .buttonStyle(.borderless)
                        .foregroundStyle((probe?.ok == false) ? Color.red : BrandPalette.adaptiveAccent)
                        .disabled(isTestingThis || discovering || testing || localTesting)
                        .help("单独实测「\(bucket.title)」所选模型的端到端连通性")
                    }
                    .font(.system(size: 11))
                    .foregroundStyle(.secondary)
                    .padding(.leading, 22)
                }
                if let probe, !probe.ok, !probe.detail.isEmpty {
                    HStack(alignment: .top, spacing: 6) {
                        Image(systemName: "exclamationmark.triangle.fill")
                            .font(.caption2)
                            .foregroundStyle(.red)
                        Text(probe.detail)
                            .font(.caption2)
                            .foregroundStyle(.red)
                            .fixedSize(horizontal: false, vertical: true)
                        Spacer(minLength: 4)
                        if bucket == .speechStreaming, current?.wireFormat != .localSpeech {
                            Button("改用本机离线") {
                                let b = Self.appleLocalSpeechFallbackOption.toBinding()
                                bindings.wrappedValue[bucket] = b
                                report.wrappedValue.buckets.removeValue(forKey: bucket)
                                if !isDemoPreview {
                                    RoleSelectionStore.save(b, for: bucket, scope: scope)
                                }
                            }
                            .buttonStyle(.borderless)
                            .font(.system(size: 10.5, weight: .semibold))
                            .foregroundStyle(BrandPalette.adaptiveAccent)
                        }
                    }
                    .padding(.leading, 22)
                }
            }
        }
        .padding(.vertical, 1)
    }

    @ViewBuilder
    private func bucketStatusIcon(isReady: Bool, isTesting: Bool, probe: AzureResourceDiscovery.LiveProbeResult?) -> some View {
        if isTesting && isReady {
            ProgressView()
                .controlSize(.mini)
                .frame(width: 12, height: 12)
        } else if let probe {
            Image(systemName: probe.ok ? "checkmark.circle.fill" : "xmark.circle.fill")
                .foregroundStyle(probe.ok ? Color.green : Color.red)
                .font(.caption)
        } else {
            Image(systemName: isReady ? "smallcircle.filled.circle" : "circle.dashed")
                .foregroundStyle(isReady ? BrandPalette.adaptiveAccent : Color.secondary.opacity(0.6))
                .font(.caption)
        }
    }

    private func verifySingleBucket(_ bucket: CapabilityBucket, scope: RoleSelectionStore.Scope) async {
        let bindings: [CapabilityBucket: RoleBinding] = switch scope {
        case .gateway: gatewayBindings
        case .local: localBindings
        case .azure: azureBindings
        }
        guard let binding = bindings[bucket], binding.isConfigured else { return }
        let expectedSub = selectedSubId
        verifyingBuckets.insert(bucket)
        defer { verifyingBuckets.remove(bucket) }
        let res = await AzureResourceDiscovery.verifyBinding(
            bucket: bucket,
            binding: binding,
            scope: scope,
            subscription: expectedSub,
            gatewayKey: scope == .gateway ? WebIQ.loadKey() : nil
        )
        guard !Task.isCancelled else { return }
        switch scope {
        case .gateway:
            guard gatewayBindings[bucket] == binding else { return }
            gatewayReport.buckets[bucket] = res
        case .local:
            guard localBindings[bucket] == binding else { return }
            localReport.buckets[bucket] = res
        case .azure:
            guard selectedSubId == expectedSub, azureBindings[bucket] == binding else { return }
            azureReport.buckets[bucket] = res
        }
    }

    private func groupedOptions(_ options: [DiscoveredOption]) -> [(title: String, items: [DiscoveredOption])] {
        var order: [String] = []
        var map: [String: [DiscoveredOption]] = [:]
        for opt in options {
            let g = opt.group.isEmpty ? "其他" : opt.group
            if map[g] == nil { order.append(g) }
            map[g, default: []].append(opt)
        }
        return order.map { ($0, map[$0] ?? []) }
    }

    // MARK: Summary Section

    private var summarySection: some View {
        Section {
            usage("captions.bubble", CapabilityBucket.speechStreaming.title, describe(activeBindings[.speechStreaming]), ready: activeBindings[.speechStreaming]?.isConfigured == true)
            usage("waveform", CapabilityBucket.fastTranscription.title, describe(activeBindings[.fastTranscription]), ready: activeBindings[.fastTranscription]?.isConfigured == true)
            usage("sparkles", CapabilityBucket.aiText.title, describe(activeBindings[.aiText]), ready: activeBindings[.aiText]?.isConfigured == true)
            usage("rectangle.on.rectangle", CapabilityBucket.aiVision.title, describe(activeBindings[.aiVision]), ready: activeBindings[.aiVision]?.isConfigured == true)
            if activeMode == .local {
                usage("globe", "联网搜索", "已禁用（本机纯离线模式）", ready: false)
            } else {
                let hasGatewaySearch = saved && !Connection.normalize(endpoint).isEmpty
                usage("globe", "联网搜索", hasGatewaySearch ? "网关 /v1/search" : "Azure Responses（随 AI 文本模型）", ready: hasGatewaySearch || activeBindings[.aiText]?.isConfigured == true)
            }
            if activeMode == .azure, !azureCatalog.translatorEndpoint.isEmpty {
                LabeledContent {
                    HStack(spacing: 6) {
                        if let trProbe = azureReport.translator {
                            Badge(trProbe.ok ? "✓ \(trProbe.summary)" : "✗ \(trProbe.summary)", trProbe.ok ? .green : .red)
                                .help(trProbe.detail)
                        }
                        Text(AzureEndpointHelper.host(of: azureCatalog.translatorEndpoint))
                            .font(.callout)
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                            .truncationMode(.middle)
                    }
                } label: {
                    Label("Azure Translator 快译", systemImage: "character.book.closed")
                }
            }
        } header: {
            SectionHeader("当前生效配置", icon: "checkmark.seal")
        } footer: {
            Text("所有录音、实时字幕、会议总结（<录音名>_summary.md）与一图流均保存在本机录音文件夹。")
                .settingsFootnote()
        }
    }

    private func describe(_ b: RoleBinding?) -> String {
        guard let b, b.isConfigured else { return "未配置" }
        if b.wireFormat == .localSpeech { return "Apple 本机离线语音（$0）" }
        let host = AzureEndpointHelper.host(of: b.endpoint)
        return host.isEmpty ? b.model : "\(b.model) · \(host)"
    }

    private func usage(_ icon: String, _ what: String, _ via: String, ready: Bool) -> some View {
        LabeledContent {
            Text(via)
                .font(.callout)
                .foregroundStyle(ready ? .secondary : .tertiary)
                .lineLimit(1)
                .truncationMode(.middle)
        } label: {
            Label(what, systemImage: icon)
        }
    }

    // MARK: Actions

    private func checkCLI(autoDiscoverIfEmpty: Bool = false) async {
        cliChecking = true; defer { cliChecking = false }
        let st = await AzureResourceDiscovery.checkCLIStatus()
        cliStatus = st
        if case .loggedIn(let current, let subs) = st {
            subscriptions = subs
            if selectedSubId.isEmpty || !subs.contains(where: { $0.id == selectedSubId }) {
                selectedSubId = current.id
                RoleSelectionStore.setSubscription(current.id)
            }
            if autoDiscoverIfEmpty && azureCatalog.accountCount == 0 && !selectedSubId.isEmpty {
                triggerAzureDiscovery()
            }
        } else {
            subscriptions = []
        }
    }

    private func triggerAzureDiscovery() {
        discoveryTask?.cancel()
        verifyTask?.cancel()
        for task in bucketVerifyTasks.values { task.cancel() }
        bucketVerifyTasks.removeAll()
        verifying = false
        verifyingBuckets.removeAll()
        discoveryTask = Task { await discoverAzureResources() }
    }

    private func discoverAzureResources() async {
        guard !selectedSubId.isEmpty else { return }
        discovering = true; defer { discovering = false }
        discoveryMessage = ""
        discoveryIsError = false
        azureReport = AzureResourceDiscovery.LiveVerificationReport()
        RoleSelectionStore.setSubscription(selectedSubId)
        do {
            let catalog = try await AzureResourceDiscovery.discover(subscriptionId: selectedSubId)
            guard !Task.isCancelled else { return }
            azureCatalog = catalog
            azureBindings = RoleSelectionStore.applyDefaults(from: catalog, scope: .azure)
            let filteredPart = catalog.filteredDeployments.isEmpty ? "" : "，已过滤 \(catalog.filteredDeployments.count) 项"
            discoveryMessage = "发现 \(catalog.accountCount) 个资源、\(catalog.deploymentCount) 个部署（流式 \(catalog.speechStreaming.count) / 快转 \(catalog.fastTranscription.count) / 文本 \(catalog.aiText.count) / 视觉 \(catalog.aiVision.count)\(filteredPart)）"
        } catch {
            guard !Task.isCancelled else { return }
            discoveryIsError = true
            discoveryMessage = error.localizedDescription
        }
    }

    private func triggerVerification() {
        verifyTask?.cancel()
        verifyTask = Task { await verifyActiveConnections() }
    }

    private func verifyActiveConnections() async {
        let scope = activeScope
        let bindings = activeBindings
        guard bindings.values.contains(where: \.isConfigured) else { return }
        verifying = true; defer { verifying = false }
        let report = await AzureResourceDiscovery.verifyAll(
            bindings: bindings,
            scope: scope,
            subscription: selectedSubId,
            gatewayKey: scope == .gateway ? WebIQ.loadKey() : nil,
            translatorEndpoint: scope == .azure ? azureCatalog.translatorEndpoint : ""
        )
        guard !Task.isCancelled else { return }
        switch scope {
        case .gateway: gatewayReport = report
        case .local: localReport = report
        case .azure: azureReport = report
        }
    }

    private func resetToRecommended(scope: RoleSelectionStore.Scope) {
        let catalog: DiscoveryCatalog = switch scope {
        case .gateway: gatewayCatalog
        case .local: localCatalog
        case .azure: azureCatalog
        }
        var next: [CapabilityBucket: RoleBinding] = [:]
        for bucket in CapabilityBucket.allCases {
            if let top = catalog.options(for: bucket).first {
                let b = top.toBinding()
                next[bucket] = b
                if !isDemoPreview {
                    RoleSelectionStore.save(b, for: bucket, scope: scope)
                }
            }
        }
        switch scope {
        case .gateway:
            gatewayBindings = next
            gatewayReport = AzureResourceDiscovery.LiveVerificationReport()
        case .local:
            localBindings = next
            localReport = AzureResourceDiscovery.LiveVerificationReport()
        case .azure:
            azureBindings = next
            azureReport = AzureResourceDiscovery.LiveVerificationReport()
        }
    }

    private func saveGatewayKey() {
        let k = key.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !k.isEmpty else { return }
        WebIQ.saveKey(k); key = ""; saved = WebIQ.loadKey() != nil
        if !Connection.normalize(endpoint).isEmpty {
            Task { await testGateway() }
        }
    }

    private func testGateway() async {
        testing = true; defer { testing = false }
        let trimmedKey = key.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmedKey.isEmpty {
            WebIQ.saveKey(trimmedKey)
            key = ""
            saved = WebIQ.loadKey() != nil
        }
        guard let k = WebIQ.loadKey() else { return }
        endpoint = Connection.normalize(endpoint)
        gatewayReport = AzureResourceDiscovery.LiveVerificationReport()
        let res = await Connection.test(endpoint: endpoint, key: k)
        gatewayTest = res
        if res.ok {
            let catalog = AzureResourceDiscovery.classifyGateway(endpoint: endpoint, models: res.models)
            gatewayCatalog = catalog
            gatewayBindings = RoleSelectionStore.applyDefaults(from: catalog, scope: .gateway)
        }
    }

    private func testLocal() async {
        localTesting = true; defer { localTesting = false }
        let asrNorm = Connection.normalize(localASREndpoint)
        let llmNorm = Connection.normalize(localLLMEndpoint)
        localASREndpoint = asrNorm
        localLLMEndpoint = llmNorm
        localReport = AzureResourceDiscovery.LiveVerificationReport()

        async let asrTask: Connection.Test? = asrNorm.isEmpty ? nil : Connection.testLocal(endpoint: asrNorm, kind: .asr)
        async let llmTask: Connection.Test? = llmNorm.isEmpty ? nil : Connection.testLocal(endpoint: llmNorm, kind: .llm)
        let (asrRes, llmRes) = await (asrTask, llmTask)
        localASRTest = asrRes
        localLLMTest = llmRes

        let asrModels = asrRes?.ok == true ? (asrRes?.models ?? []) : []
        let llmModels = llmRes?.ok == true ? (llmRes?.models ?? []) : []
        let catalog = AzureResourceDiscovery.classifyLocal(
            asrEndpoint: asrNorm,
            asrModels: asrModels,
            llmEndpoint: llmNorm,
            llmModels: llmModels,
            customASRModel: localCustomASRModel
        )
        localCatalog = catalog
        localBindings = RoleSelectionStore.applyDefaults(from: catalog, scope: .local)
    }

    /// 仅开发版 `-settingsshotDemo YES` 截图自检用：构造全脱敏的合成目录与验证结果，用于审核浅色/深色排版，不接触真实订阅。
    private func applyDemoPreview() {
        let demoSub = AzureSubscription(id: "00000000-0000-0000-0000-000000000001", name: "Contoso AI Sandbox",
                                        tenantId: "00000000-0000-0000-0000-000000000002", userName: "demo@contoso.example",
                                        isDefault: true, state: "Enabled")
        cliStatus = .loggedIn(current: demoSub, subscriptions: [demoSub])
        subscriptions = [demoSub]
        selectedSubId = demoSub.id
        let ep1 = "https://demo-foundry-eu.cognitiveservices.azure.com"
        let ep2 = "https://demo-speech-eu.cognitiveservices.azure.com"
        let optSpeech = DiscoveredOption(
            bucket: .speechStreaming,
            displayName: "Azure Speech 实时转写（demo-speech-eu · swedencentral）",
            detail: "SpeechServices · Universal v2 WebSocket · 免部署 · 说话人分离",
            endpoint: ep2, model: "azure-speech-v2", modelName: "azure-speech-v2",
            wireFormat: .speechUniversalV2, accountName: "demo-speech-eu", accountKind: "SpeechServices",
            location: "swedencentral", priority: 28, group: "Azure Speech 原生服务（免部署）",
            skuName: "S0", tags: ["免部署", "实时说话人分离"], supportsDiarization: true
        )
        let optFast = DiscoveredOption(
            bucket: .fastTranscription,
            displayName: "Azure Speech 快速转录 · MAI-Transcribe-2.5（demo-foundry-eu · swedencentral）",
            detail: "AIServices · 增强模式 2025-10-15 · 说话人分离 · 自动语言",
            endpoint: ep1, model: PostTranscript.azureModel, modelName: PostTranscript.azureModel,
            wireFormat: .fastTranscription, accountName: "demo-foundry-eu", accountKind: "AIServices",
            location: "swedencentral", priority: 10, group: "增强快速转录（含说话人分离）",
            skuName: "S0", tags: ["推荐", "说话人分离"], supportsDiarization: true
        )
        let optText1 = DiscoveredOption(
            bucket: .aiText, displayName: "claude-sonnet-5-5（demo-foundry-eu · swedencentral）",
            detail: "Anthropic Messages (/anthropic/v1/messages) · GlobalStandard",
            endpoint: ep1, model: "claude-sonnet-5-5", modelName: "claude-sonnet-5-5",
            wireFormat: .anthropic, accountName: "demo-foundry-eu", accountKind: "AIServices",
            location: "swedencentral", priority: 10, group: "Anthropic（Claude）", skuName: "GlobalStandard"
        )
        let optText2 = DiscoveredOption(
            bucket: .aiText, displayName: "gpt-5.5（demo-foundry-eu · swedencentral）",
            detail: "OpenAI Chat (/openai/v1/chat/completions) · GlobalStandard",
            endpoint: ep1, model: "gpt-5.5", modelName: "gpt-5.5",
            wireFormat: .openai, accountName: "demo-foundry-eu", accountKind: "AIServices",
            location: "swedencentral", priority: 15, group: "OpenAI / AI Foundry", skuName: "GlobalStandard"
        )
        let optVision = DiscoveredOption(
            bucket: .aiVision, displayName: "claude-sonnet-5-5（demo-foundry-eu · swedencentral）",
            detail: "Anthropic Messages (/anthropic/v1/messages) · GlobalStandard",
            endpoint: ep1, model: "claude-sonnet-5-5", modelName: "claude-sonnet-5-5",
            wireFormat: .anthropic, accountName: "demo-foundry-eu", accountKind: "AIServices",
            location: "swedencentral", priority: 10, group: "Anthropic（Claude）", skuName: "GlobalStandard"
        )
        azureCatalog = DiscoveryCatalog(
            speechStreaming: [optSpeech],
            fastTranscription: [optFast],
            aiText: [optText1, optText2],
            aiVision: [optVision],
            accountCount: 3, deploymentCount: 9,
            translatorEndpoint: ep1,
            filteredDeployments: [
                FilteredDeployment(deploymentName: "gpt-5.4-mini-batch", modelName: "gpt-5.4-mini", accountName: "demo-foundry-eu", reason: .batchSku, reasonDetail: "GlobalBatch 批处理 SKU 不支持实时推理"),
                FilteredDeployment(deploymentName: "gpt-5.2-codex", modelName: "gpt-5.2-codex", accountName: "demo-foundry-eu", reason: .excludedTask, reasonDetail: "Codex 代码专用模型")
            ],
            skippedAccounts: [
                SkippedAccount(name: "demo-legacy-speech", kind: "SpeechServices", location: "eastus", reason: "未开启自定义域名（Entra ID 令牌要求 customSubDomainName）")
            ]
        )
        azureBindings = [
            .speechStreaming: optSpeech.toBinding(),
            .fastTranscription: optFast.toBinding(),
            .aiText: optText1.toBinding(),
            .aiVision: optVision.toBinding(),
        ]
        azureReport = AzureResourceDiscovery.LiveVerificationReport(
            buckets: [
                .speechStreaming: .init(ok: true, statusCode: 101, seconds: 0.9, summary: "0.9s", detail: "STS 令牌 + Universal v2 WebSocket 握手通过"),
                .fastTranscription: .init(ok: true, statusCode: 200, seconds: 0.7, summary: "0.7s", detail: "增强快速转录 (2025-10-15 · 含说话人分离) 正常"),
                .aiText: .init(ok: true, statusCode: 200, seconds: 1.1, summary: "1.1s", detail: "Anthropic Messages 推理正常"),
                .aiVision: .init(ok: true, statusCode: 200, seconds: 1.4, summary: "1.4s", detail: "多模态视觉读图正常"),
            ],
            translator: .init(ok: true, statusCode: 200, seconds: 0.4, summary: "0.4s", detail: "Translator v3.0 快译连通正常")
        )
        discoveryMessage = "发现 3 个资源、9 个部署（流式 1 / 快转 1 / 文本 2 / 视觉 1，已过滤 2 项）"
        localCatalog = AzureResourceDiscovery.classifyLocal(
            asrEndpoint: "http://127.0.0.1:8000",
            asrModels: ["mlx-community/whisper-large-v3-turbo", "Qwen/Qwen3-ASR-1.7B", "FunAudioLLM/SenseVoiceSmall"],
            llmEndpoint: "http://127.0.0.1:11434",
            llmModels: ["qwen3:14b", "qwen2.5vl:7b", "deepseek-r1:14b"]
        )
        localBindings = [
            .speechStreaming: localCatalog.speechStreaming.first!.toBinding(),
            .fastTranscription: localCatalog.fastTranscription.first!.toBinding(),
            .aiText: localCatalog.aiText.first!.toBinding(),
            .aiVision: localCatalog.aiVision.first!.toBinding(),
        ]
        localReport = AzureResourceDiscovery.LiveVerificationReport(
            buckets: [
                .speechStreaming: .init(ok: true, statusCode: 200, seconds: 0.0, summary: "本机就绪", detail: "macOS 本机离线语音识别就绪"),
                .fastTranscription: .init(ok: true, statusCode: 200, seconds: 0.4, summary: "0.4s", detail: "本机语音转写服务实测正常"),
                .aiText: .init(ok: true, statusCode: 200, seconds: 0.6, summary: "0.6s", detail: "本机大模型推理正常"),
                .aiVision: .init(ok: true, statusCode: 200, seconds: 0.9, summary: "0.9s", detail: "本机视觉读图正常"),
            ]
        )
    }
}

// MARK: 实时字幕

private struct CaptionsTab: View {
    @ObservedObject var m: SettingsModel
    var openLook: () -> Void
    var onLookChanged: () -> Void
    var onOpenConnection: () -> Void
    @AppStorage("liveCaptions") private var captionsOn = false
    @AppStorage("echoCancel") private var echoCancel = true
    @AppStorage("captionDelay") private var delay = "low"
    @AppStorage("captionLanguage") private var language = "zh"
    @AppStorage("captionMaxSegmentSeconds") private var maxSegment = 10.0
    @AppStorage("liveCaptionRemoteRows") private var remoteRows = 3
    @AppStorage("liveCaptionMeRows") private var meRows = 2
    @AppStorage("liveCaptionFontSize") private var captionFontSize = 22.0
    @AppStorage("liveCaptionTextColorHex") private var captionTextHex = "#FFFFFF"
    @AppStorage("liveCaptionTextOpacity") private var captionTextOpacity = 1.0
    @AppStorage("liveCaptionBackgroundOpacity") private var captionBgOpacity = 0.55
    @AppStorage("liveCaptionShowMe") private var captionShowMe = true
    @AppStorage("liveCaptionLocked") private var captionLocked = false
    @AppStorage("mentionAlerts") private var mentions = true
    @AppStorage("mentionNotify") private var mentionNotify = true
    @AppStorage("autoAnswerQuestions") private var autoAnswer = true
    @AppStorage("mentionExtraNames") private var extraNames = ""
    @AppStorage("screenModel") private var screenModel = ScreenReader.defaultModel
    @AppStorage("screenAuto") private var screenAuto = true
    @AppStorage("companionRecapModel") private var recapModel = CompanionSettings.defaultRecapModel

    private var isDemoPreview: Bool {
        BuildFlavor.current.isDev && UserDefaults.standard.bool(forKey: "settingsshotDemo")
    }
    private var activeScope: RoleSelectionStore.Scope {
        Connection.current().activeScope
    }
    private var boundSpeechModel: RoleBinding? {
        if isDemoPreview {
            return RoleBinding(endpoint: "https://demo-speech-eu.cognitiveservices.azure.com",
                               model: "azure-speech-realtime", wireFormat: .speechUniversalV2,
                               displayName: "Azure Speech 实时转写 (demo-speech-eu · swedencentral)",
                               accountName: "demo-speech-eu", location: "swedencentral")
        }
        return RoleSelectionStore.load(.speechStreaming, scope: activeScope)
    }
    private var boundTextModel: RoleBinding? {
        if isDemoPreview {
            return RoleBinding(endpoint: "https://demo-foundry-eu.services.ai.azure.com",
                               model: "claude-sonnet-5-5", wireFormat: .anthropic,
                               displayName: "claude-sonnet-5-5 (demo-foundry-eu · swedencentral)",
                               accountName: "demo-foundry-eu", location: "swedencentral")
        }
        return RoleSelectionStore.load(.aiText, scope: activeScope)
    }
    private var boundVisionModel: RoleBinding? {
        if isDemoPreview {
            return RoleBinding(endpoint: "https://demo-foundry-eu.services.ai.azure.com",
                               model: "gpt-5.4-mini", wireFormat: .openai,
                               displayName: "gpt-5.4-mini (demo-foundry-eu · swedencentral)",
                               accountName: "demo-foundry-eu", location: "swedencentral")
        }
        return RoleSelectionStore.load(.aiVision, scope: activeScope)
    }
    @State private var showFallbackEngines = false

    static let engines: [(id: String, name: String, badges: [(String, Color)], note: String)] = [
        ("mai", "MAI-Transcribe-2-Streaming", [("推荐", .accentColor), ("流式", .cyan)],
         "微软 MAI 流式转写，首字延迟约 0.6 秒，支持中英混说自动识别。"),
        ("speech", "Azure Speech 实时转写", [("说话人分离", .green)],
         "支持实时区分「对方 1、对方 2…」，整句定稿延迟略高于 MAI。"),
        ("whisper", "gpt-realtime-whisper", [],
         "OpenAI 实时转写，支持延迟档位调节，长句稳定。"),
        ("live", "gpt-live-transcribe", [],
         "OpenAI 实时转写备选模型，适合英文及通用多语会议。"),
        ("local", "本机识别（Apple Speech）", [("离线", .secondary)],
         "完全本机处理、不连网、不计费；需要 macOS 26 及以上。"),
    ]
    private let delays: [(String, String)] = [("minimal", "最快"), ("low", "低（缺省）"), ("medium", "中"), ("high", "高")]
    static let languages: [(code: String, name: String, speech: String)] = [
        ("", "自动识别（中英混说推荐）", "zh-CN"), ("zh", "中文", "zh-CN"), ("en", "英文", "en-US"), ("ja", "日文", "ja-JP"),
    ]

    var body: some View {
        Form {
            Section {
                Toggle("开会时自动弹出浮动字幕条", isOn: $captionsOn)
                Toggle("外放时启用声学回声消除（WebRTC AEC3）", isOn: $echoCancel)
            } header: {
                SectionHeader("字幕与音频处理", icon: "waveform.and.mic")
            } footer: {
                Text("不录音时也可从菜单栏开启「实时字幕（⌘C）」，仅监听不存文件。外放开会时开启 AEC3 可将麦克风里的对方回声压低 22–27 dB，两人同时说话也能准确出字（戴耳机时无副作用，下一场录音生效）。")
                    .settingsFootnote()
            }

            Section {
                if let bound = boundSpeechModel, bound.isConfigured {
                    LabeledContent("当前实时字幕模型") {
                        HStack(spacing: 8) {
                            Badge("连接页生效", .green)
                            Text(bound.displayName.isEmpty ? bound.model : bound.displayName)
                                .font(.callout.weight(.medium))
                                .lineLimit(1)
                            Button("去连接页切换") { onOpenConnection() }
                                .controlSize(.small)
                        }
                    }
                    DisclosureGroup("兜底识别引擎（仅连接页未选定模型时生效）", isExpanded: $showFallbackEngines) {
                        ForEach(Self.engines, id: \.id) { e in
                            ChoiceRow(selected: m.captionEngine == e.id, title: e.name, badges: e.badges, note: e.note,
                                      action: { m.setCaptionEngine(e.id) }) {
                                if e.id == "whisper", m.captionEngine == "whisper" {
                                    Picker("延迟", selection: $delay) { ForEach(delays, id: \.0) { Text($0.1).tag($0.0) } }
                                        .labelsHidden().fixedSize()
                                }
                            }
                        }
                    }
                } else {
                    ForEach(Self.engines, id: \.id) { e in
                        ChoiceRow(selected: m.captionEngine == e.id, title: e.name, badges: e.badges, note: e.note,
                                  action: { m.setCaptionEngine(e.id) }) {
                            if e.id == "whisper", m.captionEngine == "whisper" {
                                Picker("延迟", selection: $delay) { ForEach(delays, id: \.0) { Text($0.1).tag($0.0) } }
                                    .labelsHidden().fixedSize()
                            }
                        }
                    }
                }
            } header: {
                SectionHeader("实时识别引擎", icon: "cpu")
            } footer: {
                Text("优先使用你在「连接与模型」页「实时字幕」桶中选定的模型；不可用时自动按顺序降级（MAI → Azure Speech → Whisper → 本机），录音与字幕不中断。")
                    .settingsFootnote()
            }

            Section {
                Picker("识别语言", selection: Binding(get: { language }, set: { v in
                    language = v
                    UserDefaults.standard.set(Self.languages.first { $0.code == v }?.speech ?? "zh-CN", forKey: "liveCaptionLanguage")
                })) {
                    ForEach(Self.languages, id: \.code) { Text($0.name).tag($0.code) }
                }
                LabeledContent("单句最长切分") {
                    HStack {
                        Slider(value: $maxSegment, in: 6 ... 15, step: 1).frame(width: 180)
                        Text("\(Int(maxSegment)) 秒").monospacedDigit().frame(width: 44, alignment: .trailing)
                    }
                }
                Stepper("浮动条显示对方 \(remoteRows) 句", value: $remoteRows, in: 1 ... 8)
                    .onChange(of: remoteRows) { _, _ in onLookChanged() }
                Stepper("浮动条显示我 \(meRows) 句", value: $meRows, in: 1 ... 8)
                    .onChange(of: meRows) { _, _ in onLookChanged() }
            } header: {
                SectionHeader("识别语言与断句", icon: "textformat.size")
            } footer: {
                Text("平时按标点和停顿自动断句；连续长句达到上限时长后切分。Azure Speech 与本机识别不支持自动语种时将回退为中文。")
                    .settingsFootnote()
            }

            Section {
                captionStudioPreview
                LabeledContent("文字颜色") {
                    HStack(spacing: 10) {
                        ForEach(CaptionAppearance.swatches, id: \.1) { name, hex in
                            let selected = captionTextHex.uppercased() == hex
                            Button {
                                captionTextHex = hex
                                onLookChanged()
                            } label: {
                                ZStack {
                                    Circle()
                                        .fill(Self.colorFromHex(hex))
                                        .frame(width: 22, height: 22)
                                        .overlay(Circle().stroke(Color.primary.opacity(0.22), lineWidth: 0.8))
                                    if selected {
                                        Circle()
                                            .stroke(BrandPalette.adaptiveAccent, lineWidth: 2.2)
                                            .frame(width: 28, height: 28)
                                    }
                                }
                            }
                            .buttonStyle(.plain)
                            .help(name)
                        }
                    }
                }
                LabeledContent("字幕字号") {
                    HStack(spacing: 8) {
                        Slider(value: $captionFontSize, in: 12 ... 48, step: 2)
                            .frame(width: 150)
                            .onChange(of: captionFontSize) { _, _ in onLookChanged() }
                        Text("\(Int(captionFontSize)) pt")
                            .font(.caption.monospacedDigit().weight(.semibold))
                            .frame(width: 40, alignment: .trailing)
                        HStack(spacing: 4) {
                            ForEach([(18.0, "小"), (22.0, "标准"), (28.0, "大"), (36.0, "演讲")], id: \.0) { sz, lbl in
                                let active = abs(captionFontSize - sz) < 0.5
                                Button(lbl) {
                                    captionFontSize = sz
                                    onLookChanged()
                                }
                                .buttonStyle(.plain)
                                .font(.system(size: 10.5, weight: active ? .semibold : .regular))
                                .padding(.horizontal, 7).padding(.vertical, 3)
                                .background(Capsule().fill(active ? BrandPalette.adaptiveAccent : Color.primary.opacity(0.07)))
                                .foregroundStyle(active ? Color.white : Color.secondary)
                            }
                        }
                    }
                }
                LabeledContent("玻璃背景深度") {
                    Picker("", selection: $captionBgOpacity) {
                        Text("透明").tag(0.0)
                        Text("淡").tag(0.25)
                        Text("标准").tag(0.55)
                        Text("深").tag(0.75)
                        Text("很深").tag(0.9)
                    }
                    .pickerStyle(.segmented)
                    .labelsHidden()
                    .frame(maxWidth: 290)
                    .onChange(of: captionBgOpacity) { _, _ in onLookChanged() }
                }
                LabeledContent("文字透明度") {
                    HStack(spacing: 8) {
                        Slider(value: $captionTextOpacity, in: 0.4 ... 1.0, step: 0.1)
                            .frame(width: 170)
                            .onChange(of: captionTextOpacity) { _, _ in onLookChanged() }
                        Text("\(Int((captionTextOpacity * 100).rounded()))%")
                            .font(.caption.monospacedDigit())
                            .frame(width: 38, alignment: .trailing)
                    }
                }
                Toggle("浮动条同时显示「我」的字幕", isOn: $captionShowMe)
                    .onChange(of: captionShowMe) { _, _ in onLookChanged() }
                Toggle("锁定浮动条位置与大小（防止开会误拖）", isOn: $captionLocked)
                    .onChange(of: captionLocked) { _, _ in onLookChanged() }
                HStack(spacing: 10) {
                    Button { openLook() } label: {
                        Label("在桌面显示实时预览", systemImage: "macwindow.on.rectangle")
                    }
                    .buttonStyle(.borderedProminent)
                    Button("恢复默认外观") {
                        var look = CaptionAppearance()
                        look.reset()
                        captionFontSize = 22.0
                        captionTextHex = "#FFFFFF"
                        captionTextOpacity = 1.0
                        captionBgOpacity = 0.55
                        captionShowMe = true
                        captionLocked = false
                        remoteRows = 3
                        meRows = 2
                        onLookChanged()
                    }
                    .buttonStyle(.bordered)
                    Spacer()
                }
                .padding(.top, 2)
            } header: {
                SectionHeader("字幕设计栏（实时生效）", icon: "paintpalette")
            } footer: {
                Text("调整字号、颜色与深紫夜玻璃透明度会立即同步到桌面悬浮字幕条；右键悬浮字幕条也可随时微调。")
                    .settingsFootnote()
            }

            Section {
                Toggle("有人点名问我或派活时弹出提醒卡片", isOn: $mentions)
                if mentions {
                    Toggle("同时发送 macOS 系统通知", isOn: $mentionNotify)
                    LabeledContent("你的常用称呼") {
                        TextField("", text: $extraNames, prompt: Text("逗号分隔，例如 Alex, 小明"))
                            .textFieldStyle(.roundedBorder)
                            .frame(maxWidth: 260)
                    }
                }
                if let bound = boundTextModel, bound.isConfigured {
                    LabeledContent("会中总结模型") {
                        HStack(spacing: 8) {
                            Badge("连接页生效", .green)
                            Text(bound.model)
                                .font(.callout.weight(.medium))
                                .lineLimit(1)
                            Button("去切换") { onOpenConnection() }
                                .controlSize(.small)
                        }
                    }
                } else {
                    Picker("会中总结模型（兜底选项）", selection: $recapModel) {
                        ForEach(CompanionSettings.recapModels, id: \.id) { Text($0.name).tag($0.id) }
                    }
                }
                Toggle("别人提问时自动起草建议回答（结合会议与联网）", isOn: $autoAnswer)
            } header: {
                SectionHeader("会中助手与点名提醒", icon: "bell.badge")
            } footer: {
                Text("优先使用你在「连接与模型」页「AI 文本与推理」桶中选定的模型。联网搜索优先使用网关 /v1/search，未配置网关时使用 Azure Responses 联网。随时按 ⌃⌥W 打开会中助手。")
                    .settingsFootnote()
            }

            Section {
                Toggle("录会议软件时自动跟踪共享屏幕窗口", isOn: $screenAuto)
                if let bound = boundVisionModel, bound.isConfigured {
                    LabeledContent("看图模型") {
                        HStack(spacing: 8) {
                            Badge("连接页生效", .green)
                            Text(bound.model)
                                .font(.callout.weight(.medium))
                                .lineLimit(1)
                            Button("去切换") { onOpenConnection() }
                                .controlSize(.small)
                        }
                    }
                } else {
                    Picker("看图模型（兜底选项）", selection: $screenModel) {
                        ForEach(ScreenReader.models, id: \.id) { Text($0.name).tag($0.id) }
                        Text("仅截图与本机 OCR，不调模型").tag("")
                    }
                }
            } header: {
                SectionHeader("看共享屏幕", icon: "rectangle.on.rectangle")
            } footer: {
                Text("优先使用你在「连接与模型」页「AI 视觉（看屏幕）」桶中选定的模型。画面停住约 2 秒自动记为一页，翻页时结合同期字幕总结，截图与 pages.json 仅保存在本机录音目录。")
                    .settingsFootnote()
            }
        }
        .formStyle(.grouped)
    }
    private var captionStudioPreview: some View {
        let previewFont = min(22, max(11.5, captionFontSize * 0.68))
        let trFont = max(10.5, previewFont * 0.86)
        let textColor = Self.colorFromHex(captionTextHex).opacity(captionTextOpacity)
        let glassAlpha = captionBgOpacity < 0.05 ? 0.08 : min(0.95, captionBgOpacity * 0.92 + 0.24)
        return VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Circle()
                    .fill(Color(red: 0.655, green: 0.545, blue: 0.980))
                    .frame(width: 6.5, height: 6.5)
                Text("TapeMeet 悬浮字幕条预览 · \(Int(captionFontSize))pt · 背景 \(Int((captionBgOpacity * 100).rounded()))%")
                    .font(.system(size: 10.5, weight: .medium))
                    .foregroundStyle(Color(red: 0.914, green: 0.890, blue: 0.996).opacity(0.82))
                Spacer()
                if captionLocked {
                    Label("已锁定", systemImage: "lock.fill")
                        .font(.system(size: 10, weight: .medium))
                        .foregroundStyle(Color(red: 0.655, green: 0.545, blue: 0.980))
                }
            }
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Text("▍对方")
                    .font(.system(size: max(10.5, previewFont * 0.66), weight: .semibold))
                    .foregroundStyle(Color(red: 0.98, green: 0.55, blue: 0.24))
                Text("下周三前我们确认 Android 架构和发布节奏。")
                    .font(.system(size: previewFont, weight: .semibold))
                    .foregroundStyle(textColor)
                    .lineLimit(1)
            }
            Text("Let's confirm the Android architecture and release cadence before next Wednesday.")
                .font(.system(size: trFont, weight: .medium))
                .foregroundStyle(Color(red: 0.39, green: 0.88, blue: 0.92).opacity(captionTextOpacity))
                .lineLimit(1)
            if captionShowMe {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text("▍我")
                        .font(.system(size: max(10.5, previewFont * 0.66), weight: .semibold))
                        .foregroundStyle(Color(red: 1.0, green: 0.84, blue: 0.04))
                    Text("没问题，今晚我把跨端契约和 CI 全部验证完。")
                        .font(.system(size: max(11, previewFont * 0.84)))
                        .foregroundStyle(textColor.opacity(0.84))
                        .lineLimit(1)
                }
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 11)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(Color(red: 0.075, green: 0.051, blue: 0.149).opacity(glassAlpha))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .stroke(Color(red: 0.655, green: 0.545, blue: 0.980).opacity(captionBgOpacity < 0.05 ? 0.35 : 0.32), lineWidth: 1)
        )
        .padding(.vertical, 2)
    }

    private static func colorFromHex(_ hex: String) -> Color {
        var h = hex.trimmingCharacters(in: .whitespaces).uppercased()
        if h.hasPrefix("#") { h.removeFirst() }
        guard h.count == 6, let v = UInt32(h, radix: 16) else { return .white }
        return Color(
            red: Double((v >> 16) & 0xFF) / 255.0,
            green: Double((v >> 8) & 0xFF) / 255.0,
            blue: Double(v & 0xFF) / 255.0
        )
    }
}

// MARK: 翻译

private struct TranslateTab: View {
    var onTranslationChanged: () -> Void
    var onOpenConnection: () -> Void
    @AppStorage("captionTranslate") private var translate = "off"
    @AppStorage("captionTranslateEngine") private var trEngine = "llm"
    @AppStorage("captionTranslatePartial") private var trPartial = true
    @AppStorage("captionTranslateLLMModel") private var llmModel = TranslationSettings.defaultLLMModel
    @AppStorage("captionTranslateLLMTimeout") private var llmTimeout = 3.0
    @State private var sample = "下周三前我们把产品发布方案和预算再确认一下，有问题随时在群里同步。"
    @State private var probing = false
    @State private var probe: CaptionTranslator.ProbeResult?
    @State private var showFallbackModels = false

    private var boundTextModel: RoleBinding? {
        if BuildFlavor.current.isDev && UserDefaults.standard.bool(forKey: "settingsshotDemo") {
            return RoleBinding(endpoint: "https://demo-foundry-eu.services.ai.azure.com",
                               model: "claude-sonnet-5-5", wireFormat: .anthropic,
                               displayName: "claude-sonnet-5-5 (demo-foundry-eu · swedencentral)",
                               accountName: "demo-foundry-eu", location: "swedencentral")
        }
        let scope = Connection.current().activeScope
        return RoleSelectionStore.load(.aiText, scope: scope)
    }

    private var model: TranslationSettings.LLMModel? {
        let activeId = boundTextModel?.model ?? llmModel
        return TranslationSettings.llmModels.first { $0.id == activeId }
    }

    var body: some View {
        Form {
            Section {
                Picker("字幕翻译", selection: $translate) {
                    Text("不翻译（仅显示原文）").tag("off")
                    ForEach(TranslationSettings.languages, id: \.code) { l in Text("原文 + " + l.name).tag(l.code) }
                }
                .onChange(of: translate) { _, _ in onTranslationChanged() }
            } header: {
                SectionHeader("翻译模式", icon: "character.bubble")
            } footer: {
                Text("每句原文下方实时显示一行译文，按句子对齐。会议中修改立即生效，也可在浮动字幕窗右键随时切换。")
                    .settingsFootnote()
            }

            Section {
                ForEach(TranslationSettings.engines, id: \.code) { e in
                    ChoiceRow(selected: trEngine == e.code, title: e.name, note: e.note) {
                        trEngine = e.code; onTranslationChanged()
                    }
                }
                Toggle(isOn: $trPartial) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("长句未说完时先翻半句")
                        Text("边说边出快译，整句定稿后再补全与精译").font(.caption).foregroundStyle(.secondary)
                    }
                }
                .onChange(of: trPartial) { _, _ in onTranslationChanged() }
            } header: {
                SectionHeader("翻译策略", icon: "bolt.circle")
            }
            .disabled(translate == "off")

            if trEngine == "llm" {
                Section {
                    if let bound = boundTextModel, bound.isConfigured {
                        LabeledContent("当前精译模型") {
                            HStack(spacing: 8) {
                                Badge("连接页生效", .green)
                                Text(bound.model)
                                    .font(.callout.weight(.medium))
                                    .lineLimit(1)
                                Button("去连接页切换") { onOpenConnection() }
                                    .controlSize(.small)
                            }
                        }
                        DisclosureGroup("兜底模型列表（仅连接页未选定模型时生效）", isExpanded: $showFallbackModels) {
                            ForEach(TranslationSettings.llmModels, id: \.id) { mm in
                                ChoiceRow(selected: llmModel == mm.id, title: mm.name, note: mm.note,
                                          action: { llmModel = mm.id; onTranslationChanged() }) {
                                    Text(String(format: "约 %.1f 秒", mm.seconds))
                                        .font(.caption)
                                        .monospacedDigit()
                                        .foregroundStyle(mm.seconds > llmTimeout ? Color.orange : Color.secondary)
                                }
                            }
                        }
                    } else {
                        ForEach(TranslationSettings.llmModels, id: \.id) { mm in
                            ChoiceRow(selected: llmModel == mm.id, title: mm.name, note: mm.note,
                                      action: { llmModel = mm.id; onTranslationChanged() }) {
                                Text(String(format: "约 %.1f 秒", mm.seconds))
                                    .font(.caption)
                                    .monospacedDigit()
                                    .foregroundStyle(mm.seconds > llmTimeout ? Color.orange : Color.secondary)
                            }
                        }
                    }
                    LabeledContent("精译最大等待") {
                        HStack {
                            Slider(value: $llmTimeout, in: 1.5 ... 5, step: 0.5) { editing in if !editing { onTranslationChanged() } }
                                .frame(width: 180)
                            Text(String(format: "%.1f 秒", llmTimeout)).monospacedDigit().frame(width: 48, alignment: .trailing)
                        }
                    }
                    if let mm = model, mm.seconds > llmTimeout {
                        Label("\(mm.name) 平均耗时约 \(String(format: "%.1f", mm.seconds)) 秒，当前超时设为 \(String(format: "%.1f", llmTimeout)) 秒，部分句子将保留快译。",
                              systemImage: "exclamationmark.triangle.fill")
                            .font(.caption)
                            .foregroundStyle(.orange)
                    }
                } header: {
                    SectionHeader("上下文精译", icon: "sparkles")
                } footer: {
                    Text("优先使用你在「连接」页选择的「AI 文本与推理」模型，结合前 3 句上下文与会议标题精译；超时自动保留快译，字幕不卡顿。")
                        .settingsFootnote()
                }
                .disabled(translate == "off")
            }

            Section {
                TextField("试译句子", text: $sample, prompt: Text("输入一句话进行实测"), axis: .vertical)
                    .labelsHidden()
                    .multilineTextAlignment(.leading)
                    .lineLimit(1 ... 3)
                HStack(spacing: 10) {
                    Button {
                        Task { await runProbe() }
                    } label: {
                        Label(probing ? "正在试译…" : "试译这一句", systemImage: "play.circle")
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(probing || sample.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    if probing { ProgressView().controlSize(.small) }
                    Spacer()
                }
                if let p = probe {
                    if let q = p.quick { probeRow("快译 · Translator", q, p.quickSeconds) }
                    if let r = p.refined { probeRow("精译 · 上下文模型", r, p.refinedSeconds, slow: p.refinedSeconds > llmTimeout) }
                    if let e = p.error {
                        Label(e, systemImage: "xmark.octagon.fill").font(.caption).foregroundStyle(.red)
                    }
                }
            } header: {
                SectionHeader("在线试译", icon: "wand.and.stars")
            } footer: {
                Text("使用当前连接与翻译设置实测译文效果与耗时（首次获取令牌或建连可能多 1–2 秒）。").settingsFootnote()
            }
        }
        .formStyle(.grouped)
    }

    private func probeRow(_ title: String, _ text: String, _ secs: Double, slow: Bool = false) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack {
                Text(title).font(.caption.weight(.semibold))
                Spacer()
                Text(String(format: "%.2f 秒", secs) + (slow ? "（超出等待上限）" : ""))
                    .font(.caption)
                    .monospacedDigit()
                    .foregroundStyle(slow ? Color.orange : Color.secondary)
            }
            Text(text).textSelection(.enabled)
        }
        .padding(.vertical, 2)
    }

    private func runProbe() async {
        probing = true; defer { probing = false }
        var s = TranslationSettings.load()
        s.engine = trEngine
        let mode = translate == "off" ? "auto" : translate
        let to = TranslationSettings.target(for: sample, mode: mode) ?? (mode == "auto" ? "en" : mode)
        let text = sample
        probe = await CaptionTranslator(settings: s).probe(text, to: to)
    }
}

// MARK: 通用

private struct GeneralTab: View {
    private let flavor = BuildFlavor.current
    @AppStorage("autoRecord") private var auto = BuildFlavor.current.autoRecordDefault
    @AppStorage("onlineMicOnly") private var onlineMicOnly = true
    @AppStorage("postTranscribe") private var postTranscribe = true
    @AppStorage("dockAssistant") private var dockAssistant = true
    @AppStorage("dockResizeMeeting") private var dockResize = true
    @AppStorage("dockAutoTile") private var dockAutoTile = false
    @AppStorage("dockPanelShare") private var dockShare = SideBySide.defaultShare
    @AppStorage("recordingsDir") private var savedDirPath = ""
    @State private var axTrusted = MeetingDock.trusted
    @State private var micGranted = AVCaptureDevice.authorizationStatus(for: .audio) == .authorized
    @State private var screenGranted = CGPreflightScreenCaptureAccess()
    @State private var login = SMAppService.mainApp.status == .enabled
    @State private var loginError = ""

    var onAutoChanged: () -> Void
    var onRecordingsDirChanged: (URL) -> Void

    private var currentDir: URL {
        savedDirPath.isEmpty ? flavor.defaultRecordingsDir : URL(fileURLWithPath: savedDirPath)
    }

    var body: some View {
        Form {
            if flavor.isDev {
                Section {
                    Label("开发版隔离模式：录音存到 ~/Documents/TapeMeet-dev，默认关闭自动录音且不注册登录项。",
                          systemImage: "hammer.fill")
                        .font(.callout)
                        .foregroundStyle(.orange)
                }
            }

            Section {
                Toggle("开会时自动开始录音", isOn: $auto)
                    .onChange(of: auto) { _, _ in onAutoChanged() }
                Toggle("只录线上会议里的我（会议软件静音时不录麦克风）", isOn: $onlineMicOnly)
                Toggle("会后自动快速转录并重出一图流与 Markdown 总结", isOn: $postTranscribe)
            } header: {
                SectionHeader("录音与会后整理", icon: "record.circle")
            } footer: {
                Text("支持自动检测 Teams、腾讯会议、飞书、Zoom、Webex、钉钉等会议开始，结束 8 秒后自动停止。会中手动停止后，该场会议不会再次自动触发。")
                    .settingsFootnote()
            }

            Section {
                Toggle("开会时自动打开会中助手窗口", isOn: $dockAssistant)
                Toggle("自动排成一屏两栏（会议窗口左 · 助手右）", isOn: $dockAutoTile)
                    .disabled(!dockAssistant)
                Toggle("同时调整会议窗口位置与宽度", isOn: $dockResize)
                    .disabled(!dockAssistant || !dockAutoTile)
                Picker("助手栏宽度比例", selection: $dockShare) {
                    ForEach(SideBySide.shares, id: \.value) { Text($0.label).tag($0.value) }
                }
                .disabled(!dockAssistant || !dockAutoTile)

                LabeledContent("系统权限自检") {
                    HStack(spacing: 8) {
                        StatusPill(text: micGranted ? "麦克风 ✓" : "麦克风未授权", color: micGranted ? .green : .orange)
                        StatusPill(text: screenGranted ? "录屏音频 ✓" : "录屏音频未授权", color: screenGranted ? .green : .orange)
                        StatusPill(text: axTrusted ? "辅助功能 ✓" : "辅助功能未授权", color: axTrusted ? .green : .orange)
                        if !axTrusted || !micGranted || !screenGranted {
                            Button("刷新 / 授权") {
                                if !axTrusted { MeetingDock.requestTrust() }
                                if !micGranted {
                                    AVCaptureDevice.requestAccess(for: .audio) { ok in
                                        DispatchQueue.main.async { micGranted = ok }
                                    }
                                }
                                if !screenGranted { _ = CGRequestScreenCaptureAccess() }
                                DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) {
                                    axTrusted = MeetingDock.trusted
                                    micGranted = AVCaptureDevice.authorizationStatus(for: .audio) == .authorized
                                    screenGranted = CGPreflightScreenCaptureAccess()
                                }
                            }
                            .controlSize(.small)
                        }
                    }
                }
                .onAppear {
                    axTrusted = MeetingDock.trusted
                    micGranted = AVCaptureDevice.authorizationStatus(for: .audio) == .authorized
                    screenGranted = CGPreflightScreenCaptureAccess()
                }
            } header: {
                SectionHeader("会中助手与窗口分屏", icon: "rectangle.split.2x1")
            } footer: {
                Text("TapeMeet 会按显示器记住你摆好的窗口位置；自动两栏移动会议窗口需要 macOS 辅助功能权限，未授权时仍可正常定位助手窗口。")
                    .settingsFootnote()
            }

            Section {
                Toggle("登录 macOS 时自动启动 TapeMeet", isOn: Binding(get: { login }, set: { v in
                    do {
                        if v { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() }
                        loginError = ""
                    } catch {
                        loginError = error.localizedDescription
                    }
                    login = SMAppService.mainApp.status == .enabled
                }))
                .disabled(!flavor.mayRegisterLoginItem)
                if !loginError.isEmpty {
                    Text(loginError).font(.caption).foregroundStyle(.red)
                }

                LabeledContent("录音与总结目录") {
                    HStack(spacing: 8) {
                        Button((currentDir.path as NSString).abbreviatingWithTildeInPath) {
                            try? FileManager.default.createDirectory(at: currentDir, withIntermediateDirectories: true)
                            NSWorkspace.shared.open(currentDir)
                        }
                        .buttonStyle(.link)
                        .foregroundStyle(BrandPalette.adaptiveAccent)
                        .lineLimit(1)
                        .truncationMode(.middle)
                        Button("更改…") { pickFolder() }
                            .controlSize(.small)
                        if !savedDirPath.isEmpty {
                            Button("恢复默认") {
                                savedDirPath = ""
                                onRecordingsDirChanged(flavor.defaultRecordingsDir)
                            }
                            .controlSize(.small)
                        }
                    }
                }
            } header: {
                SectionHeader("系统与本机存储", icon: "folder.badge.gearshape")
            } footer: {
                Text("每场会议的三轨无损录音（对方、我、混合）、实时字幕（_captions.md）、一图流（_overview.png）与总结（_summary.md）全部保存在该本机目录。")
                    .settingsFootnote()
            }
        }
        .formStyle(.grouped)
    }

    private func pickFolder() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = true
        panel.directoryURL = currentDir
        panel.prompt = "选择录音目录"
        NSApp.activate(ignoringOtherApps: true)
        if panel.runModal() == .OK, let url = panel.url {
            savedDirPath = url.path
            onRecordingsDirChanged(url)
        }
    }
}

// MARK: 关于与快捷键

private struct AboutTab: View {
    private let flavor = BuildFlavor.current
    @State private var resetDone = false

    private var versionText: String {
        let ver = Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "3.0.0"
        let build = Bundle.main.infoDictionary?["CFBundleVersion"] as? String ?? "30000"
        return "v\(ver) (Build \(build))"
    }

    private let shortcuts: [(keys: String, title: String, note: String)] = [
        ("⌃⌥R", "一键开始 / 停止录音", "自动识别当前会议窗口，无会议时开始现场录音"),
        ("⌃⌥W", "打开 / 收起会中助手", "查看实时字幕、总结、AI 画板与问答"),
        ("⌃⌥P", "暂停 / 继续录入", "闲聊不录，静音占位且不进字幕与纪要"),
        ("⌃⌥N", "记一条会中笔记", "自动附带当前时间戳并参与会后总结"),
        ("⌃⌥A", "向 AI 提问", "基于当前会议上下文或联网起草回答"),
        ("⌃⌥1 – 4", "一键标记这一刻", "分别标记 重点 / 待办 / 决定 / 问题"),
    ]

    var body: some View {
        Form {
            Section {
                VStack(spacing: 10) {
                    AppBrandIcon(size: 72)
                    Text(flavor.displayName)
                        .font(.title.weight(.bold))
                    HStack(spacing: 8) {
                        Badge(versionText, BrandPalette.adaptiveAccent)
                        Badge(flavor.isDev ? "Dev Build" : "Public Release", flavor.isDev ? .orange : .green)
                    }
                    Text("本地优先、跨平台的会议录音、实时双语字幕、共享屏幕解读与 AI 会议纪要助手")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.center)
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 12)
            }

            Section {
                privacyRow("internaldrive", BrandPalette.adaptiveAccent, "录音与纪要仅存本机", "所有 FLAC 音频、截图与 Markdown 总结只保存在你的本地文件夹，不自动上传私有云。")
                privacyRow("key.fill", BrandPalette.secondary, "密钥安全隔离", "API Key 仅存入 macOS 系统钥匙串；Azure CLI 模式全程使用短期 Entra ID 令牌，零密钥落地。")
                privacyRow("lock.shield", .green, "开源透明 · 零遥测", "不含任何隐藏遥测、个人账号或私域路径，可自行审计和重新编译打包。")
            } header: {
                SectionHeader("隐私与安全承诺", icon: "hand.raised")
            }

            Section {
                ForEach(shortcuts, id: \.keys) { item in
                    HStack(spacing: 12) {
                        Text(item.keys)
                            .font(.system(.caption, design: .monospaced).weight(.semibold))
                            .padding(.horizontal, 8)
                            .padding(.vertical, 3)
                            .background(RoundedRectangle(cornerRadius: 6).fill(Color(nsColor: .controlBackgroundColor)))
                            .overlay(RoundedRectangle(cornerRadius: 6).stroke(Color(nsColor: .separatorColor)))
                            .frame(width: 78, alignment: .center)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(item.title).font(.callout.weight(.medium))
                            Text(item.note).font(.caption).foregroundStyle(.secondary)
                        }
                        Spacer()
                    }
                    .padding(.vertical, 1)
                }
            } header: {
                SectionHeader("全局快捷键", icon: "keyboard")
            }

            Section {
                HStack(spacing: 10) {
                    Button {
                        let dir = UserDefaults.standard.string(forKey: "recordingsDir").map { URL(fileURLWithPath: $0) } ?? flavor.defaultRecordingsDir
                        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
                        NSWorkspace.shared.open(dir)
                    } label: {
                        Label("打开录音文件夹", systemImage: "folder")
                    }
                    Button {
                        var look = CaptionAppearance()
                        look.reset()
                        resetDone = true
                        DispatchQueue.main.asyncAfter(deadline: .now() + 2) { resetDone = false }
                    } label: {
                        Label(resetDone ? "已恢复默认字幕外观 ✓" : "重置字幕外观与位置", systemImage: "arrow.counterclockwise")
                    }
                    Spacer()
                }
            } header: {
                SectionHeader("维护与快捷操作", icon: "wrench.and.screwdriver")
            }
        }
        .formStyle(.grouped)
    }

    private func privacyRow(_ icon: String, _ color: Color, _ title: String, _ detail: String) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: icon)
                .font(.system(size: 14, weight: .semibold))
                .foregroundStyle(color)
                .frame(width: 24, height: 24)
                .background(RoundedRectangle(cornerRadius: 6).fill(color.opacity(0.12)))
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.callout.weight(.medium))
                Text(detail).font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.vertical, 2)
    }
}

private extension View {
    func settingsFootnote() -> some View {
        font(BrandType.footnote)
            .foregroundStyle(.secondary)
            .lineSpacing(2.5)
            .multilineTextAlignment(.leading)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
    }
}

// MARK: Settings Root View & Window Controller

struct SettingsView: View {
    enum Tab: String, CaseIterable, Identifiable {
        case connection, captions, translate, general, about
        var id: String { rawValue }
        var title: String {
            switch self {
            case .connection: return "连接与模型"
            case .captions: return "实时字幕"
            case .translate: return "双语翻译"
            case .general: return "通用与录音"
            case .about: return "关于 TapeMeet"
            }
        }
        var subtitle: String {
            switch self {
            case .connection: return "Azure · 网关 · 本机"
            case .captions: return "引擎 · 提醒 · 看屏"
            case .translate: return "快译 · 上下文精译"
            case .general: return "自动录 · 分屏 · 存储"
            case .about: return "版本 · 隐私 · 快捷键"
            }
        }
        var icon: String {
            switch self {
            case .connection: return "link"
            case .captions: return "captions.bubble.fill"
            case .translate: return "character.bubble.fill"
            case .general: return "gearshape.fill"
            case .about: return "sparkles"
            }
        }
        var tint: Color {
            switch self {
            case .connection: return BrandPalette.adaptiveAccent
            case .captions: return Color(red: 0.04, green: 0.65, blue: 0.85)
            case .translate: return Color(red: 0.48, green: 0.36, blue: 0.92)
            case .general: return Color(red: 0.42, green: 0.46, blue: 0.53)
            case .about: return Color(red: 0.08, green: 0.72, blue: 0.52)
            }
        }
    }

    @ObservedObject var m: SettingsModel
    var openLook: () -> Void
    var onAutoChanged: () -> Void
    var onTranslationChanged: () -> Void
    var onLookChanged: () -> Void
    var onRecordingsDirChanged: (URL) -> Void

    private var versionString: String {
        Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "3.0.0"
    }

    var body: some View {
        HStack(spacing: 0) {
            sidebar
                .frame(width: 220)
                .background(Color(nsColor: .controlBackgroundColor))
            Divider()
            detailPane
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(Color(nsColor: .windowBackgroundColor))
        }
        .frame(minWidth: 840, idealWidth: 900, minHeight: 680, idealHeight: 740)
        .tint(BrandPalette.adaptiveAccent)
    }

    private var sidebar: some View {
        VStack(alignment: .leading, spacing: 0) {
            // 品牌头部
            HStack(spacing: 11) {
                AppBrandIcon(size: 38)
                VStack(alignment: .leading, spacing: 2) {
                    Text(BuildFlavor.current.displayName)
                        .font(.system(size: 15, weight: .bold))
                    Text("v\(versionString)")
                        .font(.caption2.monospacedDigit())
                        .foregroundStyle(.secondary)
                }
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 16)
            .padding(.top, 16)
            .padding(.bottom, 14)

            Divider().padding(.horizontal, 12).padding(.bottom, 10)

            // 导航菜单项
            VStack(spacing: 4) {
                ForEach(Tab.allCases) { tab in
                    sidebarItem(tab)
                }
            }
            .padding(.horizontal, 10)

            Spacer(minLength: 0)

            // 底部本地存储与隐私标识
            VStack(alignment: .leading, spacing: 4) {
                Divider().padding(.bottom, 6)
                HStack(spacing: 6) {
                    Image(systemName: "lock.shield.fill")
                        .font(.caption)
                        .foregroundStyle(BrandPalette.secondary)
                    Text("本地优先 · 密钥隔离")
                        .font(.caption2.weight(.medium))
                        .foregroundStyle(.secondary)
                }
                Text("录音与纪要仅保存在本机")
                    .font(.caption2)
                    .foregroundStyle(.tertiary)
            }
            .padding(.horizontal, 16)
            .padding(.bottom, 14)
        }
    }

    private func sidebarItem(_ tab: Tab) -> some View {
        let selected = m.tab == tab
        return Button {
            m.tab = tab
        } label: {
            HStack(spacing: 10) {
                ZStack {
                    RoundedRectangle(cornerRadius: 7.5, style: .continuous)
                        .fill(selected ? BrandPalette.adaptiveAccent : Color.primary.opacity(0.065))
                        .frame(width: 28, height: 28)
                    Image(systemName: tab.icon)
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(selected ? Color.white : Color.secondary)
                }
                VStack(alignment: .leading, spacing: 1.5) {
                    Text(tab.title)
                        .font(.system(size: 13, weight: selected ? .semibold : .medium))
                        .foregroundStyle(selected ? BrandPalette.adaptiveAccent : Color.primary.opacity(0.88))
                    Text(tab.subtitle)
                        .font(.system(size: 11))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
                Spacer(minLength: 4)
                if tab == .connection {
                    let ok = Connection.current().hasActiveConfig()
                    Circle()
                        .fill(ok ? Color.green : Color.orange)
                        .frame(width: 7, height: 7)
                        .help(ok ? "连接已就绪" : "尚未完成连接配置")
                }
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 8.5)
            .background(
                RoundedRectangle(cornerRadius: 9.5, style: .continuous)
                    .fill(selected ? BrandPalette.adaptiveSoftFill : Color.clear)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 9.5, style: .continuous)
                    .stroke(selected ? BrandPalette.adaptiveSoftBorder : Color.clear, lineWidth: 1)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    @ViewBuilder
    private var detailPane: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                Text(m.tab.title)
                    .font(BrandType.pageTitle)
                Text("·")
                    .font(BrandType.pageSubtitle)
                    .foregroundStyle(.tertiary)
                Text(m.tab.subtitle)
                    .font(BrandType.pageSubtitle)
                    .foregroundStyle(.secondary)
                Spacer()
            }
            .padding(.horizontal, 22)
            .padding(.vertical, 14)
            .background(Color(nsColor: .windowBackgroundColor))
            Divider()
            Group {
                switch m.tab {
                case .connection:
                    ConnectionTab()
                case .captions:
                    CaptionsTab(m: m, openLook: openLook, onLookChanged: onLookChanged,
                                onOpenConnection: { m.tab = .connection })
                case .translate:
                    TranslateTab(onTranslationChanged: onTranslationChanged,
                                 onOpenConnection: { m.tab = .connection })
                case .general:
                    GeneralTab(onAutoChanged: onAutoChanged, onRecordingsDirChanged: onRecordingsDirChanged)
                case .about:
                    AboutTab()
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }
}

@MainActor
final class SettingsWindow: NSObject, NSWindowDelegate {
    private var window: NSWindow?
    private let model = SettingsModel()
    var openLook: () -> Void = {}
    var onAutoChanged: () -> Void = {}
    var onTranslationChanged: () -> Void = {}
    var onLookChanged: () -> Void = {}
    var onRecordingsDirChanged: (URL) -> Void = { _ in }

    private func rootView() -> SettingsView {
        SettingsView(
            m: model,
            openLook: { [weak self] in self?.openLook() },
            onAutoChanged: { [weak self] in self?.onAutoChanged() },
            onTranslationChanged: { [weak self] in self?.onTranslationChanged() },
            onLookChanged: { [weak self] in self?.onLookChanged() },
            onRecordingsDirChanged: { [weak self] dir in self?.onRecordingsDirChanged(dir) }
        )
    }

    func show(tab: SettingsView.Tab? = nil) {
        if let tab { model.tab = tab }
        if window == nil {
            let host = NSHostingController(rootView: rootView())
            let w = NSWindow(contentViewController: host)
            w.title = BuildFlavor.current.displayName + " 设置"
            w.styleMask = [.titled, .closable, .miniaturizable, .resizable]
            w.minSize = NSSize(width: 840, height: 680)
            w.setContentSize(NSSize(width: 900, height: 740))
            w.isReleasedWhenClosed = false
            w.delegate = self
            w.center()
            window = w
        }
        NSApp.setActivationPolicy(.regular)          // 有窗口时出现在 Dock 和 ⌘Tab，关掉后恢复为菜单栏程序
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
    }

    /// 开发版截图自检（`-settingsshot <目录>`）：每个标签页画成 settings-<tab>.png。
    func snapshot(to dir: URL, dark: Bool, done: @escaping () -> Void) {
        Task { @MainActor in
            for tab in SettingsView.Tab.allCases {
                model.tab = tab
                let h = CGFloat(max(740, UserDefaults.standard.integer(forKey: "settingsshotHeight")))
                let host = NSHostingView(rootView: rootView().frame(width: 900, height: h))
                let w = NSWindow(contentRect: NSRect(x: -4000, y: 0, width: 900, height: h + 28),
                                 styleMask: [.titled], backing: .buffered, defer: false)
                w.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
                w.contentView = host
                w.orderFrontRegardless()
                try? await Task.sleep(for: .milliseconds(600))
                host.layoutSubtreeIfNeeded()
                if let rep = host.bitmapImageRepForCachingDisplay(in: host.bounds) {
                    host.cacheDisplay(in: host.bounds, to: rep)
                    try? rep.representation(using: .png, properties: [:])?.write(to: dir.appendingPathComponent("settings-\(tab.rawValue).png"))
                }
                w.orderOut(nil)
            }
            done()
        }
    }

    func windowWillClose(_: Notification) { NSApp.setActivationPolicy(.accessory) }
}
