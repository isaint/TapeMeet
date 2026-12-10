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
