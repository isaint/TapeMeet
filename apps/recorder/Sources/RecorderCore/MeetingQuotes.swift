import AVFoundation
import Foundation
import os

/// 2.44：原话摘录 + 找原话。
///
/// - 会后（快速转录之后）让总结模型从全文里挑「以后可能要原样引用 / 转述给别人」的段落：领导表态、合规风险、关键数字、
///   对客户的承诺、分工指派、决定。模型**只给句子编号区间**，原文由程序照抄（不经模型改写），带说话人、起止时间、标签。
///   存 `<stem>_quotes.json`，也进 `_companion.json`（quotes）、`_captions.md`（## 原话摘录）和 Vault 会议速览。
/// - 找原话：在本机所有录音的会后转录（没有就用会中字幕）里按关键词找，返回原文、说话人、时间和前后文，
///   可以切出那一段音频（`~/Documents/AIMeetings/clips/`）回听核对。
public struct MeetingQuote: Sendable, Equatable, Codable {
    public var at: Double          // 起（秒，距录音开始）
    public var end: Double         // 止（下一句开始；最后一句 +15 秒）
    public var who: String
    public var tag: String         // 领导表态 / 合规风险 / 关键数字 / 客户承诺 / 分工指派 / 决定
    public var title: String
    public var why: String
    public var text: String        // 原文（照抄会后转录；换人说话时前面带「名字：」）
    public init(at: Double, end: Double, who: String, tag: String, title: String, why: String, text: String) {
        self.at = at; self.end = end; self.who = who; self.tag = tag; self.title = title; self.why = why; self.text = text
    }
}

public enum MeetingQuotes {
    static let logger = Logger(subsystem: "aime.recorder", category: "Quotes")
    public static let tags = ["领导表态", "合规风险", "关键数字", "客户承诺", "分工指派", "决定"]
    public static let schema = "aimeetings-quotes/1"

    static let system = """
    会议已经结束。给你会后转录全文（整段录音重新识别；说话人是按时间对回会中声纹的，可能有出入），每句前面有编号〔n〕。
    挑出值得原文保留的段落——以后可能要原样引用、转述给客户或同事、或回头核对的：
    领导 / 高层的表态和要求、合规 / 法务 / 安全 / 红线和风险、关键数字（金额、数量、卡数、比例、日期、指标）、对客户或伙伴的承诺、明确的分工指派、重要决定。
    每段给连续的编号区间 from–to：把一个完整的意思包进来（前因后果都要，宁可多两句，不要截半句），通常是同一个人连续说的话，最多 20 句。
    只输出 JSON：{"quotes":[{"from":12,"to":18,"tag":"合规风险","title":"小标题（≤16 字，写清是什么事）","why":"为什么值得留（≤30 字）"}]}
    tag 只能从「领导表态、合规风险、关键数字、客户承诺、分工指派、决定」里选一个。按时间排，区间不要重叠；寒暄、技术故障、闲聊不要；没有值得留的就给空数组。
    不要改写、不要复述原文，只给编号。
    """

    /// 全文 → 给模型看的若干窗口（每窗口 ≤ limit 字，带全局编号）。
    static func windows(_ segs: [PostTranscript.Segment], limit: Int = 40000) -> [(lo: Int, hi: Int, text: String)] {
        var out: [(Int, Int, String)] = []
        var lo = 0, buf: [String] = [], size = 0
        for (i, s) in segs.enumerated() {
            let line = "〔\(i)〕\(MeetingNotes.clock(s.at)) \(s.who): \(s.text)"
            if size + line.count > limit, !buf.isEmpty {
                out.append((lo, i - 1, buf.joined(separator: "\n"))); buf = []; size = 0; lo = max(0, i - 3)
                // 窗口之间重叠 3 句，免得一段话被切开
                for j in lo ..< i { let l = "〔\(j)〕\(MeetingNotes.clock(segs[j].at)) \(segs[j].who): \(segs[j].text)"; buf.append(l); size += l.count }
            }
            buf.append(line); size += line.count
        }
        if !buf.isEmpty { out.append((lo, segs.count - 1, buf.joined(separator: "\n"))) }
        return out
    }

    /// 模型的回答 → 原话（程序照抄原文）。越界、重叠、过长的区间修掉 / 扔掉。
    static func parse(_ raw: String, segs: [PostTranscript.Segment], lo: Int, hi: Int) -> [MeetingQuote] {
        guard let a = raw.firstIndex(of: "{"), let b = raw.lastIndex(of: "}"), a < b,
              let j = try? JSONSerialization.jsonObject(with: Data(raw[a ... b].utf8)) as? [String: Any],
              let qs = j["quotes"] as? [[String: Any]] else { return [] }
        var out: [MeetingQuote] = []
        for q in qs {
            guard var f = (q["from"] as? Int) ?? (q["from"] as? Double).map(Int.init),
                  var t = (q["to"] as? Int) ?? (q["to"] as? Double).map(Int.init) ?? Optional(f) else { continue }
            if t < f { swap(&f, &t) }
            f = max(f, lo); t = min(t, hi, f + 24)
            guard f <= t, f < segs.count else { continue }
            out.append(make(segs, f, t, tag: q["tag"] as? String ?? "", title: q["title"] as? String ?? "", why: q["why"] as? String ?? ""))
        }
        return out
    }

    static func make(_ segs: [PostTranscript.Segment], _ f: Int, _ t: Int, tag: String, title: String, why: String) -> MeetingQuote {
        let part = segs[f ... t]
        let multi = Set(part.map(\.who)).count > 1
        var text = "", last = ""
        for s in part {
            if multi, s.who != last { text += (text.isEmpty ? "" : "\n") + s.who + "：" }
            text += s.text
            last = s.who
        }
        let end = t + 1 < segs.count ? segs[t + 1].at : segs[t].at + 15
        // 说话人：这段里说得最多的那个
        var count: [String: Int] = [:]
        for s in part { count[s.who, default: 0] += s.text.count }
        let who = count.max { $0.value < $1.value || ($0.value == $1.value && $0.key > $1.key) }?.key ?? segs[f].who
        return MeetingQuote(at: segs[f].at, end: end, who: who, tag: tags.contains(tag) ? tag : "决定",
                            title: title.trimmingCharacters(in: .whitespacesAndNewlines), why: why.trimmingCharacters(in: .whitespacesAndNewlines), text: text)
    }

    /// 去重叠（后来的和前面的重叠一半以上就扔），按时间排，最多 max 段。
    static func tidy(_ qs: [MeetingQuote], max n: Int = 16) -> [MeetingQuote] {
        var out: [MeetingQuote] = []
        for q in qs.sorted(by: { $0.at < $1.at }) {
            if let p = out.last, q.at < p.end {
                let ov = min(p.end, q.end) - q.at
                if ov >= (q.end - q.at) / 2 { continue }
            }
            out.append(q)
        }
        return Array(out.prefix(n))
    }

    /// 会后转录全文 → 原话摘录（每个窗口一问；失败的窗口跳过）。
    public static func pick(_ segs: [PostTranscript.Segment], background: String, ask: @escaping MeetingCompanion.Ask) async -> [MeetingQuote] {
        guard segs.count >= 5 else { return [] }
        var all: [MeetingQuote] = []
        for w in windows(segs) {
            let user = background + "\n【会后转录全文" + (w.lo > 0 || w.hi < segs.count - 1 ? "（第 \(w.lo)–\(w.hi) 句）" : "") + "】\n" + w.text
            do {
                let raw = try await withTimeout(170) { try await ask(system, user, 2500, "low") }
                all += parse(raw, segs: segs, lo: w.lo, hi: w.hi)
            } catch {
                logger.error("quotes window \(w.lo, privacy: .public) failed: \(error.localizedDescription, privacy: .public)")
            }
        }
        return tidy(all)
    }

    // MARK: 存 / 读

    public static func write(_ qs: [MeetingQuote], stem: String, to dir: URL, model: String = "") {
        let rows = (try? JSONSerialization.jsonObject(with: JSONEncoder().encode(qs))) ?? []
        let obj: [String: Any] = ["schema": schema, "stem": stem, "model": model, "basis": "post_transcript",
                                  "picked_at": ISO8601DateFormatter().string(from: Date()), "quotes": rows]
        if let d = try? JSONSerialization.data(withJSONObject: obj, options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]) {
            try? d.write(to: dir.appendingPathComponent("\(stem)_quotes.json"))
        }
    }

    public static func load(stem: String, dir: URL) -> [MeetingQuote] {
        guard let d = try? Data(contentsOf: dir.appendingPathComponent("\(stem)_quotes.json")),
              let j = (try? JSONSerialization.jsonObject(with: d)) as? [String: Any], let q = j["quotes"],
              let qd = try? JSONSerialization.data(withJSONObject: q) else { return [] }
        return (try? JSONDecoder().decode([MeetingQuote].self, from: qd)) ?? []
    }

    /// `_captions.md` 里的一节。
    public static func section(_ qs: [MeetingQuote]) -> String {
        guard !qs.isEmpty else { return "" }
        var out = ["", "## 原话摘录（\(qs.count) 段，原文照录会后转录，AI 只挑段落）", ""]
        for q in qs {
            out.append("> [!quote] `\(MeetingNotes.clock(q.at))–\(MeetingNotes.clock(q.end))` **\(q.who)** · \(q.tag)" + (q.title.isEmpty ? "" : " · \(q.title)"))
            for l in q.text.components(separatedBy: "\n") { out.append("> " + l) }
            if !q.why.isEmpty { out.append("> — \(q.why)") }
            out.append("")
        }
        return out.joined(separator: "\n")
    }

    /// 把 `_captions.md` 里的「## 原话摘录」换成新的（没有就加在「## 会中总结」之后那一节前 / 末尾）。
    public static func replaceSection(in md: String, with section: String) -> String {
        var lines = md.components(separatedBy: "\n")
        let body = section.trimmingCharacters(in: .newlines).components(separatedBy: "\n")
        if let s = lines.firstIndex(where: { $0.hasPrefix("## 原话摘录") }) {
            let e = lines[(s + 1)...].firstIndex(where: { $0.hasPrefix("## ") }) ?? lines.count
            lines.replaceSubrange(s ..< e, with: section.isEmpty ? [] : body + [""])
            return lines.joined(separator: "\n")
        }
        guard !section.isEmpty else { return md }
        if let s = lines.firstIndex(where: { $0.hasPrefix("## 会中总结") }) {
            let e = lines[(s + 1)...].firstIndex(where: { $0.hasPrefix("## ") }) ?? lines.count
            lines.insert(contentsOf: body + [""], at: e)
        } else if let i = lines.firstIndex(where: { $0.hasPrefix("## 会上问 AI") || $0.hasPrefix("## 问我的") || $0.hasPrefix("## 本场 AI 成本") }) {
            lines.insert(contentsOf: body + [""], at: i)
        } else {
            lines += [""] + body
        }
        return lines.joined(separator: "\n")
    }

    // MARK: 找原话

    public struct Hit: Sendable {
        public var stem: String
        public var title: String
        public var started: Date?
        public var at: Double
        public var end: Double
        public var who: String
        public var text: String           // 命中的原文（命中句 + 后面几句，同一个人连续说的）
        public var before: String         // 前文（一两句）
        public var basis: String          // quote / post_transcript / captions
        public var tag: String
        public var score: Double
    }

    struct Line { var at: Double; var who: String; var text: String }

    static func fold(_ s: String) -> String {
        s.lowercased().folding(options: [.widthInsensitive, .diacriticInsensitive], locale: nil)
            .replacingOccurrences(of: " ", with: "")
    }

    /// 查询拆成词：空格分开；中文不拆（「合规 20K 卡」→ 合规 / 20k / 卡）。
    static func terms(_ q: String) -> [String] {
        q.split(whereSeparator: { $0 == " " || $0 == "　" || $0 == "," || $0 == "，" }).map { fold(String($0)) }.filter { !$0.isEmpty }
    }

    /// 一场录音的原文：有会后转录用它，没有用 `_captions.md` 的正文。
    static func lines(stem: String, dir: URL) -> (lines: [Line], basis: String) {
        if let d = try? Data(contentsOf: dir.appendingPathComponent("\(stem)_post_transcript.json")),
           let j = (try? JSONSerialization.jsonObject(with: d)) as? [String: Any], let segs = j["segments"] as? [[String: Any]], !segs.isEmpty {
            return (segs.map { Line(at: $0["at"] as? Double ?? 0, who: $0["who"] as? String ?? "", text: $0["text"] as? String ?? "") }, "post_transcript")
        }
        guard let md = try? String(contentsOf: dir.appendingPathComponent("\(stem)_captions.md"), encoding: .utf8) else { return ([], "") }
        return (Self.captionLines(md).map { Line(at: $0.at, who: $0.who, text: $0.text) }, "captions")
    }

    static func meta(stem: String, dir: URL) -> (title: String, started: Date?) {
        var title = stem, started: Date? = Self.stemDate(stem)
        if let d = try? Data(contentsOf: dir.appendingPathComponent("\(stem)_companion.json")),
           let j = (try? JSONSerialization.jsonObject(with: d)) as? [String: Any], let t = j["title"] as? String, !t.isEmpty { title = t }
        if let d = try? Data(contentsOf: dir.appendingPathComponent("\(stem)_meta.json")),
           let j = (try? JSONSerialization.jsonObject(with: d)) as? [String: Any] {
            if title == stem, let t = j["title"] as? String, !t.isEmpty { title = t }
            if let s = j["startedAt"] as? String, let t = ISO8601DateFormatter().date(from: s) { started = t }
        }
        return (Self.cleanTitle(title == stem ? "" : title, calendar: nil, meta: nil), started)
    }

    static func cleanTitle(_ live: String, calendar: String?, meta: String?) -> String {
        for c in [live, calendar ?? "", meta ?? ""] {
            var t = c.trimmingCharacters(in: .whitespacesAndNewlines)
            if t.contains(" | ") {
                let parts = t.components(separatedBy: " | ").map { $0.trimmingCharacters(in: .whitespaces) }
                t = parts.first { !$0.isEmpty && !["会议加入", "Meeting", "Microsoft"].contains($0) } ?? ""
            }
            t = t.replacingOccurrences(of: #"\s*\((General|常规)\)$"#, with: "", options: .regularExpression)
            if !t.isEmpty, t != "现场录音" { return t }
        }
        return "会议"
    }

    static func stemDate(_ stem: String) -> Date? {
        let f = DateFormatter(); f.locale = Locale(identifier: "en_US_POSIX"); f.dateFormat = "yyyyMMdd_HHmmss"
        return f.date(from: String(stem.prefix(15)))
    }

    static func captionLines(_ md: String) -> [(at: Double, who: String, text: String)] {
        var out: [(at: Double, who: String, text: String)] = []
        var inBody = false
        let head = try! NSRegularExpression(pattern: #"^\*\*(.+?)\*\* `(\d+):(\d\d):(\d\d)`"#)
        for raw in md.components(separatedBy: "\n") {
            let line = raw.trimmingCharacters(in: .whitespaces)
            if line.hasPrefix("# ") { inBody = true; continue }
            guard inBody else { continue }
            if line.hasPrefix("## ") { break }
            if let m = head.firstMatch(in: line, range: NSRange(line.startIndex..., in: line)) {
                let g = { (i: Int) in String(line[Range(m.range(at: i), in: line)!]) }
                let at = (Double(g(2)) ?? 0) * 3600 + (Double(g(3)) ?? 0) * 60 + (Double(g(4)) ?? 0)
                out.append((at, g(1), ""))
            } else if !line.isEmpty, !line.hasPrefix(">"), !line.hasPrefix("!["), !line.hasPrefix("- `"), !out.isEmpty {
                out[out.count - 1].text += (out[out.count - 1].text.isEmpty ? "" : " ") + line
            }
        }
        return out.filter { !$0.text.isEmpty }
    }

    /// 录音目录里所有场次（按开始时间倒序）。
    static func stems(_ dir: URL) -> [String] {
        let names = (try? FileManager.default.contentsOfDirectory(atPath: dir.path)) ?? []
        var set = Set<String>()
        for n in names where n.hasSuffix("_captions.md") || n.hasSuffix("_post_transcript.json") {
            set.insert(PostRefine.stem(of: URL(fileURLWithPath: n)))
        }
        return set.sorted(by: >)
    }

    /// 在所有录音里找原话。每个词都要在一个小窗口（命中句 ± 2 句）里出现；原话摘录里命中的排前面。
    public static func search(_ query: String, recordings dir: URL, since: Date? = nil, limit: Int = 20) -> [Hit] {
        let ts = terms(query)
        guard !ts.isEmpty else { return [] }
        var hits: [Hit] = []
        for stem in stems(dir) {
            let m = meta(stem: stem, dir: dir)
            if let since, let s = m.started, s < since { continue }
            var covered: [(Double, Double)] = []
            for q in load(stem: stem, dir: dir) {
                let f = fold(q.title + q.text + q.tag + q.who)
                guard ts.allSatisfy({ f.contains($0) }) else { continue }
                hits.append(Hit(stem: stem, title: m.title, started: m.started, at: q.at, end: q.end, who: q.who, text: q.text,
                                before: "", basis: "quote", tag: q.tag, score: 2))
                covered.append((q.at, q.end))
            }
            let (ls, basis) = lines(stem: stem, dir: dir)
            guard !ls.isEmpty else { continue }
            let folded = ls.map { fold($0.text) }
            var i = 0
            while i < ls.count {
                let lo = max(0, i - 2), hi = min(ls.count - 1, i + 2)
                let win = folded[lo ... hi].joined()
                guard ts.contains(where: { folded[i].contains($0) }), ts.allSatisfy({ win.contains($0) }) else { i += 1; continue }
                // 命中：从命中句往后收同一个人连续说的（最多 6 句），前文一两句
                var j = i
                while j + 1 < ls.count, j - i < 5, ls[j + 1].who == ls[i].who { j += 1 }
                let at = ls[i].at
                if covered.contains(where: { at >= $0.0 - 5 && at < $0.1 }) { i = j + 1; continue }
                let before = ls[max(0, i - 2) ..< i].map { "\($0.who)：\($0.text)" }.joined(separator: "\n")
                let text = ls[i ... j].map(\.text).joined()
                let end = j + 1 < ls.count ? ls[j + 1].at : ls[j].at + 15
                let hitsIn = Double(ts.filter { folded[i].contains($0) }.count) / Double(ts.count)
                hits.append(Hit(stem: stem, title: m.title, started: m.started, at: ls[i].at, end: end, who: ls[i].who, text: text,
                                before: before, basis: basis, tag: "", score: hitsIn + (basis == "post_transcript" ? 0.1 : 0)))
                i = j + 1
            }
        }
        return Array(hits.sorted { $0.score != $1.score ? $0.score > $1.score : ($0.started ?? .distantPast) > ($1.started ?? .distantPast) }.prefix(limit))
    }

    /// 一条结果 → 给人看 / 复制的文字。
    public static func render(_ h: Hit) -> String {
        let df = DateFormatter(); df.locale = Locale(identifier: "zh_CN"); df.dateFormat = "M月d日 HH:mm"
        let when = h.started.map { df.string(from: $0) } ?? h.stem
        let src = ["quote": "原话摘录", "post_transcript": "会后转录", "captions": "会中字幕"][h.basis] ?? h.basis
        var out = "【\(h.title)】\(when) · `\(MeetingNotes.clock(h.at))–\(MeetingNotes.clock(h.end))` · \(h.who)" + (h.tag.isEmpty ? "" : " · \(h.tag)") + "（\(src)）"
        if !h.before.isEmpty { out += "\n  …" + h.before.replacingOccurrences(of: "\n", with: "\n  ") }
        out += "\n  " + h.text.replacingOccurrences(of: "\n", with: "\n  ")
        return out
    }

    // MARK: 切音频

    public static let clipsDir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Documents/AIMeetings/clips", isDirectory: true)

    /// 把那一段（两路混在一起）切成 m4a，回听核对用。前后各留几秒。
    public static func clip(stem: String, recordings dir: URL, from: Double, to: Double, pad: Double = 3, into out: URL = clipsDir) throws -> URL {
        try FileManager.default.createDirectory(at: out, withIntermediateDirectories: true)
        let srcs = ["_app.flac", "_mic.flac"].map { dir.appendingPathComponent(stem + $0) }.filter { FileManager.default.fileExists(atPath: $0.path) }
        guard let first = srcs.first else { throw PostRefine.Failure.missing("\(stem)_app.flac / _mic.flac") }
        let a = max(0, from - pad), b = to + pad
        let fmt = try AVAudioFile(forReading: first).processingFormat
        let n = AVAudioFrameCount((b - a) * fmt.sampleRate)
        guard let mix = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: n) else { throw PostRefine.Failure.missing("buffer") }
        mix.frameLength = 0
        for src in srcs {
            let f = try AVAudioFile(forReading: src)
            guard f.processingFormat.sampleRate == fmt.sampleRate, f.processingFormat.channelCount == fmt.channelCount else { continue }
            let start = AVAudioFramePosition(a * fmt.sampleRate)
            guard start < f.length else { continue }
            f.framePosition = start
            guard let buf = AVAudioPCMBuffer(pcmFormat: f.processingFormat, frameCapacity: n) else { continue }
            try f.read(into: buf, frameCount: min(n, AVAudioFrameCount(f.length - start)))
            if mix.frameLength < buf.frameLength {
                for c in 0 ..< Int(fmt.channelCount) {
                    let m = mix.floatChannelData![c]
                    for k in Int(mix.frameLength) ..< Int(buf.frameLength) { m[k] = 0 }
                }
                mix.frameLength = buf.frameLength
            }
            for c in 0 ..< Int(fmt.channelCount) {
                let m = mix.floatChannelData![c], s = buf.floatChannelData![c]
                for k in 0 ..< Int(buf.frameLength) { m[k] = max(-1, min(1, m[k] + s[k])) }
            }
        }
        let url = out.appendingPathComponent("\(stem)_\(Int(from)).m4a")
        try? FileManager.default.removeItem(at: url)
        do {
            let w = try AVAudioFile(forWriting: url, settings: [AVFormatIDKey: kAudioFormatMPEG4AAC, AVSampleRateKey: fmt.sampleRate,
                                                                 AVNumberOfChannelsKey: fmt.channelCount, AVEncoderBitRateKey: 64000],
                                    commonFormat: fmt.commonFormat, interleaved: fmt.isInterleaved)
            try w.write(from: mix)
        }
        return url
    }
}
