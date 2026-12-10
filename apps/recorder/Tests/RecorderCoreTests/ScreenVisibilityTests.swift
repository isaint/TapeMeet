import CoreGraphics
import XCTest
@testable import RecorderCore

/// 2.20.2：会议窗口看不看得到、没看到的时间段进记录。
final class ScreenVisibilityTests: XCTestCase {
    let screen = CGRect(x: 0, y: 0, width: 1920, height: 1080)
    let win = CGRect(x: 100, y: 100, width: 1000, height: 600)

    func testFractions() {
        XCTAssertEqual(WindowVisibility.fractions(win, above: [], screens: [screen]).visible, 1, accuracy: 0.001)
        // 完全盖住
        let all = WindowVisibility.fractions(win, above: [CGRect(x: 0, y: 0, width: 1500, height: 900)], screens: [screen])
        XCTAssertEqual(all.inScreen, 1, accuracy: 0.001)
        XCTAssertEqual(all.visible, 0, accuracy: 0.001)
        // 露出右边 30 px 一条（实测这样 Chromium 还在刷新）
        let strip = WindowVisibility.fractions(win, above: [CGRect(x: 0, y: 0, width: 1070, height: 900)], screens: [screen])
        XCTAssertGreaterThan(strip.visible, WindowVisibility.minVisible)
        // 两个窗口拼起来盖住
        let two = WindowVisibility.fractions(win, above: [CGRect(x: 0, y: 0, width: 700, height: 900), CGRect(x: 600, y: 0, width: 900, height: 900)], screens: [screen])
        XCTAssertEqual(two.visible, 0, accuracy: 0.001)
        // 大半拖出屏幕、整个拖出屏幕；副屏上算在屏幕里
        XCTAssertEqual(WindowVisibility.fractions(CGRect(x: 1820, y: 100, width: 1000, height: 600), above: [], screens: [screen]).inScreen, 0.1, accuracy: 0.02)
        XCTAssertEqual(WindowVisibility.fractions(CGRect(x: 3000, y: 100, width: 1000, height: 600), above: [], screens: [screen]).inScreen, 0)
        XCTAssertEqual(WindowVisibility.fractions(CGRect(x: 2000, y: 100, width: 1000, height: 600), above: [],
                                                  screens: [screen, CGRect(x: 1920, y: 0, width: 2560, height: 1440)]).visible, 1, accuracy: 0.001)
    }

    func testAssess() {
        XCTAssertEqual(WindowVisibility.assess(frameGap: 12, appHidden: false, cgOnScreen: false, inScreen: 0, visible: 0, throttles: false), .minimized)
        XCTAssertEqual(WindowVisibility.assess(frameGap: 12, appHidden: true, cgOnScreen: false, inScreen: 0, visible: 0, throttles: true), .hidden)
        XCTAssertEqual(WindowVisibility.assess(frameGap: 0.5, appHidden: false, cgOnScreen: true, inScreen: 1, visible: 0, throttles: true), .covered)
        XCTAssertEqual(WindowVisibility.assess(frameGap: 0.5, appHidden: false, cgOnScreen: true, inScreen: 0, visible: 0, throttles: true), .offscreen)
        // 原生窗口挡住了也照样能截
        XCTAssertNil(WindowVisibility.assess(frameGap: 0.5, appHidden: false, cgOnScreen: true, inScreen: 1, visible: 0, throttles: false))
        XCTAssertNil(WindowVisibility.assess(frameGap: 0.5, appHidden: false, cgOnScreen: true, inScreen: 1, visible: 0.04, throttles: true))
        // 帧在来、但 CGWindowList 说不在当前桌面（全屏 Space 里）：几何不可信，不报
        XCTAssertNil(WindowVisibility.assess(frameGap: 0.5, appHidden: false, cgOnScreen: false, inScreen: 1, visible: 0, throttles: true))
    }

    func testThrottlingApps() {
        XCTAssertTrue(WindowVisibility.throttlesWhenCovered(bundleID: "com.microsoft.teams2"))
        XCTAssertTrue(WindowVisibility.throttlesWhenCovered(bundleID: "com.electron.lark"))
        XCTAssertTrue(WindowVisibility.throttlesWhenCovered(bundleID: "com.google.Chrome"))
        XCTAssertFalse(WindowVisibility.throttlesWhenCovered(bundleID: "us.zoom.xos"))
        XCTAssertFalse(WindowVisibility.throttlesWhenCovered(bundleID: "com.tencent.meeting"))
    }

    /// 看不到期间不收帧（冻住的旧画面不算翻页）；时间段写进 pages.json；短的不记。
    func testSessionGaps() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("screen-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: dir) }
        let s = ScreenSession(dir: dir, title: "测试会", look: nil, dwell: 0.3, context: { _, _ in "" }, changed: { _ in })
        let a = try XCTUnwrap(ScreenTests.image(gray: 0.2)), b = try XCTUnwrap(ScreenTests.image(gray: 0.8))
        for i in 0 ..< 3 { await s.frame(a, at: Double(i)) }
        await s.blind(.covered, at: 10)
        for i in 11 ..< 14 { await s.frame(b, at: Double(i)) }       // 挡住时送来的帧不算
        var pages = await s.pages
        XCTAssertEqual(pages.count, 1)
        await s.blind(.covered, at: 12)                               // 重复调不另起一段
        await s.seen(at: 40)
        await s.blind(.minimized, at: 50)
        await s.seen(at: 52)                                          // 2 秒：不记
        await s.blind(.hidden, at: 60)
        await s.blind(.hidden, at: 70)
        pages = await s.finish(timeout: 1)
        let gaps = await s.gaps
        XCTAssertEqual(gaps, [ScreenGap(at: 10, end: 40, reason: .covered), ScreenGap(at: 60, end: 70, reason: .hidden)])
        let obj = try XCTUnwrap(try JSONSerialization.jsonObject(with: Data(contentsOf: dir.appendingPathComponent("pages.json"))) as? [String: Any])
        XCTAssertEqual((obj["gaps"] as? [Any])?.count, 2)
    }

    func testGapInCaptionLog() {
        let log = CaptionLog()
        log.add(Caption(source: .remote, text: "先看收入", isFinal: true, seconds: 10, speaker: "林舟"))
        log.add(Caption(source: .remote, text: "下一页是成本", isFinal: true, seconds: 90, speaker: "林舟"))
        var p = ScreenPage(id: 1, no: 1, at: 20, file: "", ocr: ""); p.kind = "slide"; p.title = "收入"
        log.setScreen([p], dir: nil)
        log.setScreenGaps([ScreenGap(at: 30, end: 75, reason: .minimized)])
        let md = log.markdown(title: "测试会", app: "Teams", started: Date(), stem: "x")
        let a = md.range(of: "第 1 页 · 收入")!.lowerBound, b = md.range(of: "这段没看到共享屏幕")!.lowerBound, c = md.range(of: "下一页是成本")!.lowerBound
        XCTAssertTrue(a < b && b < c)
        XCTAssertTrue(md.contains("会议窗口最小化了或在别的桌面，约 00:45"))
    }
}
