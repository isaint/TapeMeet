import Foundation

/// 2.32：会中快速检索。不调模型、本机即时：在字幕、共享屏幕的页、我的笔记、之前问过的答案里找。
///
/// 中文按两字一组（「迁移」「移时」「时间」）匹配，英文 / 数字按词（不分大小写）。
/// 打分 = 命中的不同词数（长词更重）+ 一点点「越近越优先」。面板上边打边出结果，也用来给问答挑相关片段
/// （不再把整场字幕都塞给模型，答得更快）。
public enum MeetingSearch {
    public enum Kind: String, Sendable { case caption, page, note, answer, work }

    public struct Doc: Sendable, Equatable {
        public var kind: Kind
        public var at: Double
        public var who: String
        public var text: String
        public init(kind: Kind, at: Double, who: String = "", text: String) {
            self.kind = kind; self.at = at; self.who = who; self.text = text
        }
    }

    public struct Hit: Sendable, Equatable, Identifiable {
        public var doc: Doc
        public var score: Double
        public var index: Int          // 在 docs 里的位置（字幕取前后句用）
        public var id: Int { index }
    }

    static let stop: Set<String> = ["the", "a", "an", "is", "are", "of", "to", "and", "or", "in", "on", "for", "what", "how",
                                    "why", "when", "which", "who", "do", "does", "did", "we", "you", "it", "this", "that"]
    static let zhStop: Set<String> = ["什么", "怎么", "多少", "是不", "不是", "我们", "你们", "他们", "一下", "这个", "那个", "刚才",
                                      "有没", "没有", "可以", "是什", "么时", "时候", "的是", "了吗", "说的", "说了", "会上"]

    /// 查询词：中文连续段拆成两字组（单字段保留单字），拉丁 / 数字按词。
    /// 问句里的虚词 / 疑问词：先换成分隔，免得拆出「要多」「是多」这种没用的两字组。
    static let fillers = ["为什么", "是不是", "有没有", "能不能", "可不可以", "什么时候", "多少", "多久", "多长", "什么", "怎么", "如何",
                          "哪些", "哪个", "大概", "一下", "刚才", "会上", "我们", "你们", "他们", "这个", "那个", "需要", "提到",
                          "说的", "说了", "吗", "呢", "吧", "了", "的", "是", "要", "在", "和", "有", "都", "还", "就", "请", "问"]

    public static func terms(_ q: String) -> [String] {
        var q = q
        for f in fillers { q = q.replacingOccurrences(of: f, with: " ") }
        var out: [String] = [], seen = Set<String>()
        func add(_ s: String) { if !s.isEmpty, seen.insert(s).inserted { out.append(s) } }
        var han: [Character] = [], word = ""
        func flushHan() {
            if han.count == 1 { add(String(han)) }
            else if han.count > 1 { for i in 0 ..< han.count - 1 { let g = String(han[i ... i + 1]); if !zhStop.contains(g) { add(g) } } }
            han = []
        }
        func flushWord() {
            let w = word.lowercased()
            if w.count >= 2 || w.allSatisfy(\.isNumber), !w.isEmpty, !stop.contains(w) { add(w) }
            word = ""
        }
        for ch in q {
            if isHan(ch) { flushWord(); han.append(ch) }
            else if ch.isLetter || ch.isNumber || ch == "." && !word.isEmpty { flushHan(); word.append(ch) }
            else { flushHan(); flushWord() }
        }
        flushHan(); flushWord()
        return out
    }

    static func isHan(_ c: Character) -> Bool {
        c.unicodeScalars.contains { (0x4E00 ... 0x9FFF).contains($0.value) || (0x3400 ... 0x4DBF).contains($0.value) }
    }

    public static func search(_ q: String, in docs: [Doc], limit: Int = 8) -> [Hit] {
        let ts = terms(q)
        guard !ts.isEmpty, !docs.isEmpty else { return [] }
        let latest = docs.map(\.at).max() ?? 0
        var hits: [Hit] = []
        for (i, d) in docs.enumerated() {
            let hay = (d.who + " " + d.text).lowercased()
            var s = 0.0, n = 0
            for t in ts where hay.contains(t) { s += t.count >= 3 ? 1.5 : 1; n += 1 }
            guard n > 0 else { continue }
            // 只命中一个两字组、而查询有四个以上的词：多半是巧合
            if ts.count >= 4 && n == 1 && ts.allSatisfy({ $0.count <= 2 }) { continue }
            s = s / Double(ts.count) * 10
            if d.kind == .page || d.kind == .answer { s += 0.5 }
            s += latest > 0 ? max(0, d.at) / latest * 0.8 : 0      // 越近越优先（最多 +0.8）
            hits.append(Hit(doc: d, score: s, index: i))
        }
        return Array(hits.sorted { $0.score != $1.score ? $0.score > $1.score : $0.doc.at > $1.doc.at }.prefix(limit))
    }

    /// 给模型的「相关片段」：命中的字幕带前后各一句，按时间排。
    public static func excerpt(_ q: String, in docs: [Doc], limit: Int = 10, maxChars: Int = 5000) -> String {
        let hits = search(q, in: docs, limit: limit)
        guard !hits.isEmpty else { return "" }
        var idx = Set<Int>()
        for h in hits {
            idx.insert(h.index)
            if h.doc.kind == .caption {
                for j in [h.index - 1, h.index + 1] where docs.indices.contains(j) && docs[j].kind == .caption { idx.insert(j) }
            }
        }
        var out = "", last = -2
        for i in idx.sorted(by: { docs[$0].at != docs[$1].at ? docs[$0].at < docs[$1].at : $0 < $1 }) {
            let d = docs[i]
            if i != last + 1 && !out.isEmpty { out += "…\n" }
            if d.kind == .work {          // 2.33：会前的往来，没有会上时间
                out += "【\(d.who)】\(d.text)\n"
            } else {
                let tag = d.kind == .page ? "【屏幕】" : d.kind == .note ? "【我的笔记】" : d.kind == .answer ? "【之前的答案】" : ""
                out += "〔\(MeetingCompanion.clock(d.at))〕\(tag)\(d.who.isEmpty ? "" : d.who + ": ")\(d.text)\n"
            }
            last = i
            if out.count > maxChars { break }
        }
        return out
    }
}
