import Foundation

/// 把实时字幕整理成一份记录：录音结束时写本机 `<stem>_captions.md`，并在 Obsidian 的
/// `10 Inbox/01 AIMeetings/02 实时记录/` 只新建一篇（同名已存在就不写，绝不覆盖）。
/// 会议中不写 OneDrive，避免同步抖动。
public final class CaptionLog: @unchecked Sendable {
    private let lock = NSLock()
    private var lines: [Caption] = []
    /// 2.10：定稿句子的译文（按原句文本对上）。
    private var translated: [String: String] = [:]

    /// 2.13：记录末尾附加的一节（会上「问我的」）。
    private var appendix = ""
    /// 2.19：共享屏幕的页（按时间插进字幕），和截图所在目录（<stem>_screen/）。
    private var screen: [ScreenPage] = []
    private var screenDir: URL?
    private var gaps: [ScreenGap] = []

    public init() {}

    public func setScreen(_ pages: [ScreenPage], dir: URL?) { lock.lock(); screen = pages; screenDir = dir; lock.unlock() }

    /// 2.20.2：没看到屏幕的时间段。
    public func setScreenGaps(_ g: [ScreenGap]) { lock.lock(); gaps = g; lock.unlock() }

    public func setAppendix(_ s: String) { lock.lock(); appendix = s; lock.unlock() }
    public var appendixText: String { lock.lock(); defer { lock.unlock() }; return appendix }

    /// 2.23：会上一键标记，按时间插进字幕，末尾再列一遍。
    private var marks: [MeetingMark] = []
    public func setMarks(_ m: [MeetingMark]) { lock.lock(); marks = m.sorted { $0.at < $1.at }; lock.unlock() }

    /// 2.21：会中声纹认出来的人（名字，confirmed / probable），写进 frontmatter，给会后导入核对。
    private var voices: [(String, String)] = []

    /// 2.21：录完按最终的声纹结果把每句的说话人重标一遍。
    public func relabel(_ f: ([Caption]) -> [Caption], speakers: [(String, String)]) {
        lock.lock(); lines = f(lines); voices = speakers; lock.unlock()
    }

    /// 2.28：我的显示名（算「谁在说」时麦克风那一路记在我名下）。
    private var meName = ""
    public func setMe(_ name: String) { lock.lock(); meName = name; lock.unlock() }

    /// 2.28：谁说了多少（按定稿字幕）。
    public var speakerShare: SpeakerShare {
        lock.lock(); let ls = lines.sorted { $0.seconds < $1.seconds }; let me = meName; lock.unlock()
        return SpeakerShare.make(ls, me: me)
    }

    /// 自检 / 测试用：定稿句子的说话人。
    public var speakers: [String?] { lock.lock(); defer { lock.unlock() }; return lines.map(\.speaker) }

    /// 2.29：到目前为止的定稿句子（按时间），给「像不像会议」看来回说话。
    public var finals: [Caption] { lock.lock(); defer { lock.unlock() }; return lines.sorted { $0.seconds < $1.seconds } }

    public func add(_ c: Caption) {
        guard c.isFinal else { return }
        lock.lock(); lines.append(c); lock.unlock()
    }

    public func addTranslation(of text: String, _ translation: String) {
        lock.lock(); translated[text.trimmingCharacters(in: .whitespacesAndNewlines)] = translation; lock.unlock()
    }

    public var count: Int { lock.lock(); defer { lock.unlock() }; return lines.count }
    /// 2.23：最近定稿的一句（打标记时记下上下文）。
    public var lastFinal: Caption? { lock.lock(); defer { lock.unlock() }; return lines.max { $0.seconds < $1.seconds } }
    public var translationCount: Int { lock.lock(); defer { lock.unlock() }; return translated.count }
    /// 自检用：定稿句子和译文。
    public var snapshot: [(String, String?)] {
        lock.lock(); defer { lock.unlock() }
        return lines.map { ($0.text, translated[$0.text.trimmingCharacters(in: .whitespacesAndNewlines)]) }
    }

    /// images：页 id → 这页截图的嵌入写法（本机副本用相对路径，Obsidian 里用附件路径）；没有的页不放图。
    public func markdown(title: String, app: String, started: Date, stem: String, images: [Int: String] = [:]) -> String {
        lock.lock(); let ls = lines.sorted { $0.seconds < $1.seconds }; let tr = translated; let tail = appendix; let vs = voices; let meName = self.meName
        var pages = screen.filter { !$0.isEmpty && !$0.brief }.sorted { $0.at < $1.at }
        var holes = gaps.sorted { $0.at < $1.at }; let allMarks = marks; lock.unlock()
        var mk = allMarks.filter { $0.afterCaption != nil }.sorted { $0.afterCaption! < $1.afterCaption! }
        let day = CaptionLog.fmt("yyyy-MM-dd", started), time = CaptionLog.fmt("HH:mm", started)
        // 2.50：库规范 v8（page-standard material_kind）：字幕页是资料页 kind: material + material_kind: live-captions，挂 02 实时记录主页
        var out = ["---", "type: note", "kind: material", "material_kind: live-captions", "title: \(CaptionLog.q(title))", "date: \(day)",
                   "start: \(CaptionLog.q(time))", "location: \(CaptionLog.q(app))", "source: TapeMeet",
                   "recording: \(CaptionLog.q(stem))", "human_status: machine_draft"]
        if !allMarks.isEmpty { out.append("marks: \(allMarks.count)") }
        if !vs.isEmpty {
            // 会中声纹的建议（待核对，不是定论）：确认 = 3 段都指向同一人；可能 = 名字后面带「?」
            out.append("live_speakers:")
            for (n, tier) in vs { out.append("  - name: \(CaptionLog.q(n))"); out.append("    tier: \(tier)") }
            out.append("live_speakers_status: 待核对")
        }
        // 2.28：谁说了多少（只在分出了不止一个人时写，给会后导入 / Obsidian 一图流）
        let share = SpeakerShare.make(ls, me: meName)
        if share.entries.count > 1 { out += share.frontmatter() }
        // generated_by：库里 garden 按它认出这是 Lite 写的机器页（存量 11-19 已由 Cloud PC 补齐），放在 note 后、--- 前
        out += Personal.isPublic ? ["note: 本机实时字幕（未经校对）；会议总结见 \(stem)_summary.md", "generated_by: TapeMeet", "---", ""]
            : ["note: 本机实时字幕（未经校对）；说话人是会中声纹的建议，待核对；正式转录与纪要由 meeting.aimeetings-import 生成",
                "generated_by: \(CaptionLog.generatedBy)", "---", ""]
        out += [
                "# \(title) · 实时字幕", ""]
        var last: String?
        for c in ls {
            while true {
                let p = pages.first.flatMap { $0.at <= c.seconds ? $0 : nil }, g = holes.first.flatMap { $0.at <= c.seconds ? $0 : nil }
                if let g, p.map({ g.at <= $0.at }) ?? true { out.append(ScreenNotes.gap(g)); holes.removeFirst(); last = nil }
                else if let p { out.append(ScreenNotes.block(p, image: images[p.id])); pages.removeFirst(); last = nil }
                else { break }
            }
            // 标记挂在它之前最后一句的后面：遇到比标记晚的句子，先把标记放下
            while let m = mk.first, m.afterCaption! < c.seconds { out.append(MeetingMarks.inline(m)); mk.removeFirst(); last = nil }
            let t = Int(c.seconds)
            let stamp = String(format: "%02d:%02d:%02d", t / 3600, t % 3600 / 60, t % 60)
            let who = c.speaker ?? c.source.rawValue
            if who != last { out.append(""); out.append("**\(who)** `\(stamp)`  ") }
            out.append(c.text)
            if let t = tr[c.text.trimmingCharacters(in: .whitespacesAndNewlines)] { out.append("> \(t)") }
            last = who
        }
        for p in pages { out.append(ScreenNotes.block(p, image: images[p.id])) }
        for g in holes { out.append(ScreenNotes.gap(g)) }
        for m in mk + allMarks.filter({ $0.afterCaption == nil }) { out.append(MeetingMarks.inline(m)) }
        if !allMarks.isEmpty { out.append(MeetingMarks.section(allMarks)) }
        lock.lock(); let all = screen; lock.unlock()
        let idx = ScreenNotes.index(all)
        if !idx.isEmpty { out.append(idx) }
        if !tail.isEmpty { out.append(tail) }
        return out.joined(separator: "\n") + "\n"
    }

    /// 写本机 `<stem>_captions.md`（公开版只写本机录音目录，不写 Obsidian）。
    @discardableResult
    public func save(title: String, app: String, started: Date, stem: String, recordings: URL, vault: URL? = nil,
                     vaultImages: Bool = false) -> String? {
        lock.lock(); let pages = screen.filter { !$0.isEmpty && !$0.brief && !$0.revisit && !$0.file.isEmpty }; let sdir = screenDir; lock.unlock()
        guard count > 0 || !pages.isEmpty else { return nil }
        var local: [Int: String] = [:]
        if let sdir { for p in pages { local[p.id] = "![第 \(p.no) 页](\(sdir.lastPathComponent)/\(p.file))" } }
        let md = markdown(title: title, app: app, started: started, stem: stem, images: local)
        try? md.write(to: recordings.appendingPathComponent("\(stem)_captions.md"), atomically: true, encoding: .utf8)
        return nil
    }

    public static let generatedBy = "TapeMeet"

    static func fmt(_ f: String, _ d: Date) -> String {
        let x = DateFormatter(); x.locale = Locale(identifier: "en_US_POSIX"); x.dateFormat = f; return x.string(from: d)
    }

    static func q(_ s: String) -> String {
        "\"" + s.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: "\"", with: "\\\"") + "\""
    }

    static func safe(_ s: String) -> String {
        let bad = CharacterSet(charactersIn: "\\/:*?\"<>|#^[]\r\n")
        let t = s.components(separatedBy: bad).joined(separator: " ")
            .replacingOccurrences(of: " +", with: " ", options: .regularExpression)
            .trimmingCharacters(in: .whitespaces)
        return t.isEmpty ? "会议" : String(t.prefix(50))
    }
}
