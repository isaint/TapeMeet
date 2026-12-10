import CoreGraphics
import Foundation
@testable import RecorderCore
import XCTest

/// 2.19 看共享屏幕：分页、认同一页、请求和解析、写进记录。
final class ScreenTests: XCTestCase {
    func thumb(_ f: (Int, Int) -> UInt8) -> ScreenThumb {
        var px = [UInt8](repeating: 0, count: ScreenThumb.count)
        for y in 0 ..< ScreenThumb.height { for x in 0 ..< ScreenThumb.width { px[y * ScreenThumb.width + x] = f(x, y) } }
        return ScreenThumb(px: px)
    }

    func testThumbDiffIgnoresMaskedCells() {
        let a = thumb { _, _ in 100 }
        let b = thumb { x, _ in x < 64 ? 200 : 100 }
        XCTAssertEqual(ScreenThumb.diff(a, a), 0)
        XCTAssertEqual(ScreenThumb.diff(a, b), 0.5, accuracy: 0.001)
        let ignore = (0 ..< ScreenThumb.count).map { $0 % ScreenThumb.width < 64 }
        XCTAssertEqual(ScreenThumb.diff(a, b, ignore: ignore), 0)
    }

    func testThumbFromImage() throws {
        let ctx = try XCTUnwrap(CGContext(data: nil, width: 640, height: 360, bitsPerComponent: 8, bytesPerRow: 0,
                                          space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue))
        ctx.setFillColor(gray: 1, alpha: 1); ctx.fill(CGRect(x: 0, y: 0, width: 640, height: 360))
        ctx.setFillColor(gray: 0, alpha: 1); ctx.fill(CGRect(x: 0, y: 0, width: 320, height: 360))
        let t = try XCTUnwrap(ScreenThumb(image: try XCTUnwrap(ctx.makeImage())))
        XCTAssertLessThan(t.px[10], 30)
        XCTAssertGreaterThan(t.px[120], 220)
    }

    /// 静止 2 秒才算一页；同一页不再报；换页再报。
    func testTrackerNeedsStillness() {
        var tr = PageTracker()
        let a = thumb { x, y in UInt8((x + y) % 200) }
        let b = thumb { x, y in UInt8((x * 3 + y) % 250) }
        XCTAssertNil(tr.feed(a, at: 0))
        XCTAssertNil(tr.feed(a, at: 1))
        XCTAssertEqual(tr.feed(a, at: 2), .newPage)
        tr.commit(a, at: 2)
        XCTAssertNil(tr.feed(a, at: 3))
        XCTAssertNil(tr.feed(b, at: 4))           // 刚变：还在动
        XCTAssertNil(tr.feed(b, at: 5))
        XCTAssertEqual(tr.feed(b, at: 6), .newPage)
    }

    /// 页旁边有一块一直在动的视频：那块记成易变、不算，页还是能静止下来。
    func testTrackerMasksVideoTile() {
        var tr = PageTracker()
        var got: PageTracker.Decision?
        for i in 0 ..< 12 {
            let t = thumb { x, y in x >= 100 && y < 20 ? UInt8((i * 50 + x) % 256) : 120 }
            if let d = tr.feed(t, at: Double(i)) { got = d; break }
        }
        XCTAssertEqual(got, .newPage)
        XCTAssertLessThan(tr.volatileFraction, 0.2)
    }

    /// 整个画面一直在动（放视频）：不分页。
    func testTrackerSkipsFullVideo() {
        var tr = PageTracker()
        for i in 0 ..< 15 {
            XCTAssertNil(tr.feed(thumb { x, y in UInt8((i * 37 + x * 5 + y * 3) % 256) }, at: Double(i)))
        }
    }

    /// 只差几个像素：不直接算新页，隔 10 秒让调用方核对一次文字。
    func testTrackerRecheck() {
        var tr = PageTracker()
        let a = thumb { _, _ in 120 }
        let b = thumb { x, y in x < 10 && y < 5 ? 250 : 120 }     // 50 格 ≈ 0.5%
        _ = tr.feed(a, at: 0); _ = tr.feed(a, at: 1)
        XCTAssertEqual(tr.feed(a, at: 2), .newPage)
        tr.commit(a, at: 2)
        _ = tr.feed(b, at: 3); _ = tr.feed(b, at: 4)
        XCTAssertNil(tr.feed(b, at: 5))           // 距上次核对不到 10 秒
        XCTAssertEqual(tr.feed(b, at: 12), .recheck)
    }

    /// 共享内容在哪一块：翻过两次页后取「两页之间变了的格子」的外框；一直在动的视频条、孤立的小点不算。
    func testContentRegionFromPageChanges() throws {
        var r = ContentRegion()
        let none = [Bool](repeating: false, count: ScreenThumb.count)
        XCTAssertNil(r.rect(ignore: none))                       // 还没翻过页、也没有动的条：不裁
        func page(_ v: UInt8) -> ScreenThumb {
            thumb { x, y in
                if x >= 10, x < 90, y >= 5, y < 55 { return UInt8((Int(v) + x) % 256) }   // 共享的页
                if x == 120, y == 2 { return v }                                         // 右上角时钟
                return 30
            }
        }
        r.pageChanged(from: page(0), to: page(100), ignore: none)
        r.pageChanged(from: page(100), to: page(200), ignore: none)
        let rect = try XCTUnwrap(r.rect(ignore: none))
        XCTAssertEqual(rect.minX, 9.0 / 128, accuracy: 0.001)
        XCTAssertEqual(rect.maxX, 91.0 / 128, accuracy: 0.001)
        XCTAssertEqual(rect.minY, 4.0 / 72, accuracy: 0.001)
        XCTAssertEqual(rect.maxY, 56.0 / 72, accuracy: 0.001)

        // 只有页里一行字变了：沿着页的底色长到页的边（页 = 亮底，界面 = 暗底）
        var g = ContentRegion()
        func slide(_ v: UInt8) -> ScreenThumb {
            thumb { x, y in
                guard x >= 10, x < 90, y >= 5, y < 55 else { return 30 }
                return x >= 30 && x < 70 && y >= 25 && y < 30 ? v : 240
            }
        }
        g.pageChanged(from: slide(0), to: slide(100), ignore: none)
        g.pageChanged(from: slide(100), to: slide(10), ignore: none)
        let grown = try XCTUnwrap(g.rect(ignore: none, frame: slide(10)))
        XCTAssertEqual(grown.minX, 9.0 / 128, accuracy: 0.001)
        XCTAssertEqual(grown.maxX, 91.0 / 128, accuracy: 0.001)
        XCTAssertEqual(grown.minY, 4.0 / 72, accuracy: 0.001)
        XCTAssertEqual(grown.maxY, 56.0 / 72, accuracy: 0.001)

        // 没翻过页：只裁掉下面一直在动的视频条
        let videoBand = (0 ..< ScreenThumb.count).map { $0 / ScreenThumb.width >= 58 && $0 / ScreenThumb.width < 70 }   // 最下 2 行是不动的边距
        let band = try XCTUnwrap(ContentRegion().rect(ignore: videoBand))
        XCTAssertEqual(band.minY, 0)
        XCTAssertEqual(band.maxY, 59.0 / 72, accuracy: 0.001)         // 视频条上沿 + 1 格余量
        XCTAssertEqual(ScreenReader.maxSide(for: "claude-sonnet-5-5"), 2048)       // 2.31.1 省视觉 token
        XCTAssertEqual(ScreenReader.maxSide(for: "gpt-6.2-sol"), 2048)
    }

    func testSimilarityAndSamePage() {
        let page = "FY27 预算评审\n第三季度收入 1.2 亿，同比增长 18%\n下一步：华东区扩张计划，负责人 林舟"
        XCTAssertEqual(ScreenReader.similarity("", ""), 1)
        XCTAssertGreaterThan(ScreenReader.similarity(page, page + " "), 0.99)
        XCTAssertLessThan(ScreenReader.similarity(page, "Architecture overview\nAPI gateway, queue, worker"), 0.1)
        // 高亮了一行、光标动了：像素变得不多，文字一样 → 同一页
        XCTAssertTrue(ScreenSession.samePage(page, page, pixels: 0.05, recheck: false))
        // 同一模板换了内容：像素变得多，文字不同 → 新页
        XCTAssertFalse(ScreenSession.samePage(page, "FY27 预算评审\n第四季度计划\n招聘 12 人", pixels: 0.2, recheck: false))
        // 文字太少时不能只看文字
        XCTAssertFalse(ScreenSession.samePage("Q&A", "Q&A", pixels: 0.3, recheck: false))
    }

    /// 2.56.1：整个会议窗口截下来时，同一张 PPT 周围的聊天、参会人、时钟一直在变 → 仍是同一页；换了一张 → 新页。
    func testSameLinesIgnoresMeetingChrome() {
        let slide = "FY27 预算评审\n第三季度收入 1.2 亿，同比增长 18%\n华东区扩张计划，负责人 林舟\n下一步：招聘与渠道建设\n风险：供应链交付周期"
        let a = slide + "\n张大伟 正在讲话\n10:31\n聊天：会后发一下材料\n参会者 12"
        let b = slide + "\nAlex Chen 正在讲话\n10:34\n聊天：第二页的数据来源是哪里？\n参会者 14"
        XCTAssertLessThan(ScreenReader.similarity(a, b), 0.9)                       // 整段比会当成新页
        XCTAssertTrue(ScreenReader.sameLines(a, b))
        XCTAssertTrue(ScreenSession.samePage(a, b, pixels: 0.06, recheck: false))
        XCTAssertTrue(ScreenSession.samePage(a, b, pixels: 0.01, recheck: true))
        let next = "客户案例：华南零售集团\n上线三个月节省人工 30%\n系统架构：网关、队列、工作节点\n后续合作：二期数据平台\n联系人 Alex Chen"
            + "\n张大伟 正在讲话\n10:36\n聊天：会后发一下材料\n参会者 14"
        XCTAssertFalse(ScreenReader.sameLines(b, next))
        XCTAssertFalse(ScreenSession.samePage(b, next, pixels: 0.2, recheck: false))
        // 行太少不按行比
        XCTAssertFalse(ScreenReader.sameLines("Q&A 环节\n谢谢大家", "Q&A 环节\n谢谢大家"))
    }

    func testParseAndLine() {
        var p = ScreenPage(id: 1, no: 3, at: 125, file: "p003.jpg", ocr: "预算评审\n收入 1.2 亿")
        XCTAssertEqual(p.label, "预算评审")
        XCTAssertFalse(p.understood)
        XCTAssertTrue(ScreenReader.parse("```json\n{\"kind\":\"Slide\",\"title\":\"Q3 收入\",\"summary\":\"收入同比增长 18%\",\"points\":[\"1.2 亿\",\" \",\"a\",\"b\",\"c\",\"d\"],\"said\":\"林舟说华东最好\"}\n```", into: &p))
        XCTAssertEqual(p.kind, "slide")
        XCTAssertEqual(p.points, ["1.2 亿", "a", "b", "c"])
        XCTAssertEqual(p.line, "第 3 页〔02:05〕《Q3 收入》：收入同比增长 18%（1.2 亿；a；b；c）；会上说：林舟说华东最好")
        var bad = ScreenPage(id: 2, no: 4, at: 0, file: "", ocr: "")
        XCTAssertFalse(ScreenReader.parse("不是 JSON", into: &bad))
        XCTAssertFalse(bad.understood)
        XCTAssertEqual(bad.label, "（没认出文字）")
        XCTAssertEqual(p.solution, "")
    }

    func testSolutionTag() throws {
        var p = ScreenPage(id: 1, no: 1, at: 0, file: "p001.jpg", ocr: "")
        XCTAssertTrue(ScreenReader.parse("{\"kind\":\"slide\",\"title\":\"架构\",\"solution\":\" 智能客服 RAG 架构 \"}", into: &p))
        XCTAssertEqual(p.solution, "智能客服 RAG 架构")
        var none = ScreenPage(id: 2, no: 2, at: 0, file: "", ocr: "")
        XCTAssertTrue(ScreenReader.parse("{\"kind\":\"none\",\"solution\":\"乱写\"}", into: &none))
        XCTAssertEqual(none.solution, "")
        let round = try JSONDecoder().decode(ScreenPage.self, from: JSONEncoder().encode(p))
        XCTAssertEqual(round.solution, "智能客服 RAG 架构")
        let old = try JSONDecoder().decode(ScreenPage.self, from: Data("{\"id\":1,\"no\":1,\"at\":0}".utf8))
        XCTAssertEqual(old.solution, "")
    }

    func testRequestBodies() {
        let jpeg = Data([0xFF, 0xD8, 0xFF])
        let a = ScreenReader.body(model: "claude-sonnet-5-5", system: "S", text: "T", jpeg: jpeg)
        XCTAssertEqual(a["system"] as? String, "S")
        let content = ((a["messages"] as? [[String: Any]])?.first?["content"] as? [[String: Any]]) ?? []
        XCTAssertEqual(content.first?["type"] as? String, "image")
        XCTAssertEqual((content.first?["source"] as? [String: String])?["media_type"], "image/jpeg")
        XCTAssertEqual((content.first?["source"] as? [String: String])?["data"], jpeg.base64EncodedString())
        XCTAssertEqual((a["thinking"] as? [String: String])?["type"], "between_tools")

        let g = ScreenReader.body(model: "gpt-6.2-sol", system: "S", text: "T", jpeg: jpeg)
        let msgs = g["messages"] as? [[String: Any]] ?? []
        XCTAssertEqual(msgs.first?["role"] as? String, "system")
        let user = msgs.last?["content"] as? [[String: Any]] ?? []
        XCTAssertEqual(user.first?["type"] as? String, "image_url")
        XCTAssertTrue(((user.first?["image_url"] as? [String: String])?["url"] ?? "").hasPrefix("data:image/jpeg;base64,"))
        XCTAssertEqual(g["reasoning_effort"] as? String, "low")
        XCTAssertNil(g["thinking"])
        XCTAssertEqual((user.first?["image_url"] as? [String: String])?["detail"], "high")
        XCTAssertTrue(ScreenReader.system.contains("和 OCR 核对"))
    }

    func testUserTextCapsOCR() {
        let t = ScreenReader.userText(meeting: "", previous: "第 1 页《封面》", ocr: String(repeating: "字", count: 5000), captions: "")
        XCTAssertTrue(t.contains("（无标题）"))
        XCTAssertTrue(t.contains("【上一页】第 1 页《封面》"))
        XCTAssertTrue(t.contains("（无）"))
        XCTAssertLessThan(t.count, 3200)
    }

    func testNotesBlocksAndIndex() {
        var p = ScreenPage(id: 1, no: 2, at: 3725, file: "p002.jpg", ocr: "")
        p.kind = "slide"; p.title = "路线图"; p.summary = "三个阶段"; p.points = ["Q1 试点"]; p.said = "下周定"
        let b = ScreenNotes.block(p, image: "![x](a.jpg)")
        XCTAssertTrue(b.contains("> [!screen] 屏幕 `01:02:05` 第 2 页 · 路线图"))
        XCTAssertTrue(b.contains("> - Q1 试点"))
        XCTAssertTrue(b.contains("> 会上说：下周定"))
        XCTAssertTrue(b.contains("> ![x](a.jpg)"))
        var r = ScreenPage(id: 2, no: 2, at: 4000, file: "", ocr: "", revisit: true); r.kind = "slide"; r.title = "路线图"
        XCTAssertTrue(ScreenNotes.block(r, image: nil).contains("[!screen]- 屏幕 `01:06:40` 回到第 2 页"))
        var none = ScreenPage(id: 3, no: 3, at: 10, file: "", ocr: ""); none.kind = "none"
        let idx = ScreenNotes.index([p, r, none])
        XCTAssertTrue(idx.contains("## 共享屏幕（1 页）"))
        XCTAssertTrue(idx.contains("第 2 页 · 路线图：三个阶段"))
        XCTAssertEqual(ScreenNotes.index([none]), "")
    }

    /// 页按时间插进字幕记录；没停够的页和没共享内容的画面不进。
    func testCaptionLogInsertsPagesByTime() {
        let log = CaptionLog()
        log.add(Caption(source: .remote, text: "先看收入", isFinal: true, seconds: 10, speaker: "林舟"))
        log.add(Caption(source: .remote, text: "华东增长最快", isFinal: true, seconds: 70, speaker: "林舟"))
        var p = ScreenPage(id: 1, no: 1, at: 40, file: "p001.jpg", ocr: ""); p.kind = "slide"; p.title = "收入"
        var brief = ScreenPage(id: 2, no: 2, at: 50, file: "p002.jpg", ocr: ""); brief.brief = true
        var none = ScreenPage(id: 3, no: 3, at: 55, file: "", ocr: ""); none.kind = "none"
        log.setScreen([p, brief, none], dir: URL(fileURLWithPath: "/tmp/x_screen"))
        let md = log.markdown(title: "测试会", app: "Teams", started: Date(), stem: "x", images: [1: "![第 1 页](x_screen/p001.jpg)"])
        let a = md.range(of: "先看收入")!.lowerBound, b = md.range(of: "第 1 页 · 收入")!.lowerBound, c = md.range(of: "华东增长最快")!.lowerBound
        XCTAssertTrue(a < b && b < c)
        XCTAssertTrue(md.contains("> ![第 1 页](x_screen/p001.jpg)"))
        XCTAssertFalse(md.contains("第 2 页"))
        XCTAssertTrue(md.contains("## 共享屏幕（1 页）"))
        // 说话人在屏幕块之后重新标出来
        XCTAssertEqual(md.components(separatedBy: "**林舟**").count - 1, 2)
    }

    /// 停够 dwell 的页在会中就去理解（不用等结束）；翻走时按这页期间的字幕再总结一次。
    func testSessionUnderstandsDuringMeeting() async throws {
        let calls = TextBox()
        let s = ScreenSession(dir: nil, title: "测试会", look: { _, _, _ in
            calls.set(calls.get() + "x")
            return #"{"kind":"slide","title":"页","summary":"s","points":[]}"#
        }, dwell: 0.3, context: { _, _ in "" }, changed: { _ in })
        let a = try XCTUnwrap(Self.image(gray: 0.2)), b = try XCTUnwrap(Self.image(gray: 0.9))
        for i in 0 ..< 3 { await s.frame(a, at: Double(i)) }
        try await Task.sleep(nanoseconds: 1_000_000_000)
        let pages = await s.pages
        XCTAssertEqual(pages.count, 1)
        XCTAssertTrue(pages[0].understood)
        for i in 3 ..< 6 { await s.frame(b, at: Double(i)) }
        // 翻走时这页期间没人说话：已理解过的不再花一次钱
        XCTAssertEqual(calls.get(), "x")
        let all = await s.finish(timeout: 5)
        XCTAssertEqual(all.count, 2)
        XCTAssertTrue(all.allSatisfy(\.understood))
        XCTAssertEqual(all[0].end, 5)
    }

    /// 看到哪讲到哪：翻走时带上这页从出现到翻走期间的字幕（只这一段），模型的 said 记到这页上。
    func testFinalPassUsesInPageCaptions() async throws {
        let asked = TextBox(), spans = TextBox()
        let s = ScreenSession(dir: nil, title: "测试会", look: { _, text, _ in
            asked.set(asked.get() + "\n----\n" + text)
            return text.contains("从出现到翻走")
                ? #"{"kind":"slide","title":"收入","summary":"增长 18%","points":[],"said":"林舟说华东最好"}"#
                : #"{"kind":"slide","title":"收入","summary":"增长","points":[]}"#
        }, dwell: 0.3, context: { from, to in
            spans.set(spans.get() + "[\(Int(from)),\(to.isInfinite ? "∞" : String(Int(to)))]")
            return to.isInfinite ? "〔00:01〕林舟: 先看收入" : "〔00:02〕林舟: 华东最好，同比增长百分之十八，主要是零售和制造两个行业带动的，下季度目标再提五个点"
        }, changed: { _ in })
        let a = try XCTUnwrap(Self.image(gray: 0.2)), b = try XCTUnwrap(Self.image(gray: 0.9))
        for i in 0 ..< 3 { await s.frame(a, at: Double(i)) }
        try await Task.sleep(nanoseconds: 800_000_000)
        for i in 3 ..< 6 { await s.frame(b, at: Double(i)) }
        let all = await s.finish(timeout: 5)
        let first = try XCTUnwrap(all.first)
        XCTAssertTrue(first.final)
        XCTAssertEqual(first.said, "林舟说华东最好")
        XCTAssertEqual(first.end, 5)
        XCTAssertTrue(spans.get().contains("[-58,∞]"))           // 先看一次：出现前 1 分钟起
        XCTAssertTrue(spans.get().contains("[-3,5]"))            // 翻走后：只这页期间
        XCTAssertTrue(asked.get().contains("【刚才对这页的初步理解"))
        XCTAssertTrue(first.line.contains("会上说：林舟说华东最好"))
    }

    /// pages.json 随时写：没结束也已经有了，结构是 aimeetings-screen/2。
    func testPagesJSONWrittenLive() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("screen-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: dir) }
        let s = ScreenSession(dir: dir, title: "测试会", look: nil, dwell: 0.3, context: { _, _ in "" }, changed: { _ in })
        let a = try XCTUnwrap(Self.image(gray: 0.2))
        for i in 0 ..< 3 { await s.frame(a, at: Double(i)) }
        let data = try Data(contentsOf: dir.appendingPathComponent("pages.json"))
        let obj = try XCTUnwrap(try JSONSerialization.jsonObject(with: data) as? [String: Any])
        XCTAssertEqual(obj["schema"] as? String, "aimeetings-screen/2")
        XCTAssertEqual((obj["pages"] as? [Any])?.count, 1)
        XCTAssertTrue(FileManager.default.fileExists(atPath: dir.appendingPathComponent("p001.jpg").path))
    }

    /// 2.19 写的 pages.json（没有 end / final）还能读。
    func testOldPageDecodes() throws {
        let old = #"{"id":1,"no":2,"at":30,"file":"p002.jpg","ocr":"x","revisit":false,"kind":"slide","title":"t","summary":"s","points":[],"said":"","brief":false}"#
        let p = try JSONDecoder().decode(ScreenPage.self, from: Data(old.utf8))
        XCTAssertEqual(p.no, 2)
        XCTAssertNil(p.end)
        XCTAssertFalse(p.final)
        XCTAssertNil(p.duration)
    }

    func testUserTextFinalLabels() {
        let t = ScreenReader.userText(meeting: "周会", previous: nil, ocr: "收入", captions: "林舟: 华东", final: true, earlier: "第 1 页《收入》")
        XCTAssertTrue(t.contains("从出现到翻走"))
        XCTAssertTrue(t.contains("OCR（仅供参考）"))
        XCTAssertTrue(t.contains("【刚才对这页的初步理解"))
        let i = ScreenReader.userText(meeting: "周会", previous: nil, ocr: "收入", captions: "林舟: 华东")
        XCTAssertFalse(i.contains("从出现到翻走"))
    }

    static func image(gray: CGFloat) -> CGImage? {
        guard let ctx = CGContext(data: nil, width: 320, height: 180, bitsPerComponent: 8, bytesPerRow: 0,
                                  space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return nil }
        ctx.setFillColor(gray: gray, alpha: 1); ctx.fill(CGRect(x: 0, y: 0, width: 320, height: 180))
        return ctx.makeImage()
    }

    func testOldMeetingStateDecodes() throws {
        let old = #"{"topic":"预算","points":[],"decided":[],"open":[],"updatedAt":12,"lines":3}"#
        let s = try JSONDecoder().decode(MeetingState.self, from: Data(old.utf8))
        XCTAssertEqual(s.topic, "预算")
        XCTAssertEqual(s.screen, "")
        XCTAssertEqual(s.pages, 0)
    }

    func testCaptionsAroundAndRecapIncludesScreen() async {
        let t0 = Date().addingTimeInterval(-600)
        let box = TextBox()
        let c = MeetingCompanion(settings: .load(UserDefaults(suiteName: "screen-\(UUID().uuidString)")!), names: [],
                                 title: "测试会", attendees: [], started: t0,
                                 ask: { _, user, _, _ in
                                     box.set(user)
                                     return #"{"topic":"收入","points":[],"decided":[],"open":[],"screen":"第 1 页讲收入"}"#
                                 })
        _ = await c.add(Caption(source: .remote, text: "很早的一句", isFinal: true, seconds: 0), at: 10)
        _ = await c.add(Caption(source: .remote, text: "看这页收入", isFinal: true, seconds: 0), at: 300)
        _ = await c.add(Caption(source: .me, text: "好的", isFinal: true, seconds: 0), at: 330)
        let around = await c.captions(around: 320)
        XCTAssertTrue(around.contains("看这页收入"))
        XCTAssertTrue(around.contains("我: 好的"))
        XCTAssertFalse(around.contains("很早的一句"))

        var p = ScreenPage(id: 1, no: 1, at: 310, file: "", ocr: ""); p.kind = "slide"; p.title = "收入"; p.summary = "增长 18%"
        await c.setScreen([p])
        let s = await c.refresh(force: true)
        XCTAssertEqual(s.screen, "第 1 页讲收入")
        XCTAssertEqual(s.pages, 1)
        XCTAssertTrue(box.get().contains("《收入》：增长 18%"))
        let span = await c.captions(from: 290, to: 310)
        XCTAssertTrue(span.contains("看这页收入"))
        XCTAssertFalse(span.contains("好的"))
    }

    /// 「到哪了」用 Claude / GPT：请求体按各自的格式。
    func testRecapAskBodies() {
        let a = MeetingCompanion.askBody(model: "claude-sonnet-5-5", system: "S", user: "U", maxTokens: 1500, effort: "low")
        XCTAssertEqual(a["system"] as? String, "S")
        XCTAssertNil(a["response_format"])
        XCTAssertEqual((a["messages"] as? [[String: Any]])?.count, 1)
        let g = MeetingCompanion.askBody(model: "gpt-6.2-sol", system: "S", user: "U", maxTokens: 1500, effort: "low")
        XCTAssertEqual((g["response_format"] as? [String: String])?["type"], "json_object")
        XCTAssertEqual((g["messages"] as? [[String: Any]])?.first?["role"] as? String, "system")
        XCTAssertNotNil(g["reasoning_effort"])
        XCTAssertEqual(MeetingCompanion.askBody(model: "gpt-5.4-mini", system: "S", user: "U", maxTokens: 10, effort: "none")["reasoning_effort"] as? String, "none")
        XCTAssertTrue(CompanionSettings.recapModels.contains { $0.id == CompanionSettings.defaultRecapModel })
    }
}

private final class TextBox: @unchecked Sendable {
    private let l = NSLock(); private var v = ""
    func set(_ s: String) { l.lock(); v = s; l.unlock() }
    func get() -> String { l.lock(); defer { l.unlock() }; return v }
}
