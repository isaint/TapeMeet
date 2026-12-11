import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers
import Vision
import os.log

private let logger = Logger(subsystem: RecorderLog.subsystem, category: "Screen")

/// 2.19：会上「看共享屏幕」（会议共享屏幕实时理解可行性调研 2026-11-18 §4）。
///
/// 2.19：用户在系统选择窗里点会议窗口；2.20：录会议软件时自动找它的会议窗口（MeetingWindowPicker）。
/// 之后每秒取一帧，画面静止约 2 秒算一页，本机 Vision OCR，新页交给视觉模型理解，进「到哪了」和会后记录。
///
/// 2.20「看到哪讲到哪」（参考 LectureLens / slidegeist：一页的讲稿 = 从它出现到下一页出现之间说的话）：
/// - 页停留 8 秒：图 + 出现前 1 分钟到现在的字幕交给 GPT / Claude 先理解一次（会中「到哪了」马上能用）；
/// - 翻到下一页时：这页的结束时间定下来，图 + 这页停留期间的全部字幕再交给模型一次，补全「会上说」和要点；
/// - 每有变化就把 pages.json 写到本机录音目录（中途崩了也有记录）。OCR 只是给模型的提示，以图为准。
///
/// 这个文件只放不碰屏幕的部分（缩略图比对、分页、OCR、请求和解析），方便测试；截屏在 ScreenWatch。

// MARK: 缩略图

/// 128×72 灰度缩略图。比 64 位 dHash 细：同一模板的两页只差标题时也能看出来。
public struct ScreenThumb: Sendable, Equatable {
    public static let width = 128, height = 72
    public static let count = width * height
    public let px: [UInt8]

    public init(px: [UInt8]) {
        precondition(px.count == Self.count)
        self.px = px
    }

    public init?(image: CGImage) {
        var buf = [UInt8](repeating: 0, count: Self.count)
        let ok = buf.withUnsafeMutableBytes { raw -> Bool in
            guard let ctx = CGContext(data: raw.baseAddress, width: Self.width, height: Self.height, bitsPerComponent: 8,
                                      bytesPerRow: Self.width, space: CGColorSpaceCreateDeviceGray(),
                                      bitmapInfo: CGImageAlphaInfo.none.rawValue) else { return false }
            ctx.interpolationQuality = .medium
            ctx.draw(image, in: CGRect(x: 0, y: 0, width: Self.width, height: Self.height))
            return true
        }
        guard ok else { return nil }
        px = buf
    }

    /// 变了的格子占比（ignore 里为 true 的格子不算）。
    public static func diff(_ a: ScreenThumb, _ b: ScreenThumb, ignore: [Bool]? = nil, delta: Int = 8) -> Double {
        var n = 0, c = 0
        for i in 0 ..< count {
            if let ignore, ignore[i] { continue }
            n += 1
            if abs(Int(a.px[i]) - Int(b.px[i])) > delta { c += 1 }
        }
        return n == 0 ? 1 : Double(c) / Double(n)
    }
}

// MARK: 分页

/// 一串帧 → 什么时候算新的一页。
/// - 一直在变的格子（视频头像、动画）记成「易变」，比较时不算，所以旁边的视频不会让画面永远不静止。
/// - 相邻两帧变化少于 motion 并持续 stillSeconds 秒 = 静止；静止时和上一页比，变了超过 pageChange = 新页。
/// - 变得很少（只改了一两个字）时不直接算新页，每 recheckSeconds 秒让调用方 OCR 核对一次文字。
public struct PageTracker: Sendable {
    public enum Decision: Sendable, Equatable { case newPage, recheck }

    public var stillSeconds = 2.0
    public var motion = 0.02
    public var pageChange = 0.03
    public var recheckSeconds = 10.0
    public var cellDelta = 8

    private var prev: ScreenThumb?
    private var vol = [Float](repeating: 0, count: ScreenThumb.count)
    private var stillSince: Double?
    private var lastCheck = -Double.infinity
    public private(set) var page: ScreenThumb?

    public init() {}

    public var ignore: [Bool] { vol.map { $0 > 0.4 } }
    public var volatileFraction: Double { Double(vol.filter { $0 > 0.4 }.count) / Double(ScreenThumb.count) }

    public mutating func feed(_ t: ScreenThumb, at time: Double) -> Decision? {
        if let p = prev {
            for i in 0 ..< ScreenThumb.count {
                let ch: Float = abs(Int(p.px[i]) - Int(t.px[i])) > cellDelta ? 1 : 0
                vol[i] = vol[i] * 0.75 + ch * 0.25
            }
            if ScreenThumb.diff(p, t, ignore: ignore, delta: cellDelta) > motion { stillSince = time }
        }
        if stillSince == nil { stillSince = time }
        prev = t
        guard let since = stillSince, time - since >= stillSeconds else { return nil }
        guard volatileFraction < 0.7 else { return nil }          // 大半个画面一直在动（在放视频）：不分页
        guard let page else { return .newPage }
        let d = ScreenThumb.diff(page, t, ignore: ignore, delta: cellDelta)
        if d > pageChange { return .newPage }
        if d > 0.002, time - lastCheck >= recheckSeconds { lastCheck = time; return .recheck }
        return nil
    }

    /// 调用方认定了这一页（或者核对后认为没变）：以它为准。
    public mutating func commit(_ t: ScreenThumb, at time: Double) { page = t; lastCheck = time }
}

// MARK: 共享内容在哪一块

/// 2.20.1：会议窗口里共享内容占哪一块。裁掉视频头像条、聊天栏、工具条，同样的像素放大给模型看（小字更清楚）。
/// - 翻过两次页以后：两页之间变了的格子 = 共享内容（会议软件的界面不随翻页变，视频格子一直在动、不算）；
/// - 还没翻过页时：只把贴着边、一直在动的条（视频头像条）裁掉。
/// 裁完还占 85% 以上就不裁；不到 8%（多半认错了）也不裁。坐标是 0…1，左上角为原点。
public struct ContentRegion: Sendable {
    public private(set) var changes = [UInt8](repeating: 0, count: ScreenThumb.count)
    public private(set) var transitions = 0

    public init() {}

    public mutating func pageChanged(from a: ScreenThumb, to b: ScreenThumb, ignore: [Bool], delta: Int = 8) {
        var any = false
        for i in 0 ..< ScreenThumb.count where !ignore[i] && abs(Int(a.px[i]) - Int(b.px[i])) > delta {
            if changes[i] < 255 { changes[i] += 1 }
            any = true
        }
        if any { transitions += 1 }
    }

    /// frame：当前画面的缩略图，用来把「变了的格子」往外长到共享内容的边（页的底色和会议界面之间亮度会跳一下）。
    public func rect(ignore: [Bool], frame: ScreenThumb? = nil) -> CGRect? {
        let W = ScreenThumb.width, H = ScreenThumb.height
        var x0 = 0, y0 = 0, x1 = W - 1, y1 = H - 1
        if transitions >= 2 {
            var minX = W, minY = H, maxX = -1, maxY = -1
            for y in 0 ..< H {
                for x in 0 ..< W {
                    let i = y * W + x
                    guard changes[i] > 0, !ignore[i] else { continue }
                    var n = 0                                            // 孤立的格子（时钟、小红点）不算
                    for dy in -1 ... 1 {
                        for dx in -1 ... 1 where dx != 0 || dy != 0 {
                            let xx = x + dx, yy = y + dy
                            if xx >= 0, xx < W, yy >= 0, yy < H, changes[yy * W + xx] > 0 { n += 1 }
                        }
                    }
                    guard n >= 2 else { continue }
                    minX = min(minX, x); maxX = max(maxX, x); minY = min(minY, y); maxY = max(maxY, y)
                }
            }
            guard maxX >= 0 else { return nil }
            x0 = minX; x1 = maxX; y0 = minY; y1 = maxY
            // 翻页时变的往往只是页里的字：往外长，直到碰到一条贯穿的直边（页的边框，八成以上的格子都跳变）或一直在动的格子。
            // 字的边不是贯穿的，所以长得过去。
            if let f = frame {
                func px(_ x: Int, _ y: Int) -> Int { Int(f.px[y * W + x]) }
                // 判断边时至少看 1/4 高（宽）：页的边框很长，一行字的边很短，不会被当成边。
                func span(_ lo: Int, _ hi: Int, _ n: Int) -> [Int] {
                    let want = max(hi - lo + 1, n / 4), mid = (lo + hi) / 2
                    let a = max(0, min(n - want, mid - want / 2))
                    return Array(a ..< min(n, a + want))
                }
                func colEdge(_ a: Int, _ b: Int) -> Bool {          // a、b 两列之间是不是一条边（或者 b 在动）
                    let ys = span(y0, y1, H)
                    if Double(ys.filter { ignore[$0 * W + b] }.count) / Double(ys.count) > 0.3 { return true }
                    return Double(ys.filter { abs(px(a, $0) - px(b, $0)) > 20 }.count) / Double(ys.count) >= 0.8
                }
                func rowEdge(_ a: Int, _ b: Int) -> Bool {
                    let xs = span(x0, x1, W)
                    if Double(xs.filter { ignore[b * W + $0] }.count) / Double(xs.count) > 0.3 { return true }
                    return Double(xs.filter { abs(px($0, a) - px($0, b)) > 20 }.count) / Double(xs.count) >= 0.8
                }
                var grew = true
                while grew {
                    grew = false
                    if x0 > 0, !colEdge(x0, x0 - 1) { x0 -= 1; grew = true }
                    if x1 < W - 1, !colEdge(x1, x1 + 1) { x1 += 1; grew = true }
                    if y0 > 0, !rowEdge(y0, y0 - 1) { y0 -= 1; grew = true }
                    if y1 < H - 1, !rowEdge(y1, y1 + 1) { y1 += 1; grew = true }
                }
            }
        } else {
            func colVol(_ x: Int) -> Double { Double((0 ..< H).filter { ignore[$0 * W + x] }.count) / Double(H) }
            func rowVol(_ y: Int) -> Double { Double((0 ..< W).filter { ignore[y * W + $0] }.count) / Double(W) }
            // 窗口最外几格常是不动的边距：从边往里 3 格内找到动的条才算，再一直裁到条的里侧。
            func inward(_ start: Int, _ step: Int, _ limit: Int, _ vol: (Int) -> Double) -> Int {
                guard let hit = (0 ... 3).map({ start + $0 * step }).first(where: { vol($0) >= 0.15 }) else { return start }
                var i = hit
                while i != limit, vol(i) >= 0.15 { i += step }
                return i
            }
            x0 = inward(0, 1, W / 3, colVol); x1 = inward(W - 1, -1, W * 2 / 3, colVol)
            y0 = inward(0, 1, H / 3, rowVol); y1 = inward(H - 1, -1, H * 2 / 3, rowVol)
        }
        x0 = max(0, x0 - 1); y0 = max(0, y0 - 1); x1 = min(W - 1, x1 + 1); y1 = min(H - 1, y1 + 1)
        let r = CGRect(x: Double(x0) / Double(W), y: Double(y0) / Double(H),
                       width: Double(x1 - x0 + 1) / Double(W), height: Double(y1 - y0 + 1) / Double(H))
        let area = r.width * r.height
        return area > 0.85 || area < 0.08 ? nil : r
    }
}

// MARK: 一页

public struct ScreenPage: Sendable, Equatable, Codable, Identifiable {
    public var id: Int                    // 顺序号（每条都不同）
    public var no: Int                    // 第几页；回到旧页时是那一页的页码
    public var at: Double                 // 距会议开始的秒数
    public var file: String               // 截图文件名（<stem>_screen/ 里）；回到旧页、只听不录时为空
    public var ocr: String
    public var revisit = false            // 回到了之前的第 no 页
    public var kind = ""                  // slide / doc / sheet / code / web / chat / video / none；"" = 还没理解
    public var title = ""
    public var summary = ""
    public var points: [String] = []
    public var said = ""                  // 字幕里对这页说了什么
    public var brief = false              // 停留不到 8 秒（翻页途中）：不理解
    public var end: Double?               // 2.20：翻走的时间（距会议开始的秒数）；nil = 还在这页
    public var final = false              // 2.20：已按这页停留期间的全部字幕总结过
    public var solution = ""              // 2.37：方案内容（架构 / 产品方案 / 对比 / 报价 / 路线图）的主题；"" = 不是方案页

    public init(id: Int, no: Int, at: Double, file: String, ocr: String, revisit: Bool = false) {
        self.id = id; self.no = no; self.at = at; self.file = file; self.ocr = ocr; self.revisit = revisit
    }

    enum CodingKeys: String, CodingKey { case id, no, at, file, ocr, revisit, kind, title, summary, points, said, brief, end, final, solution }

    /// 旧的 pages.json（2.19，没有 end / final）也能读。
    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        id = try c.decode(Int.self, forKey: .id); no = try c.decode(Int.self, forKey: .no); at = try c.decode(Double.self, forKey: .at)
        file = try c.decodeIfPresent(String.self, forKey: .file) ?? ""; ocr = try c.decodeIfPresent(String.self, forKey: .ocr) ?? ""
        revisit = try c.decodeIfPresent(Bool.self, forKey: .revisit) ?? false
        kind = try c.decodeIfPresent(String.self, forKey: .kind) ?? ""; title = try c.decodeIfPresent(String.self, forKey: .title) ?? ""
        summary = try c.decodeIfPresent(String.self, forKey: .summary) ?? ""
        points = try c.decodeIfPresent([String].self, forKey: .points) ?? []
        said = try c.decodeIfPresent(String.self, forKey: .said) ?? ""; brief = try c.decodeIfPresent(Bool.self, forKey: .brief) ?? false
        end = try c.decodeIfPresent(Double.self, forKey: .end); final = try c.decodeIfPresent(Bool.self, forKey: .final) ?? false
        solution = try c.decodeIfPresent(String.self, forKey: .solution) ?? ""
    }

    /// 停留了多久（还在这页时 nil）。
    public var duration: Double? { end.map { max(0, $0 - at) } }

    /// 没有共享内容（只有视频头像、会议界面）的画面。
    public var isEmpty: Bool { kind == "none" }
    public var understood: Bool { !kind.isEmpty }

    /// 标题；模型还没给时用 OCR 第一行像样的字。
    public var label: String {
        if !title.isEmpty { return title }
        let line = ocr.split(separator: "\n").map { $0.trimmingCharacters(in: .whitespaces) }.first { $0.count >= 4 } ?? ""
        return line.isEmpty ? "（没认出文字）" : String(line.prefix(24))
    }

    /// 给「到哪了」和下一页理解用的一行。
    public var line: String {
        var s = "第 \(no) 页〔\(MeetingCompanion.clock(at))〕\(revisit ? "（回到这页）" : "")《\(label)》"
        if !summary.isEmpty { s += "：" + summary }
        if !points.isEmpty { s += "（" + points.joined(separator: "；") + "）" }
        if !said.isEmpty { s += "；会上说：" + said }
        return s
    }
}

// MARK: 识别和理解

public enum ScreenReader {
    public typealias Look = @Sendable (_ system: String, _ text: String, _ jpeg: Data) async throws -> String

    /// 看图模型：2026-11-18 用同一张会议截图实测（含 OCR 文字和字幕）。
    public static let models: [(id: String, name: String, note: String)] = [
        ("claude-sonnet-5-5", "Claude Sonnet 5.5（缺省）", "最准，数字和专有名词都对；约 6 秒一页"),
        ("claude-haiku-5-5-dz", "Claude Haiku 5.5", "快（约 4 秒），要点略粗"),
        ("gpt-6.2-sol", "GPT-6.2 Sol", "和 Sonnet 差不多准，约 6 秒"),
    ]
    public static let defaultModel = "claude-sonnet-5-5"

    public static func model(_ d: UserDefaults = .standard) -> String {
        if let s = d.string(forKey: "screenModel") { return s }
        let conn = Connection.current(d)
        let scope = conn.activeScope
        return RoleSelectionStore.load(.aiVision, scope: scope, d)?.model ?? defaultModel
    }

    /// 文字相似度（字符二元组的 Jaccard），中英文都能用。两边都空算 1。
    public static func similarity(_ a: String, _ b: String) -> Double {
        func grams(_ s: String) -> Set<String> {
            let c = Array(s.lowercased().filter { !$0.isWhitespace })
            guard c.count > 1 else { return Set(c.map { String($0) }) }
            return Set((0 ..< c.count - 1).map { String(c[$0 ... $0 + 1]) })
        }
        let x = grams(a), y = grams(b)
        if x.isEmpty && y.isEmpty { return 1 }
        return Double(x.intersection(y).count) / Double(x.union(y).count)
    }

    /// 2.56.1：按行比是不是同一页。数字、时间、标点去掉（时钟、计数、百分比一直变）；短于 4 个字的行不算。
    /// 一行在对面找得到相似度 ≥ 0.6 的行就算「还在」。两边都至少 3 行，且两边各自「不见了」的行
    /// 都不超过 max(4, 25%)，就是同一页（会议窗口里聊天、名字、字幕那几行变了不算翻页）。
    public static func sameLines(_ a: String, _ b: String) -> Bool {
        let x = pageLines(a), y = pageLines(b)
        guard x.count >= 3, y.count >= 3 else { return false }
        func missing(_ from: [String], in other: [String]) -> Int {
            from.filter { l in !other.contains { similarity(l, $0) >= 0.6 } }.count
        }
        func ok(_ m: Int, _ n: Int) -> Bool { Double(m) <= max(4, Double(n) * 0.25) }
        return ok(missing(x, in: y), x.count) && ok(missing(y, in: x), y.count)
    }

    static func pageLines(_ s: String) -> [String] {
        let drop = CharacterSet(charactersIn: "0123456789０１２３４５６７８９:：.,%/-")
        return s.split(whereSeparator: \.isNewline).compactMap { line in
            let t = String(String.UnicodeScalarView(line.unicodeScalars.filter { !drop.contains($0) }))
                .trimmingCharacters(in: .whitespaces)
            return t.filter { !$0.isWhitespace }.count >= 4 ? t : nil
        }
    }

    /// 本机 OCR（Vision，中英文），按从上到下、从左到右排。
    public static func ocr(_ image: CGImage) -> String {
        let req = VNRecognizeTextRequest()
        req.recognitionLevel = .accurate
        req.recognitionLanguages = ["zh-Hans", "en-US"]
        req.usesLanguageCorrection = true
        do { try VNImageRequestHandler(cgImage: image).perform([req]) } catch {
            logger.error("ocr failed: \(error.localizedDescription, privacy: .public)")
            return ""
        }
        let obs = (req.results ?? []).sorted {
            abs($0.boundingBox.midY - $1.boundingBox.midY) > 0.01 ? $0.boundingBox.midY > $1.boundingBox.midY : $0.boundingBox.minX < $1.boundingBox.minX
        }
        return obs.compactMap { $0.topCandidates(1).first?.string }.joined(separator: "\n")
    }

    /// 2.20.1：发给模型的图最长边。Claude 4.7 以后的模型原生看 2576 px（官方文档 Vision · Resolution and token cost），
    /// 一张 16:9 约 4.7k 视觉 token；GPT 走 detail=high，2048 以内不会再被缩。
    /// 2.31.1：Claude 也降到 2048（16:9 约 3k 视觉 token，比 2560 少 ~35%；幻灯片字号下 OCR 文字另给，准确度不受影响）。
    public static func maxSide(for model: String) -> Int { 2048 }

    /// 2.31.1：翻走时的二次总结：这页已经看懂过，主要补「会上说」，图用 1280 就够（约 1.2k 视觉 token）。
    public static let finalSide = 1280

    /// 翻走时这页期间说的话少于这么多字，就不再花一次钱补总结。
    public static let finalMinCaptionChars = 40

    /// 裁出 rect（0…1，左上原点）那一块。
    public static func crop(_ image: CGImage, to r: CGRect) -> CGImage? {
        let px = CGRect(x: r.minX * Double(image.width), y: r.minY * Double(image.height),
                        width: r.width * Double(image.width), height: r.height * Double(image.height)).integral
        return image.cropping(to: px)
    }

    public static func image(_ jpeg: Data) -> CGImage? {
        guard let src = CGImageSourceCreateWithData(jpeg as CFData, nil) else { return nil }
        return CGImageSourceCreateImageAtIndex(src, 0, nil)
    }

    /// 缩到长边不超过 maxSide 的 JPEG（存盘和发给模型共用）。
    public static func jpeg(_ image: CGImage, maxSide: Int = 1600, quality: Double = 0.75) -> Data? {
        let scale = min(1, Double(maxSide) / Double(max(image.width, image.height)))
        var img = image
        if scale < 1 {
            let w = Int(Double(image.width) * scale), h = Int(Double(image.height) * scale)
            guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
                                      space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return nil }
            ctx.interpolationQuality = .high
            ctx.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
            guard let s = ctx.makeImage() else { return nil }
            img = s
        }
        let data = NSMutableData()
        guard let dest = CGImageDestinationCreateWithData(data, UTType.jpeg.identifier as CFString, 1, nil) else { return nil }
        CGImageDestinationAddImage(dest, img, [kCGImageDestinationLossyCompressionQuality: quality] as CFDictionary)
        return CGImageDestinationFinalize(dest) ? data as Data : nil
    }

    static let system = """
    你在会议里帮我看共享屏幕上的一页，并把它和会上说的话对上（看到哪讲到哪）。
    给你：这页的截图（可能已经裁到共享内容那一块；以图为准，自己读图上的标题、数字、表格和图表）；
    本机 OCR 出的文字（只是辅助，可能有错字、漏字，顺序可能乱，不要照 OCR 的顺序拼句子）；
    和这页相关的实时字幕（语音识别，可能有同音错字，按页面和上下文理解）。
    只输出 JSON：{"kind":"slide|doc|sheet|code|web|chat|video|none","title":"这页的标题（≤20 字）","summary":"这页在讲什么（一句话，≤60 字）","points":["要点，页上的结论、数字、日期、专有名词，以及会上围绕这页补充的关键信息，最多 4 条"],"said":"会上围绕这页说了什么：结论、追问、决定、谁负责（≤80 字，没讲就空）","solution":"这页是方案内容（架构图、产品或解决方案介绍、产品对比、报价、路线图、实施计划）时写方案主题（≤20 字，如「Azure OpenAI 智能客服架构」），否则空"}
    规则：画面里只有视频头像、会议软件界面、桌面或空白，没有共享的内容 → kind 写 none，其它留空。
    数字、金额、百分比、日期、人名、产品名要和 OCR 核对：一致就照写；不一致时以图上看得清的为准；图上也看不清就不写具体值，不要猜。
    字幕里和这页无关的闲聊不写进 said；只写页上和字幕里有的，不编造；中文输出，专有名词保留原文。
    """

    /// final：这页已经翻走，captions 是它停留期间的全部字幕；earlier：之前对这页的初步理解（在它基础上补全）。
    static func userText(meeting: String, previous: String?, ocr: String, captions: String, final: Bool = false,
                         earlier: String? = nil) -> String {
        var o = ocr.trimmingCharacters(in: .whitespacesAndNewlines)
        if o.count > 3000 { o = String(o.prefix(3000)) + "…" }
        let label = final ? "【字幕（这页从出现到翻走期间说的话，said 主要看这里）】" : "【字幕（这页出现前约 1 分钟到现在）】"
        return "会议：\(meeting.isEmpty ? "（无标题）" : meeting)\n" + (previous.map { "【上一页】\($0)\n" } ?? "")
            + (earlier.map { "【刚才对这页的初步理解（在它基础上补全、改正）】\($0)\n" } ?? "")
            + "【OCR（仅供参考）】\n\(o.isEmpty ? "（没认出文字）" : o)\n\(label)\n\(captions.isEmpty ? "（无）" : captions)"
    }

    /// 请求体：Anthropic Messages（图 + 文）或 OpenAI chat completions（image_url）。
    static func body(model: String, system: String, text: String, jpeg: Data) -> [String: Any] {
        let b64 = jpeg.base64EncodedString()
        let effort = TranslationSettings.effort(for: model)
        if TranslationSettings.api(for: model) == "anthropic" {
            var b: [String: Any] = ["model": model, "max_tokens": 800, "system": system,
                                    "messages": [["role": "user", "content": [
                                        ["type": "image", "source": ["type": "base64", "media_type": "image/jpeg", "data": b64]],
                                        ["type": "text", "text": text]]]]]
            if let e = effort { b["thinking"] = ["type": e] }
            return b
        }
        var b: [String: Any] = ["model": model, "max_completion_tokens": 1400, "response_format": ["type": "json_object"],
                                "messages": [["role": "system", "content": system],
                                             ["role": "user", "content": [
                                                 ["type": "image_url", "image_url": ["url": "data:image/jpeg;base64," + b64, "detail": "high"]],
                                                 ["type": "text", "text": text]]]]]
        if let e = effort { b["reasoning_effort"] = e }
        return b
    }

    /// 把模型的 JSON 填进这一页。解析不了返回 false（这页保持「没理解」，只有截图和 OCR）。
    @discardableResult
    static func parse(_ raw: String, into p: inout ScreenPage) -> Bool {
        guard let j = MeetingCompanion.jsonObject(raw) else { return false }
        let kind = (j["kind"] as? String ?? "other").lowercased().trimmingCharacters(in: .whitespaces)
        p.kind = kind.isEmpty ? "other" : kind
        p.title = (j["title"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        p.summary = (j["summary"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        p.points = (j["points"] as? [String] ?? []).map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }.prefix(4).map { $0 }
        p.said = (j["said"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        p.solution = p.kind == "none" ? "" : String((j["solution"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines).prefix(30))
        return true
    }

    /// 2.40：走网关（API 地址 + Key）：Claude → /v1/messages，GPT → /v1/chat/completions，同一份请求体。
    public static func gateway(model: String, connection c: Connection) -> Look {
        { system, text, jpeg in
            let req = try c.llmRequest(model: model, body: body(model: model, system: system, text: text, jpeg: jpeg), timeout: 40)
            let (data, resp) = try await LLMClient.session.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            guard code == 200 else { throw CaptionError.connect("screen HTTP \(code)") }
            let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any]
            CostMeter.shared.addLLM("screen", model: model, response: obj)
            let out = CaptionTranslator.llmText(obj) ?? ""
            guard !out.isEmpty else { throw CaptionError.connect("screen: empty") }
            return out
        }
    }

    /// 选连接：本机模式或网关模式走 OpenAI 兼容接口，否则走 Azure（优先使用「AI 视觉」选中部署的所属资源 endpoint）。
    public static func look(model: String, translation tr: TranslationSettings, connection c: Connection = .current(),
                            defaults d: UserDefaults = .standard) -> Look {
        if c.usesLocal {
            let visionEp = RoleSelectionStore.load(.aiVision, scope: .local, d)?.endpoint
                .trimmingCharacters(in: .whitespacesAndNewlines)
            let localEp = Connection.normalize((visionEp?.isEmpty == false) ? visionEp! : c.localLLMEndpoint)
            let localConn = Connection(mode: .local, endpoint: localEp, key: nil, azAvailable: false,
                                       localLLMEndpoint: localEp, localASREndpoint: c.localASREndpoint)
            return gateway(model: model, connection: localConn)
        }
        if let gw = c.keyOnly { return gateway(model: model, connection: gw) }
        let visionEndpoint = RoleSelectionStore.load(.aiVision, scope: .azure, d)?.endpoint
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let ep = (visionEndpoint?.isEmpty == false ? visionEndpoint! : tr.llmEndpoint)
        return azure(model: model, endpoint: ep, subscription: tr.subscription)
    }

    /// 走 Azure（Entra 令牌）：地址和精译模型同一张表（Claude 走同资源的 /anthropic/v1/messages）。
    public static func azure(model: String, endpoint: String, subscription: String) -> Look {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 40
        let session = URLSession(configuration: cfg)
        return { system, text, jpeg in
            let token = try await AzureCLIToken.shared.token(subscription: subscription)
            guard let url = CaptionTranslator.llmURL(model: model, endpoint: endpoint) else { throw CaptionError.connect("screen: bad url") }
            var req = URLRequest(url: url)
            req.httpMethod = "POST"
            req.setValue("Bearer " + token, forHTTPHeaderField: "Authorization")
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            if TranslationSettings.api(for: model) == "anthropic" { req.setValue("2023-06-01", forHTTPHeaderField: "anthropic-version") }
            req.httpBody = try JSONSerialization.data(withJSONObject: body(model: model, system: system, text: text, jpeg: jpeg))
            let (data, resp) = try await session.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            guard code == 200 else { throw CaptionError.connect("screen HTTP \(code)") }
            let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any]
            CostMeter.shared.addLLM("screen", model: model, response: obj)
            let out = CaptionTranslator.llmText(obj) ?? ""
            guard !out.isEmpty else { throw CaptionError.connect("screen: empty") }
            return out
        }
    }
}

// MARK: 会后记录

public enum ScreenNotes {
    /// 一页插进字幕记录的样子（Obsidian callout）。image：截图的嵌入写法；nil = 不放图。
    public static func block(_ p: ScreenPage, image: String?) -> String {
        let stamp = clock(p.at)
        let stay = p.duration.map { "（停留 \(MeetingCompanion.clock($0))）" } ?? ""
        if p.revisit {
            var head = "\n> [!screen]- 屏幕 `\(stamp)` 回到第 \(p.no) 页 · \(p.label)\(stay)"
            if !p.said.isEmpty { head += "\n> 会上说：\(p.said)" }
            return head + "\n"
        }
        var out = ["", "> [!screen] 屏幕 `\(stamp)` 第 \(p.no) 页 · \(p.label)\(stay)"]
        if !p.summary.isEmpty { out.append("> \(p.summary)") }
        for x in p.points { out.append("> - \(x)") }
        if !p.said.isEmpty { out.append("> 会上说：\(p.said)") }
        if let image { out.append("> " + image) }
        return out.joined(separator: "\n") + "\n"
    }

    /// 2.20.2：一段没看到屏幕的时间，插进字幕记录。
    public static func gap(_ g: ScreenGap) -> String {
        let stay = g.duration.map { "，约 \(MeetingCompanion.clock($0))" } ?? ""
        return "\n> [!warning] 屏幕 `\(clock(g.at))` 这段没看到共享屏幕（\(g.reason.note)\(stay)），期间翻过的页没有记下\n"
    }

    /// 记录末尾的屏幕目录。
    public static func index(_ pages: [ScreenPage]) -> String {
        let shown = pages.filter { !$0.isEmpty && !$0.revisit && !$0.brief }
        guard !shown.isEmpty else { return "" }
        var out = ["", "## 共享屏幕（\(shown.count) 页）", ""]
        for p in shown {
            out.append("- `\(clock(p.at))` 第 \(p.no) 页 · \(p.label)" + (p.summary.isEmpty ? "" : "：\(p.summary)")
                       + (p.said.isEmpty ? "" : "（会上说：\(p.said)）"))
        }
        return out.joined(separator: "\n") + "\n"
    }

    static func clock(_ s: Double) -> String {
        let t = Int(s)
        return String(format: "%02d:%02d:%02d", t / 3600, t % 3600 / 60, t % 60)
    }
}
