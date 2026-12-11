import Foundation
import os.log

private let logger = Logger(subsystem: RecorderLog.subsystem, category: "Companion")

/// 2.13：会上「谁问我、问什么」和「到哪了」（会议转写模型与「谁问我」设计 2026-11-18 §2a）。
///
/// - 点名：对方一路定稿的一句里出现我的别名 → 这句加前 3 句交给 gpt-5.4-mini（不推理）判断是不是在问我 / 请我确认 / 给我派活；
///   只是提到我（含「我猜大卫的意思是…」这种替我转述）只记一笔、不弹。同一个人 60 秒内连着问，合并成一张卡片。
/// - 到哪了：按下时（或会中每 4 分钟、攒够新句子时）用 gpt-5.4-mini 增量更新一份会议状态：现在在谈什么、要点、已定、未定。
///   不是每次从头总结整场，所以按下去基本马上有。
/// - 我答了没有：点名后 45 秒内「我」一路说了一句像样的话，就当已回应；面板里也可以手动标已答。
/// 失败只是没有卡片 / 状态不更新，不影响字幕和录音。

/// 我的名字和别名：设置里填的（mentionExtraNames，逗号分隔）。
public enum MyNames {
    public static func load(_ d: UserDefaults = .standard, glossaryMe: [String] = []) -> [String] {
        let extra = (d.string(forKey: "mentionExtraNames") ?? "").split(whereSeparator: { ",，、;；".contains($0) }).map(String.init)
        return clean(glossaryMe + extra)
    }

    /// 补上会上真正的叫法：三个字的中文名加名（张大伟 → 大伟），「Dave Zhang」加名（Dave）；
    /// 去掉邮箱 / 账号式的别名（会上没人这么叫）、太短的拉丁名（会误报）、重复。
    static func clean(_ raw: [String]) -> [String] {
        var expanded: [String] = []
        for n in raw {
            let t = n.trimmingCharacters(in: .whitespaces)
            expanded.append(t)
            let latin = t.unicodeScalars.allSatisfy { $0.isASCII }
            if !latin, t.count == 3, !t.hasSuffix("总") { expanded.append(String(t.dropFirst())) }
            if latin, t.contains(" "), let first = t.split(separator: " ").first, first.count >= 4 { expanded.append(String(first)) }
        }
        var seen = Set<String>(), out: [String] = []
        for n in expanded {
            let t = n.trimmingCharacters(in: .whitespaces)
            guard !t.isEmpty, !t.contains("@"), !t.contains("."), seen.insert(t.lowercased()).inserted else { continue }
            let latin = t.unicodeScalars.allSatisfy { $0.isASCII }
            if latin && t.count < 3 { continue }
            if !latin && t.count < 2 { continue }
            if latin && t == t.lowercased() && !t.contains(" ") && t.count > 6 { continue }   // davidzhang 这种账号名
            out.append(t)
        }
        return out
    }

    /// 2.43.1：把文字里我的别名 / 同音字（大卫、大伟、张大伟、David…）统一换成规范名 names[0]。
    /// 已经是规范名的地方原样跳过（不会把「David Zhang」换成「David Zhang Liu」）；拉丁别名按词边界、不分大小写。
    public static func canonicalize(_ text: String, names: [String]) -> String {
        guard let canon = names.first, !canon.isEmpty, !text.isEmpty else { return text }
        let aliases = names.dropFirst().filter { !$0.isEmpty && $0.lowercased() != canon.lowercased() }.sorted { $0.count > $1.count }
        guard !aliases.isEmpty else { return text }
        let cs = Array(text), canonCs = Array(canon.lowercased())
        func isLatin(_ c: Character) -> Bool { c.isASCII && (c.isLetter || c.isNumber) }
        func at(_ i: Int, _ w: [Character]) -> Bool {
            guard i + w.count <= cs.count else { return false }
            for k in 0 ..< w.count where Character(cs[i + k].lowercased()) != w[k] { return false }
            let latin = w.allSatisfy { $0.isASCII }
            if latin {
                if i > 0, isLatin(cs[i - 1]) { return false }
                if i + w.count < cs.count, isLatin(cs[i + w.count]) { return false }
            }
            return true
        }
        let al = aliases.map { Array($0.lowercased()) }
        var out = "", i = 0
        while i < cs.count {
            if at(i, canonCs) { out += String(cs[i ..< i + canonCs.count]); i += canonCs.count; continue }
            if let a = al.first(where: { at(i, $0) }) { out += canon; i += a.count; continue }
            out.append(cs[i]); i += 1
        }
        return out
    }
}

extension MeetingState {
    /// 2.43.1：状态里所有文字过一遍（人名规范化用）。
    public func mapText(_ f: (String) -> String) -> MeetingState {
        var s = self
        s.topic = f(topic); s.brief = f(brief); s.screen = f(screen)
        s.keywords = keywords.map(f)
        s.chapters = chapters.map { .init(at: $0.at, title: f($0.title), summary: f($0.summary)) }
        s.todos = todos.map { .init(who: f($0.who), what: f($0.what), due: $0.due, at: $0.at) }
        s.points = points.map { .init(at: $0.at, text: f($0.text)) }
        s.decided = decided.map(f); s.open = open.map(f)
        s.review = review?.mapText(f)
        func walk(_ n: MindNode) -> MindNode { MindNode(f(n.t), n.c.map(walk)) }
        s.map = map.map(walk)
        return s
    }

    /// 我的别名 → 规范名；待办里负责人写「我」的也换成规范名（一图流给别人看，「我」是谁说不清）。
    public func canonicalNames(_ names: [String]) -> MeetingState {
        guard let canon = names.first, !canon.isEmpty else { return self }
        var s = mapText { MyNames.canonicalize($0, names: names) }
        s.todos = s.todos.map { var t = $0; if t.who == "我" { t.who = canon }; return t }
        return s
    }
}

/// 2.31：便宜的本地预筛：这句像不像一个实质问题（像才去问快模型）。
public enum QuestionMatcher {
    static let zhCues = ["吗", "呢", "怎么", "为什么", "为啥", "多少", "几个", "多久", "什么时候", "哪些", "哪个", "哪里",
                         "是否", "能不能", "可不可以", "有没有", "支不支持", "是不是", "如何", "区别", "对比", "价格", "多大"]
    static let enCues = ["what", "how", "why", "when", "which", "where", "who", "can you", "could you", "do you", "does",
                         "is there", "are there", "is it", "will", "should"]
    static let smallTalk = ["听得到", "听到吗", "看得到", "看到吗", "能看到", "声音", "对吧", "是吧", "好吗", "可以吗", "行吗",
                            "can you hear", "can you see", "right?", "okay?", "ok?"]

    public static func looksLikeQuestion(_ text: String) -> Bool {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let lower = t.lowercased()
        let latin = t.unicodeScalars.filter { $0.isASCII && CharacterSet.letters.contains($0) }.count > t.count / 2
        guard latin ? lower.split(separator: " ").count >= 4 : t.count >= 6 else { return false }
        if smallTalk.contains(where: { lower.contains($0) }) && t.count < 16 { return false }
        if t.hasSuffix("？") || t.hasSuffix("?") { return true }
        if latin { return enCues.contains { lower.hasPrefix($0 + " ") } }
        return zhCues.contains { t.contains($0) }
    }
}

public enum MentionMatcher {
    /// 这句里点到我的那个名字（中文直接包含；拉丁名按词边界、不分大小写）。没有返回 nil。
    public static func hit(_ text: String, names: [String]) -> String? {
        for n in names.sorted(by: { $0.count > $1.count }) {
            if n.unicodeScalars.allSatisfy({ $0.isASCII }) {
                let pat = "(?i)(?<![A-Za-z])" + NSRegularExpression.escapedPattern(for: n) + "(?![A-Za-z])"
                if text.range(of: pat, options: .regularExpression) != nil { return n }
            } else if text.contains(n) { return n }
        }
        return nil
    }
}

public struct Mention: Sendable, Equatable, Codable, Identifiable {
    public enum Kind: String, Sendable, Codable { case question, request, confirm, mention }
    public var id: Int
    public var at: Double            // 距会议开始的秒数
    public var who: String
    public var kind: Kind
    public var ask: String
    public var quote: String
    public var answered: Bool
    public var count: Int = 1        // 合并了几次

    public init(id: Int, at: Double, who: String, kind: Kind, ask: String, quote: String, answered: Bool, count: Int = 1) {
        self.id = id; self.at = at; self.who = who; self.kind = kind; self.ask = ask; self.quote = quote
        self.answered = answered; self.count = count
    }

    public var shown: Bool { kind != .mention }
    public var verb: String {
        switch kind { case .question: "问你"; case .request: "请你做"; case .confirm: "请你确认"; case .mention: "提到你" }
    }
}

/// 「到哪了」：滚动更新的会议状态。
/// 2.25：会议脑图（飞书妙记式思维导图）：根 = 会议主题，下面 2–3 层。
public struct MindNode: Sendable, Equatable, Codable, Identifiable {
    public var t: String
    public var c: [MindNode]
    public var id: String { t + "#\(c.count)" }
    public init(_ t: String, _ c: [MindNode] = []) { self.t = t; self.c = c }
    enum CodingKeys: String, CodingKey { case t, c }
    public init(from d: Decoder) throws {
        let k = try d.container(keyedBy: CodingKeys.self)
        t = try k.decodeIfPresent(String.self, forKey: .t) ?? ""
        c = try k.decodeIfPresent([MindNode].self, forKey: .c) ?? []
    }

    static func parse(_ any: Any?, depth: Int = 0) -> MindNode? {
        guard depth < 4, let j = any as? [String: Any] else { return nil }
        let t = ((j["t"] ?? j["text"]) as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return nil }
        let kids = ((j["c"] ?? j["children"]) as? [Any] ?? []).prefix(8).compactMap { parse($0, depth: depth + 1) }
        return MindNode(t, Array(kids))
    }

    public var count: Int { 1 + c.reduce(0) { $0 + $1.count } }

    /// Obsidian / GitHub 都能渲染的 Mermaid mindmap。括号之类是形状语法，换成全角。
    public func mermaid() -> String {
        func clean(_ s: String) -> String {
            var x = s
            for (a, b) in [("(", "（"), (")", "）"), ("[", "【"), ("]", "】"), ("{", "｛"), ("}", "｝"), ("\n", " "), ("`", "'"), ("\"", "'")] {
                x = x.replacingOccurrences(of: a, with: b)
            }
            return x.trimmingCharacters(in: .whitespaces)
        }
        var out = ["mindmap", "  root((\(clean(t))))"]
        func walk(_ n: MindNode, _ depth: Int) {
            for k in n.c { out.append(String(repeating: "  ", count: depth + 2) + clean(k.t)); walk(k, depth + 1) }
        }
        walk(self, 0)
        return out.joined(separator: "\n")
    }
}

public struct MeetingState: Sendable, Equatable, Codable {
    public struct Point: Sendable, Equatable, Codable { public var at: String; public var text: String }
    /// 2.25：章节（飞书妙记「智能章节」）：整场按话题分段，最新一章是正在谈的。
    public struct Chapter: Sendable, Equatable, Codable, Identifiable {
        public var at: String; public var title: String; public var summary: String
        public var id: String { at + title }
        public init(at: String, title: String, summary: String) { self.at = at; self.title = title; self.summary = summary }
    }
    /// 2.26.1：待办（Teams / 腾讯会议 / 飞书妙记都单列：谁、做什么、什么时候）。
    public struct Todo: Sendable, Equatable, Codable, Identifiable {
        public var who: String; public var what: String; public var due: String; public var at: String
        public var id: String { what }
        public init(who: String, what: String, due: String, at: String) { self.who = who; self.what = what; self.due = due; self.at = at }
    }
    public var topic = ""
    /// 2.27：一图流用：整场一句话概括、关键词（标高亮）。
    public var brief = ""
    public var keywords: [String] = []
    public var chapters: [Chapter] = []
    public var todos: [Todo] = []
    public var map: MindNode?
    public var points: [Point] = []
    public var decided: [String] = []
    public var open: [String] = []
    public var screen = ""                    // 2.19：屏幕上现在是哪页、讲到页上哪一点
    /// 2.54.1：Review 会（Territory / ROB / 2by2）按人 → 他的客户、再按 manager 分开总结，不混成一锅。非 Review 会是 nil。
    public var review: Review?
    public var updatedAt: Double = 0          // 距会议开始的秒数
    public var lines = 0                      // 已经读到第几句
    public var pages = 0                      // 2.19：已经读到第几条屏幕记录
    public init() {}

    enum CodingKeys: String, CodingKey { case topic, brief, keywords, chapters, todos, map, points, decided, open, screen, review, updatedAt, lines, pages }
    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        topic = try c.decodeIfPresent(String.self, forKey: .topic) ?? ""
        chapters = try c.decodeIfPresent([Chapter].self, forKey: .chapters) ?? []
        todos = try c.decodeIfPresent([Todo].self, forKey: .todos) ?? []
        brief = try c.decodeIfPresent(String.self, forKey: .brief) ?? ""
        keywords = try c.decodeIfPresent([String].self, forKey: .keywords) ?? []
        map = try c.decodeIfPresent(MindNode.self, forKey: .map)
        points = try c.decodeIfPresent([Point].self, forKey: .points) ?? []
        decided = try c.decodeIfPresent([String].self, forKey: .decided) ?? []
        open = try c.decodeIfPresent([String].self, forKey: .open) ?? []
        screen = try c.decodeIfPresent(String.self, forKey: .screen) ?? ""
        review = try c.decodeIfPresent(Review.self, forKey: .review)
        updatedAt = try c.decodeIfPresent(Double.self, forKey: .updatedAt) ?? 0
        lines = try c.decodeIfPresent(Int.self, forKey: .lines) ?? 0
        pages = try c.decodeIfPresent(Int.self, forKey: .pages) ?? 0
    }
}

extension MeetingState {
    /// 2.54.1：Review 会的分人总结。
    public struct Review: Sendable, Equatable, Codable {
        /// 一个人的 Territory：他负责的客户逐个说。
        public struct Person: Sendable, Equatable, Codable, Identifiable {
            public var who: String
            public var manager: String
            public var summary: String
            public var customers: [Account]
            public var asks: [String]
            public var id: String { who }
            public init(who: String, manager: String = "", summary: String = "", customers: [Account] = [], asks: [String] = []) {
                self.who = who; self.manager = manager; self.summary = summary; self.customers = customers; self.asks = asks
            }
        }
        public struct Account: Sendable, Equatable, Codable, Identifiable {
            public var name: String
            public var update: String
            public var risk: String
            public var next: String
            public var id: String { name }
            public init(name: String, update: String = "", risk: String = "", next: String = "") {
                self.name = name; self.update = update; self.risk = risk; self.next = next
            }
        }
        /// 一位 manager：对他这组人的总结、他提的要求。
        public struct Manager: Sendable, Equatable, Codable, Identifiable {
            public var who: String
            public var team: [String]
            public var summary: String
            public var asks: [String]
            public var id: String { who }
            public init(who: String, team: [String] = [], summary: String = "", asks: [String] = []) {
                self.who = who; self.team = team; self.summary = summary; self.asks = asks
            }
        }
        public var people: [Person] = []
        public var managers: [Manager] = []
        public var isEmpty: Bool { people.isEmpty && managers.isEmpty }
        public init(people: [Person] = [], managers: [Manager] = []) { self.people = people; self.managers = managers }

        enum CodingKeys: String, CodingKey { case people, managers }
        public init(from d: Decoder) throws {
            let c = try d.container(keyedBy: CodingKeys.self)
            people = try c.decodeIfPresent([Person].self, forKey: .people) ?? []
            managers = try c.decodeIfPresent([Manager].self, forKey: .managers) ?? []
        }

        /// 模型给的 JSON → 结构；名字空的丢掉。
        static func parse(_ any: Any?) -> Review? {
            guard let j = any as? [String: Any] else { return nil }
            func str(_ o: [String: Any], _ k: String) -> String { (o[k] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines) }
            func strs(_ o: [String: Any], _ k: String) -> [String] {
                (o[k] as? [String] ?? []).map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
            }
            let people: [Person] = (j["people"] as? [[String: Any]] ?? []).prefix(20).compactMap { p in
                let who = str(p, "who")
                guard !who.isEmpty else { return nil }
                let cs: [Account] = (p["customers"] as? [[String: Any]] ?? []).prefix(12).compactMap { c in
                    let n = str(c, "name")
                    return n.isEmpty ? nil : Account(name: n, update: str(c, "update"), risk: str(c, "risk"), next: str(c, "next"))
                }
                return Person(who: who, manager: str(p, "manager"), summary: str(p, "summary"), customers: cs, asks: strs(p, "asks"))
            }
            let managers: [Manager] = (j["managers"] as? [[String: Any]] ?? []).prefix(8).compactMap { m in
                let who = str(m, "who")
                return who.isEmpty ? nil : Manager(who: who, team: strs(m, "team"), summary: str(m, "summary"), asks: strs(m, "asks"))
            }
            let r = Review(people: people, managers: managers)
            return r.isEmpty ? nil : r
        }

        func mapText(_ f: (String) -> String) -> Review {
            Review(people: people.map { p in
                Person(who: f(p.who), manager: f(p.manager), summary: f(p.summary),
                       customers: p.customers.map { Account(name: f($0.name), update: f($0.update), risk: f($0.risk), next: f($0.next)) },
                       asks: p.asks.map(f))
            }, managers: managers.map { Manager(who: f($0.who), team: $0.team.map(f), summary: f($0.summary), asks: $0.asks.map(f)) })
        }

        /// Markdown（Vault 速览页 / 字幕记录的会中总结共用）。heading 是「## 」或「### 」。
        public func markdown(heading h: String, name: (String) -> String = { $0 }, fix: (String) -> String = { $0 }) -> [String] {
            var b: [String] = []
            if !people.isEmpty {
                b += [h + "按人复盘（Territory）", ""]
                for p in people {
                    b.append("**\(name(p.who))**" + (p.manager.isEmpty ? "" : "（manager：\(name(p.manager))）") + (p.summary.isEmpty ? "" : "：" + fix(p.summary)))
                    for c in p.customers {
                        var parts: [String] = []
                        if !c.update.isEmpty { parts.append(fix(c.update)) }
                        if !c.risk.isEmpty { parts.append("⚠️ " + fix(c.risk)) }
                        if !c.next.isEmpty { parts.append("➡️ " + fix(c.next)) }
                        b.append("- **\(fix(c.name))**" + (parts.isEmpty ? "" : "：" + parts.joined(separator: "；")))
                    }
                    for a in p.asks { b.append("- 🙋 " + fix(a)) }
                    b.append("")
                }
            }
            if !managers.isEmpty {
                b += [h + "Manager 总结", ""]
                for m in managers {
                    b.append("**\(name(m.who))**" + (m.team.isEmpty ? "" : "（\(m.team.map(name).joined(separator: "、"))）") + (m.summary.isEmpty ? "" : "：" + fix(m.summary)))
                    for a in m.asks { b.append("- 📌 " + fix(a)) }
                    b.append("")
                }
            }
            return b
        }
    }
}

public struct CompanionSettings: Sendable, Equatable {
    public var mentions: Bool                // 点名提醒（缺省开）
    public var notify: Bool                  // 点名时同时发系统通知（缺省开，通知中心里会后还能翻到）
    public var endpoint: String
    public var model: String                 // 点名判断：要快（约 2 秒），缺省 GPT-5.4 mini
    public var subscription: String
    /// 2.20：「到哪了」和会后屏幕总结用的大模型（GPT / Claude），缺省 Claude Sonnet 5.5。
    public var recapModel: String = CompanionSettings.defaultRecapModel
    /// 2.31：会上别人提问时自动起草回答（会上内容 + 联网搜索），缺省开
    public var autoAnswer: Bool = true
    /// 2.31：联网搜索用的模型（Azure Responses API 的 web_search 工具）
    public var searchModel: String = "gpt-5.4-mini"
    /// 2.33.1：AI 网关（WebIQ 搜索）
    public var gateway: String = WebIQ.defaultEndpoint

    public static let defaultRecapModel = "claude-sonnet-5-5"
    /// 设置里可选的总结模型（和精译同一张表里的 GPT / Claude）。
    public static let recapModels: [(id: String, name: String, note: String)] = [
        ("claude-sonnet-5-5", "Claude Sonnet 5.5（缺省）", "总结最稳，能把字幕和页上的数字对上"),
        ("gpt-6.2-sol", "GPT-6.2 Sol", "和 Sonnet 差不多，偶尔慢一点"),
        ("gpt-6.1-terra", "GPT-6.1 Terra", ""),
        ("claude-haiku-5-5-dz", "Claude Haiku 5.5", "快、省，要点略粗"),
        ("gpt-5.4-mini", "GPT-5.4 mini", "以前的缺省；最快，但常漏要点"),
    ]

    public static func load(_ d: UserDefaults = .standard) -> CompanionSettings {
        let conn = Connection.current(d)
        let scope = conn.activeScope
        let textRole = RoleSelectionStore.load(.aiText, scope: scope, d)
        let ep = (!conn.usesKey && !conn.usesLocal ? textRole?.endpoint : nil)
            ?? d.string(forKey: "captionTranslateLLMEndpoint").flatMap { $0.isEmpty ? nil : $0 }
            ?? Personal.swcLLM
        let recap = textRole?.model
            ?? d.string(forKey: "companionRecapModel").flatMap { $0.isEmpty ? nil : $0 }
            ?? defaultRecapModel
        let quick = textRole?.model
            ?? d.string(forKey: "companionModel").flatMap { $0.isEmpty ? nil : $0 }
            ?? "gpt-5.4-mini"
        let search = textRole?.model
            ?? d.string(forKey: "companionSearchModel").flatMap { $0.isEmpty ? nil : $0 }
            ?? "gpt-5.4-mini"
        let gwEndpoint: String
        if conn.usesLocal {
            let localEp = textRole?.endpoint.trimmingCharacters(in: .whitespacesAndNewlines)
            gwEndpoint = (localEp?.isEmpty == false ? localEp! : conn.localLLMEndpoint)
        } else {
            gwEndpoint = d.string(forKey: "gatewayEndpoint").flatMap { $0.isEmpty ? nil : $0 } ?? WebIQ.defaultEndpoint
        }
        return CompanionSettings(
            mentions: d.object(forKey: "mentionAlerts") as? Bool ?? true,
            notify: d.object(forKey: "mentionNotify") as? Bool ?? true,
            endpoint: ep,
            model: quick,
            subscription: RoleSelectionStore.subscription(d),
            recapModel: recap,
            autoAnswer: d.object(forKey: "autoAnswerQuestions") as? Bool ?? true,
            searchModel: search,
            gateway: gwEndpoint)
    }
}

public actor MeetingCompanion {
    public struct Line: Sendable, Codable, Equatable {
        public var at: Double; public var who: String; public var me: Bool; public var text: String
    }
    public enum MentionEvent: Sendable, Equatable {
        case new(Mention), merged(Mention), logged(Mention)
        /// 2.31：别人（没点我名）问了个像样的问题 → App 去起草回答
        case question(who: String, text: String, at: Double)
    }

    public typealias Ask = @Sendable (_ system: String, _ user: String, _ maxTokens: Int, _ effort: String?) async throws -> String
    /// 2.31：带联网搜索的问（回答 + 出处）
    public typealias SearchAsk = @Sendable (_ system: String, _ user: String, _ maxTokens: Int) async throws -> (String, [WebSource])

    private let settings: CompanionSettings
    public let names: [String]
    private let me: String
    public nonisolated let started: Date
    private var title: String
    private var attendees: [String]
    private let ask: Ask
    /// 2.20：总结（到哪了）用的大模型；测试里传了 ask 时两者是同一个。
    private let recapAsk: Ask
    /// 2.24：会中问 AI、会后整理笔记：同一个总结模型，超时放长（整场字幕，可能要一分多钟）。
    private let longAsk: Ask
    private let searchAsk: SearchAsk
    /// 2.33.1：WebIQ（网关 /v1/search，约 1 秒）+ 答题模型；没配网关 Key 时为 nil，退回 searchAsk。
    private let webSearch: WebIQ.Search?
    private let webAsk: Ask
    private var lastAutoQuestion: Double = -1000
    public private(set) var qa: [MeetingQA] = []
    public nonisolated var recapModel: String { settings.recapModel }
    public private(set) var lines: [Line] = []
    public private(set) var mentions: [Mention] = []
    public private(set) var state = MeetingState()
    /// 2.19：共享屏幕上认出的页（ScreenSession 每有变化就整份送过来）。
    public private(set) var screen: [ScreenPage] = []
    private var nextID = 1
    private var updating = false
    private var failures = 0

    public init(settings: CompanionSettings = .load(), names: [String], title: String, attendees: [String],
                started: Date = Date(), ask: Ask? = nil, searchAsk: SearchAsk? = nil, webSearch: WebIQ.Search? = nil) {
        self.settings = settings
        self.names = names
        self.me = names.first ?? "我"
        self.title = title
        self.attendees = attendees
        self.started = started
        // 测试里传了 ask 就不碰钥匙串
        let conn = ask == nil ? Connection.current() : nil
        let key = conn?.key
        let isLocal = conn?.usesLocal == true
        let gw = conn?.usesKey == true || isLocal
        self.keyOnly = gw
        if gw {
            // 2.40 / 3.0：API 网关（Key）或本机离线模型（Local AI）：不碰 az
            let s = settings
            func g(_ m: String, _ t: Double, _ p: String) -> Ask {
                MeetingCompanion.gatewayAsk(s, key: isLocal ? nil : key, model: m, timeout: t, purpose: p, local: isLocal)!
            }
            self.ask = ask ?? g(settings.model, isLocal ? 40 : 20, "mention")
            self.quick = MeetingCompanion.gatewayStream(s, key: isLocal ? nil : key, model: settings.model, timeout: isLocal ? 40 : 20, purpose: "draft", local: isLocal)!
            self.recapAsk = g(settings.recapModel, isLocal ? 120 : 60, "recap")
            let long = g(settings.recapModel, 180, "qa")
            self.longAsk = long
            // 网关 / 本机模型不支持 Responses + web_search；联网仅在网关模式下走 WebIQ
            self.searchAsk = searchAsk ?? { system, user, maxTokens in (try await long(system, user, maxTokens, nil), []) }
            self.webSearch = webSearch ?? (isLocal ? nil : key.map { WebIQ.search(endpoint: s.gateway, key: $0) })
            self.webAsk = g(settings.searchModel, isLocal ? 60 : 30, "search")
            self.hosts = [URL(string: Connection.normalize(settings.gateway))]
            return
        }
        let gwKey = Connection.normalize(settings.gateway).isEmpty ? nil : key
        // 2.34：会中要快的几路：Azure 主路（若同时配了网关地址与 Key，3–4 秒没出字可对冲备路）
        self.ask = ask ?? LLMClient.hedged(MeetingCompanion.azureAsk(settings, model: settings.model, timeout: 20, purpose: "mention"),
                                           MeetingCompanion.gatewayAsk(settings, key: gwKey, model: settings.model, timeout: 20, purpose: "mention"),
                                           after: 4)
        self.quick = ask.map(LLMClient.asStream) ?? LLMClient.hedged(
            MeetingCompanion.azureStream(settings, model: settings.model, timeout: 20, purpose: "draft"),
            MeetingCompanion.gatewayStream(settings, key: gwKey, model: settings.model, timeout: 20, purpose: "draft"), after: 3)
        self.recapAsk = ask ?? MeetingCompanion.azureAsk(settings, model: settings.recapModel, purpose: "recap")
        self.longAsk = ask ?? MeetingCompanion.azureAsk(settings, model: settings.recapModel, timeout: 150, purpose: "qa")
        self.searchAsk = searchAsk ?? MeetingCompanion.azureSearchAsk(settings, model: settings.searchModel, timeout: 90)
        self.webSearch = webSearch ?? gwKey.map { WebIQ.search(endpoint: settings.gateway, key: $0) }
        self.webAsk = ask ?? LLMClient.hedged(MeetingCompanion.azureAsk(settings, model: settings.searchModel, timeout: 30, purpose: "search"),
                                              MeetingCompanion.gatewayAsk(settings, key: gwKey, model: settings.searchModel, timeout: 30, purpose: "search"),
                                              after: 6)
        self.hosts = ask == nil ? [CaptionTranslator.llmURL(model: settings.model, endpoint: settings.endpoint),
                                   CaptionTranslator.llmURL(model: settings.recapModel, endpoint: settings.endpoint),
                                   gwKey == nil ? nil : URL(string: Connection.normalize(settings.gateway))] : []
    }

    /// 2.40：只用 API Key（网关），不用 Azure CLI。
    private let keyOnly: Bool
    /// 2.34：快稿的流（流式；说法那句写完就先上卡片）。
    private let quick: LLMClient.Stream
    private let hosts: [URL?]

    /// 2.34：把要用的连接先建好（开录时、会中每隔一会儿调一次），点 ⚡答 时不用再做 DNS + TLS（省 1–3 秒）。
    public nonisolated func prewarm() {
        LLMClient.prewarm(hosts)
        guard !hosts.isEmpty, !keyOnly else { return }
        let sub = settings.subscription
        Task.detached(priority: .utility) { _ = try? await AzureCLIToken.shared.token(subscription: sub) }
    }

    public func setContext(title: String, attendees: [String]) { self.title = title; self.attendees = attendees }

    public func setScreen(_ pages: [ScreenPage]) { screen = pages }

    /// 2.43.1：会后补跑（旧录音）：从 `_companion.json` 恢复会中那版状态，当 refine 的参考。
    public func restore(state s: MeetingState) { state = s }

    public private(set) var work: [MeetingSearch.Doc] = []
    private var workBrief = ""
    private var reviewBrief = ""
    var reviewLine: [String] {
        reviewBrief.isEmpty ? [] : ["【这是一场 Review 会：按人 / Territory / manager 分开总结，填 review】\n" + reviewBrief]
    }

    private var qaSeq = 0
    /// 新问答的 id（并发起草时不会撞号）。
    private func newQAID() -> Int { qaSeq = max(qaSeq, qa.map(\.id).max() ?? 0) + 1; return qaSeq }

    /// 某个时刻前后的字幕（给看图模型当这页的上下文）：前 before 秒到后 after 秒。
    public func captions(around t: Double, before: Double = 120, after: Double = 20) -> String {
        captions(from: t - before, to: t + after)
    }

    /// 2.20：一段时间里的字幕（这一页从出现到翻走期间说的话）。太长时留头尾、略去中间。
    public func captions(from a: Double, to b: Double, limit: Int = 6000) -> String {
        let s = lines.filter { $0.at >= a && $0.at <= b }
            .map { "〔\(Self.clock($0.at))〕\($0.who): \($0.text)" }.joined(separator: "\n")
        guard s.count > limit else { return s }
        return String(s.prefix(limit / 3)) + "\n…（中间略）…\n" + String(s.suffix(limit * 2 / 3))
    }

    private func now() -> Double { max(0, Date().timeIntervalSince(started)) }

    /// "mm:ss" / "h:mm:ss" → 秒；认不出来是 nil。
    public static func seconds(_ clock: String) -> Double? {
        let p = clock.trimmingCharacters(in: .whitespaces).split(separator: ":").map { Int($0) }
        guard (2 ... 3).contains(p.count), !p.contains(where: { $0 == nil }) else { return nil }
        return Double(p.compactMap { $0 }.reduce(0) { $0 * 60 + $1 })
    }

    public static func clock(_ s: Double) -> String {
        let t = Int(s)
        return t >= 3600 ? String(format: "%d:%02d:%02d", t / 3600, t % 3600 / 60, t % 60) : String(format: "%02d:%02d", t / 60, t % 60)
    }

    // MARK: 字幕进来

    /// 每句定稿字幕都记下（两路都记）。对方一路点到我时返回点名事件（要等大模型判断，约 2 秒）。
    public func add(_ c: Caption, at: Double? = nil) async -> MentionEvent? {
        guard c.isFinal else { return nil }
        let text = c.text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return nil }
        let t = at ?? now()
        // 2.21：麦克风那一路声纹认成别人（用扬声器开会）时当别人说的，点名照样能抓到
        let who = c.isMe ? "我" : (c.speaker ?? "对方")
        lines.append(Line(at: t, who: who, me: c.isMe, text: text))
        if c.isMe { markAnswered(at: t, text: text); return nil }
        guard settings.mentions, failures < 5, MentionMatcher.hit(text, names: names) != nil else {
            // 2.31：没点我名、但像在提问（客户问产品 / 价格 / 时间这类）→ 交给 App 起草回答；30 秒内只起一次
            if settings.autoAnswer, QuestionMatcher.looksLikeQuestion(text), t - lastAutoQuestion >= 30 {
                lastAutoQuestion = t
                if let r = takeSpec(text) { claimed[text] = r }   // 提前起草的那份留给 answerQuestion
                return .question(who: who, text: text, at: t)
            }
            _ = takeSpec(text)
            return nil
        }
        let roster = attendees.isEmpty ? "" : "参会人：" + attendees.prefix(15).joined(separator: "、") + "\n"
        let ctx = roster + lines.suffix(4).map { "\($0.who): \($0.text)" }.joined(separator: "\n")
        do {
            let raw = try await withTimeout(8) { [ask, me = self.me, names = self.names] in
                try await ask(Self.mentionSystem(me: me, names: names), ctx, 300, "none")
            }
            failures = 0
            return record(Self.parseMention(raw), at: t, speaker: who, quote: text)
        } catch {
            failures += 1
            logger.error("mention classify failed (\(self.failures)): \(error.localizedDescription, privacy: .public)")
            return nil
        }
    }

    /// 点名后 45 秒内我说了一句像样的话（≥ 6 个字），最近一条没答的就算已回应。
    private func markAnswered(at t: Double, text: String) {
        guard text.count >= 6, let i = mentions.lastIndex(where: { $0.shown && !$0.answered }), t - mentions[i].at <= 45 else { return }
        mentions[i].answered = true
    }

    public func setAnswered(_ id: Int, _ v: Bool = true) {
        if let i = mentions.firstIndex(where: { $0.id == id }) { mentions[i].answered = v }
    }

    struct Parsed: Equatable { var toMe: Bool; var kind: Mention.Kind; var who: String; var ask: String }

    static func parseMention(_ raw: String) -> Parsed? {
        guard let j = jsonObject(raw) else { return nil }
        let kind = Mention.Kind(rawValue: (j["kind"] as? String ?? "mention").lowercased()) ?? .mention
        let toMe = (j["to_me"] as? Bool) ?? false
        return Parsed(toMe: toMe && kind != .mention, kind: toMe ? kind : .mention,
                      who: (j["who"] as? String ?? "").trimmingCharacters(in: .whitespaces),
                      ask: (j["ask"] as? String ?? "").trimmingCharacters(in: .whitespaces))
    }

    /// 记一条；同一个人 60 秒内连着问（都冲我来的）合并成一条。
    func record(_ p: Parsed?, at t: Double, speaker: String, quote: String) -> MentionEvent? {
        guard let p else { return nil }
        let who = Self.goodName(p.who) ?? speaker
        if p.toMe, let i = mentions.lastIndex(where: { $0.shown }), mentions[i].who == who, t - mentions[i].at <= 60, !mentions[i].answered {
            mentions[i].count += 1
            if !p.ask.isEmpty && !mentions[i].ask.contains(p.ask) { mentions[i].ask += "；" + p.ask }
            mentions[i].quote = String((mentions[i].quote + " / " + quote).suffix(240))
            if mentions[i].kind == .mention || p.kind == .question { mentions[i].kind = p.kind }
            return .merged(mentions[i])
        }
        let m = Mention(id: nextID, at: t, who: who, kind: p.toMe ? p.kind : .mention,
                        ask: p.ask.isEmpty ? String(quote.prefix(60)) : p.ask, quote: String(quote.suffix(240)), answered: false)
        nextID += 1
        mentions.append(m)
        return p.toMe ? .new(m) : .logged(m)
    }

    /// 模型给的说话人：「说话人」「对方」「Speaker 2」这类不算名字。
    static func goodName(_ s: String) -> String? {
        let t = s.trimmingCharacters(in: .whitespaces)
        guard !t.isEmpty, t.count <= 20 else { return nil }
        if t.range(of: #"^(对方|说话人|Speaker|Guest|未知|不确定|unknown)"#, options: [.regularExpression, .caseInsensitive]) != nil { return nil }
        return t
    }

    static func mentionSystem(me: String, names: [String]) -> String {
        """
        你在会议里帮「\(me)」盯着有没有人在问他或要他做事。他的名字和别名：\(names.prefix(12).joined(separator: " / "))（语音识别可能写成同音字）。
        给你最近几句字幕，最后一句点到了他的名字。判断最后一句（结合前文）是不是对他提问、请他确认、或给他布置任务。
        规则：
        - 只是提到他、第三人称讲他（「大卫说过…」「跟大卫对过了」）→ mention；
        - 别人替他转述或猜他的意思（「我猜大卫的意思是…」「X 的意思是…」「大卫刚才讲的是…」）→ mention，不是问他；
        - 叫他的名字后问问题、要他确认、要他去做某事 → question / confirm / request，to_me = true。
        只输出 JSON：{"to_me":true|false,"kind":"question|request|confirm|mention","who":"提问 / 派活的人，前文能看出名字就写名字，否则写空","ask":"一句话说清要他回答 / 做什么（中文，≤40 字）"}
        """
    }

    // MARK: 到哪了

    /// 有没有新东西值得更新（自动更新用：攒够 12 句、或距上次超过 4 分钟且有新句子）。
    /// 2.25：eager = 面板开着在看：有 3 句新的、距上次超过 45 秒就更新（边开会边看总结）。
    public func stale(force: Bool = false, eager: Bool = false) -> Bool {
        let new = lines.count - state.lines
        let newPages = screen.filter(\.understood).count > state.pages ? 1 : 0
        if force { return new > 0 || newPages > 0 }
        // 2.31.1：一屏两栏后面板一直开着，45 秒一次整版重写太贵 → 90 秒、至少 5 句新话（或翻页）
        if eager { return (new >= 5 || newPages > 0) && now() - state.updatedAt >= 90 }
        return (new >= 12 || newPages > 0 && new >= 4) && now() - state.updatedAt >= 240
    }

    /// 增量更新会议状态：上一版状态 + 之后的新句子（最多约 12000 字，太多就只取最近的）。
    @discardableResult
    public func refresh(force: Bool = false, eager: Bool = false) async -> MeetingState {
        // 2.47.1：收尾那次（force）不能因为另一次正在跑就直接交回旧状态（S1 会议散会时两次同时起，导出的是空的）：
        // 等正在跑的那次做完，再看还有没有没总结的句子。
        if force {
            for _ in 0 ..< 1500 where updating { try? await Task.sleep(nanoseconds: 100_000_000) }
        }
        guard !updating, stale(force: force, eager: eager) else { return state }
        updating = true
        defer { updating = false }
        let upto = lines.count
        let shown = screen.filter { $0.understood && !$0.isEmpty }
        let pageCount = screen.filter(\.understood).count
        let newPages = shown.filter { $0.at > state.updatedAt || state.pages == 0 }.suffix(12).map(\.line)
        var new = lines[state.lines ..< upto].map { "〔\(Self.clock($0.at))〕\($0.who): \($0.text)" }.joined(separator: "\n")
        if new.count > 12000 { new = "…（前面的句子略）\n" + String(new.suffix(12000)) }
        let prev = (try? String(data: JSONEncoder().encode(state), encoding: .utf8)) ?? "{}"
        var bg = ["会议：" + (title.isEmpty ? "（无标题）" : title)]
        if !attendees.isEmpty { bg.append("参会人：" + attendees.prefix(15).joined(separator: "、")) }
        bg += meLine
        bg += reviewLine
        var user = bg.joined(separator: "\n") + "\n【上一版状态】\(state.lines == 0 ? "（还没有）" : prev)\n【新的字幕】\n\(new.isEmpty ? "（无）" : new)"
        if let cur = screen.last, cur.understood {
            user += "\n【共享屏幕：上次之后出现的页】\n" + (newPages.isEmpty ? "（无）" : newPages.joined(separator: "\n"))
            user += "\n【共享屏幕：现在】" + (cur.isEmpty ? "没有共享内容" : cur.line)
        }
        do {
            let raw = try await withTimeout(60) { [recapAsk, user] in try await recapAsk(Self.recapSystem, user, 3500, "low") }
            if var s = Self.parseState(raw)?.canonicalNames(names) {
                s.updatedAt = now(); s.lines = upto; s.pages = pageCount
                state = s
            }
        } catch {
            logger.error("recap failed: \(error.localizedDescription, privacy: .public)")
        }
        return state
    }

    /// 2.43.1：告诉总结模型「我」是谁、会上的同音叫法，人名统一写规范名。
    var meLine: [String] {
        guard names.count > 1 else { return [] }
        return ["我（「我」那一路）：\(me)；会上也被叫作 / 识别成：\(names.dropFirst().prefix(10).joined(separator: "、"))。写到我时一律写「\(me)」，不要写别名或同音字。"]
    }

    static let recapSystem = """
    你在会中帮我（「我」那一路是我）记住会议开到哪了。给你上一版会议状态和之后新出的实时字幕（语音识别，可能有同音错字，按上下文理解）。
    输出更新后的完整状态，只输出 JSON：
    {"topic":"现在在谈什么（一句话）","brief":"到现在为止整场一句话概括：谈了什么、定了什么（≤60 字）","keywords":["关键词 / 关键数字 / 专有名词，最多 8 个，每个 ≤8 字，原文里出现过的写法"],"chapters":[{"at":"mm:ss","title":"这一段的话题（≤14 字）","summary":"这一段谈了什么、结论是什么（≤80 字，保留数字和专有名词）"}],"points":[{"at":"mm:ss","text":"最近的要点，保留数字和专有名词"}],"decided":["已经定下来的事"],"open":["提出了但还没定 / 待确认的事"],"todos":[{"who":"谁负责（字幕里的名字或「我」；没说就空）","what":"要做的事（动词开头，≤30 字）","due":"什么时候（原话，如「下周五」；没说就空）","at":"mm:ss"}],"screen":"屏幕上现在是第几页什么内容、讲到页上的哪一点（没有共享屏幕就空）","map":{"t":"会议主题（≤12 字）","c":[{"t":"分支话题","c":[{"t":"要点 / 数字 / 结论"}]}]},"review":{"people":[{"who":"汇报人","manager":"他的 manager（名单里有就写，没有就空）","summary":"这个人整体一句话（≤50 字）","customers":[{"name":"客户","update":"进展 / 数字（≤60 字）","risk":"风险 / 卡点（没有就空）","next":"下一步 / 要的支持（没有就空）"}],"asks":["他要谁支持什么"]}],"managers":[{"who":"manager","team":["他带的、这场会上汇报的人"],"summary":"这位 manager 的总结 / 判断（≤80 字）","asks":["他对团队提的要求、追问"]}]}}
    review 只在 Review 会（Territory Review、ROB、2by2、BiWeekly、Pipeline / Forecast review，或明显是一个个人轮流汇报自己客户的会）里填，其余会议输出 null：每个汇报人一项，按汇报顺序；customers 是他的 Territory 里这场会讲到的客户（名单里有就按名单归属，没讲到的不写）；数字（ACR、pipeline、金额、比例、日期）原样保留；managers 每位 manager 一项，写他对自己这组人的总结和要求，manager 自己也汇报客户的话同时放进 people。不同人的客户不要混在一起，同一客户被两人讲到时放在负责人名下。
    chapters 覆盖从开头到现在的整场（像飞书妙记的智能章节）：按话题分段，按时间排，最多 10 章，旧的可以合并，最后一章是正在谈的；上一版的章节没有新内容就原样保留。
    map 是整场的思维导图（画成飞书一图流式的画板，每个话题一张卡）：根是会议主题，第一层是话题（按时间先后，最多 8 个，标题和 chapters 的 title 用同一个写法），第二层是要点（每个话题 3–6 个），必要时第三层；每个节点 ≤18 字，用名词短语，不写完整句子；要点里保留原话中的数字（金额、比例、人数、日期）、谁负责、结论和风险，写成「关键词：说明」更好（如「风险：接口未联调」「预算：总额 120 万」）。
    有【共享屏幕】时：每页给了「会上说」（这页停留期间大家讲了什么）；把页上的数字、结论和字幕对上，要点里可以写「（第 N 页）」；字幕和页面矛盾时以字幕里说的为准并在 open 里注明。
    规则：points 最多 8 条，按时间排，新的在后，旧的可以合并；decided、open 各最多 6 条，open 里已经定了的挪到 decided；todos 最多 8 条，只收明确有人答应或被指派要做的事，和 decided 不重复；
    不编造，没说过的不写；中文输出，短句。
    """

    /// 2.43：会后用快速转录的全文（比实时字幕准）把整场状态重做一遍，给最后那张一图流用。
    /// 会中那版状态当参考（说话人、屏幕页对得上）；失败 / 解析不了返回 nil（照旧用会中那版）。
    public func refine(post: [PostTranscript.Segment], notes: [MeetingNote] = []) async -> MeetingState? {
        guard !post.isEmpty else { return nil }
        var full = post.map { "〔\(Self.clock($0.at))〕\($0.who): \($0.text)" }.joined(separator: "\n")
        if full.count > 60000 { full = String(full.prefix(12000)) + "\n…（中间略）…\n" + String(full.suffix(48000)) }
        let prev = (try? String(data: JSONEncoder().encode(state), encoding: .utf8)) ?? "{}"
        var bg = ["会议：" + (title.isEmpty ? "（无标题）" : title)]
        if !attendees.isEmpty { bg.append("参会人：" + attendees.prefix(15).joined(separator: "、")) }
        bg += meLine
        bg += reviewLine
        let pages = screen.filter { $0.understood && !$0.isEmpty }.map(\.line)
        var user = bg.joined(separator: "\n") + "\n【会中实时版状态（参考：说话人、屏幕页、待办归属）】\(state.lines == 0 ? "（没有）" : prev)"
        if !pages.isEmpty { user += "\n【共享屏幕的页】\n" + pages.suffix(40).joined(separator: "\n") }
        if !notes.isEmpty { user += "\n【我会上记的笔记】\n" + MeetingNotes.lines(notes) }
        user += "\n【会后转录全文（以它为准）】\n" + full
        // 2.44.1：长会的完整状态可能超过 5000 token 被截断 → 解析失败；失败重试一次、放宽到 9000
        for (attempt, cap) in [5000, 9000].enumerated() {
          do {
            let raw = try await withTimeout(170) { [longAsk, user] in try await longAsk(Self.refineSystem, user, cap, "low") }
            guard var s = Self.parseState(raw)?.canonicalNames(names), !s.chapters.isEmpty else {
                logger.error("refine attempt \(attempt + 1) unparsable (\(raw.count) chars)"); continue
            }
            s.updatedAt = max(state.updatedAt, post.last?.at ?? 0); s.lines = max(lines.count, state.lines, post.count); s.pages = state.pages
            if s.screen.isEmpty { s.screen = state.screen }
            state = s
            return s
          } catch {
            logger.error("refine attempt \(attempt + 1) failed: \(error.localizedDescription, privacy: .public)")
          }
        }
        return nil
    }

    /// 2.44：会后挑原话摘录（和 refine 同一个长模型；原文由程序照抄）。
    public func pickQuotes(post: [PostTranscript.Segment]) async -> [MeetingQuote] {
        var bg = ["会议：" + (title.isEmpty ? "（无标题）" : title)]
        if !attendees.isEmpty { bg.append("参会人：" + attendees.prefix(15).joined(separator: "、")) }
        bg += meLine
        if !state.brief.isEmpty { bg.append("这场会一句话：" + state.brief) }
        let qs = await MeetingQuotes.pick(post, background: bg.joined(separator: "\n"), ask: longAsk)
        return qs.map { var q = $0; q.who = MyNames.canonicalize(q.who, names: names); q.title = MyNames.canonicalize(q.title, names: names); return q }
    }

    static let refineSystem = recapSystem.replacingOccurrences(
        of: "你在会中帮我（「我」那一路是我）记住会议开到哪了。给你上一版会议状态和之后新出的实时字幕（语音识别，可能有同音错字，按上下文理解）。",
        with: "会议已经结束。给你会后转录全文（整段录音重新识别，比会中实时字幕准，以它为准；说话人是按时间对回会中声纹的，可能有出入）、会中实时版的状态（参考）、共享屏幕的页和我的笔记。从头到尾重做一份完整的会议状态，给会后一图流用：数字、专有名词、人名以会后转录为准，会中版里写错的要改掉；topic 写这场会的主题。")

    static func parseState(_ raw: String) -> MeetingState? {
        guard let j = jsonObject(raw) else { return nil }
        var s = MeetingState()
        s.topic = j["topic"] as? String ?? ""
        s.brief = j["brief"] as? String ?? ""
        s.keywords = (j["keywords"] as? [String] ?? []).map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }.prefix(10).map { $0 }
        s.chapters = (j["chapters"] as? [[String: Any]] ?? []).prefix(12).compactMap { c in
            guard let t = c["title"] as? String, !t.isEmpty else { return nil }
            return MeetingState.Chapter(at: c["at"] as? String ?? "", title: t, summary: c["summary"] as? String ?? "")
        }
        s.map = MindNode.parse(j["map"])
        s.points = (j["points"] as? [[String: Any]] ?? []).compactMap { p in
            (p["text"] as? String).map { MeetingState.Point(at: p["at"] as? String ?? "", text: $0) }
        }
        s.decided = j["decided"] as? [String] ?? []
        s.open = j["open"] as? [String] ?? []
        s.todos = (j["todos"] as? [[String: Any]] ?? []).prefix(10).compactMap { t in
            guard let w = (t["what"] as? String)?.trimmingCharacters(in: .whitespaces), !w.isEmpty else { return nil }
            return MeetingState.Todo(who: t["who"] as? String ?? "", what: w, due: t["due"] as? String ?? "", at: t["at"] as? String ?? "")
        }
        s.screen = j["screen"] as? String ?? ""
        s.review = MeetingState.Review.parse(j["review"])
        return s
    }

    static func jsonObject(_ raw: String) -> [String: Any]? {
        guard let a = raw.firstIndex(of: "{"), let b = raw.lastIndex(of: "}"), a < b else { return nil }
        return try? JSONSerialization.jsonObject(with: Data(raw[a ... b].utf8)) as? [String: Any]
    }

    // MARK: 2.24 会中问 AI

    /// 到现在为止的全部字幕（太长时留开头一段和最近的大部分）。
    func transcript(limit: Int = 40000) -> String {
        let s = lines.map { "〔\(Self.clock($0.at))〕\($0.who): \($0.text)" }.joined(separator: "\n")
        guard s.count > limit else { return s }
        return String(s.prefix(limit / 5)) + "\n…（中间略）…\n" + String(s.suffix(limit * 4 / 5))
    }

    private func background(notes: [MeetingNote]) -> String {
        var bg = ["会议：" + (title.isEmpty ? "（无标题）" : title), "现在：开会第 \(Self.clock(now()))"]
        if !attendees.isEmpty { bg.append("参会人：" + attendees.prefix(15).joined(separator: "、")) }
        if state.lines > 0, let st = try? String(data: JSONEncoder().encode(state), encoding: .utf8) { bg.append("【会议状态（到 \(Self.clock(state.updatedAt))）】" + st) }
        let pages = screen.filter { $0.understood && !$0.isEmpty }.suffix(15).map(\.line)
        if !pages.isEmpty { bg.append("【共享屏幕的页】\n" + pages.joined(separator: "\n")) }
        if !notes.isEmpty { bg.append("【我会上记的笔记】\n" + MeetingNotes.lines(notes)) }
        if !workBrief.isEmpty { bg.append("【会前背景：近期往来摘要】\n" + workBrief) }
        return bg.joined(separator: "\n")
    }

    /// 会中随时问。2.42：先检索（会上相关片段 + 会前背景 + 笔记 + 最近对话），再附整场字幕，
    /// 回一个我能直接在会上说的方案（say 在前，要点 / 注意 / 反问在后），不是一段分析。失败也记一条（failed）。
    @discardableResult
    public func askQuestion(_ question: String, notes: [MeetingNote] = []) async -> MeetingQA {
        let q = question.trimmingCharacters(in: .whitespacesAndNewlines)
        let t = now()
        let id = newQAID()
        let tr = transcript(limit: 24000)
        let user = focused(q, notes: notes, upTo: t, recent: 40)
            + "\n【到现在为止的实时字幕（全文，供核对时间和上下文）】\n" + (tr.isEmpty ? "（还没有字幕）" : tr)
            + "\n【我的问题】" + q
        var item: MeetingQA
        do {
            let raw = try await withTimeout(90) { [longAsk, user] in try await longAsk(Self.qaSystem, user, 1500, "low") }
            item = Self.planOrText(raw, id: id, at: t, question: q)
        } catch {
            logger.error("ask failed: \(error.localizedDescription, privacy: .public)")
            item = MeetingQA(id: id, at: t, question: q, answer: "没答上来：\(error.localizedDescription)", failed: true)
        }
        qa.append(item)
        return item
    }

    static let qaSystem = """
    你是我（「我」那一路是我）的会中助手。会议还在进行，我在会上随时问你，答案是给我**直接拿去在会上说**的，不是写报告。
    给你会议背景、会议状态、共享屏幕的页、和问题相关的会上内容（检索）、会前背景资料（会前邮件 / 聊天往来或周报，可能没有）、我的笔记、最近的对话和整场字幕（语音识别，可能有同音错字，按上下文理解）。
    - 先看检索到的片段和最近的对话，再用整场字幕核对；「最近 / 刚才」按时间取最近几分钟。只依据这些材料，不编造；没有就直说「会上还没提到」。
    - say：一两句我能照着说出口的话（口语、先给结论），例如被问「刚才在讨论什么」时我可以说的那句总结；问的是「各方立场」就一句话点出分歧所在。
    - points：2–5 条支撑要点，每条一行，后面注明出处〔mm:ss〕或「背景 mm-dd」；各方立场写成「谁：主张」；待办写成「谁：做什么（时间）」。
    - caution：不宜当场说 / 承诺的、内部信息（没有就空）；ask_back：我接着可以问的一句（没有就空）。
    - 简短；问的是英文就用英文答，否则中文；专有名词和数字保留原文。
    只输出 JSON：{"say":"","points":[""],"caution":"","ask_back":"","refs":["mm:ss"]}
    """

    // MARK: 2.31 / 2.32 会上别人的提问：自动给建议应答方案（先快稿，再完整版）

    /// 2.32：检索用的材料：字幕、共享屏幕的页、我的笔记、之前的答案。
    func searchDocs(notes: [MeetingNote]) -> [MeetingSearch.Doc] {
        var d = lines.map { MeetingSearch.Doc(kind: .caption, at: $0.at, who: $0.who, text: $0.text) }
        d += screen.filter { $0.understood && !$0.isEmpty }.map { MeetingSearch.Doc(kind: .page, at: $0.at, text: $0.line) }
        d += notes.map { MeetingSearch.Doc(kind: .note, at: $0.at, text: $0.text) }
        d += qa.filter { !$0.failed && $0.pending != true }.map { MeetingSearch.Doc(kind: .answer, at: $0.at, text: $0.question + " → " + $0.answer) }
        d += work
        return d.sorted { $0.at < $1.at }
    }

    /// 2.32：会中快速检索（本机、不调模型，边打边出）。
    public func search(_ q: String, notes: [MeetingNote] = [], limit: Int = 8) -> [MeetingSearch.Hit] {
        MeetingSearch.search(q, in: searchDocs(notes: notes), limit: limit)
    }

    /// 给模型的上下文：背景 + 和问题相关的片段（检索）+ 最近的对话。比整场字幕短得多，所以快。
    func focused(_ q: String, notes: [MeetingNote], upTo t: Double, recent: Int = 24) -> String {
        let docs = searchDocs(notes: notes)
        var u = background(notes: [])
        let hits = MeetingSearch.excerpt(q, in: docs.filter { $0.kind != .work && $0.at <= t + 1 }, limit: 10, maxChars: 5000)
        if !hits.isEmpty { u += "\n【会上和这个问题相关的内容（检索）】\n" + hits }
        // 2.33：会前背景资料（会前邮件 / 聊天往来或周报）单独检索，不和会上内容抢名额
        let w = MeetingSearch.excerpt(q, in: work, limit: 6, maxChars: 2500)
        if !w.isEmpty { u += "\n【会前背景：近期往来（检索）】\n" + w }
        if !notes.isEmpty { u += "\n【我会上记的笔记】\n" + MeetingNotes.lines(notes) }
        let r = lines.filter { $0.at <= t + 1 }.suffix(recent).map { "〔\(Self.clock($0.at))〕\($0.who): \($0.text)" }.joined(separator: "\n")
        u += "\n【最近的对话】\n" + (r.isEmpty ? "（还没有字幕）" : r)
        return u
    }

    public typealias Draft = @Sendable (MeetingQA) async -> Void

    /// 2.34：流式快稿：「say」那句一写完（约 2.5 秒）就先回调一版（只有 say），整段 JSON 写完再返回。
    /// needWorth：自动判断的那条路要先看到 "worth":true 才先上（不值得答的不上卡片）。
    private func streamDraft(_ user: String, timeout: Double, needWorth: Bool, source: AsyncThrowingStream<String, Error>? = nil,
                             early: (String) async -> Void) async throws -> [String: Any]? {
        var last = "", sent = false
        for try await acc in LLMClient.deadline(source ?? quick(Self.questionSystem, user, Self.draftTokens, "none"), timeout) {
            last = acc
            if !sent, let say = Self.partialString("say", in: acc), !say.isEmpty,
               !needWorth || acc.range(of: #""worth"\s*:\s*true"#, options: .regularExpression) != nil {
                sent = true
                await early(say)
            }
        }
        return Self.jsonObject(last)
    }

    /// 2.35：快稿只写 say + 判断（约 100 字），要点交给完整版，整段快约 1 秒。
    static let draftTokens = 300

    // MARK: 2.35 提前起草（字幕还没定稿就开始）

    private struct Spec { var key: String; var at: Date; var replay: LLMClient.Replay }
    private var spec: Spec?
    private var specStarts = 0
    private var claimed: [String: LLMClient.Replay] = [:]

    /// 对方还没说完（字幕中间结果）就像在提问 → 先用这半句起草快稿；定稿后意思没变就直接用，省掉断句等待和模型首字时间。
    /// 同一句最多起 3 次（话说长了、隔 1 秒以上才重起）；定稿不是提问 / 对不上就取消。
    public func speculate(_ c: Caption) {
        guard !c.isFinal, !c.isMe, settings.autoAnswer, failures < 5 else { return }
        let text = c.text.trimmingCharacters(in: .whitespacesAndNewlines)
        let t = now()
        guard t - lastAutoQuestion >= 30, QuestionMatcher.looksLikeQuestion(text), MentionMatcher.hit(text, names: names) == nil else { return }
        let k = Self.specKey(text)
        if let s = spec {
            guard k != s.key, specStarts < 3, Date().timeIntervalSince(s.at) >= 1, k.count >= s.key.count + 4 else { return }
            s.replay.cancel()
        }
        specStarts += 1
        let user = focused(text, notes: [], upTo: t) + "\n【\(c.speaker ?? "对方") 刚在会上说（最后一句）】" + text
        spec = Spec(key: k, at: Date(), replay: LLMClient.Replay(quick(Self.questionSystem, user, Self.draftTokens, "none")))
    }

    /// 定稿那句和提前起草的那半句对得上（前缀一致、已覆盖八成以上、20 秒内）就交出去，否则取消。
    private func takeSpec(_ text: String) -> LLMClient.Replay? {
        defer { spec = nil; specStarts = 0 }
        guard let s = spec else { return nil }
        let k = Self.specKey(text)
        if Date().timeIntervalSince(s.at) < 20, k.hasPrefix(s.key) || s.key.hasPrefix(k), Double(s.key.count) >= Double(k.count) * 0.8 {
            return s.replay
        }
        s.replay.cancel()
        return nil
    }

    static func specKey(_ s: String) -> String {
        String(String.UnicodeScalarView(s.lowercased().unicodeScalars.filter { CharacterSet.alphanumerics.contains($0) }))
    }

    /// 还没写完的 JSON 里，某个字符串字段已经写完的值（没写完返回 nil）。
    static func partialString(_ key: String, in s: String) -> String? {
        guard let r = s.range(of: "\"" + key + #""\s*:\s*"((?:[^"\\]|\\.)*)""#, options: .regularExpression) else { return nil }
        let m = s[r]
        guard let q = m.range(of: #":\s*""#, options: .regularExpression) else { return nil }
        let lit = String(m[m.index(before: q.upperBound)...])
        return (try? JSONSerialization.jsonObject(with: Data(lit.utf8), options: .fragmentsAllowed)) as? String
    }

    private func earlyDraft(id: Int, at t: Double, question: String, who: String, quote: String, say: String, web: Bool) -> MeetingQA {
        var d = MeetingQA(id: id, at: t, question: question, answer: say)
        d.say = say; d.asker = who; d.quote = quote; d.pending = true; d.web = web
        return d
    }

    /// 别人提问：一次快模型调用同时判断「值不值得答」并给出快稿（约 2–4 秒，onDraft 先回调）；
    /// 然后出完整版（要查外部资料走联网，否则用总结模型按整场字幕），替换同一条。不值得答返回 nil。
    /// - Parameter force: 我点了这句 / 点名问我的问题（已经确定要答）：跳过「值不值得答」，
    ///   快稿和联网版同时开始（2.33），快稿几秒内先上，联网版（会上内容 + 会前背景 + 网上）出来后替换。
    @discardableResult
    public func answerQuestion(who: String, text: String, at t: Double, notes: [MeetingNote] = [], force: Bool = false,
                               onDraft: Draft? = nil) async -> MeetingQA? {
        if force { return await answerNow(who: who, text: text, at: t, notes: notes, onDraft: onDraft) }
        let user = focused(text, notes: notes, upTo: t) + "\n【\(who) 刚在会上说（最后一句）】" + text
        var question = text, web = true
        var draft: MeetingQA?
        let id = newQAID()
        do {
            let pre = claimed.removeValue(forKey: text)?.stream()
            guard let j = try await streamDraft(user, timeout: 12, needWorth: true, source: pre, early: { say in
                let d = self.earlyDraft(id: id, at: t, question: text, who: who, quote: text, say: say, web: true)
                self.replace(d)
                await onDraft?(d)
            }) else { qa.removeAll { $0.id == id }; return nil }
            let worth = j["worth"] as? Bool ?? false
            if !worth { qa.removeAll { $0.id == id }; return nil }
            if let q = (j["question"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines), !q.isEmpty { question = q }
            web = j["web"] as? Bool ?? true
            if var d = Self.plan(j, id: id, at: t, question: question) {
                d.asker = who; d.quote = text; d.pending = true; d.web = web
                draft = d
                replace(d)
                await onDraft?(d)
            }
        } catch {
            logger.error("question classify failed: \(error.localizedDescription, privacy: .public)")
            if var d = qa.first(where: { $0.id == id }) { d.pending = nil; replace(d); return d }   // say 已经出来了：留着
            return nil
        }
        let full = await answer(question, asker: who, quote: text, at: t, notes: notes, web: web, replacing: draft?.id ?? id)
        if full.failed, var d = draft {          // 完整版失败：留快稿
            d.pending = nil
            replace(d)
            return d
        }
        return full
    }

    /// 2.33：点了就答：快稿（快模型，会上检索 + 会前背景）和联网版（同样的材料 + 网上）同时跑。
    /// 快稿先到先上卡片；联网版到了替换同一条（问题沿用快稿改写好的那句）。联网版失败就留快稿。
    private func answerNow(who: String, text: String, at t: Double, notes: [MeetingNote], onDraft: Draft?) async -> MeetingQA? {
        let id = newQAID()
        let user = focused(text, notes: notes, upTo: t) + "\n【\(who) 在会上说（我点了这句，要马上答）】" + text
        async let fullItem = answer(text, asker: who, quote: text, at: t, notes: notes, web: true, replacing: id, timeout: 45)
        var draft: MeetingQA?
        do {
            let j = try await streamDraft(user, timeout: 10, needWorth: false, early: { say in
                // 联网版已经先到了就不再上快稿
                if let done = self.qa.first(where: { $0.id == id }), done.pending != true, !done.failed { return }
                let d = self.earlyDraft(id: id, at: t, question: text, who: who, quote: text, say: say, web: true)
                self.replace(d)
                await onDraft?(d)
            })
            if let j {
                let q = (j["question"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines).nilIfEmpty ?? text
                if var d = Self.plan(j, id: id, at: t, question: q) {
                    d.asker = who; d.quote = text; d.web = true
                    if let done = qa.first(where: { $0.id == id }), done.pending != true, !done.failed {
                        // 联网版已经先到了：只把问题换成改写好的
                        var x = done; x.question = q; replace(x)
                    } else {
                        d.pending = true
                        replace(d)
                        await onDraft?(d)
                    }
                    draft = d
                }
            }
        } catch {
            logger.error("quick draft failed: \(error.localizedDescription, privacy: .public)")
            // 流断在半路：say 那句已经上了就留着当快稿
            if let d = qa.first(where: { $0.id == id }), d.pending == true { draft = d }
        }
        var full = await fullItem
        if full.failed {
            guard var d = draft else { replace(full); return full }
            d.pending = nil
            replace(d)
            return d
        }
        if let d = draft { full.question = d.question; replace(full) }
        return full
    }

    private func replace(_ x: MeetingQA) {
        if let i = qa.firstIndex(where: { $0.id == x.id }) { qa[i] = x } else { qa.append(x) }
    }

    /// 起草回答：web = true 时联网（Azure Responses web_search，只带相关片段，快），否则用总结模型按整场字幕。
    /// replacing：替换那条快稿（同一个 id）。
    @discardableResult
    public func answer(_ question: String, asker: String? = nil, quote: String? = nil, at: Double? = nil,
                       notes: [MeetingNote] = [], web: Bool, replacing: Int? = nil, timeout: Double = 90) async -> MeetingQA {
        let q = question.trimmingCharacters(in: .whitespacesAndNewlines)
        let t = at ?? now()
        let id = replacing ?? newQAID()
        var user: String
        if web {
            user = focused(q, notes: notes, upTo: t)
        } else {
            let tr = transcript(limit: 40000)
            user = background(notes: notes) + "\n【到现在为止的实时字幕】\n" + (tr.isEmpty ? "（还没有字幕）" : tr)
            let w = MeetingSearch.excerpt(q, in: work, limit: 6, maxChars: 2500)
            if !w.isEmpty { user += "\n【会前背景：近期往来（检索）】\n" + w }
        }
        if let asker { user += "\n【\(asker) 在会上问】" + (quote ?? q) + "\n【要回答的问题】" + q } else { user += "\n【我的问题】" + q }
        var item: MeetingQA
        do {
            if web, let webSearch {
                // 2.33.1：联网检索先拿网页摘要（约 1 秒），再一次写完。搜不到 / 搜失败也照样答（只用会上 + 会前背景）。
                let hits = (try? await withTimeout(8) { try await webSearch(q) }) ?? []
                var u = user
                if !hits.isEmpty { u += "\n【网上搜到的（WebIQ，编号是出处）】\n" + WebIQ.context(hits) }
                let raw = try await withTimeout(timeout) { [webAsk, u] in try await webAsk(Self.answerSystem, u, 1500, "low") }
                item = Self.planOrText(raw, id: id, at: t, question: q)
                item.answer = Self.stripCitations(item.answer)
                item.say = item.say.map(Self.stripCitations)
                item.points = item.points?.map(Self.stripCitations)
                item.sources = Array(hits.prefix(6)).map { WebSource(title: $0.title, url: $0.url) }
                item.web = !hits.isEmpty
            } else if web {
                let (raw, src) = try await withTimeout(timeout) { [searchAsk, user] in try await searchAsk(Self.answerSystem, user, 2000) }
                item = Self.planOrText(raw, id: id, at: t, question: q)
                item.answer = Self.stripCitations(item.answer)
                item.say = item.say.map(Self.stripCitations)
                item.points = item.points?.map(Self.stripCitations)
                item.sources = Array(src.prefix(6)); item.web = true
            } else {
                let raw = try await withTimeout(timeout) { [longAsk, user] in try await longAsk(Self.answerSystem, user, 1500, "low") }
                item = Self.planOrText(raw, id: id, at: t, question: q)
            }
            item.asker = asker; item.quote = quote
        } catch {
            logger.error("answer failed: \(error.localizedDescription, privacy: .public)")
            item = MeetingQA(id: id, at: t, question: q, answer: "没答上来：\(error.localizedDescription)", failed: true, asker: asker, quote: quote)
        }
        if !(item.failed && replacing != nil) { replace(item) }
        return item
    }

    /// 应答方案 JSON → MeetingQA（answer 是拼好的全文，复制 / 写进记录用）。没有 say 返回 nil。
    static func plan(_ j: [String: Any], id: Int, at: Double, question: String) -> MeetingQA? {
        let say = (j["say"] as? String ?? j["answer"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !say.isEmpty else { return nil }
        let pts = (j["points"] as? [String] ?? []).map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
        let caution = (j["caution"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines).nilIfEmpty
        let back = (j["ask_back"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines).nilIfEmpty
        var x = MeetingQA(id: id, at: at, question: question, answer: composed(say: say, points: pts, caution: caution, askBack: back),
                          refs: j["refs"] as? [String] ?? [])
        x.say = say; x.points = pts; x.caution = caution; x.askBack = back
        return x
    }

    static func composed(say: String, points: [String], caution: String?, askBack: String?) -> String {
        var s = say
        for p in points { s += "\n- " + p }
        if let caution { s += "\n⚠️ " + caution }
        if let askBack { s += "\n↩︎ 可以反问：" + askBack }
        return s
    }

    static func planOrText(_ raw: String, id: Int, at: Double, question: String) -> MeetingQA {
        if let j = jsonObject(raw), let x = plan(j, id: id, at: at, question: question) { return x }
        let (a, refs) = parseAnswer(raw)
        return MeetingQA(id: id, at: at, question: question, answer: a, refs: refs)
    }

    static func parseAnswer(_ raw: String) -> (String, [String]) {
        if let j = jsonObject(raw), let a = j["answer"] as? String, !a.isEmpty { return (a, j["refs"] as? [String] ?? []) }
        return (raw.trimmingCharacters(in: .whitespacesAndNewlines), [])
    }

    /// 搜索模型会在正文里塞 ([example.com](https://…)) 这类出处；出处另外列，正文去掉。
    static func stripCitations(_ s: String) -> String {
        s.replacingOccurrences(of: #"\s*\(\[[^\]]*\]\([^)]*\)\)"#, with: "", options: .regularExpression)
            .replacingOccurrences(of: #"\[([^\]]*)\]\(https?://[^)]*\)"#, with: "$1", options: .regularExpression)
    }

    static let questionSystem = """
    你在会议里帮「我」（「我」那一路是我）盯着别人提的问题，并马上给我一个应答方案。给你会议背景、和问题相关的会上内容（检索）、会前背景资料（会前邮件 / 聊天往来或周报，可能没有）、最近的对话（语音识别，可能有同音错字），最后一句是别人刚说的。
    1. 判断最后一句是不是值得帮我准备答案的实质问题：客户 / 同事在问产品、技术、价格、时间、数字、方案、事实、对比、建议、风险等。
       寒暄（「听得到吗」「能看到屏幕吗」「对吧？」）、反问、自问自答、会务安排（「谁来共享」）都不算。
    2. web：回答要不要查外部资料（产品功能、价格、政策、新闻、行业数据要查；只问会上说过的内容不用查）。
    3. 值得答就给 say：我能直接照着说的一两句话（口语、先给结论；只用给你的材料和常识，拿不准的说「会后确认」，不编数字）。
       要点、出处、注意事项由后面的完整版补，这里不要写。
    问的是英文就用英文写 say，否则中文；专有名词和数字保留原文。
    只输出 JSON，按这个字段顺序：{"worth":true|false,"say":"","web":true|false,"question":"把问题改写成完整、独立的一句"}
    """

    static let answerSystem = """
    你是我（「我」那一路是我）的会中助手。会议还在进行，有人在会上提了问题（或者我自己问），给你会议背景、会议状态、共享屏幕的页、我的笔记和会上内容（语音识别，可能有同音错字）。
    给我一个可以直接在会上用的应答方案：
    - 先用会上已有的内容（说过的数字、结论、屏幕上的页），要点后注明〔mm:ss〕；
    - 再用会前背景资料（会前邮件 / 聊天往来或周报：之前答应过什么、对方关心什么），注明「背景 mm-dd」；内部信息（报价底线、内部讨论）只给我参考，不要写进 say；
    - 会上没有的事实（产品功能、价格、政策、最新情况）用联网查到的（给了【网上搜到的】就用它，要点后标 [编号]），不要编；查不到就说「需要会后确认」；
    - say：一两句我能照着说的话（口语、先给结论）；points：2–5 条支撑要点；caution：要注意的坑 / 不要当场承诺的（没有就空）；ask_back：可以反问对方澄清的一句（没有就空）；
    - 简短；问的是英文就用英文答，否则中文，专有名词和数字保留原文。
    只输出 JSON：{"say":"","points":[""],"caution":"","ask_back":"","refs":["mm:ss"]}
    """

    // MARK: 2.24 会后：以我的笔记为骨架整理（Granola 式）

    /// 录完调用：笔记 + 整场字幕 → 一份 markdown（以我记的为主线，用字幕补全细节、数字、谁说的）。没有笔记返回 nil。
    public func enhance(notes: [MeetingNote]) async -> String? {
        guard !notes.isEmpty else { return nil }
        let user = background(notes: notes) + "\n【整场实时字幕】\n" + (lines.isEmpty ? "（没有字幕）" : transcript(limit: 60000))
        do {
            let raw = try await withTimeout(160) { [longAsk, user] in try await longAsk(Self.enhanceSystem, user, 4000, "low") }
            if let j = Self.jsonObject(raw), let md = j["markdown"] as? String, !md.isEmpty { return md }
            return nil
        } catch {
            logger.error("enhance failed: \(error.localizedDescription, privacy: .public)")
            return nil
        }
    }

    static let enhanceSystem = """
    会议刚结束。给你我会上随手记的笔记（带时间）和整场实时字幕（语音识别，可能有同音错字）。
    以我的笔记为骨架整理一份会后笔记：我记了的每一条都要保留、按时间对上字幕把它补全（谁说的、具体数字、结论、原因）；
    字幕里重要但我没记的，放在最后「我没记到的」里，最多 5 条。没有说过的不写，不编造；拿不准的标「（待核对）」。
    格式：markdown，按话题分 ### 小节，小节下用 - 列表，每条末尾注明〔mm:ss〕；最后单列「### 待办」（谁 / 做什么 / 何时，没有就省略）。中文，短句。
    只输出 JSON：{"markdown":"……"}
    """

    /// 写进字幕记录的问答一节。
    public func qaSection() -> String { MeetingQA.section(qa) }

    // MARK: 会后

    /// 2.25：写进字幕记录的「会中总结」：章节、已定 / 未定、脑图（Mermaid）。还没整理过就空。
    public func summarySection(post: Bool = false) -> String { Self.summarySection(state, post: post) }

    /// 开发用：从 JSON 解析一份脑图。
    public static func mindNode(_ any: Any?) -> MindNode? { MindNode.parse(any) }

    public static func summarySection(_ st: MeetingState, post: Bool = false) -> String {
        guard st.lines > 0, !st.chapters.isEmpty || st.map != nil || !st.points.isEmpty || !st.todos.isEmpty else { return "" }
        let head = post ? "## 会中总结（AI 按会后转录整理，到 \(clock(st.updatedAt))，待核对）" : "## 会中总结（AI 按实时字幕整理，到 \(clock(st.updatedAt))，待核对）"
        var out = ["", head, ""]
        if !st.brief.isEmpty { out += ["> " + st.brief, ""] }
        if !st.keywords.isEmpty { out += ["关键词：" + st.keywords.joined(separator: " · "), ""] }
        if !st.chapters.isEmpty {
            out.append("### 章节")
            for c in st.chapters { out.append("- `\(c.at)` **\(c.title)**" + (c.summary.isEmpty ? "" : "：\(c.summary)")) }
            out.append("")
        } else if !st.points.isEmpty {
            out.append("### 要点")
            for p in st.points { out.append("- `\(p.at)` \(p.text)") }
            out.append("")
        }
        if !st.decided.isEmpty { out.append("### 已定"); out += st.decided.map { "- " + $0 }; out.append("") }
        if !st.open.isEmpty { out.append("### 未定"); out += st.open.map { "- " + $0 }; out.append("") }
        if !st.todos.isEmpty {
            out.append("### 待办")
            out += st.todos.map { t in "- [ ] " + t.what + (t.who.isEmpty ? "" : "（\(t.who)）") + (t.due.isEmpty ? "" : " 📅 \(t.due)") }
            out.append("")
        }
        if let r = st.review, !r.isEmpty { out += r.markdown(heading: "### ") }
        if let m = st.map, !m.c.isEmpty { out += ["### 脑图", "", "```mermaid", m.mermaid(), "```", ""] }
        return out.joined(separator: "\n")
    }

    /// 写进字幕记录的一节（有点名才有）。
    public func markdownSection() -> String {
        let shown = mentions.filter(\.shown)
        guard !mentions.isEmpty else { return "" }
        var out = ["", "## 问我的（会上实时提醒，\(shown.count) 条，\(shown.filter { !$0.answered }.count) 条未回应）", ""]
        for m in shown {
            out.append("- \(m.answered ? "✅" : "❓") \(m.who) 〔\(Self.clock(m.at))〕\(m.verb)：\(m.ask)" + (m.count > 1 ? "（连问 \(m.count) 次）" : ""))
        }
        let logged = mentions.filter { !$0.shown }
        if !logged.isEmpty {
            out.append("- 只是提到我：" + logged.map { "\($0.who)〔\(Self.clock($0.at))〕" }.joined(separator: "、"))
        }
        return out.joined(separator: "\n") + "\n"
    }

    /// `<stem>_companion.json`：会上的状态和点名，给会后导入当草稿 / 核对用。
    public func export() -> [String: Any] {
        let enc = JSONEncoder()
        let ms = (try? JSONSerialization.jsonObject(with: enc.encode(mentions))) ?? []
        let st = (try? JSONSerialization.jsonObject(with: enc.encode(state))) ?? [:]
        let sc = (try? JSONSerialization.jsonObject(with: enc.encode(screen))) ?? []
        let q = (try? JSONSerialization.jsonObject(with: enc.encode(qa))) ?? []
        return ["schema": "aimeetings-companion/1", "title": title, "me": names.first ?? "", "mentions": ms, "state": st,
                "lines": lines.count, "screen": sc, "qa": q]
    }

    // MARK: Azure（GPT / Claude）

    /// 2.20：同一张模型表：GPT 走 chat completions，Claude 走同一资源的 /anthropic/v1/messages（以前只能用 GPT）。
    /// 2.34：所有请求共用 LLMClient.session（连接复用，不再每个 Ask 一个新 session → 少一次 TLS 握手）。
    static func azureAsk(_ s: CompanionSettings, model: String, timeout: Double = 40, purpose: String = "companion") -> Ask {
        { system, user, maxTokens, effort in
            let body = askBody(model: model, system: system, user: user, maxTokens: maxTokens, effort: effort)
            return try await LLMClient.once({ try await LLMClient.azureRequest(s, model: model, body: body, timeout: timeout) },
                                            purpose: purpose, model: model)(system, user, maxTokens, effort)
        }
    }

    /// 2.34：流式（Azure，只用于 GPT；Claude 退回一次性）。
    static func azureStream(_ s: CompanionSettings, model: String, timeout: Double = 30, purpose: String) -> LLMClient.Stream {
        if TranslationSettings.api(for: model) == "anthropic" { return LLMClient.asStream(azureAsk(s, model: model, timeout: timeout, purpose: purpose)) }
        return { system, user, maxTokens, effort in
            let body = LLMClient.streamBody(askBody(model: model, system: system, user: user, maxTokens: maxTokens, effort: effort))
            return LLMClient.sse({ try await LLMClient.azureRequest(s, model: model, body: body, timeout: timeout) }, purpose: purpose, model: model)
        }
    }

    /// 2.34：网关备路或本机离线模型（不依赖 az 登录）。网关模式没有 Key 返回 nil；本机模式允许无 Key。
    static func gatewayAsk(_ s: CompanionSettings, key: String?, model: String, timeout: Double = 40, purpose: String, local: Bool = false) -> Ask? {
        guard local || key != nil else { return nil }
        return { system, user, maxTokens, effort in
            let body = askBody(model: model, system: system, user: user, maxTokens: maxTokens, effort: effort)
            return try await LLMClient.once({ try LLMClient.gatewayRequest(endpoint: s.gateway, key: key, model: model, body: body, timeout: timeout, local: local) },
                                            purpose: purpose + (local ? "·local" : "·gw"), model: model)(system, user, maxTokens, effort)
        }
    }

    static func gatewayStream(_ s: CompanionSettings, key: String?, model: String, timeout: Double = 30, purpose: String, local: Bool = false) -> LLMClient.Stream? {
        guard local || key != nil else { return nil }
        if !local && TranslationSettings.api(for: model) == "anthropic" {
            return gatewayAsk(s, key: key, model: model, timeout: timeout, purpose: purpose, local: false).map(LLMClient.asStream)
        }
        return { system, user, maxTokens, effort in
            let body = LLMClient.streamBody(askBody(model: model, system: system, user: user, maxTokens: maxTokens, effort: effort))
            return LLMClient.sse({ try LLMClient.gatewayRequest(endpoint: s.gateway, key: key, model: model, body: body, timeout: timeout, local: local) },
                                 purpose: purpose + (local ? "·local" : "·gw"), model: model)
        }
    }

    /// 2.31：Azure OpenAI Responses API + web_search 工具（同一个 Foundry 资源、同一个 az 登录）。
    static func azureSearchAsk(_ s: CompanionSettings, model: String, timeout: Double = 90) -> SearchAsk {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = timeout
        let session = URLSession(configuration: cfg)
        return { system, user, maxTokens in
            let token = try await AzureCLIToken.shared.token(subscription: s.subscription)
            guard let url = responsesURL(endpoint: s.endpoint) else { throw CaptionError.connect("search: bad url") }
            var req = URLRequest(url: url)
            req.httpMethod = "POST"
            req.setValue("Bearer " + token, forHTTPHeaderField: "Authorization")
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: searchBody(model: model, system: system, user: user, maxTokens: maxTokens))
            let (data, resp) = try await session.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            guard code == 200 else { throw CaptionError.connect("search HTTP \(code)") }
            let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any]
            CostMeter.shared.addLLM("search", model: model, response: obj)
            CostMeter.shared.addSearch()
            let (text, src) = parseResponses(obj)
            guard !text.isEmpty else { throw CaptionError.connect("search: empty") }
            return (text, src)
        }
    }

    static func responsesURL(endpoint: String) -> URL? {
        let base = AzureEndpointHelper.resourceBase(endpoint)
        guard !base.isEmpty else { return nil }
        return URL(string: base + "/openai/v1/responses")
    }

    static func searchBody(model: String, system: String, user: String, maxTokens: Int) -> [String: Any] {
        var b: [String: Any] = ["model": model, "instructions": system, "input": user,
                                "tools": [["type": "web_search"]], "max_output_tokens": maxTokens]
        if model.hasPrefix("gpt-5") { b["reasoning"] = ["effort": "low"] }
        return b
    }

    /// Responses API 的结果：message 里的文字 + url_citation 出处（按 url 去重）。
    static func parseResponses(_ j: [String: Any]?) -> (String, [WebSource]) {
        var text = "", src: [WebSource] = [], seen = Set<String>()
        for item in j?["output"] as? [[String: Any]] ?? [] where item["type"] as? String == "message" {
            for c in item["content"] as? [[String: Any]] ?? [] {
                text += c["text"] as? String ?? ""
                for a in c["annotations"] as? [[String: Any]] ?? [] where a["type"] as? String == "url_citation" {
                    guard let u = a["url"] as? String, seen.insert(u).inserted else { continue }
                    src.append(WebSource(title: a["title"] as? String ?? "", url: u))
                }
            }
        }
        return (text.trimmingCharacters(in: .whitespacesAndNewlines), src)
    }

    /// 请求体。Claude：system 放顶层，thinking 按模型表（Sonnet 5.5 between_tools、Haiku disabled，要快）；
    /// GPT：gpt-5 系列按调用方给的 effort（点名 none、总结 low），表里其它模型按表（GPT-6.x Sol 最低 low）。
    static func askBody(model: String, system: String, user: String, maxTokens: Int, effort: String?) -> [String: Any] {
        if TranslationSettings.api(for: model) == "anthropic" {
            var b: [String: Any] = ["model": model, "max_tokens": maxTokens, "system": system,
                                    "messages": [["role": "user", "content": user]]]
            if let e = TranslationSettings.effort(for: model) { b["thinking"] = ["type": e] }
            return b
        }
        var b: [String: Any] = ["model": model, "max_completion_tokens": maxTokens,
                                "messages": [["role": "system", "content": system], ["role": "user", "content": user]],
                                "response_format": ["type": "json_object"]]
        if model.hasPrefix("gpt-5"), let effort { b["reasoning_effort"] = effort }
        else if let e = TranslationSettings.effort(for: model) { b["reasoning_effort"] = e }
        return b
    }
}

extension String {
    var nilIfEmpty: String? { isEmpty ? nil : self }
}
