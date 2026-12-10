import Foundation
@testable import RecorderCore
import XCTest

/// 2.20：录音时自动找会议窗口。
final class MeetingWindowPickerTests: XCTestCase {
    typealias C = MeetingWindowPicker.Candidate
    let teams = MeetingWindowPicker.Target(appName: "Microsoft Teams", pid: 100, bundleID: "com.microsoft.teams2")

    func w(_ id: UInt32, _ title: String, pid: Int32 = 100, owner: String = "Microsoft Teams", bundle: String = "com.microsoft.teams2",
           w: Double = 1200, h: Double = 800, on: Bool = true, layer: Int = 0) -> C {
        C(id: id, pid: pid, bundleID: bundle, owner: owner, title: title, width: w, height: h, onScreen: on, layer: layer)
    }

    /// 会议窗口比更大的日历页签优先；别的 App、小浮窗、非 0 层不要。
    func testPicksMeetingWindow() {
        let all = [
            w(1, "Calendar | Microsoft Teams", w: 1800, h: 1100),
            w(2, "产品周会 | Microsoft Teams", w: 1000, h: 700, on: false),
            w(3, "产品周会 | Microsoft Teams", w: 300, h: 150),                 // 共享时的小控制条
            w(4, "", w: 1600, h: 1000, layer: 3),
            w(5, "Safari", pid: 200, owner: "Safari", bundle: "com.apple.Safari", w: 2000, h: 1200),
        ]
        XCTAssertEqual(MeetingWindowPicker.pick(all, for: teams)?.id, 2)
    }

    /// 没有会议标题时：在屏幕上的、大的那个。
    func testFallsBackToLargestOnScreen() {
        let all = [w(1, "", w: 900, h: 600), w(2, "", w: 1400, h: 900), w(3, "", w: 2000, h: 1200, on: false)]
        XCTAssertEqual(MeetingWindowPicker.pick(all, for: teams)?.id, 2)
    }

    /// 只有 App 名（本地化名 / 没有进程号）也能认出来；辅助进程的 Bundle ID 也算。
    func testBelongsByOwnerAndBundle() {
        let byName = MeetingWindowPicker.Target(appName: "Microsoft Teams (work or school)")
        XCTAssertEqual(MeetingWindowPicker.pick([w(7, "周会 | Microsoft Teams", pid: 9)], for: byName)?.id, 7)
        let byBundle = MeetingWindowPicker.Target(appName: "", bundleID: "us.zoom.xos")
        let z = w(8, "Zoom Meeting", pid: 9, owner: "zoom.us", bundle: "us.zoom.xos.helper")
        XCTAssertEqual(MeetingWindowPicker.pick([z], for: byBundle)?.id, 8)
        XCTAssertNil(MeetingWindowPicker.pick([w(9, "x", pid: 1, owner: "Notes", bundle: "com.apple.Notes")], for: teams))
    }

    /// 已经在看的窗口还在就不来回跳；不见了或者出现了高一档的会议窗口才换。
    func testShouldSwitch() {
        let idle = w(1, "Chat | Microsoft Teams"), plain = w(2, ""), plain2 = w(3, "", w: 1900, h: 1100)
        let meet = w(4, "产品周会 | Microsoft Teams")
        XCTAssertTrue(MeetingWindowPicker.shouldSwitch(from: nil, to: plain, all: [plain], target: teams))
        XCTAssertFalse(MeetingWindowPicker.shouldSwitch(from: plain, to: plain2, all: [plain, plain2], target: teams))
        XCTAssertTrue(MeetingWindowPicker.shouldSwitch(from: idle, to: meet, all: [idle, meet], target: teams))
        XCTAssertTrue(MeetingWindowPicker.shouldSwitch(from: meet, to: plain, all: [plain], target: teams))
        XCTAssertFalse(MeetingWindowPicker.shouldSwitch(from: meet, to: meet, all: [meet], target: teams))
        XCTAssertFalse(MeetingWindowPicker.shouldSwitch(from: meet, to: nil, all: [], target: teams))
    }
}
