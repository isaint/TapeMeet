import CoreGraphics
import Foundation
@testable import RecorderCore
import XCTest

/// 2.51：会中助手「我自己摆」——按屏幕记住人摆的位置；会议在别的桌面时只跟一次。
final class DockLayoutTests: XCTestCase {
    let laptop = CGRect(x: 0, y: 25, width: 1512, height: 920)          // 可用区域（左上角原点）
    let external = CGRect(x: 1512, y: 0, width: 2560, height: 1415)

    func defaults() -> UserDefaults { UserDefaults(suiteName: "dock-layout-\(UUID().uuidString)")! }

    func testFirstTimeSitsBesideMeetingWithoutMovingIt() {
        let meeting = CGRect(x: 1600, y: 100, width: 1400, height: 900)
        let p = DockLayout.panel(saved: nil, meeting: meeting, screen: external)
        XCTAssertTrue(external.contains(p))
        XCTAssertGreaterThanOrEqual(p.minX, meeting.maxX - 1)          // 贴在会议窗口右边，不压住会议画面
    }

    func testSavedLayoutWinsAndIsClampedIntoScreen() {
        let saved = CGRect(x: 3800, y: 50, width: 600, height: 1300)    // 右边出界了（换过分辨率）
        let p = DockLayout.panel(saved: saved, meeting: .zero, screen: external)
        XCTAssertEqual(p.width, 600)
        XCTAssertEqual(p.maxX, external.maxX)
        XCTAssertTrue(external.contains(p))
        // 太小的记录不用
        let tiny = DockLayout.panel(saved: CGRect(x: 1600, y: 0, width: 80, height: 80), meeting: CGRect(x: 1512, y: 0, width: 1500, height: 1000), screen: external)
        XCTAssertGreaterThan(tiny.width, 200)
    }

    func testSavedMeetingOnlyIfOnThisScreen() {
        XCTAssertNil(DockLayout.meeting(saved: CGRect(x: 0, y: 25, width: 1000, height: 800), screen: external))
        XCTAssertNil(DockLayout.meeting(saved: nil, screen: external))
        let m = DockLayout.meeting(saved: CGRect(x: 1512, y: 0, width: 1700, height: 1415), screen: external)
        XCTAssertEqual(m, CGRect(x: 1512, y: 0, width: 1700, height: 1415))
    }

    func testPerScreenRoundTrip() {
        let d = defaults()
        let kLaptop = DockLayout.key(screen: CGRect(x: 0, y: 0, width: 1512, height: 982))
        let kExt = DockLayout.key(screen: CGRect(x: 1512, y: 0, width: 2560, height: 1440))
        XCTAssertNotEqual(kLaptop, kExt)
        DockLayout.save(.init(panel: CGRect(x: 1000, y: 30, width: 500, height: 900), meeting: CGRect(x: 0, y: 25, width: 1000, height: 900)), for: kLaptop, d)
        DockLayout.save(.init(panel: CGRect(x: 3200, y: 0, width: 870, height: 1400), meeting: nil), for: kExt, d)
        let all = DockLayout.load(d)
        XCTAssertEqual(all[kLaptop]?.meeting, CGRect(x: 0, y: 25, width: 1000, height: 900))
        XCTAssertEqual(all[kExt]?.panel.width, 870)
        XCTAssertNil(all[kExt]?.meeting)
        // 只拖了助手：会议窗口那一半留着
        DockLayout.update(panel: CGRect(x: 900, y: 30, width: 600, height: 900), for: kLaptop, d)
        XCTAssertEqual(DockLayout.load(d)[kLaptop]?.panel.minX, 900)
        XCTAssertEqual(DockLayout.load(d)[kLaptop]?.meeting, CGRect(x: 0, y: 25, width: 1000, height: 900))
        DockLayout.forget(d)
        XCTAssertTrue(DockLayout.load(d).isEmpty)
    }

    func testStandaloneRoomRecordingGoesTopRightOfThatScreen() {
        let r = DockLayout.standalone(saved: nil, screen: external)
        XCTAssertTrue(external.contains(r))
        XCTAssertGreaterThan(r.minX, external.midX - 200)
        let saved = CGRect(x: 1600, y: 200, width: 700, height: 800)
        XCTAssertEqual(DockLayout.standalone(saved: saved, screen: external), saved)
    }

    // MARK: 换桌面

    func testFollowsOnlyOnSwitchIntoMeetingDesktop() {
        var f = SpaceFollow()
        let t0 = Date(timeIntervalSince1970: 1_000)
        XCTAssertTrue(f.shouldFollow(onScreen: true, now: t0))                       // 切到会议桌面：跟一次
        for i in 1...20 { XCTAssertFalse(f.shouldFollow(onScreen: true, now: t0 + Double(i) * 0.5)) }   // 一直在：不再拉
        XCTAssertFalse(f.shouldFollow(onScreen: false, now: t0 + 11))                // 切走：不跟着人走
        XCTAssertTrue(f.shouldFollow(onScreen: true, now: t0 + 20))                  // 再切回来：跟一次
    }

    func testFlappingIsRateLimited() {
        var f = SpaceFollow()
        let t0 = Date(timeIntervalSince1970: 2_000)
        var moves = 0
        // Teams 会议窗口和主窗口在两个桌面：每 0.5 秒一会儿在一会儿不在，40 秒
        for i in 0..<80 where f.shouldFollow(onScreen: i % 2 == 0, now: t0 + Double(i) * 0.5) { moves += 1 }
        XCTAssertLessThanOrEqual(moves, 4)                                           // 以前是每次都挪（一场会 146 次）
        XCTAssertGreaterThanOrEqual(moves, 1)
    }
}
