import Foundation

/// 三种一等连接方式（设置 →「连接」）：
/// 1. **Azure CLI（Entra ID / AAD）**：零 API Key，经 `az login` 自动发现订阅下的 Cognitive Services / AI Foundry / OpenAI / Speech 资源与模型部署。
/// 2. **API 网关（Key）**：填 OpenAI 兼容网关地址 + Bearer Key（`/v1/models`、`/v1/chat/completions`、`/v1/messages`、`/v1/realtime`、`/v1/audio/fast-transcriptions`、`/v1/search`）。
/// 3. **本机离线模型（Local AI）**：零 API Key、成本 $0、数据不出本机，直连本机 Ollama / LM Studio / mlx-audio / whisper.cpp / faster-whisper / Qwen 等 OpenAI 兼容服务。
///
/// 模式（`connectionMode`）：
/// - `azure`：使用 Azure CLI（Entra ID / AAD）令牌。
/// - `key`：所有能力都走 OpenAI 兼容 API 网关（Key）。
/// - `local`：所有能力都走本机离线模型（ASR + LLM/VLM + 本机语音实时字幕）。
/// - `auto`（缺省）：若已配置 Key 且未装 `az` 则走网关；若装了 `az` 且未强制 Key，按已配置情况自动选择。
public struct Connection: Sendable, Equatable {
    public enum Mode: String, Sendable, CaseIterable { case auto, key, azure, local }

    public enum LocalServiceKind: String, Sendable { case llm, asr }

    public var mode: Mode
    public var endpoint: String
    public var key: String?
    public var azAvailable: Bool
    public var localLLMEndpoint: String
    public var localASREndpoint: String

    public init(mode: Mode = .auto,
                endpoint: String = WebIQ.defaultEndpoint,
                key: String?,
                azAvailable: Bool,
                localLLMEndpoint: String = Connection.defaultLocalLLMEndpoint,
                localASREndpoint: String = Connection.defaultLocalASREndpoint) {
        self.mode = mode
        self.endpoint = endpoint
        self.key = key
        self.azAvailable = azAvailable
        self.localLLMEndpoint = localLLMEndpoint
        self.localASREndpoint = localASREndpoint
    }

    /// 这次走本机离线模型吗。
    public var usesLocal: Bool { mode == .local }

    /// 这次走网关（Key）吗。
    public var usesKey: Bool {
        guard mode != .local, key != nil, !base.isEmpty else { return false }
        switch mode {
        case .key: return true
        case .azure, .local: return false
        case .auto: return !azAvailable
        }
    }

    /// 当前激活的能力桶存储域。
    public var activeScope: RoleSelectionStore.Scope {
        if usesLocal { return .local }
        return usesKey ? .gateway : .azure
    }

    /// 走网关时返回自己，否则 nil（给各处设置用）。
    public var keyOnly: Connection? { usesKey ? self : nil }

    /// 走 OpenAI 兼容接口（API 网关或本机离线 LLM）时返回可用连接，否则 nil。
    public var openAICompatible: Connection? {
        if usesKey { return self }
        if usesLocal {
            let localBase = Self.normalize(localLLMEndpoint)
            guard !localBase.isEmpty else { return nil }
            return Connection(mode: .local, endpoint: localBase, key: nil, azAvailable: false,
                              localLLMEndpoint: localBase, localASREndpoint: localASREndpoint)
        }
        return nil
    }

    /// 能用吗：本机模式始终可用（支持本机语音与本机端点）；走 Key 就要有地址和 Key；走 Azure 要装了 az。
    public var ready: Bool { usesLocal || usesKey || (mode != .key && azAvailable) }

    /// 用户是否已完成至少一项能力配置（网关已配好、本机模式已配置至少 1 项或有效地址、或 Azure 至少绑定了 1 个能力桶）。
    public func hasActiveConfig(_ d: UserDefaults = .standard) -> Bool {
        if usesLocal {
            if CapabilityBucket.allCases.contains(where: { RoleSelectionStore.load($0, scope: .local, d)?.isConfigured == true }) {
                return true
            }
            return !Self.normalize(localLLMEndpoint).isEmpty || !Self.normalize(localASREndpoint).isEmpty
        }
        if usesKey { return true }
        guard mode != .key, azAvailable else { return false }
        return CapabilityBucket.allCases.contains { RoleSelectionStore.load($0, scope: .azure, d)?.isConfigured == true }
    }

    /// 地址去掉尾部的 / 和误填的 /v1（空串保持空串）。
    public var base: String { Self.normalize(usesLocal ? localLLMEndpoint : endpoint) }

    public static func isLoopback(_ s: String) -> Bool {
        let trimmed = s.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !trimmed.isEmpty else { return false }
        if let u = URL(string: trimmed.contains("://") ? trimmed : "http://" + trimmed),
           let host = u.host?.lowercased() {
            return host == "localhost" || host == "127.0.0.1" || host.hasPrefix("127.") || host == "::1" || host == "0.0.0.0" || host.hasSuffix(".local")
        }
        return trimmed.hasPrefix("localhost") || trimmed.hasPrefix("127.") || trimmed.hasPrefix("[::1]")
    }

    public static func normalize(_ s: String) -> String {
        var t = s.trimmingCharacters(in: .whitespacesAndNewlines)
        if t.isEmpty { t = WebIQ.defaultEndpoint }
        guard !t.isEmpty else { return "" }
        if !t.contains("://") {
            let low = t.lowercased()
            let loopback = low.hasPrefix("localhost") || low.hasPrefix("127.") || low.hasPrefix("[::1]") || low.hasPrefix("::1") || low.hasPrefix("0.0.0.0")
            t = (loopback ? "http://" : "https://") + t
        }
        while t.hasSuffix("/") { t.removeLast() }
        for suffix in ["/openai/v1", "/v1", "/api/tags"] where t.hasSuffix(suffix) { t.removeLast(suffix.count); break }
        return t
    }

    // MARK: 读取

    public static let modeKey = "connectionMode"
    public static let endpointKey = "gatewayEndpoint"
    public static let localLLMEndpointKey = "localLLMEndpoint"
    public static let localASREndpointKey = "localASREndpoint"
    public static let localCustomASRModelKey = "localCustomASRModel"
    public static let defaultLocalLLMEndpoint = "http://127.0.0.1:11434"
    public static let defaultLocalASREndpoint = "http://127.0.0.1:8000"
    static let azPaths = ["/opt/homebrew/bin/az", "/usr/local/bin/az", "/usr/bin/az"]
    public static var azInstalled: Bool { azPaths.contains { FileManager.default.isExecutableFile(atPath: $0) } }

    public static func current(_ d: UserDefaults = .standard) -> Connection {
        let ep = d.string(forKey: endpointKey).flatMap { $0.isEmpty ? nil : $0 } ?? WebIQ.defaultEndpoint
        let localLLM = d.string(forKey: localLLMEndpointKey) ?? defaultLocalLLMEndpoint
        let localASR = d.string(forKey: localASREndpointKey) ?? defaultLocalASREndpoint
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
        return Connection(mode: resolvedMode, endpoint: ep, key: k, azAvailable: az,
                          localLLMEndpoint: localLLM, localASREndpoint: localASR)
    }

    // MARK: 大模型

    /// 别名映射（保持兼容）。
    static let gatewayNames: [String: String] = ["gpt-6-sol-new": "gpt-6-sol"]
    public static func gatewayModel(_ id: String) -> String { gatewayNames[id] ?? id }

    /// Claude 走 /v1/messages（Anthropic 格式，和 Azure 上同一份请求体），其它走 /v1/chat/completions。
    public func llmURL(model: String) -> URL? {
        guard !base.isEmpty else { return nil }
        if usesLocal {
            return URL(string: base + "/v1/chat/completions")
        }
        return URL(string: base + (TranslationSettings.api(for: model) == "anthropic" ? "/v1/messages" : "/v1/chat/completions"))
    }

    public func llmRequest(model: String, body: [String: Any], timeout: Double) throws -> URLRequest {
        let allowNoKey = usesLocal || Self.isLoopback(base)
        let trimmedKey = key?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        if !allowNoKey && trimmedKey.isEmpty {
            throw CaptionError.connect("没有填 API Key（设置 → 连接）")
        }
        guard let url = llmURL(model: model) else { throw CaptionError.connect("API 地址无效（设置 → 连接）") }
        var b = body
        b["model"] = usesLocal ? model : Self.gatewayModel(model)
        if usesLocal, let mct = b["max_completion_tokens"], b["max_tokens"] == nil {
            b["max_tokens"] = mct
            b.removeValue(forKey: "max_completion_tokens")
            b.removeValue(forKey: "reasoning_effort")
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.timeoutInterval = timeout
        if !trimmedKey.isEmpty {
            req.setValue("Bearer " + trimmedKey, forHTTPHeaderField: "Authorization")
        }
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        if !usesLocal && TranslationSettings.api(for: model) == "anthropic" {
            req.setValue("2023-06-01", forHTTPHeaderField: "anthropic-version")
        }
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
        let trimmedKey = key.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmedKey.isEmpty {
            req.setValue("Bearer " + trimmedKey, forHTTPHeaderField: "Authorization")
        }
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

    /// 探测本机离线模型服务（免 API Key）：优先 `GET /v1/models`，Ollama 自动回退 `GET /api/tags`，
    /// `whisper.cpp` 等无 `/v1/models` 的本地 ASR 服务自动回退 `GET /health` 或 `/`。
    public static func testLocal(endpoint: String, kind: LocalServiceKind, timeout: Double = 5) async -> Test {
        let t0 = Date()
        let base = normalize(endpoint)
        guard !base.isEmpty, let modelsURL = URL(string: base + "/v1/models") else {
            return Test(ok: false, seconds: 0, models: [], message: "未填写有效的本机服务地址")
        }
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = timeout
        let session = URLSession(configuration: cfg)

        // 1) 标准 OpenAI 兼容 /v1/models（Ollama v0.1.24+ / LM Studio / mlx-audio / Speaches / vLLM）
        do {
            var req = URLRequest(url: modelsURL)
            req.timeoutInterval = timeout
            let (data, resp) = try await session.data(for: req)
            let secs = Date().timeIntervalSince(t0)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            if code == 200 {
                let parsed = parseTest(data, code: 200, seconds: secs)
                if parsed.ok { return parsed }
            }
            // 2) Ollama 原生 /api/tags 回退
            if kind == .llm, let tagsURL = URL(string: base + "/api/tags") {
                var treq = URLRequest(url: tagsURL)
                treq.timeoutInterval = timeout
                if let (tdata, tresp) = try? await session.data(for: treq),
                   (tresp as? HTTPURLResponse)?.statusCode == 200,
                   let obj = try? JSONSerialization.jsonObject(with: tdata) as? [String: Any],
                   let arr = obj["models"] as? [[String: Any]] {
                    let ids = arr.compactMap { ($0["name"] as? String) ?? ($0["model"] as? String) }
                        .filter { !$0.isEmpty }
                    if !ids.isEmpty {
                        return Test(ok: true, seconds: Date().timeIntervalSince(t0), models: ids,
                                    message: "已连接 Ollama · \(ids.count) 个本机模型")
                    }
                }
            }
            // 3) whisper.cpp / 轻量本地 ASR 服务（可能未实现 /v1/models，但 /health 或 / 返回 200）
            if kind == .asr {
                for probePath in ["/health", "/"] {
                    guard let hurl = URL(string: base + probePath) else { continue }
                    var hreq = URLRequest(url: hurl)
                    hreq.timeoutInterval = timeout
                    if let (_, hresp) = try? await session.data(for: hreq),
                       let hcode = (hresp as? HTTPURLResponse)?.statusCode,
                       (200 ... 299).contains(hcode) {
                        return Test(ok: true, seconds: Date().timeIntervalSince(t0), models: ["whisper-1"],
                                    message: "已连接本机语音转写服务（默认 whisper-1）")
                    }
                }
            }
            return parseTest(data, code: code, seconds: secs)
        } catch {
            return Test(ok: false, seconds: Date().timeIntervalSince(t0), models: [],
                        message: "未检测到运行中的本机服务（\(base)）")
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
