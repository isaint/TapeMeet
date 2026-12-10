import Foundation

/// 2.43.1：给已经录完的会补跑「会后快速转录 → 重出最后的状态」（2.43 之前录的、或当时没网关 Key 的）。
/// 只动本机录音目录：先把会中那版留成 `<stem>_companion_live.json` / `<stem>_overview_live.png`，再写新的；
/// `_captions.md` 里只换「会中总结」那一节。Vault 里的实时记录不动（那边绝不覆盖）。
public enum PostRefine {
    public struct Recording {
        public var dir: URL
        public var stem: String
        public var title: String
        public var started: Date
        public var state: MeetingState
        public var captions: [Caption]
        public var pages: [ScreenPage]
        public var companion: [String: Any]
        public var app: URL { dir.appendingPathComponent("\(stem)_app.flac") }
        public var mic: URL { dir.appendingPathComponent("\(stem)_mic.flac") }
    }

    public enum Failure: Error, CustomStringConvertible {
        case missing(String), transcribe, refine
        public var description: String {
            switch self {
            case .missing(let f): return "缺少 \(f)"
            case .transcribe: return "会后转录没拿到（网关失败过半）"
            case .refine: return "总结模型没给出新状态"
            }
        }
    }

    /// 任意一个录音文件（或 stem）→ stem。
    public static func stem(of url: URL) -> String {
        var n = url.deletingPathExtension().lastPathComponent
        for suf in ["_app", "_mic", "_mix", "_meta", "_captions", "_companion", "_overview", "_post_transcript", "_notes", "_screen"] where n.hasSuffix(suf) {
            n.removeLast(suf.count)
            break
        }
        return n
    }

    public static func load(dir: URL, stem: String) throws -> Recording {
        let fm = FileManager.default
        let cj = dir.appendingPathComponent("\(stem)_companion.json")
        guard let d = try? Data(contentsOf: cj), let comp = (try? JSONSerialization.jsonObject(with: d)) as? [String: Any] else {
            throw Failure.missing("\(stem)_companion.json")
        }
        guard fm.fileExists(atPath: dir.appendingPathComponent("\(stem)_app.flac").path)
            || fm.fileExists(atPath: dir.appendingPathComponent("\(stem)_mic.flac").path) else { throw Failure.missing("\(stem)_app.flac / _mic.flac") }
        var state = MeetingState()
        if let st = comp["state"], let sd = try? JSONSerialization.data(withJSONObject: st),
           let s = try? JSONDecoder().decode(MeetingState.self, from: sd) { state = s }
        var started = Date()
        if let md = try? Data(contentsOf: dir.appendingPathComponent("\(stem)_meta.json")),
           let meta = (try? JSONSerialization.jsonObject(with: md)) as? [String: Any],
           let s = meta["startedAt"] as? String, let t = ISO8601DateFormatter().date(from: s) { started = t }
        let md = (try? String(contentsOf: dir.appendingPathComponent("\(stem)_captions.md"), encoding: .utf8)) ?? ""
        var pages: [ScreenPage] = []
        if let pd = try? Data(contentsOf: dir.appendingPathComponent("\(stem)_screen/pages.json")),
           let pj = (try? JSONSerialization.jsonObject(with: pd)) as? [String: Any], let arr = pj["pages"],
           let ad = try? JSONSerialization.data(withJSONObject: arr) {
            pages = (try? JSONDecoder().decode([ScreenPage].self, from: ad)) ?? []
        }
        let title = (comp["title"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? stem
        return Recording(dir: dir, stem: stem, title: title, started: started, state: state,
                         captions: captions(md, me: comp["me"] as? String ?? ""), pages: pages, companion: comp)
    }

    /// `_captions.md` 正文 → 定稿字幕（说话人是会后重标过的名字；「我」/ 我的名字算麦克风那一路）。
    /// 只认 `**名字** \`hh:mm:ss\`` 开头的块，块里的每行原文都用这个时间；译文（`> `）、屏幕 callout、各节都跳过。
    public static func liveCaptions(_ md: String, me: String, names: [String] = []) -> [Caption] { captions(md, me: me, names: names) }

    static func captions(_ md: String, me: String, names: [String] = []) -> [Caption] {
        var out: [Caption] = []
        var cur: (who: String, at: Double)?
        var inBody = false
        for raw in md.components(separatedBy: "\n") {
            let line = raw.trimmingCharacters(in: .whitespaces)
            if line.hasPrefix("# ") { inBody = true; continue }
            guard inBody else { continue }
            if line.hasPrefix("## ") { break }
            if line.hasPrefix("**"), let close = line.range(of: "** `"), let end = line.range(of: "`", range: close.upperBound ..< line.endIndex) {
                let who = String(line[line.index(line.startIndex, offsetBy: 2) ..< close.lowerBound])
                let p = line[close.upperBound ..< end.lowerBound].split(separator: ":").compactMap { Double($0) }
                cur = p.count == 3 ? (who, p[0] * 3600 + p[1] * 60 + p[2]) : nil
                continue
            }
            guard let c = cur, !line.isEmpty, !line.hasPrefix(">"), !line.hasPrefix("![") else {
                if line.hasPrefix(">") && line.contains("[!") { cur = nil }
                continue
            }
            let mine = c.who == "我" || (!me.isEmpty && c.who == me) || names.contains(c.who)
            out.append(Caption(source: mine ? .me : .remote, text: line, isFinal: true, seconds: c.at, speaker: mine ? nil : c.who))
        }
        return out
    }

    /// 把 `_captions.md` 里的「## 会中总结…」那一节换成新的（没有就加在「## 会上问 AI」/ 成本表之前，再没有就加在末尾）。
    static func replaceSummary(in md: String, with section: String) -> String {
        var lines = md.components(separatedBy: "\n")
        let body = section.trimmingCharacters(in: .newlines).components(separatedBy: "\n")
        if let s = lines.firstIndex(where: { $0.hasPrefix("## 会中总结") }) {
            let e = lines[(s + 1)...].firstIndex(where: { $0.hasPrefix("## ") }) ?? lines.count
            lines.replaceSubrange(s ..< e, with: body + [""])
        } else if let i = lines.firstIndex(where: { $0.hasPrefix("## 会上问 AI") || $0.hasPrefix("## 问我的") || $0.hasPrefix("## 本场 AI 成本") }) {
            lines.insert(contentsOf: body + [""], at: i)
        } else {
            lines += [""] + body
        }
        return lines.joined(separator: "\n")
    }

    public struct Outcome: Sendable {
        public var state: MeetingState
        public var title: String
        public var started: Date
        public var segments: Int
        public var audioSeconds: Double
        public var usd: Double
        public var share: SpeakerShare
        public var quotes: [MeetingQuote] = []
    }

    /// 补跑一场：转录 → 重出状态 → 写回本机文件（旧的留 `_live` 副本）。一图流 PNG 由调用方（App，有 SwiftUI）画。
    public static func run(dir: URL, stem: String, transcribe: @escaping PostTranscript.Transcribe,
                           companion make: (Recording) -> MeetingCompanion) async throws -> Outcome {
        var rec = try load(dir: dir, stem: stem)
        let comp = make(rec)
        // 会中字幕里我可能是旧显示名（柳…）或规范名，都算麦克风那一路
        if let md = try? String(contentsOf: dir.appendingPathComponent("\(stem)_captions.md"), encoding: .utf8) {
            rec.captions = captions(md, me: rec.companion["me"] as? String ?? "", names: comp.names)
        }
        let canon = comp.names.first ?? "我"
        guard let r = await PostTranscript.run(app: rec.app, mic: rec.mic, live: rec.captions, me: canon, transcribe: transcribe,
                                                    echoCancel: PostTranscript.echoCancelOn) else { throw Failure.transcribe }
        PostTranscript.write(r, stem: stem, to: dir)
        await comp.restore(state: rec.state.canonicalNames(comp.names))
        await comp.setScreen(rec.pages)
        // 2.44.1：总结重做失败不再整场作废——留会中版状态，原话摘录照样出
        let refined = await comp.refine(post: r.segments)
        guard let st = refined ?? (rec.state.chapters.isEmpty ? nil : rec.state.canonicalNames(comp.names)) else { throw Failure.refine }
        // 2.44：原话摘录（原文照抄会后转录）
        let quotes = await comp.pickQuotes(post: r.segments)
        MeetingQuotes.write(quotes, stem: stem, to: dir, model: comp.recapModel)
        let fm = FileManager.default
        let cj = dir.appendingPathComponent("\(stem)_companion.json"), live = dir.appendingPathComponent("\(stem)_companion_live.json")
        if !fm.fileExists(atPath: live.path) { try? fm.copyItem(at: cj, to: live) }
        var ex = rec.companion
        if let sd = try? JSONEncoder().encode(st), let so = try? JSONSerialization.jsonObject(with: sd) { ex["state"] = so }
        ex["state_basis"] = refined == nil ? "live" : "post_transcript"
        ex["quotes"] = (try? JSONSerialization.jsonObject(with: JSONEncoder().encode(quotes))) ?? []
        if !comp.names.isEmpty { ex["me"] = canon }
        let usd = r.models.reduce(0) { $0 + $1.value / 3600 * (CostMeter.audioPerHour[PostTranscript.costEngine($1.key)] ?? 0.54) }
        ex["post_transcript"] = ["model": r.model, "audio_seconds": Int(r.seconds), "segments": r.segments.count,
                                 "usd": (usd * 10000).rounded() / 10000, "refined_at": ISO8601DateFormatter().string(from: Date())]
        if let d = try? JSONSerialization.data(withJSONObject: ex, options: [.prettyPrinted, .sortedKeys]) { try? d.write(to: cj) }
        let cm = dir.appendingPathComponent("\(stem)_captions.md")
        if let md = try? String(contentsOf: cm, encoding: .utf8) {
            let md2 = replaceSummary(in: md, with: MeetingCompanion.summarySection(st, post: refined != nil))
            try? MeetingQuotes.replaceSection(in: md2, with: MeetingQuotes.section(quotes)).write(to: cm, atomically: true, encoding: .utf8)
        }
        let me = comp.names.isEmpty ? rec.companion["me"] as? String ?? "" : canon
        return Outcome(state: st, title: rec.title, started: rec.started, segments: r.segments.count, audioSeconds: r.seconds,
                       usd: usd, share: SpeakerShare.make(rec.captions, me: me), quotes: quotes)
    }
}
