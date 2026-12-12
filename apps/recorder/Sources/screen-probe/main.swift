import AppKit
import CoreText
import Foundation
import RecorderCore

/// 2.19 自检：画几页假幻灯片（带一块一直在动的「视频头像」），按每秒一帧喂给 ScreenSession，
/// 走真实的 Vision OCR 和看图模型，打印分页和理解结果。2.20：每页按它停留期间的假字幕再总结一次，看「会上说」对不对得上。用法：screen-probe [模型 id | none] [输出目录]
let args = CommandLine.arguments
let model = args.count > 1 ? args[1] : ScreenReader.defaultModel
let out = URL(fileURLWithPath: args.count > 2 ? args[2] : NSTemporaryDirectory() + "screen-probe-\(Int(Date().timeIntervalSince1970))")

func slide(_ title: String, _ lines: [String], tick: Int) -> CGImage {
    let w = 1920, h = 1080
    let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                        bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
    ctx.setFillColor(CGColor(red: 0.97, green: 0.97, blue: 0.98, alpha: 1)); ctx.fill(CGRect(x: 0, y: 0, width: w, height: h))
    ctx.setFillColor(CGColor(red: 0.1, green: 0.3, blue: 0.6, alpha: 1)); ctx.fill(CGRect(x: 0, y: h - 160, width: w, height: 160))
    func text(_ s: String, _ x: CGFloat, _ y: CGFloat, _ size: CGFloat, _ color: NSColor) {
        let a = NSAttributedString(string: s, attributes: [.font: NSFont.systemFont(ofSize: size, weight: .medium), .foregroundColor: color])
        let line = CTLineCreateWithAttributedString(a)
        ctx.textPosition = CGPoint(x: x, y: y)
        CTLineDraw(line, ctx)
    }
    text(title, 80, CGFloat(h) - 110, 64, .white)
    for (i, l) in lines.enumerated() { text("• " + l, 100, CGFloat(h) - 280 - CGFloat(i) * 110, 48, .black) }
    // 右下角「视频头像」：每帧都变
    let v = CGFloat((tick * 47) % 255) / 255
    ctx.setFillColor(CGColor(red: v, green: 1 - v, blue: 0.5, alpha: 1)); ctx.fill(CGRect(x: w - 360, y: 40, width: 320, height: 200))
    return ctx.makeImage()!
}

/// 2.20.1：像 Teams 那样的会议窗口：左边共享的页（缩小）、右边聊天栏（文字不随翻页变）、下面一排视频头像。
func window(_ title: String, _ lines: [String], tick: Int) -> CGImage {
    let w = 2560, h = 1440
    let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                        bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
    ctx.setFillColor(CGColor(red: 0.12, green: 0.12, blue: 0.14, alpha: 1)); ctx.fill(CGRect(x: 0, y: 0, width: w, height: h))
    ctx.draw(slide(title, lines, tick: 0), in: CGRect(x: 40, y: 300, width: 1760, height: 990))     // 共享的页
    func text(_ s: String, _ x: CGFloat, _ y: CGFloat) {
        let a = NSAttributedString(string: s, attributes: [.font: NSFont.systemFont(ofSize: 26), .foregroundColor: NSColor.lightGray])
        ctx.textPosition = CGPoint(x: x, y: y); CTLineDraw(CTLineCreateWithAttributedString(a), ctx)
    }
    for (i, m) in ["许然：资料我发群里了", "林舟：好的，稍等", "陈默：能听到吗", "许然：可以"].enumerated() {
        text(m, 1880, CGFloat(h) - 160 - CGFloat(i) * 70)                                              // 聊天栏
    }
    text("产品周会 | Microsoft Teams   00:\(String(format: "%02d", tick % 60))", 40, CGFloat(h) - 60)       // 顶栏计时
    for k in 0 ..< 4 {                                                                                  // 视频头像条
        let v = CGFloat((tick * (37 + k * 11) + k * 60) % 255) / 255
        ctx.setFillColor(CGColor(red: v, green: 1 - v, blue: 0.5, alpha: 1))
        ctx.fill(CGRect(x: 40 + k * 450, y: 30, width: 420, height: 230))
    }
    return ctx.makeImage()!
}

let slides: [(String, [String], Int)] = [
    ("FY27 华东区业务回顾", ["第三季度收入 1.2 亿元，同比增长 18%", "新签客户 46 家，其中制造业 19 家", "负责人：林舟、许然"], 14),
    ("FY27 华东区业务回顾", ["第三季度收入 1.2 亿元，同比增长 18%", "新签客户 46 家，其中制造业 19 家", "负责人：林舟、许然"], 3),   // 光标停留：同一页
    ("下一步计划", ["Q1 在苏州、宁波各设一个交付中心", "招聘 12 名解决方案工程师", "预算待财务 11 月 30 日前确认"], 3),   // 一闪而过
    ("风险与依赖", ["GPU 配额：需要 Azure 东亚区额外 400 卡", "合作伙伴认证 2 月到期", "数据合规评审排在 12 月第二周"], 14),
    ("FY27 华东区业务回顾", ["第三季度收入 1.2 亿元，同比增长 18%", "新签客户 46 家，其中制造业 19 家", "负责人：林舟、许然"], 6),    // 回到第 1 页
]

let tr = TranslationSettings.load()
let mock: ScreenReader.Look = { _, t, _ in
    try await Task.sleep(nanoseconds: 500_000_000)
    return "{\"kind\":\"slide\",\"title\":\"mock\",\"summary\":\"\(t.count) chars\",\"points\":[]}"
}
var raw: ScreenReader.Look?
if model == "mock" { raw = mock }
else if model != "none" { raw = ScreenReader.look(model: model, translation: tr) }
let look: ScreenReader.Look? = raw.map { f in { @Sendable s, t, j in
    let t0 = Date()
    do { let r = try await f(s, t, j); let img = ScreenReader.image(j)
    print(String(format: "  [look %.1fs, %d KB, %dx%d]", Date().timeIntervalSince(t0), j.count / 1024, img?.width ?? 0, img?.height ?? 0)); return r }
    catch { print("  [look failed: \(error)]"); throw error }
} }
// 2.20：按时间排好的假字幕，检查每页拿到的是不是它停留期间说的话（看到哪讲到哪）。
let script: [(Double, String)] = [
    (3, "林舟: 先看第三季度，收入一点二亿，同比增长百分之十八。"),
    (9, "许然: 制造业那十九家里有一半是老客户转化过来的。"),
    (18, "林舟: 下一页先跳过。"),
    (24, "林舟: 风险这块最大的是 GPU 配额，东亚区还差四百张卡。"),
    (29, "许然: 合规评审我来跟，排在十二月第二周。"),
    (36, "林舟: 回到收入，十八个点里有五个点是汇率带来的。"),
]
let session = ScreenSession(dir: out, title: "华东区季度业务回顾（演示）", look: look, imageSide: ScreenReader.maxSide(for: model),
                            context: { a, b in
                                script.filter { $0.0 >= a && $0.0 <= b }.map { "〔\(MeetingCompanion.clock($0.0))〕\($0.1)" }.joined(separator: "\n")
                            },
                            changed: { _ in })
let sem = DispatchSemaphore(value: 0)
Task {
    var t = 0.0, tick = 0
    let t0 = Date()
    for (title, lines, secs) in slides {
        for _ in 0 ..< secs {
            await session.frame(window(title, lines, tick: tick), at: t)
            t += 1; tick += 1
        }
    }
    print("pages after feed: \(await session.pages.map { "\($0.no)\($0.understood ? "✓" : "")" })")
    print(String(format: "fed %.0f frames in %.1fs (OCR included)", t, Date().timeIntervalSince(t0)))
    let f0 = Date()
    let pages = await session.finish(timeout: 90)
    print(String(format: "finish took %.1fs", Date().timeIntervalSince(f0)))
    for p in pages {
        print("— id \(p.id) 第 \(p.no) 页 \(Int(p.at))–\(p.end.map { "\(Int($0))" } ?? "?")s revisit=\(p.revisit) brief=\(p.brief) final=\(p.final) kind=\(p.kind) file=\(p.file)")
        print("  label: \(p.label)")
        if !p.summary.isEmpty { print("  summary: \(p.summary)") }
        for x in p.points { print("   · \(x)") }
        if !p.said.isEmpty { print("  said: \(p.said)") }
    }
    print(ScreenNotes.index(pages))
    print("dir: \(out.path)")
    sem.signal()
}
sem.wait()
