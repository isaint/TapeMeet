import AppKit
import CoreGraphics
import AVFoundation
@testable import RecorderCore
import XCTest

final class RecorderCoreTests: XCTestCase {
    private var dir: URL!

    override func setUpWithError() throws {
        dir = FileManager.default.temporaryDirectory.appendingPathComponent("aime-recorder-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws { try? FileManager.default.removeItem(at: dir) }

    private func tone(_ hz: Float, seconds: Double, rate: Int, channels: Int) -> [Float] {
        let n = Int(seconds * Double(rate))
        var out = [Float](repeating: 0, count: n * channels)
        for i in 0..<n {
            let v = 0.3 * sin(2 * .pi * hz * Float(i) / Float(rate))
            for c in 0..<channels { out[i * channels + c] = v }
        }
        return out
    }

    private func makeWork(_ stem: String, app: Bool, mic: Bool) throws -> URL {
        let w = dir.appendingPathComponent(".\(stem).recording")
        try FileManager.default.createDirectory(at: w, withIntermediateDirectories: true)
        if app {
            let f = tone(440, seconds: 3, rate: 48000, channels: 2)
            try f.withUnsafeBytes { try Data($0).write(to: w.appendingPathComponent("app.raw")) }
        }
        if mic {
            try AudioMixer.saveWAV(samples: tone(220, seconds: 3, rate: 16000, channels: 1), sampleRate: 16000,
                                   url: w.appendingPathComponent("mic.wav"))
        }
        return w
    }

    func testFinalizeWritesSameLayoutAsAIMeetings() throws {
        let w = try makeWork("20261114_210000_microsoft_teams", app: true, mic: true)
        let r = try Recorder.finalize(work: w, stem: "20261114_210000_microsoft_teams", into: dir, appRate: 48000,
                                      appChannels: 2, micDelay: 0.1, meta: ["version": 3, "appName": "Microsoft Teams",
                                                                            "startedAt": "2026-11-14T13:00:00Z"])
        for role in ["app", "mic", "mix"] {
            XCTAssertTrue(FileManager.default.fileExists(atPath: dir.appendingPathComponent("20261114_210000_microsoft_teams_\(role).flac").path), role)
        }
        let meta = try JSONSerialization.jsonObject(with: Data(contentsOf: dir.appendingPathComponent("20261114_210000_microsoft_teams_meta.json"))) as! [String: Any]
        XCTAssertEqual(meta["appName"] as? String, "Microsoft Teams")
        XCTAssertEqual((meta["files"] as? [String: String])?["mix"], "20261114_210000_microsoft_teams_mix.flac")
        XCTAssertEqual(meta["micOnly"] as? Bool, false)
        XCTAssertEqual(r.seconds, 3.1, accuracy: 0.2)
        XCTAssertFalse(FileManager.default.fileExists(atPath: w.path), "work dir removed")
        let mix = try AVAudioFile(forReading: r.mix)
        XCTAssertEqual(mix.fileFormat.sampleRate, 16000)
        XCTAssertEqual(mix.fileFormat.channelCount, 1)
    }

    func testMicOnly() throws {
        let w = try makeWork("s1", app: false, mic: true)
        let r = try Recorder.finalize(work: w, stem: "s1", into: dir, appRate: 48000, appChannels: 2, micDelay: 0, meta: [:])
        XCTAssertTrue(r.micOnly)
        XCTAssertFalse(FileManager.default.fileExists(atPath: dir.appendingPathComponent("s1_app.flac").path))
    }

    func testNoAudioThrowsAndCleansUp() throws {
        let w = try makeWork("s2", app: false, mic: false)
        XCTAssertThrowsError(try Recorder.finalize(work: w, stem: "s2", into: dir, appRate: 48000, appChannels: 2,
                                                   micDelay: 0, meta: [:]))
        XCTAssertFalse(FileManager.default.fileExists(atPath: w.path))
    }

    func testRecoverInterruptedRecording() throws {
        _ = try makeWork("20261114_200000_live", app: true, mic: true)
        try Recorder.writeJSONStatic(["version": 3, "title": "x", "startedAt": "2026-11-14T12:00:00Z"],
                                     to: dir.appendingPathComponent(".20261114_200000_live.recording/meta.partial.json"))
        let done = Recorder(directory: dir).recoverInterrupted()
        XCTAssertEqual(done, ["20261114_200000_live"])
        let meta = try JSONSerialization.jsonObject(with: Data(contentsOf: dir.appendingPathComponent("20261114_200000_live_meta.json"))) as! [String: Any]
        XCTAssertEqual(meta["recovered"] as? Bool, true)
        XCTAssertNotNil(meta["stoppedAt"])
    }

    func testSlugAndStamp() {
        XCTAssertEqual(Recorder.slug("Microsoft Teams"), "microsoft_teams")
        XCTAssertEqual(Recorder.slug("腾讯会议"), "腾讯会议")
        XCTAssertEqual(Recorder.slug("  "), "meeting")
        XCTAssertEqual(Recorder.downmix([1, 3, 5, 7], channels: 2), [2, 6])
    }

    func testWatcherDefaultsExcludeWeChat() {
        XCTAssertFalse(MeetingWatcher.defaultApps.contains("WeChat"))
        XCTAssertTrue(MeetingWatcher.allApps.contains("WeChat"))
        XCTAssertTrue(MeetingWatcher.defaultApps.contains("Microsoft Teams"))
    }
}

final class CaptionLogTests: XCTestCase {
    func testOnlyFinalLinesAndLocalCopy() throws {
        let recs = FileManager.default.temporaryDirectory.appendingPathComponent("recs-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: recs, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: recs) }
        let log = CaptionLog()
        log.add(Caption(source: .remote, text: "临时", isFinal: false, seconds: 1))
        log.add(Caption(source: .remote, text: "你好", isFinal: true, seconds: 1))
        log.add(Caption(source: .me, text: "收到", isFinal: true, seconds: 3))
        XCTAssertEqual(log.count, 2)
        let d = Date(timeIntervalSince1970: 1_794_700_000)
        _ = log.save(title: "周会/A", app: "Microsoft Teams", started: d, stem: "s", recordings: recs, vault: nil)
        let text = try String(contentsOf: recs.appendingPathComponent("s_captions.md"), encoding: .utf8)
        XCTAssertTrue(text.contains("**对方**") && text.contains("你好") && !text.contains("临时"))
    }

    func testNoVaultStillWritesLocalCopy() throws {
        let recs = FileManager.default.temporaryDirectory.appendingPathComponent("r-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: recs, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: recs) }
        let log = CaptionLog()
        log.add(Caption(source: .me, text: "a", isFinal: true, seconds: 0))
        XCTAssertNil(log.save(title: "t", app: "x", started: Date(), stem: "s", recordings: recs, vault: nil))
        XCTAssertTrue(FileManager.default.fileExists(atPath: recs.appendingPathComponent("s_captions.md").path))
    }

    @available(macOS 26.0, *)
    func testPCMConversion() throws {
        let fmt = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000, channels: 1, interleaved: false)!
        let b = LiveCaptioner.pcm([0, 0.5, -1, 2], format: fmt)!
        XCTAssertEqual(b.frameLength, 4)
        XCTAssertEqual(b.int16ChannelData![0][1], 16383)
        XCTAssertEqual(b.int16ChannelData![0][3], 32767, "clipped")
    }
}

final class DetectionTests: XCTestCase {
    private func win(_ owner: String, _ title: String, pid: Int32 = 4242) -> [String: Any] {
        [kCGWindowOwnerName as String: owner, kCGWindowName as String: title, kCGWindowOwnerPID as String: pid,
         kCGWindowLayer as String: 0, kCGWindowBounds as String: ["X": CGFloat(0), "Y": CGFloat(0), "Width": CGFloat(1200), "Height": CGFloat(800)]]
    }

    func testTeamsMeetingWindowDetectedAfterTwoPolls() {
        let d = MeetingDetector(patterns: [AppMeetingPattern.teams])
        d.windowListProvider = { [self.win("Microsoft Teams", "周会 | Microsoft Teams")] }
        XCTAssertNil(d.checkOnce(), "needs confirmation")
        let m = d.checkOnce()
        XCTAssertEqual(m?.pattern.appName, "Microsoft Teams")
        XCTAssertTrue(d.isMeetingActive(m!))
        d.windowListProvider = { [self.win("Microsoft Teams", "Chat | Microsoft Teams")] }
        XCTAssertFalse(d.isMeetingActive(m!), "idle tab = meeting ended")
    }

    func testIdleTeamsAndTencentNotDetected() {
        let d = MeetingDetector(patterns: [AppMeetingPattern.teams, AppMeetingPattern.tencentMeeting])
        d.windowListProvider = { [self.win("Microsoft Teams", "Calendar | Microsoft Teams"), self.win("腾讯会议", "腾讯会议")] }
        XCTAssertNil(d.checkOnce()); XCTAssertNil(d.checkOnce())
    }

    func testTencentMeetingDetected() {
        let d = MeetingDetector(patterns: [AppMeetingPattern.tencentMeeting])
        d.windowListProvider = { [self.win("腾讯会议", "周例会 - 腾讯会议")] }
        _ = d.checkOnce()
        XCTAssertEqual(d.checkOnce()?.pattern.appName, "TencentMeeting")
    }

    /// 2.30.1：钉钉 8.x 会中的电源断言（11-23 实机抓的）：主进程 "start conf"，内置 Tblive "dtconf video activity"。
    func testDingTalkConferenceAssertionsDetected() {
        let d = PowerAssertionDetector(patterns: PowerAssertionDetector.defaultPatterns.filter { $0.appName == "DingTalk" })
        d.windowListProvider = { [] }
        let inCall: [Int32: [[String: Any]]] = [
            22596: [["Process Name": "DingTalk", "AssertName": "start conf", "AssertType": "PreventUserIdleSystemSleep"]],
            23438: [["Process Name": "Tblive", "AssertName": "dtconf video activity", "AssertType": "NoDisplaySleepAssertion"]]]
        d.assertionProvider = { inCall }
        XCTAssertNil(d.checkOnce(), "needs confirmation")
        let m = d.checkOnce()
        XCTAssertEqual(m?.pattern.appName, "DingTalk")
        XCTAssertTrue(d.isMeetingActive(m!))
        d.assertionProvider = { [22596: [["Process Name": "DingTalk", "AssertName": "sync", "AssertType": "PreventUserIdleSystemSleep"]]] }
        XCTAssertFalse(d.isMeetingActive(m!), "assertions gone = meeting ended")
    }
}

final class IconTests: XCTestCase {
    func testIconStates() {
        let t0 = Date(timeIntervalSince1970: 1_000_000)
        var s = RecorderStatus()
        XCTAssertEqual(s.icon(now: t0), .idle)
        s.autoWatch = true
        XCTAssertEqual(s.icon(now: t0), .watching)
        s.recording = true; s.recordingStarted = t0; s.appTrackExpected = true; s.appConnected = true
        s.observe(appDBFS: -30, micDBFS: -80, now: t0)
        XCTAssertEqual(s.icon(now: t0.addingTimeInterval(5)), .recording)
        XCTAssertEqual(s.icon(now: t0.addingTimeInterval(25)), .silent, "20 s without signal")
        s.observe(appDBFS: -90, micDBFS: -40, now: t0.addingTimeInterval(26))
        XCTAssertEqual(s.icon(now: t0.addingTimeInterval(27)), .recording)
        s.appConnected = false
        XCTAssertEqual(s.icon(now: t0.addingTimeInterval(27)), .micOnly)
        s.appTrackExpected = false
        XCTAssertEqual(s.icon(now: t0.addingTimeInterval(27)), .recording, "live mic-only recording is normal")
        s.saving = true
        XCTAssertEqual(s.icon(now: t0), .saving)
        s = RecorderStatus(); s.autoWatch = true; s.lastError = t0
        XCTAssertEqual(s.icon(now: t0.addingTimeInterval(60)), .failed)
        XCTAssertEqual(s.icon(now: t0.addingTimeInterval(700)), .watching, "error fades after 10 min")
    }

    func testAllSymbolsExist() {
        for i in RecorderIcon.allCases {
            XCTAssertNotNil(NSImage(systemSymbolName: i.symbol, accessibilityDescription: nil), i.symbol)
        }
    }
}

/// 2.8：手动停止自动录的会议后，这场会议结束前不再自动录；结束后恢复。
final class DismissTests: XCTestCase {
    private func win(_ owner: String, _ title: String) -> [String: Any] {
        [kCGWindowOwnerName as String: owner, kCGWindowName as String: title, kCGWindowOwnerPID as String: Int32(1),
         kCGWindowLayer as String: 0, kCGWindowBounds as String: ["X": CGFloat(0), "Y": CGFloat(0), "Width": CGFloat(1200), "Height": CGFloat(800)]]
    }

    func testManualStopDoesNotRestartUntilMeetingEnds() {
        let d = MeetingDetector(patterns: [AppMeetingPattern.teams])
        d.windowListProvider = { [self.win("Microsoft Teams", "周会 | Microsoft Teams")] }
        let w = MeetingWatcher(detector: d)
        XCTAssertNil(w.poll()); XCTAssertNotNil(w.poll(), "detected after two polls")
        w.dismiss()
        XCTAssertEqual(w.skippedApp, "Microsoft Teams")
        for _ in 0..<5 { XCTAssertNil(w.poll(), "same meeting still open: no auto restart") }
        d.windowListProvider = { [self.win("Microsoft Teams", "Chat | Microsoft Teams")] }
        XCTAssertNil(w.poll())
        XCTAssertNil(w.skippedApp, "meeting ended: skip cleared")
        Thread.sleep(forTimeInterval: 5.2)                 // detector cooldown after a stop (app polls every 5 s)
        d.windowListProvider = { [self.win("Microsoft Teams", "下一场 | Microsoft Teams")] }
        XCTAssertNil(w.poll()); XCTAssertNotNil(w.poll(), "next meeting records again")
    }

    func testUndoDismissAllowsRecordingAgain() {
        let d = MeetingDetector(patterns: [AppMeetingPattern.teams])
        d.windowListProvider = { [self.win("Microsoft Teams", "周会 | Microsoft Teams")] }
        let w = MeetingWatcher(detector: d)
        _ = w.poll(); _ = w.poll(); w.dismiss()
        let m = w.undoDismiss()
        XCTAssertEqual(m?.appName, "Microsoft Teams", "returns the meeting to start right away")
        XCTAssertNil(w.skippedApp)
        XCTAssertTrue(w.stillActive(), "watcher tracks it again, so it auto-stops when the meeting ends")
    }

    func testDetectNowFindsMeetingWithoutWaitingForPolls() {
        let d = MeetingDetector(patterns: [AppMeetingPattern.teams])
        d.windowListProvider = { [self.win("Microsoft Teams", "周会 | Microsoft Teams")] }
        let w = MeetingWatcher(detector: d)
        XCTAssertEqual(w.detectNow()?.appName, "Microsoft Teams", "one key press finds the open meeting at once")
        XCTAssertTrue(w.stillActive(), "tracked, so it auto-stops when the meeting ends")
        XCTAssertNil(w.poll(), "already current: the poll loop doesn't start it twice")
        w.dismiss()
        XCTAssertEqual(w.detectNow()?.appName, "Microsoft Teams", "a skipped meeting comes back")
        XCTAssertNil(w.skippedApp)
    }

    func testDetectNowNilWithoutMeetingWindow() {
        let d = MeetingDetector(patterns: [AppMeetingPattern.teams])
        d.windowListProvider = { [self.win("Microsoft Teams", "Chat | Microsoft Teams")] }
        XCTAssertNil(MeetingWatcher(detector: d).detectNow(), "no meeting: caller records live")
    }

    func testRouterProviderIsNilUntilAttached() {
        let r = CaptionRouter()
        let p = r.provider(for: .remote)
        XCTAssertNil(p())
        r.set(.remote, { _ in })
        XCTAssertNotNil(p()); XCTAssertTrue(r.isAttached)
        r.clear()
        XCTAssertNil(p()); XCTAssertFalse(r.isAttached)
    }
}

/// 2.31：只录线上会议里的我
final class MicGateTests: XCTestCase {
    func testMeetingMicOpenMatchesFamilies() {
        let dt = "5ZSL2CJU2T.com.dingtalk.mac"
        XCTAssertTrue(MicGate.meetingMicOpen(inputs: ["5ZSL2CJU2T.com.dingtalk.mac.tblive"], meetingBundle: dt), "钉钉会议走内置 tblive")
        XCTAssertFalse(MicGate.meetingMicOpen(inputs: ["com.meetingtranscriber.app", "com.apple.Siri"], meetingBundle: dt))
        XCTAssertTrue(MicGate.meetingMicOpen(inputs: ["com.microsoft.teams2.helper"], meetingBundle: "com.microsoft.teams2"))
        XCTAssertTrue(MicGate.meetingMicOpen(inputs: ["com.bytedance.lark.helper"], meetingBundle: "com.electron.lark"))
        XCTAssertFalse(MicGate.meetingMicOpen(inputs: ["us.zoom.xos"], meetingBundle: "com.microsoft.teams2"))
        XCTAssertFalse(MicGate.meetingMicOpen(inputs: ["us.zoom.xos"], meetingBundle: ""))
    }

    func testGateArmsOnlyAfterMicSeenAndNeedsTwoClosedPolls() {
        var g = MicGate()
        let t0 = Date()
        XCTAssertFalse(g.update(meetingMicOpen: false, now: t0), "never saw the app use the mic: don't gate")
        XCTAssertFalse(g.update(meetingMicOpen: false, now: t0.addingTimeInterval(1)))
        XCTAssertFalse(g.update(meetingMicOpen: true, now: t0.addingTimeInterval(2)))
        XCTAssertFalse(g.update(meetingMicOpen: false, now: t0.addingTimeInterval(3)), "one closed poll is not enough")
        XCTAssertTrue(g.update(meetingMicOpen: false, now: t0.addingTimeInterval(4)))
        XCTAssertTrue(g.update(meetingMicOpen: false, now: t0.addingTimeInterval(14)))
        XCTAssertFalse(g.update(meetingMicOpen: true, now: t0.addingTimeInterval(15)), "unmute passes immediately")
        XCTAssertEqual(g.mutedSeconds, 11, accuracy: 0.01)
        XCTAssertFalse(g.muted)
    }
}
