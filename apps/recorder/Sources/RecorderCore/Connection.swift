import Foundation

/// 两种一等连接方式（设置 →「连接」）：
/// 1. **Azure CLI（Entra ID / AAD）**：零 API Key，经 `az login` 自动发现订阅下的 Cognitive Services / AI Foundry / OpenAI / Speech 资源与模型部署。
/// 2. **API 网关（Key）**：填 OpenAI 兼容网关地址 + Bearer Key（`/v1/models`、`/v1/chat/completions`、`/v1/messages`、`/v1/realtime`、`/v1/audio/fast-transcriptions`、`/v1/search`）。
///
/// 模式（`connectionMode`）：
/// - `azure`：使用 Azure CLI（Entra ID / AAD）令牌。
/// - `key`：所有能力都走 OpenAI 兼容 API 网关（Key）。
/// - `auto`（缺省）：若已配置 Key 且未装 `az` 则走网关；若装了 `az` 且未强制 Key，按已配置情况自动选择。
public struct Connection: Sendable, Equatable {
    public enum Mode: String, Sendable, CaseIterable { case auto, key, azure }

    public var mode: Mode
    public var endpoint: String
    public var key: String?
    public var azAvailable: Bool

    public init(mode: Mode = .auto, endpoint: String = WebIQ.defaultEndpoint, key: String?, azAvailable: Bool) {
        self.mode = mode; self.endpoint = endpoint; self.key = key; self.azAvailable = azAvailable
    }

    /// 这次走网关（Key）吗。
    public var usesKey: Bool {
        guard key != nil, !base.isEmpty else { return false }
        switch mode {
        case .key: return true
        case .azure: return false
        case .auto: return !azAvailable
        }
    }

    /// 走网关时返回自己，否则 nil（给各处设置用）。
    public var keyOnly: Connection? { usesKey ? self : nil }

    /// 能用吗：走 Key 就要有地址和 Key；走 Azure 要装了 az。
    public var ready: Bool { usesKey || (mode != .key && azAvailable) }

    /// 用户是否已完成至少一项能力配置（网关已配好，或 Azure 至少绑定了 1 个能力桶）。
    public func hasActiveConfig(_ d: UserDefaults = .standard) -> Bool {
        if usesKey { return true }
        guard mode != .key, azAvailable else { return false }
        return CapabilityBucket.allCases.contains { RoleSelectionStore.load($0, scope: .azure, d)?.isConfigured == true }
    }

    /// 地址去掉尾部的 / 和误填的 /v1（空串保持空串）。
    public var base: String { Self.normalize(endpoint) }

    public static func normalize(_ s: String) -> String {
        var t = s.trimmingCharacters(in: .whitespacesAndNewlines)
        if t.isEmpty { t = WebIQ.defaultEndpoint }
        guard !t.isEmpty else { return "" }
        if !t.contains("://") { t = "https://" + t }
        while t.hasSuffix("/") { t.removeLast() }
        for suffix in ["/openai/v1", "/v1"] where t.hasSuffix(suffix) { t.removeLast(suffix.count); break }
        return t
    }

    // MARK: 读取

    public static let modeKey = "connectionMode"
    public static let endpointKey = "gatewayEndpoint"
    static let azPaths = ["/opt/homebrew/bin/az", "/usr/local/bin/az", "/usr/bin/az"]
    public static var azInstalled: Bool { azPaths.contains { FileManager.default.isExecutableFile(atPath: $0) } }

    public static func current(_ d: UserDefaults = .standard) -> Connection {
        let ep = d.string(forKey: endpointKey).flatMap { $0.isEmpty ? nil : $0 } ?? WebIQ.defaultEndpoint
        let k = WebIQ.loadKey()
        let az = azInstalled
        let savedMode = Mode(rawValue: d.string(forKey: modeKey) ?? "")
        let resolvedMode: Mode
        if let savedMode {
            resolvedMode = savedMode
        } else if k != nil, !normalize(ep).isEmpty, RoleSelectionStore.load(.aiText, scope: .azure, d) == nil {
            resolvedMode = .key
        } else {
            resolvedMode = az ? .azure : .key
        }
        return Connection(mode: resolvedMode, endpoint: ep, key: k, azAvailable: az)
    }

    // MARK: 大模型

    /// 别名映射（保持兼容）。
    static let gatewayNames: [String: String] = ["gpt-6-sol-new": "gpt-6-sol"]
    public static func gatewayModel(_ id: String) -> String { gatewayNames[id] ?? id }

    /// Claude 走 /v1/messages（Anthropic 格式，和 Azure 上同一份请求体），其它走 /v1/chat/completions。
    public func llmURL(model: String) -> URL? {
        guard !base.isEmpty else { return nil }
        return URL(string: base + (TranslationSettings.api(for: model) == "anthropic" ? "/v1/messages" : "/v1/chat/completions"))
    }

    public func llmRequest(model: String, body: [String: Any], timeout: Double) throws -> URLRequest {
        guard let key else { throw CaptionError.connect("没有填 API Key（设置 → 连接）") }
        guard let url = llmURL(model: model) else { throw CaptionError.connect("API 地址无效（设置 → 连接）") }
        var b = body
        b["model"] = Self.gatewayModel(model)
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.timeoutInterval = timeout
        req.setValue("Bearer " + key, forHTTPHeaderField: "Authorization")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        if TranslationSettings.api(for: model) == "anthropic" { req.setValue("2023-06-01", forHTTPHeaderField: "anthropic-version") }
        req.httpBody = try JSONSerialization.data(withJSONObject: b)
        return req
    }

    // MARK: 实时字幕

    /// 网关上 MAI 流式转写可能用的模型名（新的在前）。
    public static let maiStreamingModels = ["mai-transcribe-2.5-streaming", "mai-transcribe-2-streaming", "MAI-Transcribe-2-Streaming"]

    /// 网关模型表里最新的 MAI 流式模型名（没有 → nil）。
    public static func maiStreaming(in served: [String]) -> String? {
        for m in maiStreamingModels { if let s = served.first(where: { has(m, in: [$0]) }) { return s } }
        return nil
    }

    /// 网关上的实时转写。优先使用「连接」页里为「Speech 实时流式」选中的网关模型；
    /// 否则按 `backend` 与 `served`（GET /v1/models）自动挑选。
    public func realtime(_ base0: RealtimeSettings, backend: String, served: [String] = [],
                         defaults d: UserDefaults = .standard) -> RealtimeSettings? {
        guard usesKey, let key, !base.isEmpty, let u = URL(string: base), let host = u.host else { return nil }
        var s = base0
        s.host = host + (u.port.map { ":\($0)" } ?? "")
        s.bearer = key
        s.secure = u.scheme != "http"
        if let picked = RoleSelectionStore.load(.speechStreaming, scope: .gateway, d), picked.isConfigured {
            s.path = "/v1/realtime?intent=transcription&model=" + picked.model
            s.model = picked.model
            if picked.wireFormat == .maiRealtime {
                s.delay = nil
                s.rate = 16000
            } else {
                s.delay = picked.model.lowercased().contains("live") ? nil : (base0.delay ?? "low")
                s.rate = 24000
            }
            return s
        }
        if backend == "mai" || backend == "speech", let mai = Self.maiStreaming(in: served) {
            s.path = "/v1/realtime?intent=transcription&model=" + mai
            s.model = mai
            s.delay = nil
            s.rate = 16000
            return s
        }
        let live = backend == "live"
        let model = live ? "gpt-live-transcribe" : "gpt-realtime-whisper"
        s.path = "/v1/realtime?intent=transcription&model=" + model
        s.model = model
        s.delay = live ? nil : (base0.delay ?? "low")
        s.rate = 24000
        return s
    }

    /// 网关的模型表（开字幕前看有没有 MAI 流式）；3 秒拿不到就当空表。同一地址 10 分钟内复用。
    public func servedModels(timeout: Double = 3) async -> [String] {
        guard usesKey, let key else { return [] }
        let k = base
        if let c = ServedCache.shared.get(k) { return c }
        let t = await Self.test(endpoint: k, key: key, timeout: timeout)
        if t.ok { ServedCache.shared.put(k, t.models) }
        return t.models
    }

    // MARK: 测试连接

    public struct Test: Sendable, Equatable {
        public var ok: Bool
        public var seconds: Double
        public var models: [String]
        public var message: String
    }

    /// 要用的几个模型（字幕、快稿、总结 / 看图）在不在网关的模型表里。
    public static func required(recapModel: String, quickModel: String, screenModel: String) -> [(what: String, model: String)] {
        var r: [(String, String)] = [("实时字幕（首选 MAI 流式）", "mai-transcribe-2-streaming"), ("实时字幕（备用）", "gpt-realtime-whisper"),
                                     ("点名 / 快稿", quickModel), ("总结 / 问 AI", recapModel)]
        if !screenModel.isEmpty, screenModel != recapModel { r.append(("看屏幕", screenModel)) }
        return r
    }

    /// 网关模型表里有没有（claude-sonnet-5-5 ↔ claude-sonnet-5.5，大小写不论，-dz 这类部署后缀不论）。
    public static func has(_ model: String, in list: [String]) -> Bool {
        func fold(_ s: String) -> String {
            var t = s.lowercased().replacingOccurrences(of: ".", with: "-")
            if t.hasSuffix("-dz") { t.removeLast(3) }
            return t
        }
        let k = fold(gatewayModel(model))
        return list.contains { fold($0) == k }
    }

    /// GET /v1/models：通不通、多快、有哪些模型。
    public static func test(endpoint: String, key: String, timeout: Double = 10) async -> Test {
        let t0 = Date()
        let base = normalize(endpoint)
        guard !base.isEmpty, let url = URL(string: base + "/v1/models") else {
            return Test(ok: false, seconds: 0, models: [], message: "请先填写有效的 API 地址")
        }
        var req = URLRequest(url: url)
        req.timeoutInterval = timeout
        req.setValue("Bearer " + key.trimmingCharacters(in: .whitespacesAndNewlines), forHTTPHeaderField: "Authorization")
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = timeout
        do {
            let (data, resp) = try await URLSession(configuration: cfg).data(for: req)
            let secs = Date().timeIntervalSince(t0)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            return parseTest(data, code: code, seconds: secs)
        } catch {
            return Test(ok: false, seconds: Date().timeIntervalSince(t0), models: [], message: "连不上：" + error.localizedDescription)
        }
    }

    final class ServedCache: @unchecked Sendable {
        static let shared = ServedCache()
        private let lock = NSLock()
        private var v: [String: (Date, [String])] = [:]
        func get(_ k: String) -> [String]? {
            lock.lock(); defer { lock.unlock() }
            guard let (t, m) = v[k], Date().timeIntervalSince(t) < 600 else { return nil }
            return m
        }
        func put(_ k: String, _ m: [String]) { lock.lock(); v[k] = (Date(), m); lock.unlock() }
    }

    static func parseTest(_ data: Data, code: Int, seconds: Double) -> Test {
        switch code {
        case 200:
            let j = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
            let ids = (j?["data"] as? [[String: Any]] ?? []).compactMap { $0["id"] as? String }
            return ids.isEmpty ? Test(ok: false, seconds: seconds, models: [], message: "连上了，但返回的不是模型列表（地址填对了吗？）")
                : Test(ok: true, seconds: seconds, models: ids, message: "已连接 · \(ids.count) 个模型")
        case 401, 403: return Test(ok: false, seconds: seconds, models: [], message: "Key 不对或没有权限（HTTP \(code)）")
        case 404: return Test(ok: false, seconds: seconds, models: [], message: "找不到 /v1/models（地址填对了吗？）")
        default: return Test(ok: false, seconds: seconds, models: [], message: "HTTP \(code)")
        }
    }
}
