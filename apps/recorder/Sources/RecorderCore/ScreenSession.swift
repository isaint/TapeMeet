import CoreGraphics
import Foundation
import os.log

private let logger = Logger(subsystem: RecorderLog.subsystem, category: "Screen")

/// 2.19：一场会的共享屏幕：收帧 → 分页 → OCR → 存图 → 交给看图模型理解。
/// 截图存 `<录音目录>/<stem>_screen/pNN.jpg`，每有变化就写一次 `pages.json`（2.20，以前只在结束时写）；只听不录（dir = nil）时只在内存里。
/// 模型出错只是这页没有理解（还有截图和 OCR），不影响录音和字幕。
/// 2.20 看到哪讲到哪：每页理解两次——停留 8 秒时先看一次；翻走时带上这页停留期间的全部字幕再总结一次（final）。
public actor ScreenSession {
    /// from…to 秒之间的字幕（to 可以是 .infinity = 到现在）。
    public typealias Context = @Sendable (_ from: Double, _ to: Double) async -> String
    public typealias Changed = @Sendable ([ScreenPage]) -> Void

    public private(set) var pages: [ScreenPage] = []
    private var tracker = PageTracker()
    private var lastImage: CGImage?
    private var lastThumb: ScreenThumb?
    private var thumbs: [Int: ScreenThumb] = [:]         // 页码 → 缩略图（认回到旧页用）
    private var nextID = 1
    private var nextNo = 1
    private var queue: [Job] = []                        // 等理解的页
    private struct Job: Equatable { let id: Int; let final: Bool }
    private var lastAt: Double = 0                       // 最近一帧的时间
    private var calls = 0
    private var region = ContentRegion()                 // 2.20.1：共享内容在窗口里的哪一块
    /// 2.20.1：发给模型的图最长边（按模型，见 ScreenReader.maxSide）。
    public var imageSide = 1600
    /// 2.20.2：没看到共享屏幕的时间段（最小化、隐藏、被完全挡住…）。进 pages.json 和字幕记录。
    public private(set) var gaps: [ScreenGap] = []
    private var blindNow: ScreenBlindReason?
    private var blindClock: Double = 0
    /// 短于这个的不记（切窗口时一闪而过）。
    public var minGap: Double = 5
    private var looking = false
    private var failures = 0
    public nonisolated let dir: URL?
    private let title: String
    private let look: ScreenReader.Look?
    private let context: Context
    private let changed: Changed
    /// 这页至少停留多久才去理解（翻页途中一闪而过的不花钱）。
    public var dwell: Double = 8
    public var maxCalls = 400
    /// 先看一次时带上这页出现前多少秒的字幕（讲者常常先说「下一页我们看…」再翻）。
    public var lead: Double = 60

    public init(dir: URL?, title: String, look: ScreenReader.Look?, dwell: Double = 8, imageSide: Int = 1600,
                context: @escaping Context, changed: @escaping Changed) {
        self.dwell = dwell
        self.imageSide = imageSide
        self.dir = dir
        self.title = title
        self.look = look
        self.context = context
        self.changed = changed
        if let dir { try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true) }
    }

    /// 一帧（约每秒一次）。at = 距会议开始的秒数。
    public func frame(_ image: CGImage, at: Double) {
        guard blindNow == nil else { return }             // 挡住时 Chromium 送来的是旧画面
        guard let t = ScreenThumb(image: image) else { return }
        lastAt = max(lastAt, at)
        lastImage = image
        lastThumb = t
        decide(tracker.feed(t, at: at), thumb: t, image: image, at: at)
    }

    /// 画面没变（ScreenCaptureKit 报 idle）：按上一帧再算一次，静止的时间才会累计。
    public func idle(at: Double) {
        guard blindNow == nil else { return }
        guard let t = lastThumb, let img = lastImage else { return }
        lastAt = max(lastAt, at)
        decide(tracker.feed(t, at: at), thumb: t, image: img, at: at)
    }

    /// 2.20.2：开始看不到（reason 变了就另起一段）。
    /// 看不到期间每秒都可以调（记下最后的时间，结束时用来收尾）。
    public func blind(_ reason: ScreenBlindReason, at: Double) {
        blindClock = max(blindClock, at)
        guard blindNow != reason else { return }
        if blindNow != nil { closeGap(at: at) }
        blindNow = reason
        gaps.append(ScreenGap(at: at, reason: reason))
    }

    /// 2.20.2：又看得到了。
    public func seen(at: Double) {
        guard blindNow != nil else { return }
        blindNow = nil
        closeGap(at: at)
    }

    /// 字幕里真正说出来的字数（去掉时间戳、说话人前缀和空白）。
    static func spoken(_ caps: String) -> Int {
        caps.split(separator: "\n").reduce(0) { n, line in
            var l = Substring(line)
            if l.hasPrefix("〔"), let r = l.firstIndex(of: "〕") { l = l[l.index(after: r)...] }
            if let c = l.firstIndex(where: { $0 == ":" || $0 == "：" }), l.distance(from: l.startIndex, to: c) <= 12 { l = l[l.index(after: c)...] }
            return n + l.filter { !$0.isWhitespace }.count
        }
    }

    private func closeGap(at: Double) {
        guard let i = gaps.indices.last, gaps[i].end == nil else { return }
        gaps[i].end = max(at, gaps[i].at)
        if (gaps[i].duration ?? 0) < minGap { gaps.removeLast() } else { persist() }
    }

    private func decide(_ d: PageTracker.Decision?, thumb t: ScreenThumb, image: CGImage, at: Double) {
        guard let d else { return }
        let text = ScreenReader.ocr(image)
        if let c = current(), Self.samePage(c.ocr, text, pixels: ScreenThumb.diff(thumbs[c.no] ?? t, t), recheck: d == .recheck) {
            tracker.commit(t, at: at)            // 只是光标、高亮、时钟、视频头像变了
            return
        }
        let current = current()
        // 回到之前的某一页：文字几乎一样、画面也接近。
        let back = pages.last { p in
            !p.revisit && p.no != current?.no
                && (ScreenReader.similarity(p.ocr, text) >= 0.85 || ScreenReader.sameLines(p.ocr, text))
                && ScreenThumb.diff(thumbs[p.no] ?? t, t) < 0.1 && !(p.ocr.isEmpty && text.isEmpty)
        }
        if let old = tracker.page { region.pageChanged(from: old, to: t, ignore: tracker.ignore) }
        tracker.commit(t, at: at)
        if let prev = current, let i = pages.lastIndex(of: prev) {
            pages[i].end = at
            if !prev.understood, !prev.brief, at - prev.at < dwell {
                pages[i].brief = true             // 上一页没停够：不理解了
                queue.removeAll { $0.id == prev.id }
            } else if !pages[i].brief, at - prev.at >= dwell {
                enqueue(prev.id, final: true)     // 翻走了：按它停留期间说的话再总结一次
            }
        }
        if let b = back {
            var p = ScreenPage(id: nextID, no: b.no, at: at, file: "", ocr: text, revisit: true)
            p.kind = b.kind; p.title = b.title; p.summary = b.summary; p.points = b.points
            nextID += 1
            pages.append(p)
            publish()
            return
        }
        let no = nextNo
        nextNo += 1
        var file = ""
        if let dir, let data = ScreenReader.jpeg(image, maxSide: 2048) {
            file = String(format: "p%03d.jpg", no)
            do { try data.write(to: dir.appendingPathComponent(file)) } catch {
                logger.error("page save failed: \(error.localizedDescription, privacy: .public)"); file = ""
            }
        }
        if look != nil {
            // 原分辨率留在内存里（最近 12 页，约 1 MB 一页），裁剪后发给模型才清楚；更早的页用存盘的图。
            sharp[no] = ScreenReader.jpeg(image, maxSide: 3200, quality: 0.85)
            if sharp.count > 12, let old = sharp.keys.min() { sharp[old] = nil }
        }
        let p = ScreenPage(id: nextID, no: no, at: at, file: file, ocr: text)
        nextID += 1
        thumbs[no] = t
        pages.append(p)
        publish()
        logger.info("page \(no) at \(Int(at))s ocr \(text.count) chars")
        guard look != nil else { return }
        let id = p.id, wait = dwell
        Task { [weak self] in
            try? await Task.sleep(nanoseconds: UInt64(wait * 1e9))
            await self?.enqueue(id, final: false)
        }
    }

    /// 告诉界面，并把 pages.json 写到本机（中途崩了也有记录）。
    private func publish() {
        changed(pages)
        persist()
    }

    private func persist() {
        guard let dir, !pages.isEmpty || !gaps.isEmpty else { return }
        let enc = JSONEncoder()
        enc.outputFormatting = [.prettyPrinted, .sortedKeys]
        if let d = try? enc.encode(["schema": AnyEncodable("aimeetings-screen/2"), "title": AnyEncodable(title),
                                    "pages": AnyEncodable(pages), "gaps": AnyEncodable(gaps)]) {
            try? d.write(to: dir.appendingPathComponent("pages.json"), options: .atomic)
        }
    }

    /// 现在显示的那一页（回到旧页时是那条记录）。
    private func current() -> ScreenPage? { pages.last }

    /// 画面变了，但还是同一页吗：文字几乎一样，且画面变化不大或文字够多（够多时文字说了算）。
    /// 2.56.1：整段文字比不够——会议窗口整个截下来，聊天、参会人、时钟、字幕一直在变，同一张 PPT 前后两帧
    /// 整段相似度只有 0.7–0.9，以前一变就当成新的一页（三四页 PPT 记成六十多页）。现在也按行比：
    /// 两边绝大多数行都还在（只差几行），就是同一页。
    static func samePage(_ a: String, _ b: String, pixels: Double, recheck: Bool) -> Bool {
        if ScreenReader.sameLines(a, b) { return true }
        let sim = ScreenReader.similarity(a, b)
        if recheck { return sim >= 0.9 }
        if pixels < 0.08 { return sim >= 0.9 }
        return sim >= 0.95 && min(a.count, b.count) >= 40
    }

    /// final = 翻走后的总结（会替掉还没轮到的初次理解，省一次调用）。
    private func enqueue(_ id: Int, final: Bool) {
        guard look != nil, let p = pages.first(where: { $0.id == id }), !p.brief else { return }
        if final {
            guard !p.final, !queue.contains(Job(id: id, final: true)) else { return }
            queue.removeAll { $0 == Job(id: id, final: false) }
        } else {
            guard !p.understood, !p.revisit, !queue.contains(where: { $0.id == id }) else { return }
        }
        queue.append(Job(id: id, final: final))
        if !looking { Task { await self.drain() } }
    }

    private func drain() async {
        guard !looking else { return }
        looking = true
        defer { looking = false }
        while !queue.isEmpty {
            let job = queue.removeFirst()
            await understand(job.id, final: job.final)
        }
    }

    private func understand(_ id: Int, final: Bool) async {
        guard let look, failures < 6, calls < maxCalls, let i = pages.firstIndex(where: { $0.id == id }) else { return }
        let p = pages[i]
        // 回到旧页：用那一页的截图。
        let src = p.revisit ? pages.first { $0.no == p.no && !$0.revisit } ?? p : p
        let stored: Data?
        if let d = sharp[src.no] { stored = d }
        else if let dir, !src.file.isEmpty { stored = try? Data(contentsOf: dir.appendingPathComponent(src.file)) }
        else { stored = nil }
        guard let stored, var img = ScreenReader.image(stored) else { return }
        // 裁到共享内容那块，OCR 也在裁出来的图上重做一次（不混进聊天栏、名字条的字）。
        var ocr = p.ocr
        if let r = region.rect(ignore: tracker.ignore, frame: tracker.page), let c = ScreenReader.crop(img, to: r) {
            img = c
            ocr = ScreenReader.ocr(c)
            logger.info("page \(p.no) cropped to \(Int(r.width * 100))%x\(Int(r.height * 100))%")
        }
        let side = final && p.understood ? min(imageSide, ScreenReader.finalSide) : imageSide
        guard let jpeg = ScreenReader.jpeg(img, maxSide: side, quality: 0.85) else { return }
        let caps = final ? await context(p.at - 5, p.end ?? .infinity) : await context(p.at - lead, .infinity)
        // 翻走时这页期间几乎没人说话，已经理解过的就不再花一次钱（2.31.1：空 → 少于 40 字）。
        if final, p.understood, Self.spoken(caps) < ScreenReader.finalMinCaptionChars {
            if let j = pages.firstIndex(where: { $0.id == id }) { pages[j].final = true; publish() }
            return
        }
        let prev = pages[..<i].last { $0.understood && !$0.isEmpty && $0.no != p.no }?.line
        let earlier = p.understood && !p.isEmpty ? p.line : nil
        let text = ScreenReader.userText(meeting: title, previous: prev, ocr: ocr, captions: caps, final: final, earlier: earlier)
        calls += 1
        do {
            let raw = try await withTimeout(45) { try await look(ScreenReader.system, text, jpeg) }
            failures = 0
            guard let j = pages.firstIndex(where: { $0.id == id }) else { return }
            var q = pages[j]
            if ScreenReader.parse(raw, into: &q) {
                if final { q.final = true }
                pages[j] = q
                // 之后回到这页的、还没自己总结过的，先跟着拿到页面内容（会上说留给它自己）。
                if !q.revisit {
                    for k in pages.indices where pages[k].revisit && pages[k].no == q.no && !pages[k].final {
                        pages[k].kind = q.kind; pages[k].title = q.title; pages[k].summary = q.summary; pages[k].points = q.points
                    }
                }
                publish()
            }
        } catch {
            failures += 1
            logger.error("page \(p.no) understand failed (\(self.failures)): \(error.localizedDescription, privacy: .public)")
        }
    }

    /// 最近几页的高清图（页码 → JPEG）。只听不录时这是唯一的图。
    private var sharp: [Int: Data] = [:]

    /// 结束：当前页的结束时间定为最后一帧；最多等 timeout 秒把排队的理解做完，写 pages.json，返回全部页。
    public func finish(timeout: Double = 60) async -> [ScreenPage] {
        let deadline = Date().addingTimeInterval(timeout)
        if let i = pages.indices.last, pages[i].end == nil { pages[i].end = max(lastAt, pages[i].at) }
        if blindNow != nil { blindNow = nil; closeGap(at: max(lastAt, blindClock)) }
        // 停够了、还没按整页字幕总结过的（含当前页）：都排上 final；不够 dwell 但还没理解的新页也看一次。
        for p in pages where !p.brief && !p.final {
            if (p.duration ?? 0) >= dwell { enqueue(p.id, final: true) }
            else if !p.revisit, !p.understood { enqueue(p.id, final: true) }
        }
        if !looking, !queue.isEmpty { Task { await self.drain() } }
        while (looking || !queue.isEmpty), Date() < deadline { try? await Task.sleep(nanoseconds: 500_000_000) }
        persist()
        if let dir, pages.isEmpty { try? FileManager.default.removeItem(at: dir) }     // 空目录不留
        return pages
    }
}

private struct AnyEncodable: Encodable {
    let f: (Encoder) throws -> Void
    init<T: Encodable>(_ v: T) { f = v.encode }
    func encode(to e: Encoder) throws { try f(e) }
}
