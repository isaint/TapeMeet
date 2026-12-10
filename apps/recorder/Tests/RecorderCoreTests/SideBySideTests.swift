import CoreGraphics
import XCTest
@testable import RecorderCore

/// 2.31：会议窗口 + 会中助手一屏两栏
final class SideBySideTests: XCTestCase {
    let mac = CGRect(x: 0, y: 25, width: 1728, height: 1080)          // 左上角原点，去掉菜单栏

    func testTilesMeetingLeftAndPanelRightFillingScreen() {
        let p = SideBySide.plan(meeting: CGRect(x: 200, y: 100, width: 1100, height: 700), screen: mac, canMoveMeeting: true)
        XCTAssertEqual(p.panel.width, 576)                              // 2.35：1728 × 1/3（会议 2/3）
        XCTAssertEqual(p.meeting, CGRect(x: 0, y: 25, width: 1728 - 576, height: 1080))
        XCTAssertEqual(p.panel.minX, p.meeting!.maxX)
        XCTAssertEqual(p.panel.maxX, mac.maxX)
        XCTAssertEqual(p.panel.height, mac.height)
    }

    func testWithoutPermissionOnlyPanelFollowsMeeting() {
        let m = CGRect(x: 100, y: 80, width: 900, height: 700)
        let p = SideBySide.plan(meeting: m, screen: mac, canMoveMeeting: false)
        XCTAssertNil(p.meeting)
        XCTAssertEqual(p.panel, CGRect(x: 1000, y: 80, width: 576, height: 700))
        // 会议窗口靠右，右边放不下：贴屏幕右边
        let q = SideBySide.plan(meeting: CGRect(x: 600, y: 80, width: 1100, height: 700), screen: mac, canMoveMeeting: false)
        XCTAssertEqual(q.panel.maxX, mac.maxX)
    }

    func testFullScreenAndNarrowScreenDoNotMoveMeeting() {
        XCTAssertNil(SideBySide.plan(meeting: mac, screen: mac, canMoveMeeting: true, fullScreen: true).meeting)
        let small = CGRect(x: 0, y: 25, width: 1180, height: 760)
        let p = SideBySide.plan(meeting: CGRect(x: 0, y: 25, width: 1180, height: 760), screen: small, canMoveMeeting: true)
        XCTAssertNil(p.meeting)
        XCTAssertEqual(p.panel.width, SideBySide.minPanel)
        XCTAssertEqual(p.panel.maxX, small.maxX)
    }

    func testShareOptions() {
        let k = CGRect(x: 0, y: 25, width: 1920, height: 1050)             // 4K 显示器按 1920 宽
        let p = SideBySide.plan(meeting: k, screen: k, canMoveMeeting: true)
        XCTAssertEqual(p.panel.width, 640)
        XCTAssertEqual(p.meeting?.width, 1280, "meeting gets 2/3")
        XCTAssertEqual(SideBySide.plan(meeting: k, screen: k, canMoveMeeting: true, share: 0.5).panel.width, 960)
        XCTAssertEqual(SideBySide.panelWidth(screen: CGRect(x: 0, y: 0, width: 1280, height: 800)), 500, "clamped to min")
    }

    func testMovedToleranceAndFlip() {
        XCTAssertFalse(SideBySide.moved(CGRect(x: 0, y: 0, width: 100, height: 100), CGRect(x: 3, y: 2, width: 101, height: 100)))
        XCTAssertTrue(SideBySide.moved(CGRect(x: 0, y: 0, width: 100, height: 100), CGRect(x: 30, y: 0, width: 100, height: 100)))
        XCTAssertEqual(SideBySide.flip(CGRect(x: 10, y: 25, width: 100, height: 200), primaryHeight: 1117),
                       CGRect(x: 10, y: 892, width: 100, height: 200))
    }

    /// 2.36：两栏当一个窗口：拖中间分隔线两边一起变
    func testDividerAndFill() {
        // 会议窗口改窄 → 助手补满右边
        XCTAssertEqual(SideBySide.fill(meeting: CGRect(x: 0, y: 25, width: 1000, height: 1080), screen: mac),
                       CGRect(x: 1000, y: 25, width: 728, height: 1080))
        XCTAssertNil(SideBySide.fill(meeting: CGRect(x: 0, y: 25, width: 1500, height: 1080), screen: mac), "too narrow")
        XCTAssertNil(SideBySide.fill(meeting: CGRect(x: 300, y: 25, width: 900, height: 1080), screen: mac), "moved off the edge")
        // 助手左边往左拖 → 会议窗口变窄
        XCTAssertEqual(SideBySide.divider(panel: CGRect(x: 1100, y: 25, width: 628, height: 1080), screen: mac),
                       CGRect(x: 0, y: 25, width: 1100, height: 1080))
        XCTAssertNil(SideBySide.divider(panel: CGRect(x: 600, y: 200, width: 600, height: 700), screen: mac), "dragged away")
        XCTAssertEqual(SideBySide.share(panelWidth: 864, screen: mac), 0.5)
        XCTAssertEqual(SideBySide.share(panelWidth: 100, screen: mac), 0.25)
    }
}
