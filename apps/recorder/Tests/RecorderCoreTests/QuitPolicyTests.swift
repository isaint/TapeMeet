@testable import RecorderCore
import XCTest

/// 2.9.1：录音时拒绝别的程序发来的退出；系统注销/关机、自己的退出菜单照常。
final class QuitPolicyTests: XCTestCase {
    let me: Int32 = 500

    func testOtherProcessRefusedOnlyWhileRecording() {
        let osa = QuitPolicy.classify(senderPID: 45100, selfPID: me, senderBundleID: nil, senderName: "osascript", quitReason: nil)
        XCTAssertEqual(osa, .otherProcess(pid: 45100, bundleID: nil, name: "osascript"))
        guard case let .refuse(why) = QuitPolicy.decide(osa, recording: true) else { return XCTFail("must refuse while recording") }
        XCTAssertTrue(why.contains("osascript") && why.contains("45100"), why)
        XCTAssertEqual(QuitPolicy.decide(osa, recording: false), .allow, "idle: other apps may still quit it (installs)")
    }

    func testLogoutShutdownRestartAlwaysAllowed() {
        for r in ["logo", "rlgo", "shut", "rrst", "rest"] {
            let s = QuitPolicy.classify(senderPID: 612, selfPID: me, senderBundleID: nil, senderName: "x", quitReason: r)
            XCTAssertEqual(s, .system, r)
            XCTAssertEqual(QuitPolicy.decide(s, recording: true), .allow, r)
        }
        let lw = QuitPolicy.classify(senderPID: 612, selfPID: me, senderBundleID: "com.apple.loginwindow", senderName: "loginwindow", quitReason: nil)
        XCTAssertEqual(QuitPolicy.decide(lw, recording: true), .allow)
    }

    func testOwnQuitAllowed() {
        for pid in [me, 0] {
            let s = QuitPolicy.classify(senderPID: pid, selfPID: me, senderBundleID: nil, senderName: nil, quitReason: nil)
            XCTAssertEqual(s, .ownMenu)
            XCTAssertEqual(QuitPolicy.decide(s, recording: true), .allow)
        }
    }

    func testInstallerOrDockQuitWhileRecordingIsRefused() {
        let dock = QuitPolicy.classify(senderPID: 700, selfPID: me, senderBundleID: "com.apple.dock", senderName: "Dock", quitReason: nil)
        XCTAssertNotEqual(QuitPolicy.decide(dock, recording: true), .allow, "Dock Quit while recording: use the app's own menu (asks first)")
    }
}

/// 2.9.2：开发版和正式版分开。
final class BuildFlavorTests: XCTestCase {
    func testBundleIDFlavorMapping() {
        XCTAssertEqual(BuildFlavor.from(bundleID: "com.tapemeet.app"), .public)
        XCTAssertEqual(BuildFlavor.from(bundleID: "com.tapemeet.app.release"), .release)
        for id in ["com.tapemeet.app.dev", "tapemeet.quitguard.test", nil, ""] {
            XCTAssertEqual(BuildFlavor.from(bundleID: id), .dev, String(describing: id))
        }
    }

    func testDevDefaultsAreSafe() {
        let d = BuildFlavor.dev, p = BuildFlavor.public, r = BuildFlavor.release
        XCTAssertTrue(d.defaultRecordingsDir.path.hasSuffix("Documents/TapeMeet-dev"))
        XCTAssertTrue(p.defaultRecordingsDir.path.hasSuffix("Documents/TapeMeet"))
        XCTAssertTrue(r.defaultRecordingsDir.path.hasSuffix("Documents/TapeMeet"))
        XCTAssertEqual(p.displayName, "TapeMeet")
        XCTAssertEqual(d.displayName, "TapeMeet Dev")
        XCTAssertFalse(d.autoRecordDefault); XCTAssertTrue(p.autoRecordDefault); XCTAssertTrue(r.autoRecordDefault)
        XCTAssertFalse(d.mayRegisterLoginItem); XCTAssertTrue(p.mayRegisterLoginItem); XCTAssertTrue(r.mayRegisterLoginItem)
    }

    func testTestRunnerIsNotRelease() {
        XCTAssertEqual(BuildFlavor.current, .dev, "xctest must never act as the release recorder")
    }
}

/// 2.9.3：「对方」一路接上了但一直是数字静音时要报出来（以前麦克风有声就当正常）。
final class AppTrackDeadTests: XCTestCase {
    func testSilentAppTrackWithMicSignalBecomesMicOnly() {
        let t0 = Date(timeIntervalSince1970: 2_000_000)
        var s = RecorderStatus()
        s.recording = true; s.recordingStarted = t0; s.appTrackExpected = true; s.appConnected = true
        for i in 0..<40 { s.observe(appDBFS: -91, micDBFS: -25, now: t0.addingTimeInterval(Double(i))) }
        XCTAssertTrue(s.appTrackDead(now: t0.addingTimeInterval(40)))
        XCTAssertEqual(s.icon(now: t0.addingTimeInterval(40)), .micOnly)
    }

    func testQuietMeetingIsNotDead() {
        let t0 = Date(timeIntervalSince1970: 2_000_000)
        var s = RecorderStatus()
        s.recording = true; s.recordingStarted = t0; s.appTrackExpected = true; s.appConnected = true
        for i in 0..<40 { s.observe(appDBFS: -62, micDBFS: -25, now: t0.addingTimeInterval(Double(i))) }   // 有底噪：只是没人说话
        XCTAssertFalse(s.appTrackDead(now: t0.addingTimeInterval(40)))
        XCTAssertEqual(s.icon(now: t0.addingTimeInterval(40)), .recording)
    }

    func testBothSilentIsSilentNotDead() {
        let t0 = Date(timeIntervalSince1970: 2_000_000)
        var s = RecorderStatus()
        s.recording = true; s.recordingStarted = t0; s.appTrackExpected = true; s.appConnected = true
        for i in 0..<40 { s.observe(appDBFS: -120, micDBFS: -90, now: t0.addingTimeInterval(Double(i))) }
        XCTAssertFalse(s.appTrackDead(now: t0.addingTimeInterval(40)), "mic silent too: not an app-track fault")
        XCTAssertEqual(s.icon(now: t0.addingTimeInterval(40)), .silent)
    }

    func testLiveMicOnlyRecordingNeverDead() {
        let t0 = Date(timeIntervalSince1970: 2_000_000)
        var s = RecorderStatus()
        s.recording = true; s.recordingStarted = t0; s.appTrackExpected = false
        for i in 0..<40 { s.observe(appDBFS: -120, micDBFS: -25, now: t0.addingTimeInterval(Double(i))) }
        XCTAssertFalse(s.appTrackDead(now: t0.addingTimeInterval(40)))
    }
}
