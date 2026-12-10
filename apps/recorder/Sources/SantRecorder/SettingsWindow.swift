import AppKit
import RecorderCore
import ServiceManagement
import SwiftUI

/// 「设置…」窗口：连接 / 实时字幕 / 翻译 / 通用。
/// 所有偏好存在本机 UserDefaults（API Key 存在钥匙串），改了立即生效。
@MainActor
final class SettingsModel: ObservableObject {
    @Published var captionEngine = UserDefaults.standard.string(forKey: "captionRealtimeBackend") ?? "mai"

    func setCaptionEngine(_ e: String) {
        captionEngine = e
        UserDefaults.standard.set(e, forKey: "captionRealtimeBackend")
        UserDefaults.standard.set(e == "speech" ? "azure" : e == "local" ? "local" : "realtime", forKey: "captionEngine")
    }
}

// MARK: 2.17 共用的小部件

private struct Badge: View {
    let text: String
    var color: Color = .accentColor
    init(_ text: String, _ color: Color = .accentColor) { self.text = text; self.color = color }
    var body: some View {
        Text(text).font(.caption2.weight(.semibold)).padding(.horizontal, 6).padding(.vertical, 1.5)
            .background(Capsule().fill(color.opacity(0.15))).foregroundStyle(color)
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
                    .foregroundStyle(selected ? Color.accentColor : Color.secondary).padding(.top, 1)
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Text(title).fontWeight(selected ? .semibold : .regular)
                        ForEach(badges, id: \.0) { Badge($0.0, $0.1) }
                    }
                    Text(note).font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 8)
                trailing()
            }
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

// MARK: 实时字幕

private struct CaptionsTab: View {
    @ObservedObject var m: SettingsModel
    var openLook: () -> Void
    var onLookChanged: () -> Void
    // 2.10：缺省关。字幕随时可以在菜单栏「实时字幕」（⌘C）打开，录不录音都行。
    @AppStorage("liveCaptions") private var captionsOn = false
    @AppStorage("echoCancel") private var echoCancel = true
    @AppStorage("captionDelay") private var delay = "low"
    @AppStorage("captionLanguage") private var language = "zh"
    @AppStorage("captionMaxSegmentSeconds") private var maxSegment = 10.0
    @AppStorage("liveCaptionRemoteRows") private var remoteRows = 3
    @AppStorage("liveCaptionMeRows") private var meRows = 2
    @AppStorage("mentionAlerts") private var mentions = true
    @AppStorage("mentionNotify") private var mentionNotify = true
    @AppStorage("autoAnswerQuestions") private var autoAnswer = true
    @AppStorage("mentionExtraNames") private var extraNames = ""
    @AppStorage("screenModel") private var screenModel = ScreenReader.defaultModel
    @AppStorage("screenAuto") private var screenAuto = true
    @AppStorage("companionRecapModel") private var recapModel = CompanionSettings.defaultRecapModel

    /// 2.17：五种实时识别。说明里的数字是 2026-11-18 在 Mac 上用同一段 60 秒会议录音实测的。
    static let engines: [(id: String, name: String, badges: [(String, Color)], note: String)] = [
        ("mai", "MAI-Transcribe-2-Streaming", [("推荐", .accentColor), ("预览", .orange)],
         "微软 MAI 流式转写。首字约 0.6 秒，最快；识别语言选「自动」时中英夹杂也能认。不分对方的不同说话人。"),
        ("speech", "Azure Speech 实时转写", [],
         "能把对方分成「对方 1、对方 2…」；整句定稿比 MAI 慢。"),
        ("whisper", "gpt-realtime-whisper", [],
         "OpenAI 实时转写，可调延迟，识别稳；比 MAI 慢几秒。"),
        ("live", "gpt-live-transcribe", [("2026-07 新", .green)],
         "OpenAI 最新实时转写。实测中文专有名词错得比 MAI 多（「三菱」「敌人」），先当备选。"),
        ("local", "本机识别", [],
         "不连网、不计费；需要 macOS 26，准确率最低。"),
    ]
    private let delays: [(String, String)] = [("minimal", "最快"), ("low", "低（缺省）"), ("medium", "中"), ("high", "高")]
    static let languages: [(code: String, name: String, speech: String)] = [
        ("", "自动识别（中英夹杂时选）", "zh-CN"), ("zh", "中文", "zh-CN"), ("en", "英文", "en-US"), ("ja", "日文", "ja-JP"),
    ]

    var body: some View {
        Form {
            Section {
                Toggle("开会时自动弹出浮动字幕条（缺省关：会中助手里一直有字幕，后台照样记录）", isOn: $captionsOn)
            } footer: {
                Text("不录音时也能看：菜单栏点「实时字幕」，字幕听这台 Mac 播放的声音和麦克风，不录音、不存文件。这一页改了立即生效，不用点保存。")
                    .settingsFootnote()
            }

            Section {
                Toggle("外放时消掉麦克风里的对方声音（回声消除）", isOn: $echoCancel)
            } footer: {
                Text("用扬声器开会时，麦克风会把对方的声音再录一遍。打开后（默认），在本机拿「对方」那一路当参考，把它从麦克风里声学上减掉（WebRTC AEC3），只留你说的话：会中字幕里「我」不再被对方说话时的静音门砍掉，两人同时说也能出字；会后转录前也先消一遍，按文字去重照旧兜底。实测外放回声压低 22–27 dB；戴耳机时没影响。不多花钱，本机计算约 1–2% 单核。回声没消干净时自动退回原来的静音门。会中设置下一场录音生效。")
                    .settingsFootnote()
            }

            Section {
                ForEach(Self.engines, id: \.id) { e in
                    ChoiceRow(selected: m.captionEngine == e.id, title: e.name, badges: e.badges, note: e.note,
                              action: { m.setCaptionEngine(e.id) }) {
                        if e.id == "whisper", m.captionEngine == "whisper" {
                            Picker("延迟", selection: $delay) { ForEach(delays, id: \.0) { Text($0.1).tag($0.0) } }
                                .labelsHidden().fixedSize()
                        }
                    }
                }
            } header: {
                Text("识别引擎")
            } footer: {
                Text("连不上时自动往下换（MAI → Azure Speech → whisper → 本机），字幕和录音都不中断。开着字幕时改引擎：在菜单栏关掉字幕再打开就生效。")
                    .settingsFootnote()
            }

            Section("识别") {
                Picker("识别语言", selection: Binding(get: { language }, set: { v in
                    language = v
                    UserDefaults.standard.set(Self.languages.first { $0.code == v }?.speech ?? "zh-CN", forKey: "liveCaptionLanguage")
                })) {
                    ForEach(Self.languages, id: \.code) { Text($0.name).tag($0.code) }
                }
                LabeledContent("一句最长") {
                    HStack {
                        Slider(value: $maxSegment, in: 6 ... 15, step: 1).frame(width: 180)
                        Text("\(Int(maxSegment)) 秒").monospacedDigit().frame(width: 40, alignment: .trailing)
                    }
                }
                Text("平时按句号和停顿断句；一直不停的长句到这个长度就切。越长译文越完整，但要等更久才定稿。Azure Speech 和本机识别不用「自动」，按中文认。")
                    .settingsFootnote()
            }

            Section("显示") {
                Stepper("对方显示 \(remoteRows) 句", value: $remoteRows, in: 1 ... 8).onChange(of: remoteRows) { _, _ in onLookChanged() }
                Stepper("我显示 \(meRows) 句", value: $meRows, in: 1 ... 8).onChange(of: meRows) { _, _ in onLookChanged() }
                LabeledContent("颜色、字号、背景、锁定位置") { Button("字幕外观…") { openLook() } }
            }

            Section {
                // 2.13：会上点名提醒 + 「到哪了」。
                Toggle("有人点名问我、请我确认、给我派活时弹卡片", isOn: $mentions)
                Picker("「到哪了」总结模型", selection: $recapModel) {
                    ForEach(CompanionSettings.recapModels, id: \.id) { Text($0.name).tag($0.id) }
                }
                if let rm = CompanionSettings.recapModels.first(where: { $0.id == recapModel }), !rm.note.isEmpty {
                    Text(rm.note).settingsFootnote()
                }
                Toggle("别人提问时帮我起草回答（会上内容 + 联网搜索）", isOn: $autoAnswer)
                Text("客户或同事在会上问产品、价格、时间、方案这类问题时，自动按会上说过的和屏幕上的内容、需要时再联网查，起草一个能直接说的回答（带出处），悄悄放进会中助手「问 AI」（页签上有数字），不弹卡片。点名问你、或你点了某句「答」时才弹一张卡片，15 秒自己收。每场约多几分钱。").settingsFootnote()
                Text(WebIQ.loadKey() != nil ? "联网搜索用「连接」页的 API Key（WebIQ，约 1 秒搜完）。"
                     : "在「连接」页填了 API Key 就用 WebIQ 联网（约 1 秒搜完）；不填用 Azure 自带的联网搜索（慢，常要十几秒以上）。").settingsFootnote()
                if mentions {
                    Toggle("同时发系统通知", isOn: $mentionNotify)
                    LabeledContent("别的叫法") {
                        TextField("", text: $extraNames, prompt: Text("逗号分隔，例如 Alex, 小明")).frame(maxWidth: 260)
                    }
                }
            } header: {
                Text("会上提醒")
            } footer: {
                Text("在这里填你的常用称呼，有人点名问你时弹出卡片；只是提到你、替你转述的不弹。开着字幕时才有；随时按 ⌃⌥W 看现在在谈什么、问我的有几条没答。「到哪了」由下面选的大模型总结（字幕 + 共享屏幕的页）。")
                    .settingsFootnote()
            }

            Section {
                // 2.19：看共享屏幕。2.20：录会议软件时自动看它的会议窗口。
                Toggle("录会议软件时自动看会议窗口", isOn: $screenAuto)
                Picker("看图模型", selection: $screenModel) {
                    ForEach(ScreenReader.models, id: \.id) { Text($0.name).tag($0.id) }
                    Text("只截图和 OCR，不调模型").tag("")
                }
                if let mm = ScreenReader.models.first(where: { $0.id == screenModel }) {
                    Text(mm.note).settingsFootnote()
                }
            } header: {
                Text("看共享屏幕")
            } footer: {
                Text("录 Teams、Zoom、飞书、腾讯会议等的时候，字幕一开就自动找这个 App 的会议窗口（会议窗口换了会跟过去，最小化时暂停）；找错了从菜单「换一个窗口…」自己点。现场录音或只听不录时，从菜单或「到哪了」点「看共享屏幕」。\n每秒看一眼，画面停住约 2 秒算一页。停留 8 秒的页把截图和字幕交给上面选的模型先看一次（以图为准，本机 OCR 只做提示）；翻到下一页时，再带上这页停留期间说的全部话总结一次（看到哪讲到哪）。录音结束时按时间插进字幕记录。截图和 pages.json 保存在本机录音目录的 <录音名>_screen/。")
                    .settingsFootnote()
            }
        }
        .formStyle(.grouped)
    }
}

// MARK: 连接（Azure CLI Entra ID / AAD + API 网关 Key）

/// 两种一等连接方式：
/// 1. Azure CLI（Entra ID / AAD）：免 API Key，经 `az login` 自动发现订阅下的 Cognitive Services / AI Foundry / Speech 资源与部署，按 4 桶归类。
/// 2. API 网关（Key）：填写 OpenAI 兼容地址 + Bearer Key，经 `GET /v1/models` 自动按 4 桶归类。
private struct ConnectionTab: View {
    @AppStorage(Connection.modeKey) private var mode = Connection.azInstalled ? Connection.Mode.azure.rawValue : Connection.Mode.key.rawValue
    @AppStorage(Connection.endpointKey) private var endpoint = WebIQ.defaultEndpoint
    @State private var key = ""
    @State private var saved = WebIQ.loadKey() != nil
    @State private var testing = false
    @State private var gatewayTest: Connection.Test?
    @State private var gatewayCatalog: DiscoveryCatalog = RoleSelectionStore.loadCatalog(scope: .gateway) ?? DiscoveryCatalog()
    @State private var gatewayBindings: [CapabilityBucket: RoleBinding] = Self.loadBindings(scope: .gateway)

    // Azure CLI (Entra ID / AAD) 状态
    @State private var cliChecking = false
    @State private var cliStatus: AzureCLIStatus?
    @State private var subscriptions: [AzureSubscription] = []
    @State private var selectedSubId: String = RoleSelectionStore.subscription()
    @State private var discovering = false
    @State private var discoveryMessage = ""
    @State private var discoveryIsError = false
    @State private var azureCatalog: DiscoveryCatalog = RoleSelectionStore.loadCatalog(scope: .azure) ?? DiscoveryCatalog()
    @State private var azureBindings: [CapabilityBucket: RoleBinding] = Self.loadBindings(scope: .azure)
    @State private var copiedLoginCmd = false

    private static func loadBindings(scope: RoleSelectionStore.Scope) -> [CapabilityBucket: RoleBinding] {
        var out: [CapabilityBucket: RoleBinding] = [:]
        for b in CapabilityBucket.allCases {
            if let v = RoleSelectionStore.load(b, scope: scope) { out[b] = v }
        }
        return out
    }

    private var activeMode: Connection.Mode {
        let m = Connection.Mode(rawValue: mode) ?? .azure
        return m == .key ? .key : .azure
    }

    private var activeScope: RoleSelectionStore.Scope {
        activeMode == .key ? .gateway : .azure
    }

    private var activeBindings: [CapabilityBucket: RoleBinding] {
        activeMode == .key ? gatewayBindings : azureBindings
    }

    var body: some View {
        Form {
            Section {
                statusCard
            }

            Section {
                Picker("连接方式", selection: Binding(
                    get: { activeMode.rawValue },
                    set: { mode = $0 }
                )) {
                    Text("Azure CLI (Entra ID / AAD)").tag(Connection.Mode.azure.rawValue)
                    Text("API 网关 (Key)").tag(Connection.Mode.key.rawValue)
                }
                .pickerStyle(.segmented)
                Text(activeMode == .azure
                     ? "零 API Key：复用本机 Azure CLI（az login）Entra ID 身份，自动列出订阅下的 AI Foundry / OpenAI / Speech 资源与部署。"
                     : "OpenAI 兼容网关模式：只需一个网关地址和 Bearer Key（支持 /v1/models、/v1/chat/completions、/v1/messages、/v1/realtime、/v1/audio/fast-transcriptions）。")
                    .settingsFootnote()
            } header: {
                Text("连接模式")
            }

            if activeMode == .azure {
                azureSection
            } else {
                gatewaySection
            }

            summarySection
        }
        .formStyle(.grouped)
        .task {
            if activeMode == .azure && cliStatus == nil {
                await checkCLI()
            }
        }
        .onChange(of: mode) { _, _ in
            if activeMode == .azure && cliStatus == nil {
                Task { await checkCLI() }
            }
        }
    }

    // MARK: Status Card

    private var statusCard: some View {
        let (icon, color, title, detail): (String, Color, String, String) = {
            if activeMode == .key {
                let norm = Connection.normalize(endpoint)
                if saved && !norm.isEmpty {
                    return ("checkmark.seal.fill", .green, "已配置 API 网关（Key）", norm)
                }
                return ("exclamationmark.triangle.fill", .orange, "尚未配置 API 网关", "填写 API 地址并保存 Key 后点击「测试连接」")
            } else {
                if case .loggedIn(let current, _) = cliStatus {
                    let configuredCount = azureBindings.values.filter(\.isConfigured).count
                    let subName = subscriptions.first(where: { $0.id == selectedSubId })?.name ?? current.name
                    let info = configuredCount > 0
                        ? "已登录 \(current.userName.isEmpty ? subName : current.userName) · 已配置 \(configuredCount)/4 项能力"
                        : "已登录 \(current.userName.isEmpty ? subName : current.userName) · 点击下方「加载 / 刷新 Azure 资源」"
                    return ("checkmark.shield.fill", configuredCount > 0 ? .green : .blue, "Azure CLI (Entra ID / AAD)", info)
                }
                if case .notInstalled = cliStatus {
                    return ("exclamationmark.triangle.fill", .orange, "未检测到 Azure CLI（az）", "请先安装 Azure CLI（brew install azure-cli），或切换到 API 网关模式")
                }
                if case .notLoggedIn = cliStatus {
                    return ("person.badge.key.fill", .orange, "Azure CLI 未登录", "请在终端执行 az login 后点击「重新检查」")
                }
                return ("person.badge.key.fill", .blue, "Azure CLI (Entra ID / AAD)", "正在检查本机 Azure 登录状态…")
            }
        }()
        return HStack(spacing: 12) {
            Image(systemName: icon).font(.system(size: 26)).foregroundStyle(color).frame(width: 34)
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.headline)
                Text(detail).font(.callout).foregroundStyle(.secondary).lineLimit(2)
            }
            Spacer()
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

            if !(cliStatus?.isLoggedIn ?? false) {
                HStack(spacing: 8) {
                    Text("az login")
                        .font(.system(.callout, design: .monospaced))
                        .padding(.horizontal, 8).padding(.vertical, 4)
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
                Picker("Azure 订阅", selection: Binding(
                    get: { selectedSubId },
                    set: { newVal in
                        selectedSubId = newVal
                        RoleSelectionStore.setSubscription(newVal)
                    }
                )) {
                    ForEach(subscriptions) { sub in
                        Text(sub.displayLabel).tag(sub.id)
                    }
                }
            }

            HStack(spacing: 10) {
                Button(discovering ? "正在加载 Azure 资源…" : "加载 / 刷新 Azure 资源") {
                    Task { await discoverAzureResources() }
                }
                .disabled(discovering || cliChecking || !(cliStatus?.isLoggedIn ?? false) || selectedSubId.isEmpty)
                if discovering { ProgressView().controlSize(.small) }
                if !discoveryMessage.isEmpty {
                    Text(discoveryMessage)
                        .font(.caption)
                        .foregroundStyle(discoveryIsError ? Color.red : Color.secondary)
                        .lineLimit(2)
                }
                Spacer()
            }
        } header: {
            Text("Azure 身份与订阅")
        } footer: {
            Text("通过 ARM 只读接口列出该订阅下的 Cognitive Services / AI Foundry / OpenAI / Speech 资源与模型部署，并按 4 类能力自动分组。权限由当前 Entra ID 账号控制，不在本地保存任何 API Key。")
                .settingsFootnote()
        }

        Section {
            ForEach(CapabilityBucket.allCases, id: \.self) { bucket in
                bucketPickerRow(bucket: bucket, scope: .azure, catalog: azureCatalog, bindings: $azureBindings)
            }
        } header: {
            Text("Azure 资源与模型分配（4 项能力）")
        } footer: {
            Text("每个模型会记住其所属的 Azure 资源 Endpoint 与协议格式（Claude 自动走 /anthropic/v1/messages，GPT / DeepSeek 等走 /openai/v1/chat/completions）。")
                .settingsFootnote()
        }
    }

    // MARK: Gateway (Key) Section

    @ViewBuilder
    private var gatewaySection: some View {
        Section {
            LabeledContent("API 地址") {
                TextField("", text: $endpoint, prompt: Text(WebIQ.placeholderEndpoint))
                    .textFieldStyle(.roundedBorder).frame(maxWidth: 320)
                    .onSubmit { endpoint = Connection.normalize(endpoint); gatewayTest = nil }
            }
            LabeledContent("API Key") {
                HStack {
                    SecureField("", text: $key, prompt: Text(saved ? "已保存在钥匙串（••••）" : "粘贴 Key，例如 sk-…"))
                        .textFieldStyle(.roundedBorder).frame(maxWidth: 230)
                        .onSubmit { saveGatewayKey() }
                    if !key.isEmpty {
                        Button("保存") { saveGatewayKey() }.keyboardShortcut(.defaultAction)
                    } else if saved {
                        Button("清除") { WebIQ.saveKey(""); saved = false; gatewayTest = nil }
                    }
                }
            }
            HStack(spacing: 10) {
                Button(testing ? "测试中…" : "测试连接并加载模型") { Task { await testGateway() } }
                    .disabled(testing || (!saved && key.isEmpty) || Connection.normalize(endpoint).isEmpty)
                if testing { ProgressView().controlSize(.small) }
                if let r = gatewayTest {
                    Image(systemName: r.ok ? "checkmark.circle.fill" : "xmark.octagon.fill")
                        .foregroundStyle(r.ok ? .green : .red)
                    Text(r.message + (r.ok ? String(format: " · %.1f 秒", r.seconds) : "")).font(.callout)
                }
                Spacer()
            }
        } header: {
            Text("API 网关地址与 Key")
        } footer: {
            Text("填写 OpenAI 兼容网关地址（例如 \(WebIQ.placeholderEndpoint)）。Key 只保存在这台 Mac 的系统钥匙串里，不写入配置文件。点击「测试连接并加载模型」后自动按 4 项能力归类。")
                .settingsFootnote()
        }

        Section {
            ForEach(CapabilityBucket.allCases, id: \.self) { bucket in
                bucketPickerRow(bucket: bucket, scope: .gateway, catalog: gatewayCatalog, bindings: $gatewayBindings)
            }
        } header: {
            Text("网关模型分配（4 项能力）")
        } footer: {
            Text("从网关 /v1/models 列表中自动归类。选定后立即生效，下一场会议开始使用。")
                .settingsFootnote()
        }
    }

    // MARK: Shared 4-Bucket Picker Row

    @ViewBuilder
    private func bucketPickerRow(bucket: CapabilityBucket, scope: RoleSelectionStore.Scope,
                                 catalog: DiscoveryCatalog, bindings: Binding<[CapabilityBucket: RoleBinding]>) -> some View {
        let options = catalog.options(for: bucket)
        let current = bindings.wrappedValue[bucket]
        VStack(alignment: .leading, spacing: 4) {
            if options.isEmpty {
                LabeledContent(bucket.title) {
                    if let current, current.isConfigured {
                        Text(current.displayName).foregroundStyle(.secondary)
                    } else {
                        Text(scope == .azure ? "未发现可用资源（点上方刷新）" : "未发现可用模型（先点测试连接）")
                            .font(.caption).foregroundStyle(.tertiary)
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
                        RoleSelectionStore.save(b, for: bucket, scope: scope)
                    }
                )
                Picker(bucket.title, selection: selectionId) {
                    ForEach(options) { opt in
                        Text(opt.displayName).tag(opt.id)
                    }
                }
                if let cur = bindings.wrappedValue[bucket],
                   let opt = options.first(where: { $0.endpoint == cur.endpoint && $0.model == cur.model && $0.wireFormat == cur.wireFormat }) {
                    HStack(spacing: 6) {
                        Text(bucket.subtitle)
                        if !opt.detail.isEmpty { Text("· " + opt.detail) }
                    }
                    .font(.caption2).foregroundStyle(.secondary)
                }
            }
        }
    }

    // MARK: Summary Section

    private var summarySection: some View {
        Section {
            usage("captions.bubble", CapabilityBucket.speechStreaming.title, describe(activeBindings[.speechStreaming]))
            usage("waveform", CapabilityBucket.fastTranscription.title, describe(activeBindings[.fastTranscription]))
            usage("sparkles", CapabilityBucket.aiText.title, describe(activeBindings[.aiText]))
            usage("rectangle.on.rectangle", CapabilityBucket.aiVision.title, describe(activeBindings[.aiVision]))
            usage("globe", "联网搜索", (saved && !Connection.normalize(endpoint).isEmpty) ? "WebIQ（网关 /v1/search）" : "Azure Responses（需 AI 文本模型）")
        } header: {
            Text("当前各能力配置")
        } footer: {
            Text("所有录音、实时字幕、会议总结（<录音名>_summary.md）与一图流均保存在本机录音文件夹。")
                .settingsFootnote()
        }
    }

    private func describe(_ b: RoleBinding?) -> String {
        guard let b, b.isConfigured else { return "未配置" }
        let host = AzureEndpointHelper.host(of: b.endpoint)
        return host.isEmpty ? b.model : "\(b.model) · \(host)"
    }

    private func usage(_ icon: String, _ what: String, _ via: String) -> some View {
        LabeledContent {
            Text(via).foregroundStyle(.secondary).lineLimit(1).truncationMode(.middle)
        } label: {
            Label(what, systemImage: icon)
        }
    }

    // MARK: Actions

    private func checkCLI() async {
        cliChecking = true; defer { cliChecking = false }
        let st = await AzureResourceDiscovery.checkCLIStatus()
        cliStatus = st
        if case .loggedIn(let current, let subs) = st {
            subscriptions = subs
            if selectedSubId.isEmpty || !subs.contains(where: { $0.id == selectedSubId }) {
                selectedSubId = current.id
                RoleSelectionStore.setSubscription(current.id)
            }
        } else {
            subscriptions = []
        }
    }

    private func discoverAzureResources() async {
        guard !selectedSubId.isEmpty else { return }
        discovering = true; defer { discovering = false }
        discoveryMessage = ""
        discoveryIsError = false
        RoleSelectionStore.setSubscription(selectedSubId)
        do {
            let catalog = try await AzureResourceDiscovery.discover(subscriptionId: selectedSubId)
            azureCatalog = catalog
            azureBindings = RoleSelectionStore.applyDefaults(from: catalog, scope: .azure)
            discoveryMessage = "发现 \(catalog.accountCount) 个资源、\(catalog.deploymentCount) 个部署（流式 \(catalog.speechStreaming.count) / 快转 \(catalog.fastTranscription.count) / 文本 \(catalog.aiText.count) / 视觉 \(catalog.aiVision.count)）"
        } catch {
            discoveryIsError = true
            discoveryMessage = error.localizedDescription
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
        if !key.isEmpty { saveGatewayKey(); return }
        guard let k = WebIQ.loadKey() else { return }
        endpoint = Connection.normalize(endpoint)
        let res = await Connection.test(endpoint: endpoint, key: k)
        gatewayTest = res
        if res.ok {
            let catalog = AzureResourceDiscovery.classifyGateway(endpoint: endpoint, models: res.models)
            gatewayCatalog = catalog
            gatewayBindings = RoleSelectionStore.applyDefaults(from: catalog, scope: .gateway)
        }
    }
}

// MARK: 翻译

private struct TranslateTab: View {
    var onTranslationChanged: () -> Void
    @AppStorage("captionTranslate") private var translate = "off"
    @AppStorage("captionTranslateEngine") private var trEngine = "llm"
    @AppStorage("captionTranslatePartial") private var trPartial = true
    @AppStorage("captionTranslateLLMModel") private var llmModel = TranslationSettings.defaultLLMModel
    @AppStorage("captionTranslateLLMTimeout") private var llmTimeout = 3.0
    @State private var sample = "你觉得三分之一多吗？下周我们跟 Azure 团队再对一下 MACC 的数字。"
    @State private var probing = false
    @State private var probe: CaptionTranslator.ProbeResult?

    private var model: TranslationSettings.LLMModel? { TranslationSettings.llmModels.first { $0.id == llmModel } }

    var body: some View {
        Form {
            Section {
                Picker("字幕翻译", selection: $translate) {
                    Text("不翻译（只显示原文）").tag("off")
                    ForEach(TranslationSettings.languages, id: \.code) { l in Text("原文 + " + l.name).tag(l.code) }
                }
                .onChange(of: translate) { _, _ in onTranslationChanged() }
            } footer: {
                Text("每句原文下面一行译文，按句子对齐。开会时改了立即生效；字幕窗右键也能开关。").settingsFootnote()
            }

            Section("怎么翻") {
                ForEach(TranslationSettings.engines, id: \.code) { e in
                    ChoiceRow(selected: trEngine == e.code, title: e.name, note: e.note) {
                        trEngine = e.code; onTranslationChanged()
                    }
                }
                Toggle(isOn: $trPartial) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("没说完先翻半句")
                        Text("长句边说边出译文，末尾几个词等说完再补；只用 Translator").font(.caption).foregroundStyle(.secondary)
                    }
                }
                .onChange(of: trPartial) { _, _ in onTranslationChanged() }
            }
            .disabled(translate == "off")

            if trEngine == "llm" {
                Section {
                    ForEach(TranslationSettings.llmModels, id: \.id) { mm in
                        ChoiceRow(selected: llmModel == mm.id, title: mm.name, note: mm.note,
                                  action: { llmModel = mm.id; onTranslationChanged() }) {
                            Text(String(format: "约 %.1f 秒", mm.seconds)).font(.caption).monospacedDigit()
                                .foregroundStyle(mm.seconds > llmTimeout ? Color.orange : Color.secondary)
                        }
                    }
                    LabeledContent("精译最多等") {
                        HStack {
                            Slider(value: $llmTimeout, in: 1.5 ... 5, step: 0.5) { editing in if !editing { onTranslationChanged() } }
                                .frame(width: 180)
                            Text(String(format: "%.1f 秒", llmTimeout)).monospacedDigit().frame(width: 48, alignment: .trailing)
                        }
                    }
                    if let mm = model, mm.seconds > llmTimeout {
                        Label("\(mm.name) 常要 \(String(format: "%.1f", mm.seconds)) 秒，现在最多等 \(String(format: "%.1f", llmTimeout)) 秒：很多句会只剩快译。",
                              systemImage: "exclamationmark.triangle.fill")
                            .font(.caption).foregroundStyle(.orange)
                    }
                } header: {
                    Text("精译模型")
                } footer: {
                    Text("使用你在「连接」页选择的文本模型（Azure CLI 或 API 网关），带前 3 句和会议背景做上下文精译；超时自动保留快译，字幕不会卡顿。")
                        .settingsFootnote()
                }
                .disabled(translate == "off")
            }

            Section {
                TextField("试译的句子", text: $sample, prompt: Text("输入一句话"), axis: .vertical)
                    .labelsHidden().multilineTextAlignment(.leading).lineLimit(1 ... 3)
                HStack {
                    Button(probing ? "正在翻…" : "试译这一句") { Task { await runProbe() } }.disabled(probing || sample.isEmpty)
                    if probing { ProgressView().controlSize(.small) }
                    Spacer()
                }
                if let p = probe {
                    if let q = p.quick { probeRow("快译 · Translator", q, p.quickSeconds) }
                    if let r = p.refined { probeRow("精译 · \(llmModel)", r, p.refinedSeconds, slow: p.refinedSeconds > llmTimeout) }
                    if let e = p.error { Text(e).font(.caption).foregroundStyle(.red) }
                }
            } header: {
                Text("试一下")
            } footer: {
                Text("用现在选的方式和模型翻一句，看译文和耗时（第一次要取 Azure 令牌，会慢 1–2 秒）。").settingsFootnote()
            }
        }
        .formStyle(.grouped)
    }

    private func probeRow(_ title: String, _ text: String, _ secs: Double, slow: Bool = false) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack {
                Text(title).font(.caption.weight(.semibold))
                Spacer()
                Text(String(format: "%.2f 秒", secs) + (slow ? "（超过最多等，会议里会只剩快译）" : ""))
                    .font(.caption).monospacedDigit().foregroundStyle(slow ? Color.orange : Color.secondary)
            }
            Text(text).textSelection(.enabled)
        }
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

private extension View {
    func settingsFootnote() -> some View {
        font(.caption).foregroundStyle(.secondary).multilineTextAlignment(.leading)
            .fixedSize(horizontal: false, vertical: true).frame(maxWidth: .infinity, alignment: .leading)
    }
}

private struct GeneralTab: View {
    private let flavor = BuildFlavor.current
    @AppStorage("autoRecord") private var auto = BuildFlavor.current.autoRecordDefault
    @AppStorage("onlineMicOnly") private var onlineMicOnly = true
    @AppStorage("dockAssistant") private var dockAssistant = true
    @AppStorage("dockResizeMeeting") private var dockResize = true
    @AppStorage("dockAutoTile") private var dockAutoTile = false
    @AppStorage("dockPanelShare") private var dockShare = SideBySide.defaultShare
    @State private var axTrusted = MeetingDock.trusted
    @State private var login = SMAppService.mainApp.status == .enabled
    @State private var loginError = ""
    var onAutoChanged: () -> Void
    private var dir: URL {
        UserDefaults.standard.string(forKey: "recordingsDir").map { URL(fileURLWithPath: $0) } ?? flavor.defaultRecordingsDir
    }
    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            if flavor.isDev {
                Label("开发版：录音存到 recordings-dev（导入任务不读），默认不自动录，不能设为登录时启动。",
                      systemImage: "hammer.fill")
                    .font(.callout).foregroundStyle(.orange)
            }
            Toggle("开会时自动录音", isOn: $auto).onChange(of: auto) { _, _ in onAutoChanged() }
            Text("Teams、腾讯会议、飞书、Zoom、Webex、钉钉进入会议时自动开始，会议结束 8 秒后自动停止。会中手动停止后，这场会议不会再自动录。")
                .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            Toggle("只录线上会议里的我", isOn: $onlineMicOnly)
            Text("线上会议里你在会议软件里静音时，麦克风这一路不录、也不出「我」的字幕，旁边的闲聊不会混进来；对方的声音照常录。开麦后马上恢复。现场会议不受影响。")
                .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            Toggle("开会时自动打开会中助手", isOn: $dockAssistant)
            Text("放在会议窗口所在的那块屏幕上（不是总在主屏）。会议窗口和助手怎么分屏你自己摆，AIME 按屏幕记住，下次开会照着摆（会议窗口也挪回你摆的位置）；会议在别的桌面时，只在你切过去那一下跟过去。现场录音放在你眼前那块屏幕上次的位置。")
                .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            Toggle("自动排成两栏（会议窗口左、助手右）", isOn: $dockAutoTile).disabled(!dockAssistant).padding(.leading, 18)
            Toggle("同时把会议窗口排到左边", isOn: $dockResize).disabled(!dockAssistant || !dockAutoTile).padding(.leading, 36)
            Picker("分屏比例", selection: $dockShare) {
                ForEach(SideBySide.shares, id: \.value) { Text($0.label).tag($0.value) }
            }
            .frame(maxWidth: 320).disabled(!dockAssistant || !dockAutoTile).padding(.leading, 36)
            HStack(spacing: 8) {
                Text("自动两栏：开录后会议窗口占左边（缺省 2/3）、助手占右边，拖中间分隔线两边一起变；把助手拖离屏幕右边就退出。不开时也可以随时点菜单「会议和助手一屏两栏」排一次，排好的样子会记住。挪会议窗口需要辅助功能权限，没有权限时只摆助手。")
                    .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                if dockAssistant && !axTrusted {
                    Button("授权…") { MeetingDock.requestTrust() }.controlSize(.small)
                }
            }
            .onAppear { axTrusted = MeetingDock.trusted }
            Toggle("登录时启动", isOn: Binding(get: { login }, set: { v in
                do { if v { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() }; loginError = "" }
                catch { loginError = error.localizedDescription }
                login = SMAppService.mainApp.status == .enabled
            }))
            .disabled(!flavor.mayRegisterLoginItem)
            if !loginError.isEmpty { Text(loginError).font(.caption).foregroundStyle(.red) }
            Divider()
            LabeledContent("录音保存在") {
                Button((dir.path as NSString).abbreviatingWithTildeInPath) { NSWorkspace.shared.open(dir) }.buttonStyle(.link)
            }
            Text(Personal.isPublic ? "每场录音（对方、我、混合）和会议总结（<录音名>_summary.md）都在这个文件夹里，只存在本机。"
                 : "每场三个文件（对方、我、混合）加一个说明；录音转录进 Obsidian 后由清理任务处理。")
                .font(.caption).foregroundStyle(.secondary)
            Spacer(minLength: 0)
            let ver = Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? ""
            Text("\(flavor.displayName) \(ver)").font(.caption2).foregroundStyle(.tertiary)
        }
    }
}

struct SettingsView: View {
    enum Tab: String, CaseIterable { case connection, captions, translate, general }
    @ObservedObject var m: SettingsModel
    var openLook: () -> Void
    var onAutoChanged: () -> Void
    var onTranslationChanged: () -> Void
    var onLookChanged: () -> Void
    @State var tab: Tab = .connection
    var body: some View {
        TabView(selection: $tab) {
            ConnectionTab().tabItem { Label("连接", systemImage: "key") }.tag(Tab.connection)
            CaptionsTab(m: m, openLook: openLook, onLookChanged: onLookChanged)
                .tabItem { Label("实时字幕", systemImage: "captions.bubble") }.tag(Tab.captions)
            TranslateTab(onTranslationChanged: onTranslationChanged)
                .tabItem { Label("翻译", systemImage: "character.bubble") }.tag(Tab.translate)
            GeneralTab(onAutoChanged: onAutoChanged).padding(20).tabItem { Label("通用", systemImage: "gearshape") }.tag(Tab.general)
        }
        .frame(width: 720)
        .frame(minHeight: 680)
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

    private func view(tab: SettingsView.Tab = .connection) -> SettingsView {
        SettingsView(m: model, openLook: { [weak self] in self?.openLook() },
                     onAutoChanged: { [weak self] in self?.onAutoChanged() },
                     onTranslationChanged: { [weak self] in self?.onTranslationChanged() },
                     onLookChanged: { [weak self] in self?.onLookChanged() }, tab: tab)
    }

    func show(tab: SettingsView.Tab? = nil) {
        if let tab, window != nil { window?.close(); window = nil }      // 指定了页：重建，直接落在那一页
        if window == nil {
            let host = NSHostingController(rootView: view(tab: tab ?? .connection))
            let w = NSWindow(contentViewController: host)
            w.title = BuildFlavor.current.displayName + " 设置"
            w.styleMask = [.titled, .closable, .miniaturizable]
            w.isReleasedWhenClosed = false
            w.delegate = self
            w.center()
            window = w
        }
        NSApp.setActivationPolicy(.regular)          // 有窗口时出现在 Dock 和 ⌘Tab，关掉后恢复为菜单栏程序
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
    }

    /// 只给开发版用（`-settingsshot <目录>`）：每个标签页画成 settings-<tab>.png。
    func snapshot(to dir: URL, dark: Bool, done: @escaping () -> Void) {
        Task { @MainActor in
            for tab in SettingsView.Tab.allCases {
                let h = CGFloat(max(680, UserDefaults.standard.integer(forKey: "settingsshotHeight")))
                let host = NSHostingView(rootView: view(tab: tab).frame(height: h))
                let w = NSWindow(contentRect: NSRect(x: -4000, y: 0, width: 720, height: h + 40), styleMask: [.titled], backing: .buffered, defer: false)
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
