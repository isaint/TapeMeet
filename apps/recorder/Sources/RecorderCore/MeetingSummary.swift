import Foundation

/// 2.56 公开版：会议总结存成本机录音文件夹里的一份 markdown（`<stem>_summary.md`），不写 Obsidian。
///
/// 内容：基本信息 → 一图流（`<stem>_overview.png`，有就放）→ 谁说了多少 → AI 总结 / 待办 / 章节 / 原话 / 笔记 / 问答（会后整理那一段）
/// → 全文（会后转写，说话人1、说话人2…；会后转写没做成就用实时字幕）。
public enum MeetingSummary {
    public static func fileName(_ stem: String) -> String { "\(stem)_summary.md" }

    /// 会后转写的句子当成字幕算「谁说了多少」（我 = 麦克风那一路）。
    public static func captions(_ post: [PostTranscript.Segment]) -> [Caption] {
        post.map { Caption(source: $0.me ? .me : .remote, text: $0.text, isFinal: true, seconds: $0.at, speaker: $0.me ? nil : $0.who) }
    }

    public static func markdown(title: String, app: String, started: Date, stem: String, body: String,
                                post: [PostTranscript.Segment]?, live: [Caption], overview: Bool, me: String = "我") -> String {
        let day = fmt("yyyy-MM-dd", started), time = fmt("HH:mm", started)
        let lines = post.map(captions) ?? live
        let share = SpeakerShare.make(lines, me: me)
        var out = ["---", "title: \(q(title))", "date: \(day)", "start: \(q(time))", "app: \(q(app))", "recording: \(q(stem))",
                   "transcript: \(post == nil ? "live-captions" : "post-transcript")", "generated_by: TapeMeet", "---", "",
                   "# \(title)", "", "\(day) \(time) · \(app)", ""]
        if overview { out += ["![一图流](\(stem)_overview.png)", ""] }
        if share.entries.count > 1 {
            out += ["## 谁说了多少", ""]
            for e in share.entries { out.append("- \(e.name)：\(Int((e.share * 100).rounded()))%（\(e.lines) 句）") }
            out.append("")
        }
        let b = body.trimmingCharacters(in: .whitespacesAndNewlines)
        if !b.isEmpty { out += [b, ""] }
        out += [post == nil ? "## 全文（实时字幕，未经校对）" : "## 全文（会后转写，说话人由模型自动区分）", ""]
        var last: String?
        for c in lines {
            let who = c.isMe ? me : (c.speaker ?? c.source.rawValue)
            if who != last { out += ["", "**\(who)** `\(clock(c.seconds))`  "] }
            out.append(c.text)
            last = who
        }
        return out.joined(separator: "\n") + "\n"
    }

    @discardableResult
    public static func write(title: String, app: String, started: Date, stem: String, dir: URL, body: String,
                             post: [PostTranscript.Segment]?, live: [Caption]) -> URL? {
        guard !(post ?? []).isEmpty || !live.isEmpty || !body.isEmpty else { return nil }
        let overview = FileManager.default.fileExists(atPath: dir.appendingPathComponent("\(stem)_overview.png").path)
        let md = markdown(title: title, app: app, started: started, stem: stem, body: body,
                          post: (post ?? []).isEmpty ? nil : post, live: live, overview: overview)
        let url = dir.appendingPathComponent(fileName(stem))
        do { try md.write(to: url, atomically: true, encoding: .utf8); return url } catch { return nil }
    }

    /// 已存的 `<stem>_post_transcript.json` 读回句子（补跑后重出总结用）。
    public static func loadPost(stem: String, dir: URL) -> [PostTranscript.Segment]? {
        guard let d = try? Data(contentsOf: dir.appendingPathComponent("\(stem)_post_transcript.json")),
              let obj = (try? JSONSerialization.jsonObject(with: d)) as? [String: Any],
              let rows = obj["segments"] as? [[String: Any]] else { return nil }
        let segs = rows.compactMap { r -> PostTranscript.Segment? in
            guard let t = r["text"] as? String else { return nil }
            return PostTranscript.Segment(at: (r["at"] as? NSNumber)?.doubleValue ?? 0, me: r["me"] as? Bool ?? false, who: r["who"] as? String ?? "对方", text: t)
        }
        return segs.isEmpty ? nil : segs
    }

    /// 将会中 `MeetingState` 整理成 Markdown 正文（供面板 / 一图流「一键复制 Markdown」复用）。
    public static func recapBody(state: MeetingState, mentions: [Mention] = []) -> String {
        var out: [String] = []
        if !state.topic.isEmpty { out += ["## 当前议题", "", state.topic, ""] }
        if !state.decided.isEmpty {
            out += ["## 已定", ""]
            out += state.decided.map { "- \($0)" }
            out.append("")
        }
        if !state.open.isEmpty {
            out += ["## 未定", ""]
            out += state.open.map { "- \($0)" }
            out.append("")
        }
        if !state.todos.isEmpty {
            out += ["## 待办", ""]
            for t in state.todos {
                let owner = t.who.isEmpty ? "" : "（\(t.who)）"
                let due = t.due.isEmpty ? "" : "，截止：\(t.due)"
                out.append("- [ ] \(t.what)\(owner)\(due)")
            }
            out.append("")
        }
        if !state.chapters.isEmpty {
            out += ["## 章节", ""]
            for ch in state.chapters {
                out.append("### \(ch.at.isEmpty ? "" : "`\(ch.at)` ")\(ch.title)")
                if !ch.summary.isEmpty { out.append(ch.summary) }
                out.append("")
            }
        } else if !state.points.isEmpty {
            out += ["## 要点", ""]
            out += state.points.map { "- \($0.at.isEmpty ? "" : "`\($0.at)` ")\($0.text)" }
            out.append("")
        }
        if let review = state.review {
            out += review.markdown(heading: "## ")
        }
        let shown = mentions.filter(\.shown)
        if !shown.isEmpty {
            out += ["## 问我的", ""]
            for m in shown {
                out.append("- \(m.answered ? "✅" : "❓") \(m.who) `\(clock(m.at))` \(m.verb)：\(m.ask)")
            }
            out.append("")
        }
        return out.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// 导出标准 SubRip (`.srt`) 字幕，对齐 Windows / Python `srt_from_segments` 的 `Speaker: text` 规范。
    public static func srt(post: [PostTranscript.Segment]?, live: [Caption], me: String = "我") -> String {
        let cues = timedCues(post: post, live: live, me: me)
        guard !cues.isEmpty else { return "" }
        return cues.enumerated().map { idx, cue in
            let body = cue.who.isEmpty ? cue.text : "\(cue.who): \(cue.text)"
            return "\(idx + 1)\n\(subtitleTimestamp(cue.start, sep: ",")) --> \(subtitleTimestamp(cue.end, sep: ","))\n\(body)"
        }.joined(separator: "\n\n") + "\n"
    }

    /// 导出标准 WebVTT (`.vtt`) 字幕（带 `<v Speaker>` 说话人标签，兼容浏览器 / Notion / 剪映 / Premiere）。
    public static func vtt(post: [PostTranscript.Segment]?, live: [Caption], me: String = "我") -> String {
        let cues = timedCues(post: post, live: live, me: me)
        guard !cues.isEmpty else { return "WEBVTT\n" }
        let blocks = cues.map { cue -> String in
            let safeText = escapeVTT(cue.text)
            let body = cue.who.isEmpty ? safeText : "<v \(escapeVTT(cue.who))>\(safeText)"
            return "\(subtitleTimestamp(cue.start, sep: ".")) --> \(subtitleTimestamp(cue.end, sep: "."))\n\(body)"
        }
        return "WEBVTT\n\n" + blocks.joined(separator: "\n\n") + "\n"
    }

    private struct TimedCue { let start: Double; let end: Double; let who: String; let text: String }

    private static func timedCues(post: [PostTranscript.Segment]?, live: [Caption], me: String) -> [TimedCue] {
        let lines = (post.map(captions) ?? live).filter { !$0.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
        guard !lines.isEmpty else { return [] }
        var out: [TimedCue] = []
        out.reserveCapacity(lines.count)
        for i in lines.indices {
            let c = lines[i]
            let start = max(0, c.seconds)
            let nextStart = i + 1 < lines.count ? max(start, lines[i + 1].seconds) : nil
            let est = min(8.0, max(1.5, Double(c.text.count) * 0.16))
            var end = start + est
            if let ns = nextStart, ns > start + 0.25 {
                end = min(end, ns)
            }
            if end <= start { end = start + 1.5 }
            let who = c.isMe ? me : (c.speaker ?? c.source.rawValue)
            let clean = c.text.replacingOccurrences(of: "\r\n", with: "\n")
                .replacingOccurrences(of: "\r", with: "\n")
                .split(separator: "\n", omittingEmptySubsequences: true)
                .map { $0.trimmingCharacters(in: .whitespaces) }
                .filter { !$0.isEmpty }
                .joined(separator: "\n")
            guard !clean.isEmpty else { continue }
            out.append(TimedCue(start: start, end: end, who: who, text: clean))
        }
        return out
    }

    static func subtitleTimestamp(_ seconds: Double, sep: String) -> String {
        let ms = max(0, Int((seconds * 1000).rounded()))
        let h = ms / 3_600_000
        let m = (ms % 3_600_000) / 60_000
        let s = (ms % 60_000) / 1000
        let frac = ms % 1000
        return String(format: "%02d:%02d:%02d%@%03d", h, m, s, sep, frac)
    }

    private static func escapeVTT(_ text: String) -> String {
        text.replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
            .replacingOccurrences(of: "-->", with: "--&gt;")
    }

    static func clock(_ s: Double) -> String {
        let t = Int(s)
        return String(format: "%02d:%02d:%02d", t / 3600, t % 3600 / 60, t % 60)
    }

    static func q(_ s: String) -> String {
        "\"" + s.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: "\"", with: "\\\"").replacingOccurrences(of: "\n", with: " ") + "\""
    }

    static func fmt(_ f: String, _ d: Date) -> String {
        let x = DateFormatter(); x.locale = Locale(identifier: "zh_CN"); x.dateFormat = f
        return x.string(from: d)
    }
}
