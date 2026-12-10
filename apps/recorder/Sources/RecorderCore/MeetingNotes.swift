import Foundation

/// 2.24：会中个人笔记（参考 Granola：自己随手记几个词，会后 AI 以笔记为骨架、用字幕补全成纪要草稿）。
/// 每条记下录音第几秒，和字幕同一个时钟，AI 能按时间对上那段话。
/// 会中随时写本机 `<stem>_notes.json`（不写 OneDrive）；录完 AI 整理后再写一次，带上 enhanced。
public struct MeetingNote: Sendable, Codable, Equatable, Identifiable {
    public var id: Int
    public var at: Double
    public var text: String
    public init(id: Int, at: Double, text: String) { self.id = id; self.at = at; self.text = text }
}

public final class MeetingNotes: @unchecked Sendable {
    private let lock = NSLock()
    private var items: [MeetingNote] = []
    private var nextID = 1

    public init() {}

    @discardableResult
    public func add(_ text: String, at: Double) -> MeetingNote? {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return nil }
        lock.lock(); defer { lock.unlock() }
        let n = MeetingNote(id: nextID, at: max(0, at), text: String(t.prefix(2000)))
        nextID += 1
        items.append(n)
        return n
    }

    public func remove(_ id: Int) { lock.lock(); items.removeAll { $0.id == id }; lock.unlock() }

    public func update(_ id: Int, _ text: String) {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        lock.lock(); defer { lock.unlock() }
        guard let i = items.firstIndex(where: { $0.id == id }) else { return }
        if t.isEmpty { items.remove(at: i) } else { items[i].text = t }
    }

    public var all: [MeetingNote] { lock.lock(); defer { lock.unlock() }; return items.sorted { $0.at < $1.at } }
    public var count: Int { lock.lock(); defer { lock.unlock() }; return items.count }

    public static func clock(_ s: Double) -> String {
        let t = Int(s)
        return t >= 3600 ? String(format: "%d:%02d:%02d", t / 3600, t % 3600 / 60, t % 60) : String(format: "%02d:%02d", t / 60, t % 60)
    }

    /// 给模型看的一行一条。
    public static func lines(_ ns: [MeetingNote]) -> String {
        ns.map { "〔\(clock($0.at))〕\($0.text)" }.joined(separator: "\n")
    }

    /// `<stem>_notes.json`：会后导入（纪要）优先采用。enhanced = AI 以笔记为骨架整理的 markdown（还没整理 / 失败为 nil）。
    public static func json(stem: String, _ ns: [MeetingNote], enhanced: String? = nil, model: String? = nil) -> [String: Any] {
        var j: [String: Any] = ["schema": "aimeetings-notes/1", "recording": stem,
                                "notes": ns.map { ["at": ($0.at * 10).rounded() / 10, "stamp": clock($0.at), "text": $0.text] as [String: Any] }]
        if let enhanced { j["enhanced"] = enhanced; j["enhanced_model"] = model ?? NSNull() }
        return j
    }

    public static func write(_ j: [String: Any], to url: URL) {
        guard let d = try? JSONSerialization.data(withJSONObject: j, options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]) else { return }
        try? d.write(to: url, options: .atomic)
    }

    /// 字幕记录里的一节：AI 整理（有的话）在前，原文在后。
    public static func section(_ ns: [MeetingNote], enhanced: String?) -> String {
        guard !ns.isEmpty else { return "" }
        var out = [""]
        if let e = enhanced?.trimmingCharacters(in: .whitespacesAndNewlines), !e.isEmpty {
            out += ["## 我的笔记（AI 按笔记 + 字幕整理，待核对）", "", e, ""]
        }
        out += ["## 我的笔记（会上原文，\(ns.count) 条）", ""]
        out += ns.map { "- `\(clock($0.at))` \($0.text)" }
        return out.joined(separator: "\n") + "\n"
    }
}

/// 2.24：会中问 AI（参考 Granola / Otter / Zoom AI Companion 的会中提问）：按到目前为止的字幕、会议状态、共享屏幕和我的笔记回答。
/// 2.31：联网搜索的出处
public struct WebSource: Sendable, Codable, Equatable, Hashable {
    public var title: String
    public var url: String
    public init(title: String, url: String) { self.title = title; self.url = url }
}

public struct MeetingQA: Sendable, Codable, Equatable, Identifiable {
    public var id: Int
    public var at: Double
    public var question: String
    public var answer: String
    public var refs: [String]
    public var failed: Bool
    /// 2.31：会上别人提的问题（自动起草的答案）：谁问的、原话；手动问的为空。
    public var asker: String?
    public var quote: String?
    /// 2.31：联网搜到的出处
    public var sources: [WebSource] = []
    public var web = false
    /// 2.32：建议应答方案（别人提问时）：一句可以直接说的话、要点、别踩的坑、可以反问的澄清问题。
    public var say: String?
    public var points: [String]?
    public var caution: String?
    public var askBack: String?
    /// 2.32：先出的快稿，联网版还在查（查完替换同一条）。
    public var pending: Bool?
    public init(id: Int, at: Double, question: String, answer: String, refs: [String] = [], failed: Bool = false,
                asker: String? = nil, quote: String? = nil, sources: [WebSource] = [], web: Bool = false) {
        self.id = id; self.at = at; self.question = question; self.answer = answer; self.refs = refs; self.failed = failed
        self.asker = asker; self.quote = quote; self.sources = sources; self.web = web
    }

    /// 2.31：一键总结（会中随时点：到现在的总结 + 我接下来可以问的问题）
    public static let oneClickSummary = "一键总结：到现在为止谈了什么、定了什么、还有什么没定；再给我 3 个现在值得问的好问题。"

    /// 面板上的快捷问题。
    public static let presets: [String] = [
        "最近 5 分钟说了什么？",
        "现在在争论什么，各方立场是什么？",
        "到目前为止有哪些待办，谁负责？",
        "我接下来可以问什么好问题？",
    ]

    public static func section(_ qs: [MeetingQA]) -> String {
        let ok = qs.filter { !$0.failed }
        guard !ok.isEmpty else { return "" }
        var out = ["", "## 会上问 AI（\(ok.count) 条）", ""]
        for q in ok {
            let who = q.asker.map { "\($0) 问：" } ?? ""
            out.append("- **〔\(MeetingNotes.clock(q.at))〕\(who)\(q.question)**")
            for l in q.answer.split(separator: "\n", omittingEmptySubsequences: true) { out.append("  " + l) }
            if !q.sources.isEmpty {
                out.append("  出处：" + q.sources.map { "[\($0.title.isEmpty ? $0.url : $0.title)](\($0.url))" }.joined(separator: "、"))
            }
        }
        return out.joined(separator: "\n") + "\n"
    }
}
