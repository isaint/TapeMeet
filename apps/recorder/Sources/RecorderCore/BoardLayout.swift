import CoreGraphics
import Foundation

/// 2.39：会中「画板」（参考飞书会议 AI 视图 / 飞书画板「一图流」会议纪要模板、Miro / FigJam 的 AI 会议总结）：
/// 不再是中间一根竖线、左右两侧挂卡片，而是方方正正的分区：
///
/// - 顶部一条横幅：会议主题、整场一句话、正在聊；
/// - 数字卡：会上提到的关键数字（金额、比例、人数、日期）放大单列；
/// - 话题卡：按时间编号，宽时 2–3 列网格、同一行等高对齐，每张卡一条色头 + 要点列表（「关键词：说明」关键词加粗）；
/// - 底部三格：已定 / 待定 / 待办（谁 · 做什么 · 什么时候）。
///
/// 只用直角矩形和纯色（飞书画板规范：不用曲线、渐变、透明叠色），层级只靠字号和字重。只算位置，不画。
public struct BoardContent: Sendable, Equatable {
    public struct Stat: Sendable, Equatable { public var value: String; public var label: String; public var section: Int }
    public struct Section: Sendable, Equatable { public var title: String; public var at: String; public var bullets: [String] }

    public var title = ""
    public var brief = ""
    public var now = ""
    public var stats: [Stat] = []
    public var sections: [Section] = []
    public var decided: [String] = []
    public var open: [String] = []
    public var todos: [String] = []
    public init() {}

    /// 会议状态 → 画板内容。有脑图用脑图的话题（要点更细），没有就用章节。
    public static func make(_ st: MeetingState, title: String = "", now: String = "") -> BoardContent {
        var b = BoardContent()
        let map = st.map.flatMap { $0.c.isEmpty ? nil : $0 }
        b.title = title.isEmpty ? (map?.t ?? st.topic) : title
        b.brief = st.brief
        b.now = now
        if let map {
            // 话题顺序照脑图（提示词要求按先后）；时间取对得上的那一章，优先往后找，找不到再从头找
            var from = 0
            b.sections = map.c.map { t in
                var at = ""
                if let i = chapterIndex(t.t, st.chapters, from: from) ?? chapterIndex(t.t, st.chapters, from: 0) {
                    at = st.chapters[i].at; from = max(from, i + 1)
                }
                return Section(title: t.t, at: at, bullets: TimelineLayout.cards(t))
            }
        } else {
            b.sections = st.chapters.map { Section(title: $0.title, at: $0.at, bullets: $0.summary.isEmpty ? [] : [$0.summary]) }
        }
        b.stats = stats(b.sections)
        b.decided = st.decided
        b.open = st.open
        b.todos = st.todos.map { t in
            let who = t.who.trimmingCharacters(in: .whitespaces)
            let due = t.due.trimmingCharacters(in: .whitespaces)
            return (who.isEmpty ? "" : who + "：") + t.what + (due.isEmpty || t.what.contains(due) ? "" : "（\(due)）")
        }
        return b
    }

    static func fold(_ s: String) -> String {
        s.folding(options: [.caseInsensitive, .diacriticInsensitive, .widthInsensitive], locale: nil)
            .trimmingCharacters(in: .whitespaces)
    }

    /// 话题对应哪一章：从 from 往后找，标题相同 / 互相包含，或者两字片段重合过半。
    static func chapterIndex(_ topic: String, _ chapters: [MeetingState.Chapter], from: Int) -> Int? {
        let k = Self.fold(topic)
        guard !k.isEmpty, from < chapters.count else { return nil }
        func grams(_ s: String) -> Set<String> {
            let a = Array(s); return a.count < 2 ? [s] : Set((0 ..< a.count - 1).map { String(a[$0 ... $0 + 1]) })
        }
        let kg = grams(k)
        for i in from ..< chapters.count {
            let c = Self.fold(chapters[i].title)
            guard !c.isEmpty else { continue }
            if c == k || c.contains(k) || k.contains(c) { return i }
            if Double(kg.intersection(grams(c)).count) / Double(kg.count) >= 0.5 { return i }
        }
        return nil
    }

    static func seconds(_ at: String) -> Double? {
        let p = at.split(separator: ":").compactMap { Double($0) }
        guard !p.isEmpty, p.count == at.split(separator: ":").count else { return nil }
        return p.reduce(0) { $0 * 60 + $1 }
    }

    static let numberPattern = try! NSRegularExpression(pattern:
        #"(?<![\w.])(?:\d{1,2}\s*月\s*\d{1,2}\s*日|[$¥€£]?\d+(?:[.,]\d+)?\s*(?:%|％|千万|百万|万|亿|bn|BN|[BMK](?![a-zA-Z])|倍|人|名|个月|个|天|周|年|小时|分钟))"#)

    /// 要点里的关键数字（带单位的金额 / 比例 / 人数 / 时长，或「12 月 15 日」这样的日期）→ 数字卡，最多 4 张，同一个数只要一次。
    /// 先每个话题各取第一个数（轮流），一张图上不全是同一个话题的数。
    static func stats(_ sections: [Section], limit: Int = 4) -> [Stat] {
        var cands: [[Stat]] = sections.enumerated().map { i, s in
            s.bullets.flatMap { b in b.components(separatedBy: CharacterSet(charactersIn: "；;")) }.compactMap { stat($0, fallback: s.title, section: i) }
        }
        var out: [Stat] = [], seen = Set<String>()
        while out.count < limit, cands.contains(where: { !$0.isEmpty }) {
            for i in cands.indices where out.count < limit && !cands[i].isEmpty {
                let s = cands[i].removeFirst()
                if seen.insert(s.value.replacingOccurrences(of: " ", with: "")).inserted { out.append(s) }
            }
        }
        return out
    }

    static func stat(_ text: String, fallback: String, section: Int) -> Stat? {
        var text = text
        if let r = text.range(of: "："), text.distance(from: text.startIndex, to: r.lowerBound) <= 14 {
            // 「下月招 2 名工程师：前端 1 名」：冒号前是主语
            let head = String(text[..<r.lowerBound])
            if numberPattern.firstMatch(in: head, range: NSRange(location: 0, length: (head as NSString).length)) != nil { text = head }
        }
        let ns = text as NSString
        guard let m = numberPattern.firstMatch(in: text, range: NSRange(location: 0, length: ns.length)) else { return nil }
        let value = ns.substring(with: m.range).trimmingCharacters(in: .whitespaces)
        // 数在开头 / 结尾：剩下的就是说明（「总额 120 万」→ 总额）；数在中间会把句子拆碎，用话题名
        let trim = CharacterSet(charactersIn: " ：:，,、；;。（）()-—")
        let before = ns.substring(to: m.range.location).trimmingCharacters(in: trim)
        let after = ns.substring(from: m.range.location + m.range.length).trimmingCharacters(in: trim)
        var label = before.isEmpty ? after : after.isEmpty ? before : fallback
        if label.count < 2 { label = fallback }
        if label.count > 16 { label = String(label.prefix(15)) + "…" }
        return Stat(value: value, label: label, section: section)
    }
}

public struct BoardLayout: Sendable, Equatable {
    public enum Box: Sendable, Equatable { case header, stat, section, bar, list, dot }
    public enum TextKind: Sendable, Equatable { case title, brief, now, statValue, statLabel, number, sectionTitle, time, bullet, listTitle }
    /// 颜色：话题 / 数字卡用话题序号；横幅 -1、已定 -2、待定 -3、待办 -4。
    public static let header = -1, decided = -2, open = -3, todo = -4

    public struct Rect: Sendable, Equatable, Identifiable { public let id: Int; public let kind: Box; public let tone: Int; public var frame: CGRect }
    public struct Label: Sendable, Equatable, Identifiable {
        public let id: Int; public let kind: TextKind; public let text: String; public let tone: Int; public var frame: CGRect
    }

    public var rects: [Rect] = []
    public var labels: [Label] = []
    public var columns = 1
    public var size: CGSize = .zero

    /// measure(种类, 文字, 最大宽) -> 尺寸（高度按这个宽折行）。
    public static func make(_ c: BoardContent, width: CGFloat, padding: CGFloat = 16, gap: CGFloat = 12,
                            measure: (TextKind, String, CGFloat) -> CGSize) -> BoardLayout {
        var l = BoardLayout()
        let W = max(width, 300)
        l.columns = W >= 1080 ? 3 : W >= 620 ? 2 : 1
        let inner = W - padding * 2
        let pad: CGFloat = 14
        var y = padding

        func rect(_ k: Box, _ tone: Int, _ f: CGRect, place: Bool) { if place { l.rects.append(Rect(id: l.rects.count, kind: k, tone: tone, frame: f)) } }
        @discardableResult
        func label(_ k: TextKind, _ t: String, _ tone: Int, x: CGFloat, y: CGFloat, w: CGFloat, place: Bool, align: CGFloat? = nil) -> CGSize {
            let s = measure(k, t, w)
            if place {
                let f = align.map { CGRect(x: $0 - s.width, y: y, width: s.width, height: s.height) } ?? CGRect(x: x, y: y, width: w, height: s.height)
                l.labels.append(Label(id: l.labels.count, kind: k, text: t, tone: tone, frame: f))
            }
            return s
        }

        // 横幅
        do {
            var hy = y + pad
            let w = inner - pad * 2
            hy += label(.title, c.title.isEmpty ? "会议画板" : c.title, header, x: padding + pad, y: hy, w: w, place: true).height
            if !c.brief.isEmpty { hy += 6 + label(.brief, c.brief, header, x: padding + pad, y: hy + 6, w: w, place: true).height }
            let now = c.now.trimmingCharacters(in: .whitespacesAndNewlines)
            if !now.isEmpty { hy += 8 + label(.now, now, header, x: padding + pad, y: hy + 8, w: w, place: true).height }
            hy += pad
            l.rects.insert(Rect(id: 0, kind: .header, tone: header, frame: CGRect(x: padding, y: y, width: inner, height: hy - y)), at: 0)
            y = hy + gap
        }

        // 一行几个等宽格子，同一行等高
        func grid<T>(_ xs: [T], perRow: Int, height: (T, CGFloat, CGFloat, CGFloat, Bool) -> CGFloat) {
            var i = 0
            while i < xs.count {
                let row = Array(xs[i ..< min(i + perRow, xs.count)])
                let n = CGFloat(row.count)
                let w = ((inner - gap * (n - 1)) / n).rounded(.down)
                let h = row.map { height($0, 0, 0, w, false) }.max() ?? 0
                for (j, x) in row.enumerated() {
                    let left = padding + CGFloat(j) * (w + gap)
                    _ = height(x, left, y, w, true)
                    if let last = l.rects.lastIndex(where: { $0.kind == .stat || $0.kind == .section || $0.kind == .list }) {
                        l.rects[last].frame.size.height = h       // 同一行拉齐
                    }
                }
                y += h + gap
                i += perRow
            }
        }

        // 数字卡
        if !c.stats.isEmpty {
            let per = l.columns == 1 ? 2 : min(4, c.stats.count)
            grid(c.stats, perRow: per) { s, x, y0, w, place in
                var h = pad - 2
                h += label(.statValue, s.value, s.section, x: x + pad, y: y0 + h, w: w - pad * 2, place: place).height
                h += 2 + label(.statLabel, s.label, s.section, x: x + pad, y: y0 + h + 2, w: w - pad * 2, place: place).height
                h += pad - 2
                rect(.stat, s.section, CGRect(x: x, y: y0, width: w, height: h), place: place)
                return h
            }
        }

        // 带色头的卡：话题卡和已定 / 待定 / 待办共用
        func card(_ kind: Box, tone: Int, no: String, title: String, at: String, items: [String], x: CGFloat, y0: CGFloat, w: CGFloat, place: Bool) -> CGFloat {
            let barPad: CGFloat = 9
            var tx = x + 12
            var noW: CGFloat = 0
            if !no.isEmpty { noW = measure(.number, no, 40).width + 8 }
            let timeW: CGFloat = at.isEmpty ? 0 : measure(.time, at, 60).width + 8
            let titleK: TextKind = kind == .section ? .sectionTitle : .listTitle
            let th = measure(titleK, title, w - 24 - noW - timeW).height
            if place {
                if !no.isEmpty { label(.number, no, tone, x: tx, y: y0 + barPad + (th - measure(.number, no, 40).height) / 2, w: noW - 8, place: true) }
                tx += noW
                label(titleK, title, tone, x: tx, y: y0 + barPad, w: w - 24 - noW - timeW, place: true)
                if !at.isEmpty { label(.time, at, tone, x: 0, y: y0 + barPad + (th - measure(.time, at, 60).height) / 2, w: 60, place: true, align: x + w - 12) }
            }
            let barH = th + barPad * 2
            rect(.bar, tone, CGRect(x: x, y: y0, width: w, height: barH), place: place)
            var h = barH + 10
            let lineH = measure(.bullet, "字", 100).height
            for t in items {
                let s = label(.bullet, t, tone, x: x + 26, y: y0 + h, w: w - 26 - 12, place: place)
                if place {
                    let one = min(lineH, s.height)
                    rect(.dot, tone, CGRect(x: x + 13, y: y0 + h + one / 2 - 2.5, width: 5, height: 5), place: true)
                }
                h += s.height + 6
            }
            h += items.isEmpty ? 4 : 4
            // 色头、圆点先加了；卡本身插到它们前面画（底在下）
            if place {
                let f = CGRect(x: x, y: y0, width: w, height: h)
                let firstOwn = l.rects.lastIndex { $0.kind == .bar && $0.frame.origin == CGPoint(x: x, y: y0) } ?? l.rects.count
                l.rects.insert(Rect(id: -1, kind: kind, tone: tone, frame: f), at: firstOwn)
            }
            return h
        }

        // 话题卡
        if !c.sections.isEmpty {
            let indexed = Array(c.sections.enumerated())
            var i = 0
            while i < indexed.count {
                let row = Array(indexed[i ..< min(i + l.columns, indexed.count)])
                let n = CGFloat(row.count)
                let w = ((inner - gap * (n - 1)) / n).rounded(.down)
                let h = row.map { card(.section, tone: $0.offset, no: String(format: "%02d", $0.offset + 1), title: $0.element.title,
                                       at: $0.element.at, items: $0.element.bullets, x: 0, y0: 0, w: w, place: false) }.max() ?? 0
                for (j, s) in row.enumerated() {
                    let x = padding + CGFloat(j) * (w + gap)
                    _ = card(.section, tone: s.offset, no: String(format: "%02d", s.offset + 1), title: s.element.title,
                             at: s.element.at, items: s.element.bullets, x: x, y0: y, w: w, place: true)
                    if let k = l.rects.lastIndex(where: { $0.kind == .section }) { l.rects[k].frame.size.height = h }
                }
                y += h + gap
                i += l.columns
            }
        }

        // 已定 / 待定 / 待办
        let lists: [(Int, String, [String])] = [(decided, "已定", c.decided), (open, "待定", c.open), (todo, "待办", c.todos)].filter { !$0.2.isEmpty }
        if !lists.isEmpty {
            let per = l.columns == 1 ? 1 : lists.count
            var i = 0
            while i < lists.count {
                let row = Array(lists[i ..< min(i + per, lists.count)])
                let n = CGFloat(row.count)
                let w = ((inner - gap * (n - 1)) / n).rounded(.down)
                let h = row.map { card(.list, tone: $0.0, no: "", title: "\($0.1) · \($0.2.count)", at: "", items: $0.2, x: 0, y0: 0, w: w, place: false) }.max() ?? 0
                for (j, s) in row.enumerated() {
                    let x = padding + CGFloat(j) * (w + gap)
                    _ = card(.list, tone: s.0, no: "", title: "\(s.1) · \(s.2.count)", at: "", items: s.2, x: x, y0: y, w: w, place: true)
                    if let k = l.rects.lastIndex(where: { $0.kind == .list }) { l.rects[k].frame.size.height = h }
                }
                y += h + gap
                i += per
            }
        }

        l.rects = l.rects.enumerated().map { Rect(id: $0.offset, kind: $0.element.kind, tone: $0.element.tone, frame: $0.element.frame) }
        l.size = CGSize(width: W, height: y - gap + padding)
        return l
    }
}
