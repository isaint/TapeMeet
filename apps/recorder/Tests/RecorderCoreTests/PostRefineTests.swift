import AVFoundation
import Foundation
import XCTest
@testable import RecorderCore

/// 2.43.1 补跑旧录音。名字都是虚构的。
final class PostRefineTests: XCTestCase {
    static let md = """
    ---
    title: "预算评审"
    ---

    # 预算评审 · 实时字幕


    **周明** `00:00:05`  
    预算三十万。
    > The budget is 300k.
    含税。

    > [!screen] 屏幕 `00:20` 第 1 页 · 收入
    > 收入 1.2 亿

    **我** `00:00:30`  
    好的。

    **对方2** `00:01:10`  
    下周给方案。

    ## 共享屏幕（1 页）
    **不算** `00:09:00`  
    这行不在正文

    ## 会中总结（AI 按实时字幕整理，到 01:10，待核对）

    > 旧的

    ### 章节
    - `00:05` **旧章**

    ## 会上问 AI（0 条）
    """

    func testStem() {
        XCTAssertEqual(PostRefine.stem(of: URL(fileURLWithPath: "/r/20261101_100000_teams_app.flac")), "20261101_100000_teams")
        XCTAssertEqual(PostRefine.stem(of: URL(fileURLWithPath: "/r/20261101_100000_teams_companion.json")), "20261101_100000_teams")
    }

    func testCaptionsFromMarkdown() {
        let cs = PostRefine.captions(Self.md, me: "柳一")
        XCTAssertEqual(cs.map(\.text), ["预算三十万。", "含税。", "好的。", "下周给方案。"])
        XCTAssertEqual(cs[0].speaker, "周明")
        XCTAssertEqual(cs[1].seconds, 5)
        XCTAssertTrue(cs[2].isMe)
        XCTAssertEqual(cs[3].seconds, 70)
    }

    func testReplaceSummaryKeepsOtherSections() {
        let out = PostRefine.replaceSummary(in: Self.md, with: "\n## 会中总结（AI 按会后转录整理，到 01:10，待核对）\n\n> 新的\n")
        XCTAssertTrue(out.contains("> 新的"))
        XCTAssertFalse(out.contains("旧章"))
        XCTAssertTrue(out.contains("## 会上问 AI（0 条）"))
        XCTAssertTrue(out.contains("## 共享屏幕（1 页）"))
        XCTAssertEqual(out.components(separatedBy: "## 会中总结").count, 2)
    }

    func testRunRewritesLocalFilesAndKeepsLiveCopy() async throws {
        try XCTSkipIf(Personal.isPublic, "只测作者版（公开版不写 Vault / 没有作者的 Azure / 说话人用模型分离）")
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("refine-\(UUID())", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let stem = "20261101_100000_teams"
        // 130 秒响的对方一路 → 2 段
        do {
        let fmt = AVAudioFormat(standardFormatWithSampleRate: 16000, channels: 1)!
        let f = try AVAudioFile(forWriting: dir.appendingPathComponent("\(stem)_app.flac"),
                                settings: [AVFormatIDKey: kAudioFormatFLAC, AVSampleRateKey: 16000, AVNumberOfChannelsKey: 1])
        let buf = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: 16000 * 130)!
        buf.frameLength = 16000 * 130
        for i in 0 ..< Int(buf.frameLength) { buf.floatChannelData![0][i] = 0.3 * sin(Float(i) * 0.05) }
        try f.write(from: buf)
        }
        try Self.md.write(to: dir.appendingPathComponent("\(stem)_captions.md"), atomically: true, encoding: .utf8)
        let comp: [String: Any] = ["title": "预算评审", "me": "柳一", "lines": 4, "state": ["topic": "旧", "lines": 4, "chapters": [["at": "00:05", "title": "旧章", "summary": ""]]]]
        try JSONSerialization.data(withJSONObject: comp).write(to: dir.appendingPathComponent("\(stem)_companion.json"))
        let seen = Box()
        let o = try await PostRefine.run(dir: dir, stem: stem, transcribe: { _ in "预算三十万含税。下周给方案。" }) { rec in
            MeetingCompanion(settings: CompanionSettings.load(UserDefaults(suiteName: "refine-\(UUID())")!), names: ["柳一"], title: rec.title,
                             attendees: [], started: rec.started, ask: { sys, user, _, _ in
                seen.set(user)
                return #"{"topic":"预算","brief":"30 万含税","chapters":[{"at":"00:05","title":"新章","summary":"30 万"}]}"#
            })
        }
        XCTAssertEqual(o.state.chapters.first?.title, "新章")
        XCTAssertTrue(seen.v.contains("周明: 预算三十万含税"), "对方的话按时间对回会中说话人")
        XCTAssertTrue(seen.v.contains("旧章"), "会中那版状态作参考")
        let fm = FileManager.default
        XCTAssertTrue(fm.fileExists(atPath: dir.appendingPathComponent("\(stem)_post_transcript.json").path))
        XCTAssertTrue(fm.fileExists(atPath: dir.appendingPathComponent("\(stem)_companion_live.json").path))
        let ex = try JSONSerialization.jsonObject(with: Data(contentsOf: dir.appendingPathComponent("\(stem)_companion.json"))) as? [String: Any]
        XCTAssertEqual(ex?["state_basis"] as? String, "post_transcript")
        let md = try String(contentsOf: dir.appendingPathComponent("\(stem)_captions.md"), encoding: .utf8)
        XCTAssertTrue(md.contains("按会后转录整理"))
        XCTAssertTrue(md.contains("新章"))
        XCTAssertFalse(md.contains("旧章"))
    }

    func testMissingCompanionThrows() async {
        do {
            _ = try await PostRefine.run(dir: URL(fileURLWithPath: "/nonexistent"), stem: "x", transcribe: { _ in "" }) { _ in
                MeetingCompanion(names: [], title: "", attendees: [], ask: { _, _, _, _ in "" })
            }
            XCTFail("应当失败")
        } catch {}
    }
}

final class CanonicalNameTests: XCTestCase {
    let names = ["Yizhou Lin", "林一舟", "Yizhou", "一舟", "依舟", "Joe Lin"]

    func testAliasesBecomeCanonical() {
        XCTAssertEqual(MyNames.canonicalize("产品同学是我们依舟，技术是 Bill", names: names), "产品同学是我们Yizhou Lin，技术是 Bill")
        XCTAssertEqual(MyNames.canonicalize("会后和林一舟、yizhou 确认", names: names), "会后和Yizhou Lin、Yizhou Lin 确认")
        XCTAssertEqual(MyNames.canonicalize("Yizhou Lin 负责", names: names), "Yizhou Lin 负责")
        XCTAssertEqual(MyNames.canonicalize("Yizhoux 不是他", names: names), "Yizhoux 不是他")
    }

    func testStateTodosAndMap() {
        var s = MeetingState()
        s.brief = "一舟介绍产品"
        s.todos = [.init(who: "我", what: "发资料", due: "", at: "01:00"), .init(who: "依舟", what: "确认模板", due: "", at: "02:00")]
        s.map = MindNode("主题", [MindNode("产品：一舟")])
        let c = s.canonicalNames(names)
        XCTAssertEqual(c.brief, "Yizhou Lin介绍产品")
        XCTAssertEqual(c.todos.map(\.who), ["Yizhou Lin", "Yizhou Lin"])
        XCTAssertEqual(c.map?.c.first?.t, "产品：Yizhou Lin")
    }
}
