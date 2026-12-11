import Foundation
import os.log

private let logger = Logger(subsystem: RecorderLog.subsystem, category: "Translator")

/// 字幕翻译设置（UserDefaults）。缺省：关；开了就把每句定稿的字幕翻成目标语言，原文和译文上下两行显示。
public struct TranslationSettings: Sendable, Equatable {
    /// "off" | "auto"（中文→英文，其它→中文）| 具体目标语言代码（en / zh-Hans / ja / ko / …）
    public var mode: String
    /// 翻译引擎：llm = 先 Translator 快译、再大模型带前 3 句精译（2.15 缺省）；translator = 只用 Translator 逐句翻。
    public var engine: String
    public var endpoint: String          // Azure Translator：Azure AI 资源自定义域名（和字幕同一个，Azure CLI 令牌）
    public var llmEndpoint: String       // 大模型：Azure OpenAI v1 接口
    public var llmModel: String          // 部署名
    public var llmTimeout: Double        // 精译超过这个秒数就保留快译
    public var subscription: String
    /// 2.16：先翻半句——句子没说完就把已经确定的前半句快译出来（藏住末尾几个词），定稿后再补全。缺省开。
    public var partial: Bool = true
    /// 2.40：只填了 API 地址 + Key（没有 Azure CLI）时的网关连接：只用大模型翻（没有 Translator 快译、不先翻半句）。
    public var gateway: Connection? = nil

    public static let languages: [(code: String, name: String)] = [
        ("auto", "自动（中文↔英文）"), ("en", "英文"), ("zh-Hans", "简体中文"), ("ja", "日文"), ("ko", "韩文"),
        ("de", "德文"), ("fr", "法文"), ("es", "西班牙文"),
    ]
    public static let engines: [(code: String, name: String, note: String)] = [
        ("llm", "先快译，再大模型精译（缺省）", "Translator 约 0.3–1 秒先出；大模型看前 3 句和会议背景，约 2–3 秒后原地换成更顺的译文，术语前后一致"),
        ("translator", "只用 Azure Translator", "最快、最省；按字面逐句翻，不看上下文"),
    ]

    /// 精译可选的大模型（Azure CLI / 网关均可用）。
    /// - api = openai：effort = reasoning_effort（nil = 不发）；
    /// - api = anthropic：effort = thinking.type。
    public struct LLMModel: Sendable, Equatable {
        public let id: String, name: String, note: String, effort: String?
        public let seconds: Double     // 参考中位耗时，设置页拿它和「最多等」比
        public var api: String = "openai"
        public var host: String? = nil
    }
    public static let defaultLLMModel = "claude-sonnet-5-5"
    public static let llmModels: [LLMModel] = [
        LLMModel(id: "claude-sonnet-5-5", name: "Claude Sonnet 5.5（缺省）", note: "译文自然，能按背景改错字",
                 effort: "between_tools", seconds: 2.3, api: "anthropic"),
        LLMModel(id: "gpt-6.2-sol", name: "GPT-6.2 Sol", note: "质量和 Sonnet 相当",
                 effort: "low", seconds: 2.4, host: Personal.solHost),
        LLMModel(id: "gpt-6.1-terra", name: "GPT-6.1 Terra", note: "推理开 low 更稳定",
                 effort: "low", seconds: 2.5, host: Personal.terraHost),
        LLMModel(id: "DeepSeek-V4.1-Flash-1017", name: "DeepSeek V4.1 Flash", note: "速度快，中文口语理解好", effort: "none", seconds: 1.9),
        LLMModel(id: "claude-haiku-5-5-dz", name: "Claude Haiku 5.5", note: "快、省",
                 effort: "disabled", seconds: 2.0, api: "anthropic"),
        LLMModel(id: "gpt-6-sol-new", name: "GPT-6 Sol", note: "术语稳定", effort: "none", seconds: 2.5),
        LLMModel(id: "gpt-5.4-mini", name: "GPT-5.4 mini", note: "快稿模型，响应快", effort: "none", seconds: 1.9,
                 host: Personal.aoaiSEA.isEmpty ? nil : "https://" + Personal.aoaiSEA),
        LLMModel(id: "Kimi-K3.1-Pro", name: "Kimi K3.1 Pro", note: "中文表达自然", effort: "none", seconds: 2.4),
    ]

    public static func llmModel(_ id: String) -> LLMModel? { llmModels.first { $0.id == id } }

    /// 走哪个接口：优先按显式 wireFormat / RoleSelectionStore 绑定；再查内置表；最后兜底按模型名含 claude 判定。
    public static func api(for model: String, wireFormat: WireFormat? = nil, defaults d: UserDefaults = .standard) -> String {
        if let wf = wireFormat ?? RoleSelectionStore.wireFormat(forModel: model, d) {
            return wf == .anthropic ? "anthropic" : "openai"
        }
        return llmModel(model)?.api ?? (model.lowercased().contains("claude") ? "anthropic" : "openai")
    }

    /// openai：要不要带 reasoning_effort；anthropic：thinking.type。
    /// gpt-6.2* 不支持 "none"（Azure 返回 HTTP 400），统一用 "low"；gpt-5* / gpt-6-* 用 "none"；claude 及其他不带。
    public static func effort(for model: String) -> String? {
        if let m = llmModel(model) { return m.effort }
        let low = model.lowercased()
        if low.hasPrefix("gpt-6.2") { return "low" }
        return low.hasPrefix("gpt-5") || low.hasPrefix("gpt-6-") ? "none" : nil
    }

    public var isOn: Bool { mode != "off" }

    public static func load(_ d: UserDefaults = .standard) -> TranslationSettings {
        let conn = d == .standard ? Connection.current(d) : Connection(mode: .azure, endpoint: "", key: nil, azAvailable: true)
        let scope = conn.activeScope
        let textRole = RoleSelectionStore.load(.aiText, scope: scope, d)
        let speechRole = RoleSelectionStore.load(.speechStreaming, scope: .azure, d)
        let fastRole = RoleSelectionStore.load(.fastTranscription, scope: .azure, d)
        let translatorEndpoint = d.string(forKey: "captionTranslateEndpoint").flatMap { $0.isEmpty ? nil : $0 }
            ?? RoleSelectionStore.translatorEndpoint(d)
            ?? speechRole?.endpoint
            ?? fastRole?.endpoint
            ?? Personal.speechHost
        let llmEndpoint = textRole?.endpoint
            ?? d.string(forKey: "captionTranslateLLMEndpoint").flatMap { $0.isEmpty ? nil : $0 }
            ?? Personal.swcLLM
        let llmModel = textRole?.model
            ?? d.string(forKey: "captionTranslateLLMModel").flatMap { $0.isEmpty ? nil : $0 }
            ?? defaultLLMModel
        let openAIConn: Connection? = {
            guard d == .standard else { return nil }
            if conn.usesLocal {
                let ep = textRole?.endpoint.isEmpty == false ? textRole!.endpoint : conn.localLLMEndpoint
                let norm = Connection.normalize(ep)
                return norm.isEmpty ? nil : Connection(mode: .local, endpoint: norm, key: nil, azAvailable: false,
                                                      localLLMEndpoint: norm, localASREndpoint: conn.localASREndpoint)
            }
            return conn.keyOnly
        }()
        return TranslationSettings(
            mode: d.string(forKey: "captionTranslate") ?? "off",
            engine: conn.usesLocal ? "llm" : (d.string(forKey: "captionTranslateEngine") ?? "llm"),
            endpoint: translatorEndpoint,
            llmEndpoint: llmEndpoint,
            llmModel: llmModel,
            llmTimeout: d.object(forKey: "captionTranslateLLMTimeout") as? Double ?? (conn.usesLocal ? 12.0 : 3.0),
            subscription: RoleSelectionStore.subscription(d),
            partial: d.object(forKey: "captionTranslatePartial") as? Bool ?? true,
            gateway: openAIConn)
    }

    /// 这句话要翻成什么。auto：看原文里中日韩字符的比例，中文为主翻英文，否则翻中文。返回 nil = 不用翻（原文已经是目标语言）。
    public static func target(for text: String, mode: String) -> String? {
        let cjk = text.unicodeScalars.filter { (0x4E00 ... 0x9FFF).contains($0.value) }.count
        let letters = text.unicodeScalars.filter { CharacterSet.letters.contains($0) }.count
        let mostlyChinese = letters > 0 && Double(cjk) / Double(letters) >= 0.3
        switch mode {
        case "off": return nil
        case "auto": return mostlyChinese ? "en" : "zh-Hans"
        case "zh-Hans": return mostlyChinese ? nil : "zh-Hans"
        default: return mode == "en" && !mostlyChinese && cjk == 0 && Self.looksEnglish(text) ? nil : mode
        }
    }

    static func looksEnglish(_ t: String) -> Bool {
        let ascii = t.unicodeScalars.filter { $0.isASCII && CharacterSet.letters.contains($0) }.count
        let letters = t.unicodeScalars.filter { CharacterSet.letters.contains($0) }.count
        return letters > 0 && Double(ascii) / Double(letters) > 0.9
    }

    static let languageNames = ["en": "English", "zh-Hans": "简体中文", "ja": "日本語", "ko": "한국어",
                                "de": "Deutsch", "fr": "Français", "es": "Español"]
}

/// 会议背景：标题、参会人、专有名词（会议引擎的 glossary）。大模型翻译时附在提示里。
public struct TranslationContext: Sendable, Equatable {
    public var title: String
    public var attendees: [String]
    public var phrases: [String]
    /// 2.30：共享屏幕上现在这页（标题、摘要、要点）；大模型翻译照页上的写法翻专有名词和数字。
    public var screen: String = ""
    public init(title: String = "", attendees: [String] = [], phrases: [String] = [], screen: String = "") {
        self.title = title; self.attendees = attendees; self.phrases = phrases; self.screen = screen
    }
}

/// 把定稿字幕翻译成另一种语言。
///
/// 2.15 两段式（调研见 Vault「实时字幕翻译最佳实践调研 2026-11-18」）：
/// 1. **快译**：一句定稿马上送 Azure Translator（约 0.3–1 秒，超时 1.5 秒重试一次），先显示；
/// 2. **精译**（engine = llm，缺省）：同时送大模型，带会议背景和这一路前 3 句的「原文 → 译文」，回来后按序号原地替换同一句；
///    超时（缺省 2.5 秒）就保留快译。大模型连续失败 3 次，60 秒内只用快译。
/// - 只翻定稿的句子；同一句话缓存（重连后重复的句子不再计费）；
/// - 结果按原句的序号回调，界面据此把译文放到对的那一句下面；
/// - 不再「失败 5 次整场停掉」：连续失败就退避 5 / 15 / 30 秒再试，状态通过 onPause 告诉界面。
public actor CaptionTranslator {
    /// refined：这是精译（替换同一序号的快译）。
    public typealias Done = @Sendable (_ seq: Int, _ source: Caption.Source, _ text: String, _ translation: String, _ refined: Bool) -> Void

    private let settings: TranslationSettings
    private let session: URLSession
    private var cache: [String: String] = [:]
    private var context = TranslationContext()
    /// 每路最近 3 句「原文 → 译文」（大模型的前文，只作参考）。
    private var recent: [Caption.Source: [(seq: Int, text: String, tr: String?)]] = [:]
    /// 快译连续失败次数和暂停到什么时候（退避 5 / 15 / 30 秒）。
    private var failures = 0
    private var pausedUntil = Date.distantPast
    private var llmFailures = 0
    private var llmPausedUntil = Date.distantPast
    private var onPause: (@Sendable (Bool) -> Void)?
    /// 统计：快译、精译、精译超时 / 失败各多少句（自检和日志用）。
    public private(set) var stats: [String: Int] = [:]

    public static let backoff: [Double] = [5, 15, 30]
    /// 2.16：每路一个「先翻半句」的节流器。
    private var gates: [Caption.Source: PartialTranslationGate] = [:]
    public typealias PartialDone = @Sendable (_ source: Caption.Source, _ stable: String, _ masked: String) -> Void

    public init(settings: TranslationSettings = .load()) {
        self.settings = settings
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 8
        cfg.httpMaximumConnectionsPerHost = 6
        session = URLSession(configuration: cfg)
    }

    public nonisolated var isOn: Bool { settings.isOn }

    public func setContext(_ c: TranslationContext) { context = c }
    public func setPauseHandler(_ h: (@Sendable (Bool) -> Void)?) { onPause = h }

    /// 前文：这一路在 seq 之前的最近 3 句（有译文的带上译文）。
    func previous(_ source: Caption.Source, before seq: Int) -> [(text: String, tr: String?)] {
        (recent[source] ?? []).filter { $0.seq < seq }.suffix(3).map { ($0.text, $0.tr) }
    }

    private func remember(_ source: Caption.Source, seq: Int, text: String, tr: String?) {
        var arr = recent[source] ?? []
        if let i = arr.firstIndex(where: { $0.seq == seq }) { arr[i].tr = tr ?? arr[i].tr }
        else { arr.append((seq, text, tr)); arr.sort { $0.seq < $1.seq } }
        recent[source] = Array(arr.suffix(6))
    }

    /// 2.31.1：「好的」「OK, thanks」这种短句 Translator 就够了，不再花一次大模型（约占句数的 1/4）。
    static func tooShortToRefine(_ t: String) -> Bool {
        let cjk = t.unicodeScalars.filter { (0x4E00...0x9FFF).contains($0.value) }.count
        if cjk > 0 { return cjk <= 5 }
        return t.split(whereSeparator: { $0.isWhitespace }).count <= 3
    }

    /// 翻一句；不需要翻（已经是目标语言）就什么也不做。done 可能回调两次：先快译，再精译。
    public func translate(_ text: String, seq: Int, source: Caption.Source, done: @escaping Done) async {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return }
        if gates[source] == nil { gates[source] = PartialTranslationGate() }
        gates[source]?.reset(final: t)
        let prev = previous(source, before: seq)
        remember(source, seq: seq, text: t, tr: nil)
        guard let to = TranslationSettings.target(for: t, mode: settings.mode) else { return }
        let key = to + "|" + t
        if let hit = cache[key] { remember(source, seq: seq, text: t, tr: hit); done(seq, source, t, hit, true); return }
        let gw = settings.gateway != nil
        let useLLM = gw || (settings.engine == "llm" && Date() >= llmPausedUntil && !Self.tooShortToRefine(t))
        // 精译和快译同时发；快译先显示，精译回来原地替换
        let refine: Task<String?, Never>? = useLLM ? Task { [self] in await self.refined(t, to: to, previous: prev) } : nil
        var quick: String?
        if !gw, Date() >= pausedUntil {
            quick = await quickTranslate(t, to: to)
            if let q = quick {
                remember(source, seq: seq, text: t, tr: q)
                done(seq, source, t, q, false)
            }
        }
        if let refine, let r = await refine.value {
            remember(source, seq: seq, text: t, tr: r)
            store(key, r)
            done(seq, source, t, r, true)
        } else if let q = quick {
            store(key, q)
        }
    }

    /// 2.16 先翻半句：没说完的句子里已经确定的前半句，够长了就快译（只用 Translator，1.5 秒，不重试、不计失败），
    /// 译文藏掉末尾几个词再回调。翻译暂停（退避）时不翻。
    public func translatePartial(_ stable: String?, source: Caption.Source, done: @escaping PartialDone) async {
        guard settings.partial, settings.gateway == nil, Date() >= pausedUntil else { return }
        var g = gates[source] ?? PartialTranslationGate()
        guard let t = g.next(stable) else { return }
        gates[source] = g
        guard let to = TranslationSettings.target(for: t, mode: settings.mode) else { return }
        guard let out = try? await withTimeout(1.5, { [self] in try await self.translatorRequest(t, to: to) }),
              let masked = PartialTranslationGate.mask(out, target: to) else { return }
        stats["partial", default: 0] += 1
        done(source, t, masked)
    }

    /// 2.17 设置页「试一句」：同一句话分别走快译和精译，返回译文和耗时（不进缓存、不计失败）。
    public struct ProbeResult: Sendable { public var quick: String?; public var quickSeconds: Double; public var refined: String?; public var refinedSeconds: Double; public var error: String? }
    public func probe(_ text: String, to: String) async -> ProbeResult {
        var r = ProbeResult(quick: nil, quickSeconds: 0, refined: nil, refinedSeconds: 0, error: nil)
        if settings.gateway != nil {
            let t0 = Date()
            do { r.refined = try await withTimeout(15) { [self] in try await self.llmRequest(text, to: to, previous: []) } }
            catch { r.error = settings.llmModel + "：" + error.localizedDescription }
            r.refinedSeconds = Date().timeIntervalSince(t0)
            return r
        }
        do { _ = try await AzureCLIToken.shared.token(subscription: settings.subscription) }
        catch { r.error = "拿不到 Azure 令牌（az login？）"; return r }
        var t0 = Date()
        do { r.quick = try await withTimeout(5) { [self] in try await self.translatorRequest(text, to: to) } }
        catch { r.error = "Translator：" + error.localizedDescription }
        r.quickSeconds = Date().timeIntervalSince(t0)
        guard settings.engine == "llm" else { return r }
        t0 = Date()
        do { r.refined = try await withTimeout(10) { [self] in try await self.llmRequest(text, to: to, previous: []) } }
        catch { r.error = settings.llmModel + "：" + error.localizedDescription }
        r.refinedSeconds = Date().timeIntervalSince(t0)
        return r
    }

    private func store(_ key: String, _ v: String) {
        if cache.count > 500 { cache.removeAll() }
        cache[key] = v
    }

    /// 快译：Translator，超时 1.5 秒，重试一次。连续失败 → 退避，告诉界面「翻译暂停」。
    private func quickTranslate(_ t: String, to: String) async -> String? {
        // 令牌（第一次要跑 az，约 1–3 秒）不算在 1.5 秒超时里；之后是缓存
        _ = try? await AzureCLIToken.shared.token(subscription: settings.subscription)
        for attempt in 0 ..< 2 {
            do {
                let out = try await withTimeout(1.5) { [self] in try await self.translatorRequest(t, to: to) }
                if failures > 0 || pausedUntil > .distantPast { pausedUntil = .distantPast; onPause?(false) }
                failures = 0
                stats["quick", default: 0] += 1
                return out
            } catch {
                logger.notice("quick translate attempt \(attempt + 1) failed: \(error.localizedDescription, privacy: .public)")
            }
        }
        failures += 1
        if failures >= 2 {
            let wait = Self.backoff[min(failures - 2, Self.backoff.count - 1)]
            pausedUntil = Date().addingTimeInterval(wait)
            onPause?(true)
            logger.error("translate paused \(wait)s after \(self.failures) failures")
        }
        return nil
    }

    /// 精译：大模型带前文；超时或出错返回 nil（保留快译）。
    private func refined(_ t: String, to: String, previous: [(text: String, tr: String?)]) async -> String? {
        if settings.gateway == nil { _ = try? await AzureCLIToken.shared.token(subscription: settings.subscription) }
        // 只走网关时没有快译垫底：多等一会儿（Sonnet 约 2 秒，偶尔 4–5 秒）
        let wait = settings.gateway == nil ? settings.llmTimeout : max(settings.llmTimeout, 8)
        do {
            let out = try await withTimeout(wait) { [self] in
                try await self.llmRequest(t, to: to, previous: previous)
            }
            llmFailures = 0
            stats["refined", default: 0] += 1
            return out
        } catch {
            llmFailures += 1
            stats["refineMissed", default: 0] += 1
            if llmFailures >= 3 { llmPausedUntil = Date().addingTimeInterval(60); llmFailures = 0 }
            logger.notice("refine missed: \(error.localizedDescription, privacy: .public)")
            return nil
        }
    }

    // MARK: 大模型（Azure OpenAI chat completions）

    static func systemPrompt(to: String) -> String {
        let lang = TranslationSettings.languageNames[to] ?? to
        return """
        你是会议实时字幕的同传译员。把【当前句】翻成\(lang)，只输出译文一行，不解释、不加引号、不重复前文。
        【前文】是这一路前几句的原文和已有译文，只作参考：不要重译前文，术语和人名的译法和前文保持一致。
        当前句可能是半句或有听写错误：结合【前文】和【会议背景】理解，按完整意思翻；明显的同音错字按背景纠正（例如 Escher 应为 Azure）。
        产品名、人名、缩写（MACC、Azure、GitHub Copilot 等）保持原文。当前句听不出意思时，按字面简短翻译。
        """
    }

    static func userPrompt(_ t: String, previous: [(text: String, tr: String?)], context c: TranslationContext) -> String {
        var bg: [String] = []
        if !c.title.isEmpty { bg.append("会议：" + c.title) }
        if !c.attendees.isEmpty { bg.append("参会人：" + c.attendees.prefix(12).joined(separator: ", ")) }
        if !c.phrases.isEmpty { bg.append("专有名词：" + c.phrases.prefix(60).joined(separator: ", ")) }
        if !c.screen.isEmpty { bg.append("屏幕上这页：" + String(c.screen.prefix(400))) }
        return "【会议背景】\(bg.isEmpty ? "（无）" : bg.joined(separator: "；"))\n【前文】\(previous.isEmpty ? "（无）" : "\n" + previous.map { "- " + $0.text + ($0.tr.map { " → " + $0 } ?? "") }.joined(separator: "\n"))\n\n【当前句】\(t)"
    }

    static func effortFor(_ model: String) -> String? { TranslationSettings.effort(for: model) }

    /// 请求地址。Anthropic → `<resource>/anthropic/v1/messages`；OpenAI → `<resource>/openai/v1/chat/completions`。
    public static func llmURL(model: String, endpoint: String, wireFormat: WireFormat? = nil) -> URL? {
        let hostOverride = TranslationSettings.llmModel(model)?.host.flatMap { $0.isEmpty ? nil : $0 }
        let resource = AzureEndpointHelper.resourceBase(hostOverride ?? endpoint)
        guard !resource.isEmpty else { return nil }
        if TranslationSettings.api(for: model, wireFormat: wireFormat) == "anthropic" { return URL(string: resource + "/anthropic/v1/messages") }
        return URL(string: resource + "/openai/v1/chat/completions")
    }

    /// 请求体：openai chat completions 或 Anthropic Messages。
    static func llmBody(model: String, system: String, user: String) -> [String: Any] {
        let effort = effortFor(model)
        if TranslationSettings.api(for: model) == "anthropic" {
            var b: [String: Any] = ["model": model, "max_tokens": 300, "system": system,
                                    "messages": [["role": "user", "content": user]]]
            if let e = effort { b["thinking"] = ["type": e] }                     // 不思考：快
            return b
        }
        var b: [String: Any] = ["model": model, "max_completion_tokens": 800,
                                "messages": [["role": "system", "content": system], ["role": "user", "content": user]]]
        if let e = effort { b["reasoning_effort"] = e }
        return b
    }

    /// 取出译文。Anthropic：拼 text 块；stop_reason = refusal 当失败（保留快译）。
    static func llmText(_ obj: [String: Any]?) -> String? {
        if let blocks = obj?["content"] as? [[String: Any]] {
            if obj?["stop_reason"] as? String == "refusal" { return nil }
            return blocks.filter { $0["type"] as? String == "text" }.compactMap { $0["text"] as? String }.joined()
        }
        return ((obj?["choices"] as? [[String: Any]])?.first?["message"] as? [String: Any])?["content"] as? String
    }

    private func llmRequest(_ t: String, to: String, previous: [(text: String, tr: String?)]) async throws -> String {
        let body = Self.llmBody(model: settings.llmModel, system: Self.systemPrompt(to: to),
                                user: Self.userPrompt(t, previous: previous, context: context))
        let req: URLRequest
        if let gw = settings.gateway {
            req = try gw.llmRequest(model: settings.llmModel, body: body, timeout: 20)
        } else {
            let token = try await AzureCLIToken.shared.token(subscription: settings.subscription)
            guard let url = Self.llmURL(model: settings.llmModel, endpoint: settings.llmEndpoint) else { throw CaptionError.connect("llm 地址无效") }
            var r = URLRequest(url: url)
            r.httpMethod = "POST"
            r.setValue("Bearer " + token, forHTTPHeaderField: "Authorization")
            r.setValue("application/json", forHTTPHeaderField: "Content-Type")
            if TranslationSettings.api(for: settings.llmModel) == "anthropic" { r.setValue("2023-06-01", forHTTPHeaderField: "anthropic-version") }
            r.httpBody = try JSONSerialization.data(withJSONObject: body)
            req = r
        }
        let (data, resp) = try await session.data(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard code == 200 else { throw CaptionError.connect("llm HTTP \(code)") }
        let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any]
        CostMeter.shared.addLLM("translate", model: settings.llmModel, response: obj)
        let out = Self.clean(Self.llmText(obj) ?? "")
        guard !out.isEmpty else { throw CaptionError.connect("llm: empty") }
        return out
    }

    /// 去掉模型偶尔加的引号、前缀和换行。
    static func clean(_ s: String) -> String {
        var t = s.trimmingCharacters(in: .whitespacesAndNewlines)
        if let nl = t.firstIndex(of: "\n") { t = String(t[..<nl]) }
        for p in ["译文：", "译文:", "Translation:", "翻译："] where t.hasPrefix(p) { t = String(t.dropFirst(p.count)) }
        let quotes: Set<Character> = ["\"", "“", "”", "「", "」", "'"]
        while let f = t.first, quotes.contains(f) { t.removeFirst() }
        while let l = t.last, quotes.contains(l) { t.removeLast() }
        return t.trimmingCharacters(in: .whitespaces)
    }

    // MARK: Azure Translator（逐句，备用）

    private func translatorRequest(_ text: String, to: String) async throws -> String {
        let token = try await AzureCLIToken.shared.token(subscription: settings.subscription)
        let base = AzureEndpointHelper.resourceBase(settings.endpoint)
        guard !base.isEmpty, var c = URLComponents(string: base + "/translator/text/v3.0/translate") else {
            throw CaptionError.connect("translator endpoint 无效")
        }
        c.queryItems = [URLQueryItem(name: "api-version", value: "3.0"), URLQueryItem(name: "to", value: to)]
        guard let url = c.url else { throw CaptionError.connect("translator URL 无效") }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("Bearer " + token, forHTTPHeaderField: "Authorization")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try JSONSerialization.data(withJSONObject: [["Text": text]])
        let (data, resp) = try await session.data(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard code == 200 else { throw CaptionError.connect("translator HTTP \(code)") }
        CostMeter.shared.addTranslator(chars: text.count)
        let arr = try JSONSerialization.jsonObject(with: data) as? [[String: Any]]
        let tr = (arr?.first?["translations"] as? [[String: Any]])?.first?["text"] as? String
        guard let tr, !tr.isEmpty else { throw CaptionError.connect("translator: empty") }
        return tr
    }
}

/// 给一个异步操作加超时（超时抛错，原任务取消）。
func withTimeout<T: Sendable>(_ seconds: Double, _ op: @escaping @Sendable () async throws -> T) async throws -> T {
    try await withThrowingTaskGroup(of: T.self) { g in
        g.addTask { try await op() }
        g.addTask {
            try await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000))
            throw CaptionError.connect("timeout \(seconds)s")
        }
        defer { g.cancelAll() }
        guard let first = try await g.next() else { throw CaptionError.connect("timeout") }
        return first
    }
}
