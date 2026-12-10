import Foundation

/// 2.31：每场会议的 AI 成本。
///
/// 记的都是真实用量：大模型按接口回的 usage（输入 / 缓存命中 / 输出 token），实时转写按真的发出去的音频秒数，
/// Translator 按字符，联网搜索按次。价格表是 2026-11 的公开价（Azure 零售价 / Anthropic / 网关价目），
/// 只用来估算，不是账单。
public final class CostMeter: @unchecked Sendable {
    public struct Price: Sendable, Equatable {
        public var input: Double        // 美元 / 百万 token
        public var cached: Double
        public var cacheWrite: Double
        public var output: Double
        public init(_ input: Double, cached: Double, cacheWrite: Double = 0, output: Double) {
            self.input = input; self.cached = cached; self.cacheWrite = cacheWrite; self.output = output
        }
    }

    /// 大模型价格（美元 / 百万 token）。不在表里的按 Sonnet 估（宁高勿低）。
    public static let llmPrices: [String: Price] = [
        "claude-sonnet-5-5": Price(2, cached: 0.1, cacheWrite: 2.5, output: 10),
        "claude-haiku-5-5-dz": Price(0.1, cached: 0.01, cacheWrite: 0.125, output: 0.5),
        "claude-haiku-5-5": Price(0.1, cached: 0.01, cacheWrite: 0.125, output: 0.5),
        "gpt-5.4-mini": Price(0.75, cached: 0.075, output: 4.5),
        "gpt-6.2-sol": Price(2, cached: 0.1, output: 10),
        "gpt-6.1-terra": Price(1, cached: 0.05, output: 5),
        "gpt-6-sol-new": Price(2, cached: 0.1, output: 10),
        "DeepSeek-V4.1-Flash-1017": Price(0.3, cached: 0.006, output: 1.2),
        "mai-thinking-1": Price(2, cached: 0.2, output: 8),
    ]
    /// 实时转写（美元 / 音频小时）：MAI-Transcribe-2 $0.54（会后 2.5 价目表还没公布，先按同价记）；gpt-realtime-whisper / gpt-live-transcribe $1.02；Azure Speech 实时 $1。
    public static let audioPerHour: [String: Double] = [
        "mai": 0.54, "post": 0.54, "post2": 0.54, "whisper": 1.02, "live": 1.02, "speech": 1.0, "local": 0,
    ]
    public static let translatorPerMillionChars = 10.0
    public static let webSearchPerCall = 0.01
    /// 只用于显示「约 ¥」。
    public static let cnyPerUSD = 7.2

    public struct Usage: Sendable, Equatable {
        public var input = 0, cached = 0, cacheWrite = 0, output = 0
        public init(input: Int = 0, cached: Int = 0, cacheWrite: Int = 0, output: Int = 0) {
            self.input = input; self.cached = cached; self.cacheWrite = cacheWrite; self.output = output
        }
    }

    public static let shared = CostMeter()

    private let lock = NSLock()
    private var llm: [String: (calls: Int, u: Usage)] = [:]      // key: 用途|模型
    private var audio: [String: Double] = [:]                     // key: 引擎 → 秒
    private var translatorChars = 0
    private var searches = 0
    public private(set) var since = Date()

    public init() {}

    public func reset(now: Date = Date()) {
        lock.lock(); llm = [:]; audio = [:]; translatorChars = 0; searches = 0; since = now; lock.unlock()
    }

    // MARK: 记账

    public func addLLM(_ purpose: String, model: String, _ u: Usage) {
        lock.lock(); defer { lock.unlock() }
        var e = llm[purpose + "|" + model] ?? (0, Usage())
        e.calls += 1
        e.u.input += u.input; e.u.cached += u.cached; e.u.cacheWrite += u.cacheWrite; e.u.output += u.output
        llm[purpose + "|" + model] = e
    }

    /// 从接口回包里取 usage 记一笔（OpenAI chat / Responses / Anthropic 三种格式都认）。
    public func addLLM(_ purpose: String, model: String, response obj: [String: Any]?) {
        guard let u = Self.usage(obj) else { return }
        addLLM(purpose, model: model, u)
    }

    public func addAudio(engine: String, seconds: Double) {
        guard seconds > 0 else { return }
        lock.lock(); audio[engine, default: 0] += seconds; lock.unlock()
    }

    public func addTranslator(chars: Int) { lock.lock(); translatorChars += chars; lock.unlock() }
    public func addSearch() { lock.lock(); searches += 1; lock.unlock() }

    /// 统一成「新输入 / 缓存命中 / 写缓存 / 输出」。OpenAI 的 prompt_tokens 含缓存部分，要减掉。
    public static func usage(_ obj: [String: Any]?) -> Usage? {
        guard let u = obj?["usage"] as? [String: Any] else { return nil }
        func i(_ v: Any?) -> Int { (v as? Int) ?? (v as? NSNumber)?.intValue ?? 0 }
        if u["prompt_tokens"] != nil {                                 // chat completions
            let cached = i((u["prompt_tokens_details"] as? [String: Any])?["cached_tokens"])
            return Usage(input: max(0, i(u["prompt_tokens"]) - cached), cached: cached, output: i(u["completion_tokens"]))
        }
        if let d = u["input_tokens_details"] as? [String: Any] {        // Responses API
            let cached = i(d["cached_tokens"])
            return Usage(input: max(0, i(u["input_tokens"]) - cached), cached: cached, output: i(u["output_tokens"]))
        }
        // Anthropic：input_tokens 不含缓存
        return Usage(input: i(u["input_tokens"]), cached: i(u["cache_read_input_tokens"]),
                     cacheWrite: i(u["cache_creation_input_tokens"]), output: i(u["output_tokens"]))
    }

    // MARK: 结果

    public struct Line: Sendable, Equatable {
        public var item: String       // 实时字幕 · MAI-Transcribe-2 / 精译 · claude-sonnet-5-5 …
        public var detail: String     // 74 分钟 / 512 次 · 31 万 token
        public var usd: Double
    }

    public struct Report: Sendable, Equatable {
        public var lines: [Line]
        public var minutes: Double
        public var total: Double { lines.reduce(0) { $0 + $1.usd } }
        public var perHour: Double { minutes > 0.5 ? total / minutes * 60 : 0 }
    }

    static let purposeNames = ["translate": "精译", "screen": "看屏幕", "recap": "会议进展", "mention": "提到我",
                               "question": "判断提问", "answer": "起草回答", "search": "联网回答", "qa": "提问", "enhance": "会后整理"]
    static let engineNames = ["mai": "MAI-Transcribe-2", "whisper": "gpt-realtime-whisper", "live": "gpt-live-transcribe",
                              "speech": "Azure Speech", "local": "本机识别", "post": "MAI-Transcribe-2.5", "post2": "MAI-Transcribe-2"]

    public static func cost(model: String, _ u: Usage) -> Double {
        let p = llmPrices[model] ?? llmPrices["claude-sonnet-5-5"]!
        return (Double(u.input) * p.input + Double(u.cached) * p.cached + Double(u.cacheWrite) * p.cacheWrite
                + Double(u.output) * p.output) / 1_000_000
    }

    public func report(now: Date = Date()) -> Report {
        lock.lock(); let l = llm; let a = audio; let chars = translatorChars; let s = searches; let t0 = since; lock.unlock()
        var out: [Line] = []
        for (engine, sec) in a.sorted(by: { $0.value > $1.value }) {
            let usd = sec / 3600 * (Self.audioPerHour[engine] ?? 1.02)
            out.append(Line(item: (engine.hasPrefix("post") ? "会后转录 · " : "实时字幕 · ") + (Self.engineNames[engine] ?? engine), detail: "音频 \(Int((sec / 60).rounded())) 分钟（两路合计）", usd: usd))
        }
        if chars > 0 {
            out.append(Line(item: "快译 · Azure Translator", detail: "\(chars) 字符", usd: Double(chars) * Self.translatorPerMillionChars / 1_000_000))
        }
        let rows = l.map { (k, v) -> Line in
            let parts = k.split(separator: "|", maxSplits: 1).map(String.init)
            let tokens = v.u.input + v.u.cached + v.u.cacheWrite + v.u.output
            return Line(item: (Self.purposeNames[parts[0]] ?? parts[0]) + " · " + parts[1],
                        detail: "\(v.calls) 次 · \(Self.tokenText(tokens)) token", usd: Self.cost(model: parts[1], v.u))
        }
        out += rows.sorted { $0.usd > $1.usd }
        if s > 0 { out.append(Line(item: "联网搜索", detail: "\(s) 次", usd: Double(s) * Self.webSearchPerCall)) }
        return Report(lines: out, minutes: now.timeIntervalSince(t0) / 60)
    }

    static func tokenText(_ n: Int) -> String {
        n >= 10_000 ? String(format: "%.1f 万", Double(n) / 10_000) : "\(n)"
    }

    public static func money(_ usd: Double) -> String {
        usd < 0.01 ? "<$0.01" : String(format: "$%.2f（约 ¥%.1f）", usd, usd * cnyPerUSD)
    }
}

public extension CostMeter.Report {
    /// 写进 meta.json / _companion.json。
    func json() -> [String: Any] {
        ["usd": (total * 10000).rounded() / 10000, "per_hour_usd": (perHour * 100).rounded() / 100,
         "minutes": (minutes * 10).rounded() / 10, "basis": "usage x list price 2026-11",
         "items": lines.map { ["item": $0.item, "detail": $0.detail, "usd": ($0.usd * 10000).rounded() / 10000] }]
    }

    /// 附在字幕记录最后。
    func markdown() -> String {
        guard !lines.isEmpty else { return "" }
        var s = "\n## 本场 AI 成本（估算）\n\n合计 **\(CostMeter.money(total))**，\(Int(minutes.rounded())) 分钟"
        if perHour > 0 { s += "，折合每小时 \(CostMeter.money(perHour))" }
        s += "。按真实用量 × 2026-11 公开价估算，不是账单。\n\n| 项目 | 用量 | 美元 |\n|---|---|---|\n"
        for l in lines { s += "| \(l.item) | \(l.detail) | \(String(format: "%.3f", l.usd)) |\n" }
        return s
    }
}
