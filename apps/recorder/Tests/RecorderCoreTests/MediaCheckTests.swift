import CoreAudio
import Foundation
import XCTest
@testable import RecorderCore

/// 2.29 像不像会议：外放的有声书 / 视频被录进来时，在 meta 里标出 likely_media。
final class MediaCheckTests: XCTestCase {
    private func cap(_ src: Caption.Source, _ t: String, _ s: Double, _ who: String? = nil) -> Caption {
        Caption(source: src, text: t, isFinal: true, seconds: s, speaker: who)
    }

    /// 模拟 n 秒的录音：每秒一次电平，每 5 秒一次进程列表。
    private func activity(_ n: Int, app: Double, mic: Double, outputs: [String]) -> MediaCheck.AudioSummary {
        let a = MediaCheck.Activity()
        for i in 0 ..< n { a.sample(appDBFS: app, micDBFS: mic, outputs: i % 5 == 0 ? outputs : nil) }
        return a.summary
    }

    func testKinds() {
        XCTAssertEqual(MediaCheck.kind("com.microsoft.teams2"), .meeting)
        XCTAssertEqual(MediaCheck.kind("com.microsoft.rdc.macos"), .remote, "Cloud PC 上开会，声音从远程桌面出来")
        XCTAssertEqual(MediaCheck.kind("com.google.Chrome.helper"), .browser)
        XCTAssertEqual(MediaCheck.kind("com.apple.iBooksX"), .media)
        XCTAssertEqual(MediaCheck.kind("com.apple.Music"), .media)
        XCTAssertEqual(MediaCheck.kind("com.apple.controlcenter"), .system)
        XCTAssertEqual(MediaCheck.kind("com.ximalaya.mac"), .media)
        XCTAssertEqual(MediaCheck.kind("com.meetingtranscriber.app"), .system, "AIME 自己不算")
    }

    /// 11-18 21:39：Teams 在通话，对方那一路没声音，图书 App 一直在放小说，麦克风全是旁白（一路、没换人）。
    func testTeamsCallWithAudiobookIsMedia() {
        let a = activity(261, app: -75, mic: -27, outputs: ["com.microsoft.teams2", "com.apple.iBooksX"])
        let t = MediaCheck.Turns.make([cap(.me, "黑衣男子摘下脸上的面具露出了一张刚毅的脸庞", 10),
                                       cap(.remote, "古临渊神色平静道", 120, "对方1"),
                                       cap(.remote, "楚墨确实是在婆娑寺参加", 185, "对方1")])
        let v = MediaCheck.evaluate(a, turns: t)
        XCTAssertTrue(v.likelyMedia, "\(v.reasons)")
        XCTAssertEqual(a.other.first?.bundle, "com.apple.iBooksX")
        XCTAssertTrue(v.reasons.contains { $0.contains("图书") }, "\(v.reasons)")
    }

    /// 11-16 真 Teams 会议：对方那一路同样一直是静的（实测 0%），也没别的 App 出声 → 不能判成外放。
    func testRealTeamsMeetingWithQuietRemoteIsNotMedia() {
        let a = activity(3100, app: -60, mic: -21, outputs: ["com.microsoft.teams2"])
        let v = MediaCheck.evaluate(a, turns: nil)
        XCTAssertFalse(v.likelyMedia)
        XCTAssertFalse(v.monologue)
        XCTAssertEqual(a.otherActive, 0)
    }

    /// Cloud PC 上开会：声音从远程桌面出来，不算别的 App。
    func testRemoteDesktopIsNotMedia() {
        let v = MediaCheck.evaluate(activity(600, app: -120, mic: -25, outputs: ["com.microsoft.rdc.macos"]), turns: nil)
        XCTAssertFalse(v.likelyMedia)
    }

    /// 浏览器里开 Meet：浏览器一直出声，但字幕里有人来回说 → 不算。
    func testBrowserMeetingWithTurnsIsNotMedia() {
        var cs: [Caption] = []
        for i in 0 ..< 20 { cs.append(cap(i % 2 == 0 ? .me : .remote, "这一句话是第\(i)句", Double(i * 15))) }
        let v = MediaCheck.evaluate(activity(300, app: -30, mic: -25, outputs: ["com.google.Chrome"]), turns: .make(cs))
        XCTAssertFalse(v.likelyMedia, "\(v.reasons)")
        XCTAssertTrue(v.reasons.contains { $0.contains("来回说话") })
    }

    /// 现场录音只有麦克风一路、没声纹：字幕全是「我」，换人数没意义，不拿它否决也不拿它判独白。
    func testMicOnlyUndiarizedCaptionsAreIgnored() {
        let cs = (0 ..< 12).map { cap(.me, "旁白第\($0)段文字很长", Double($0 * 20)) }
        let t = MediaCheck.Turns.make(cs)
        XCTAssertFalse(t.diarized)
        let v = MediaCheck.evaluate(activity(240, app: -120, mic: -35, outputs: ["com.apple.iBooksX"]), turns: t)
        XCTAssertTrue(v.likelyMedia)
        XCTAssertFalse(v.monologue)
        let quiet = MediaCheck.evaluate(activity(240, app: -120, mic: -35, outputs: []), turns: t)
        XCTAssertFalse(quiet.likelyMedia)
        XCTAssertFalse(quiet.monologue, "分不出人时不判独白")
    }

    /// 没看到别的 App 出声（手机外放），但声纹认出来一直是同一个人连说 → 弱信号 monologue，不提醒。
    func testMonologueWithoutOtherAudio() {
        let cs = (0 ..< 10).map { cap(.remote, "旁白第\($0)段", Double($0 * 30), "对方1") }
        let v = MediaCheck.evaluate(activity(300, app: -40, mic: -30, outputs: []), turns: .make(cs))
        XCTAssertFalse(v.likelyMedia)
        XCTAssertTrue(v.monologue, "\(v.reasons)")
    }

    func testShortRecordingNotJudged() {
        let v = MediaCheck.evaluate(activity(20, app: -120, mic: -30, outputs: ["com.apple.Music"]), turns: nil)
        XCTAssertFalse(v.likelyMedia)
        XCTAssertEqual(v.reasons, ["太短，不判"])
    }

    /// 只放了一小会儿音乐（不到一半时间）不算。
    func testBriefMediaIsNotEnough() {
        let a = MediaCheck.Activity()
        for i in 0 ..< 300 { a.sample(appDBFS: -30, micDBFS: -25, outputs: i % 5 == 0 ? (i < 60 ? ["com.apple.Music"] : []) : nil) }
        XCTAssertEqual(a.summary.otherActive, 0.2, accuracy: 0.01)
        XCTAssertFalse(MediaCheck.evaluate(a.summary, turns: nil).likelyMedia)
    }

    func testTurnsStats() {
        let t = MediaCheck.Turns.make([cap(.me, "你好", 0), cap(.me, "我们开始吧", 10), cap(.remote, "好的", 20, "林夏"),
                                       cap(.me, "第一项", 30), cap(.remote, "没问题", 200, "林夏")])
        XCTAssertEqual(t.lines, 5)
        XCTAssertEqual(t.turns, 3)
        XCTAssertEqual(t.speakers, 2)
        XCTAssertEqual(t.longestRun, 10)
        XCTAssertTrue(t.diarized)
        XCTAssertEqual(MediaCheck.Turns.make([]).lines, 0)
    }

    func testJSONShape() throws {
        let a = activity(120, app: -120, mic: -27, outputs: ["com.apple.iBooksX"])
        let t = MediaCheck.Turns.make([cap(.me, "旁白", 1)])
        let j = MediaCheck.json(MediaCheck.evaluate(a, turns: t), audio: a, turns: t)
        XCTAssertEqual(j["likely_media"] as? Bool, true)
        XCTAssertEqual(j["basis"] as? String, "audio+captions")
        XCTAssertEqual((j["other_audio"] as? [[String: Any]])?.first?["bundle"] as? String, "com.apple.iBooksX")
        XCTAssertNotNil(try? JSONSerialization.data(withJSONObject: ["media_check": j]))
    }

    /// 11-20 实机看到的进程：钉钉带 Team ID 前缀、微信里看视频是 XPlayer、UU 远程是远程桌面。
    func testKindsSeenOnThisMac() {
        XCTAssertEqual(MediaCheck.kind("5ZSL2CJU2T.com.dingtalk.mac"), .meeting)
        XCTAssertEqual(MediaCheck.kind("com.tencent.xinWeChat"), .meeting)
        XCTAssertEqual(MediaCheck.kind("com.tencent.xinWeChat.xplayer"), .media, "微信里看视频")
        XCTAssertEqual(MediaCheck.kind("com.netease.uuremote"), .remote)
        XCTAssertEqual(MediaCheck.kind("exe:afplay"), .media)
        XCTAssertEqual(MediaCheck.kind("sys:PerfPowerServices"), .system)
        XCTAssertEqual(MediaCheck.stripTeamID("5ZSL2CJU2T.com.dingtalk.mac"), "com.dingtalk.mac")
        XCTAssertEqual(MediaCheck.stripTeamID("com.apple.Music"), "com.apple.Music")
    }

    func testUnbundledProcessLabel() {
        XCTAssertEqual(AudioOutputProbe.label(path: "/usr/bin/afplay"), "exe:afplay")
        XCTAssertEqual(AudioOutputProbe.label(path: "/opt/homebrew/bin/ffplay"), "exe:ffplay")
        XCTAssertEqual(AudioOutputProbe.label(path: "/usr/libexec/historicalaudiod"), "sys:historicalaudiod")
        XCTAssertEqual(AudioOutputProbe.label(path: "/System/Library/CoreServices/x"), "sys:x")
        XCTAssertEqual(AudioOutputProbe.label(path: ""), "sys:?")
        XCTAssertEqual(AudioOutputProbe.attribute(bundle: "com.apple.Music", pid: 0), "com.apple.Music")
    }

    func testRouteMapping() {
        let builtIn = kAudioDeviceTransportTypeBuiltIn
        XCTAssertEqual(AudioOutputProbe.routeFor(transport: builtIn, dataSource: { AudioOutputProbe.fourCC("ispk") }), .speakers)
        XCTAssertEqual(AudioOutputProbe.routeFor(transport: builtIn, dataSource: { AudioOutputProbe.fourCC("hdpn") }), .headphones)
        XCTAssertEqual(AudioOutputProbe.routeFor(transport: kAudioDeviceTransportTypeBluetooth, dataSource: { nil }), .headphones)
        XCTAssertEqual(AudioOutputProbe.routeFor(transport: kAudioDeviceTransportTypeHDMI, dataSource: { nil }), .speakers)
        XCTAssertEqual(AudioOutputProbe.routeFor(transport: kAudioDeviceTransportTypeUSB, dataSource: { nil }), .unknown)
    }

    /// 戴着耳机听书、同时开会：书的声音录不进麦克风，不算外放。
    func testHeadphonesAreNotMedia() {
        let a = MediaCheck.Activity()
        for i in 0 ..< 300 { a.sample(appDBFS: -40, micDBFS: -25, outputs: i % 5 == 0 ? ["com.apple.iBooksX"] : nil,
                                      route: i == 0 ? .headphones : nil) }
        let s = a.summary
        XCTAssertEqual(s.otherActive, 1, accuracy: 0.001)
        XCTAssertEqual(s.otherHeard, 0)
        let v = MediaCheck.evaluate(s, turns: nil)
        XCTAssertFalse(v.likelyMedia)
        XCTAssertTrue(v.reasons.contains { $0.contains("耳机") }, "\(v.reasons)")
    }

    /// 后台开着视频但麦克风一直没声音（静音 / 离得远）：没录进去，不算。
    func testSilentMicIsNotMedia() {
        let v = MediaCheck.evaluate(activity(300, app: -120, mic: -70, outputs: ["com.google.Chrome"]), turns: nil)
        XCTAssertFalse(v.likelyMedia)
        XCTAssertTrue(v.reasons.contains { $0.contains("没录进去") }, "\(v.reasons)")
    }

    /// 中途拔了耳机改外放：只算外放的那段。
    func testRouteChangesMidway() {
        let a = MediaCheck.Activity()
        a.update(outputs: ["com.apple.Music"], route: .headphones)
        for _ in 0 ..< 100 { a.sample(appDBFS: -120, micDBFS: -30) }
        a.update(outputs: ["com.apple.Music"], route: .speakers)
        for _ in 0 ..< 200 { a.sample(appDBFS: -120, micDBFS: -30) }
        XCTAssertEqual(a.summary.otherHeard, 2.0 / 3, accuracy: 0.01)
        XCTAssertTrue(MediaCheck.evaluate(a.summary, turns: nil).likelyMedia)
    }

    func testDisplayNames() {
        XCTAssertEqual(MediaCheck.displayName("com.apple.iBooksX"), "图书")
        XCTAssertEqual(MediaCheck.displayName("com.google.Chrome.helper"), "Chrome")
        XCTAssertEqual(MediaCheck.displayName("exe:afplay"), "afplay")
        XCTAssertEqual(MediaCheck.displayName("org.videolan.vlc"), "vlc")
    }

    /// 在 Chrome 里开 Meet，AIME 录的就是 Chrome：Chrome 出声是会议本身，不算外放；同时开着的音乐照算。
    func testRecordedBrowserIsTheMeeting() {
        let a = MediaCheck.Activity(meetingBundle: "com.google.Chrome")
        for i in 0 ..< 300 { a.sample(appDBFS: -30, micDBFS: -25, outputs: i % 5 == 0 ? ["com.google.Chrome.helper"] : nil,
                                      route: i == 0 ? .speakers : nil) }
        XCTAssertEqual(a.summary.otherActive, 0)
        XCTAssertFalse(MediaCheck.evaluate(a.summary, turns: nil).likelyMedia)
        let b = MediaCheck.Activity(meetingBundle: "com.google.Chrome")
        for i in 0 ..< 300 { b.sample(appDBFS: -30, micDBFS: -25, outputs: i % 5 == 0 ? ["com.google.Chrome", "com.apple.Music"] : nil,
                                      route: i == 0 ? .speakers : nil) }
        XCTAssertEqual(b.summary.other.map(\.bundle), ["com.apple.Music"])
        XCTAssertTrue(MediaCheck.evaluate(b.summary, turns: nil).likelyMedia)
        XCTAssertEqual(MediaCheck.Activity(meetingBundle: "").meetingBundle, nil)
    }

    /// 真机：能列出进程、不崩（没人出声时可以是空的）。
    func testProbeRuns() {
        _ = AudioOutputProbe.playingBundles()
        _ = AudioOutputProbe.route()
    }
}
