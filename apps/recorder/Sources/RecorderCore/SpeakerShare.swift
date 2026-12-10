import Foundation

/// 2.28：谁说了多少（一图流的「谁在说」那一条，也写进 `_companion.json` 和字幕记录 frontmatter，给会后导入 / Obsidian 一图流用）。
///
/// 按定稿字幕算：每句的字数（中文按字、英文按词）和估计时长（同声纹对句子的估法），按说话人累加。
/// 说话人只是参考：不决定纪要结构；认不出的（对方N / 没分出来）照样列出来，标 unknown，留给人去标。
public struct SpeakerShare: Sendable, Equatable, Codable {
    public struct Entry: Sendable, Equatable, Codable {
        public var name: String
        /// confirmed / probable / user / unknown / me
        public var tier: String
        public var chars: Int
        public var seconds: Double
        /// 字数占比 0–1（加起来是 1）
        public var share: Double
        /// 第一次开口（秒）
        public var first: Double
        public var lines: Int
    }

    public var entries: [Entry]
    /// 总字数 / 总估计时长
    public var chars: Int
    public var seconds: Double

    public var isEmpty: Bool { entries.isEmpty }

    /// 一句的「量」：中文字数 + 非中文词数。
    public static func weight(_ text: String) -> Int {
        let cjk = text.unicodeScalars.filter { (0x4E00...0x9FFF).contains($0.value) }.count
        let words = text.unicodeScalars.map { (0x4E00...0x9FFF).contains($0.value) ? " " : Character($0) }
        let latin = String(words).split(whereSeparator: { !$0.isLetter && !$0.isNumber }).count
        return cjk + latin
    }

    /// me：我的显示名（麦克风那一路、没被认成别人的句子算我）。
    public static func make(_ captions: [Caption], me: String) -> SpeakerShare {
        var acc: [String: Entry] = [:]
        var order: [String] = []
        for c in captions where c.isFinal {
            let w = weight(c.text)
            guard w > 0 else { continue }
            let (name, tier) = who(c, me: me)
            let w0 = Self.estimatedWindow(text: c.text, endedAt: 0)
            let dur = w0.1 - w0.0
            if acc[name] == nil {
                acc[name] = Entry(name: name, tier: tier, chars: 0, seconds: 0, share: 0, first: c.seconds, lines: 0)
                order.append(name)
            }
            acc[name]!.chars += w
            acc[name]!.seconds += dur
            acc[name]!.lines += 1
            acc[name]!.first = min(acc[name]!.first, c.seconds)
            // 同一个人既有「名字?」又有「名字」：以更可信的为准
            if rank(tier) < rank(acc[name]!.tier) { acc[name]!.tier = tier }
        }
        let total = acc.values.map(\.chars).reduce(0, +)
        let secs = acc.values.map(\.seconds).reduce(0, +)
        var es = order.compactMap { acc[$0] }
        for i in es.indices { es[i].share = total > 0 ? Double(es[i].chars) / Double(total) : 0 }
        es.sort { ($0.chars, -$0.first) > ($1.chars, -$1.first) }
        return SpeakerShare(entries: es, chars: total, seconds: (secs * 10).rounded() / 10)
    }

    static func estimatedWindow(text: String, endedAt t: Double) -> (Double, Double) {
        let cjk = text.unicodeScalars.filter { (0x4E00...0x9FFF).contains($0.value) }.count
        let words = text.split(whereSeparator: { $0.isWhitespace }).count
        let est = max(1.5, min(15, Double(cjk) / 4 + Double(max(0, words - (cjk > 0 ? 1 : 0))) / 2.5))
        return (t - 0.5 - est, t - 0.3)
    }

    static func who(_ c: Caption, me: String) -> (String, String) {
        if c.isMe { return (me.isEmpty ? "我" : me, "me") }
        guard let s = c.speaker?.trimmingCharacters(in: .whitespaces), !s.isEmpty else { return ("对方", "unknown") }
        if s.hasPrefix("对方") || s.hasPrefix("Guest") || s.hasPrefix("说话人") { return (s, "unknown") }
        if s.hasSuffix("?") || s.hasSuffix("？") { return (String(s.dropLast()), "probable") }
        return (s, "confirmed")
    }

    static func rank(_ t: String) -> Int { ["me": 0, "user": 0, "confirmed": 1, "probable": 2][t] ?? 3 }

    public func json() -> [[String: Any]] {
        entries.map { ["name": $0.name, "tier": $0.tier, "chars": $0.chars, "seconds": ($0.seconds * 10).rounded() / 10,
                       "share": ($0.share * 1000).rounded() / 1000, "first": Int($0.first), "lines": $0.lines] }
    }

    /// 2.50.1：会后改了说话人：`_companion.json` 里的「谁在说」换成这一份（其余不动）。没有文件返回 false。
    @discardableResult
    public func updateCompanion(stem: String, dir: URL, now: Date = Date()) -> Bool {
        let url = dir.appendingPathComponent("\(stem)_companion.json")
        guard let d = try? Data(contentsOf: url), var ex = (try? JSONSerialization.jsonObject(with: d)) as? [String: Any] else { return false }
        if isEmpty { ex.removeValue(forKey: "speakers") } else { ex["speakers"] = json(); ex["speakers_basis"] = "caption_chars" }
        ex["speakers_relabeled_at"] = ISO8601DateFormatter().string(from: now)
        guard let out = try? JSONSerialization.data(withJSONObject: ex, options: [.prettyPrinted, .sortedKeys]) else { return false }
        return (try? out.write(to: url, options: .atomic)) != nil
    }

    /// 字幕记录 frontmatter 的几行（YAML，缩进两格）。
    public func frontmatter() -> [String] {
        guard !entries.isEmpty else { return [] }
        var out = ["speaker_share:"]
        for e in entries {
            out.append("  - name: \(CaptionLog.q(e.name))")
            out.append("    tier: \(e.tier)")
            out.append("    share: \(String(format: "%.3f", e.share))")
            out.append("    seconds: \(Int(e.seconds.rounded()))")
        }
        out.append("speaker_share_basis: 字幕字数（会中声纹建议，待核对）")
        return out
    }
}
