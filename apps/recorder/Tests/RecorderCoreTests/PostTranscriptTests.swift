import AVFoundation
import Foundation
import XCTest
@testable import RecorderCore

/// 2.43 会后快速转录。名字都是虚构的。
final class PostTranscriptTests: XCTestCase {
    func testSentencesSpreadByLength() {
        let s = PostTranscript.sentences("预算先按三十万报。下周五之前定下来吧？好的", start: 100, duration: 20)
        XCTAssertEqual(s.count, 3)
        XCTAssertEqual(s[0].at, 100)
        XCTAssertTrue(s[1].at > 100 && s[1].at < 120)
        XCTAssertEqual(s[2].text, "好的")
    }

    func testRemoteSpeakerFromNearestLiveCaption() {
        let live = [Caption(source: .remote, text: "a", isFinal: true, seconds: 10, speaker: "周明"),
                    Caption(source: .remote, text: "b", isFinal: true, seconds: 50, speaker: "林青"),
                    Caption(source: .me, text: "c", isFinal: true, seconds: 31)]
        XCTAssertEqual(PostTranscript.who(at: 12, in: live), "周明")
        XCTAssertEqual(PostTranscript.who(at: 45, in: live), "林青")
        XCTAssertEqual(PostTranscript.who(at: 200, in: live), "对方", "30 秒内没有就不猜")
    }

    func testParseCombinedOrPhrases() {
        XCTAssertEqual(PostTranscript.parse(Data(#"{"combinedPhrases":[{"text":"你好。"}],"phrases":[{"text":"x"}]}"#.utf8)), "你好。")
        XCTAssertEqual(PostTranscript.parse(Data(#"{"phrases":[{"text":"甲"},{"text":"乙"}]}"#.utf8)), "甲乙")
        XCTAssertEqual(PostTranscript.parse(Data("oops".utf8)), "")
    }

    /// 造两路 5 分钟的录音（对方有声、我这路静音），切段、转写（假的）、对说话人。
    func testRunChunksSkipsSilenceAndAssembles() async throws {
        try XCTSkipIf(Personal.isPublic, "只测作者版（公开版不写 Vault / 没有作者的 Azure / 说话人用模型分离）")
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("pt-\(UUID())")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        func make(_ name: String, loud: Bool) throws -> URL {
            let url = dir.appendingPathComponent(name)
            let fmt = AVAudioFormat(standardFormatWithSampleRate: 16000, channels: 1)!
            let f = try AVAudioFile(forWriting: url, settings: [AVFormatIDKey: kAudioFormatFLAC, AVSampleRateKey: 16000, AVNumberOfChannelsKey: 1, AVLinearPCMBitDepthKey: 16])
            let b = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: 16000 * 300)!
            b.frameLength = b.frameCapacity
            for i in 0 ..< Int(b.frameLength) { b.floatChannelData![0][i] = loud ? Float(sin(Double(i) * 0.05) * 0.3) : 0 }
            try f.write(from: b)
            return url
        }
        let app = try make("x_app.flac", loud: true), mic = try make("x_mic.flac", loud: false)
        let calls = Box()
        let r = await PostTranscript.run(app: app, mic: mic, live: [Caption(source: .remote, text: "x", isFinal: true, seconds: 130, speaker: "周明")],
                                         transcribe: { f in calls.set(calls.v + f.lastPathComponent + ","); return "我们接着说预算。三十万含税吗？" })
        let res = try XCTUnwrap(r)
        XCTAssertEqual(res.total, 3, "300 秒对方一路切 3 段；我这路静音全跳过")
        XCTAssertEqual(res.failed, 0)
        XCTAssertEqual(res.segments.count, 6)
        XCTAssertTrue(res.segments.allSatisfy { !$0.me })
        XCTAssertEqual(res.segments.first { $0.at >= 120 && $0.at < 140 }?.who, "周明")
        XCTAssertEqual(res.seconds, 300, accuracy: 0.5)
        XCTAssertFalse(calls.v.contains("mic"))
    }

    func testRunGivesUpWhenMostChunksFail() async throws {
        struct Boom: Error {}
        let r = await PostTranscript.run(app: nil, mic: nil, live: [], transcribe: { _ in throw Boom() })
        XCTAssertNil(r)
    }

    /// 真连网关转一段真录音（只在设了 AIME_LIVE_KEY 和 AIME_POST_AUDIO 时跑）。
    func testLiveGateway() async throws {
        let env = ProcessInfo.processInfo.environment
        guard let k = env["AIME_LIVE_KEY"], !k.isEmpty, let a = env["AIME_POST_AUDIO"] else { throw XCTSkip("没设 AIME_LIVE_KEY / AIME_POST_AUDIO") }
        let t0 = Date()
        let r = await PostTranscript.run(app: URL(fileURLWithPath: a), mic: nil, live: [], transcribe: PostTranscript.gateway(endpoint: WebIQ.defaultEndpoint, key: k))
        let res = try XCTUnwrap(r)
        print("post live: \(res.segments.count) segs, \(Int(res.seconds))s audio, failed \(res.failed)/\(res.total), \(Int(Date().timeIntervalSince(t0)))s")
        print(res.segments.prefix(5).map { "\(Int($0.at)) \($0.text)" }.joined(separator: "\n"))
        XCTAssertFalse(res.segments.isEmpty)
    }

    func testMicEchoOfRemoteIsDropped() {
        let rc = PostTranscript.Chunk(file: URL(fileURLWithPath: "/x"), start: 0, duration: 60)
        let mc = PostTranscript.Chunk(file: URL(fileURLWithPath: "/y"), start: 0, duration: 60)
        let segs = PostTranscript.assemble(remote: [(rc, "预算三十万含税，下周给方案。")],
                                           mic: [(mc, "预算三十万含税，下周给方案。我们这边没问题，周五前回复。")], live: [], me: "我")
        XCTAssertEqual(segs.filter(\.me).map(\.text), ["我们这边没问题，周五前回复。"])
        XCTAssertEqual(segs.filter { !$0.me }.count, 1)
    }

    /// 2.51 现场会议：会后全文麦克风那一路按会中声纹分人，不全算我。
    func testRoomMicSentencesFollowLiveSpeakers() {
        let mc = PostTranscript.Chunk(file: URL(fileURLWithPath: "/y"), start: 0, duration: 90)
        let live = [Caption(source: .me, text: "我同意", isFinal: true, seconds: 5),
                    Caption(source: .me, text: "报价下周给", isFinal: true, seconds: 40, speaker: "Ada Vance"),
                    Caption(source: .me, text: "嗯", isFinal: true, seconds: 58, speaker: PostTranscript.roomUnknown)]
        let text: PostTranscript.Heard = "我同意这个方向。报价单我们下周一给到。那就这么定了吧好的。"
        let room = PostTranscript.assemble(remote: [], mic: [(mc, text)], live: live, me: "我", room: true)
        XCTAssertEqual(room.map(\.who), ["我", "Ada Vance", PostTranscript.roomUnknown])
        XCTAssertEqual(room.map(\.me), [true, false, false])
        let none = PostTranscript.assemble(remote: [], mic: [(mc, text)], live: [], me: "我", room: true)
        XCTAssertTrue(none.allSatisfy { !$0.me && $0.who == PostTranscript.roomUnknown }, "对不上会中声纹：不当我")
        let online = PostTranscript.assemble(remote: [], mic: [(mc, text)], live: [], me: "我")
        XCTAssertTrue(online.allSatisfy(\.me))
    }
    // MARK: 2.55 MAI-Transcribe-2.5

    func testAzureDefinitionUsesEnhancedMode25() throws {
        var o = PostTranscript.AzureOptions()
        let d = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(PostTranscript.azureDefinition(phrases: ["Contoso", "PoC"], o).utf8)) as? [String: Any])
        let em = try XCTUnwrap(d["enhancedMode"] as? [String: Any])
        XCTAssertEqual(em["enabled"] as? Bool, true)
        XCTAssertEqual(em["model"] as? String, "MAI-Transcribe-2.5")
        XCTAssertEqual((em["modelOptions"] as? [String: Any])?["transcribeStyle"] as? String, "clean")
        XCTAssertEqual((em["modelOptions"] as? [String: Any])?["timestamps"] as? String, "segment")
        XCTAssertEqual((d["diarization"] as? [String: Any])?["enabled"] as? Bool, true)
        XCTAssertNil(d["locales"], "缺省自动识别语言（中英夹杂）")
        XCTAssertEqual((d["phraseList"] as? [String: Any])?["phrases"] as? [String], ["Contoso", "PoC"])
        o.locale = "zh"; o.diarize = false; o.style = "verbatim"
        let d2 = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(PostTranscript.azureDefinition(phrases: [], o).utf8)) as? [String: Any])
        XCTAssertEqual(d2["locales"] as? [String], ["zh"])
        XCTAssertNil(d2["diarization"]); XCTAssertNil(d2["phraseList"])
    }

    func testAzureOptionsFromDefaults() {
        let d = UserDefaults(suiteName: "pt-\(UUID())")!
        XCTAssertEqual(PostTranscript.AzureOptions.load(d), PostTranscript.AzureOptions())
        d.set("verbatim", forKey: "postTranscribeStyle"); d.set("example.cognitiveservices.azure.com", forKey: "postAzureHost")
        XCTAssertEqual(PostTranscript.AzureOptions.load(d)?.style, "verbatim")
        XCTAssertEqual(PostTranscript.AzureOptions.load(d)?.host, "example.cognitiveservices.azure.com")
        d.set("gateway", forKey: "postTranscribeEngine")
        XCTAssertNil(PostTranscript.AzureOptions.load(d), "设置里改回网关")
    }

    func testBestPicksAzureOnlyWhenAzUsable() {
        let d = UserDefaults(suiteName: "pt-\(UUID())")!
        XCTAssertNil(PostTranscript.best(phrases: [], connection: Connection(mode: .key, endpoint: "https://gw.example.org", key: nil, azAvailable: true), defaults: d))
        XCTAssertNil(PostTranscript.best(phrases: [], connection: Connection(mode: .auto, endpoint: "", key: nil, azAvailable: true), defaults: d), "未配置 Azure host 时返回 nil")
        d.set("demo-speech.cognitiveservices.azure.com", forKey: "postAzureHost")
        XCTAssertNil(PostTranscript.best(phrases: [], connection: Connection(mode: .key, endpoint: "https://gw.example.org", key: nil, azAvailable: true), defaults: d), "显式选择 Key 模式且缺 Key 时绝不静默回退 Azure")
        XCTAssertNotNil(PostTranscript.best(phrases: [], connection: Connection(mode: .auto, endpoint: "", key: nil, azAvailable: true), defaults: d))
        XCTAssertNotNil(PostTranscript.best(phrases: [], connection: Connection(mode: .key, endpoint: "https://gw.example.org", key: "k", azAvailable: true), defaults: d))
    }

    /// 2.55.1：走网关时 definition 里不写 enhancedMode.model（网关按 model 字段选），其余选项照旧。
    func testGatewayDefinitionLeavesModelToGateway() throws {
        let d = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(PostTranscript.azureDefinition(phrases: ["Contoso"], .init(), model: nil).utf8)) as? [String: Any])
        let em = try XCTUnwrap(d["enhancedMode"] as? [String: Any])
        XCTAssertNil(em["model"])
        XCTAssertEqual((em["modelOptions"] as? [String: Any])?["transcribeStyle"] as? String, "clean")
        XCTAssertEqual((d["diarization"] as? [String: Any])?["enabled"] as? Bool, true)
        XCTAssertEqual(PostTranscript.costEngine("mai-transcribe-2.5"), "post")
    }

    /// 真连网关的 2.5（AIME_LIVE_GATEWAY=1 + AIME_POST_AUDIO；Key 从钥匙串读）。
    func testLiveGateway25() async throws {
        let env = ProcessInfo.processInfo.environment
        guard env["AIME_LIVE_GATEWAY"] == "1", let a = env["AIME_POST_AUDIO"], let k = Connection.current().key else { throw XCTSkip("没设 AIME_LIVE_GATEWAY / AIME_POST_AUDIO / Key") }
        let t0 = Date()
        let got = await PostTranscript.run(app: URL(fileURLWithPath: a), mic: nil, live: [], transcribe: PostTranscript.gateway25(endpoint: Connection.current().base, key: k))
        let r = try XCTUnwrap(got)
        print("gateway 2.5 live: \(r.segments.count) segs, \(Int(r.seconds))s audio, failed \(r.failed)/\(r.total), models \(r.models.mapValues { Int($0) }), \(Int(Date().timeIntervalSince(t0)))s")
        XCTAssertEqual(r.model, "MAI-Transcribe-2.5")
    }

    func testHeardKeepsSegmentTimesAndSpeakers() {
        let j = #"{"durationMilliseconds":120000,"combinedPhrases":[{"text":"预算三十万。下周给方案。"}],"phrases":[{"offsetMilliseconds":2000,"durationMilliseconds":4000,"speaker":0,"text":"预算三十万。"},{"offsetMilliseconds":60000,"durationMilliseconds":3000,"speaker":1,"text":"下周给方案。"}]}"#
        let h = PostTranscript.heard(Data(j.utf8), model: PostTranscript.azureModel)
        XCTAssertEqual(h.text, "预算三十万。下周给方案。")
        XCTAssertEqual(h.pieces.map(\.speaker), [0, 1])
        XCTAssertEqual(h.pieces.map(\.offset), [2, 60])
        let c = PostTranscript.Chunk(file: URL(fileURLWithPath: "/x"), start: 240, duration: 120)
        XCTAssertEqual(PostTranscript.lines(h, c).map(\.at), [242, 300], "用模型给的段时间，不按字数平摊")
    }

    /// 同一段里模型分出的同一个人：没对上会中声纹的句子按这个人多数的名字补。
    func testDiarizationFillsUnmatchedRemoteSentences() {
        let c = PostTranscript.Chunk(file: URL(fileURLWithPath: "/x"), start: 0, duration: 120)
        let h = PostTranscript.Heard("", pieces: [.init(offset: 5, duration: 5, speaker: 0, text: "预算先按三十万报。"),
                                                  .init(offset: 15, duration: 5, speaker: 0, text: "交付放到下个季度。"),
                                                  .init(offset: 80, duration: 5, speaker: 0, text: "这个先这样定下来。"),
                                                  .init(offset: 90, duration: 5, speaker: 1, text: "好的没有问题的。")], model: PostTranscript.azureModel)
        let live = [Caption(source: .remote, text: "a", isFinal: true, seconds: 8, speaker: "周明"),
                    Caption(source: .remote, text: "b", isFinal: true, seconds: 16, speaker: "周明")]
        let segs = PostTranscript.assemble(remote: [(c, h)], mic: [], live: live, me: "我")
        XCTAssertEqual(segs.map(\.who), ["周明", "周明", "周明", "对方"], "说话人 1 没有对上的名字就保持「对方」")
    }

    func testFallbackToGatewayAndStopTryingWhenUnavailable() async throws {
        let n = CallCount()
        let primary: PostTranscript.Transcribe = { _ in n.add(); throw PostTranscript.Unavailable(errorDescription: "HTTP 403") }
        let t = PostTranscript.preferring(primary, fallback: { _ in PostTranscript.Heard("好", model: PostTranscript.model) })
        let a = try await t(URL(fileURLWithPath: "/x")), b = try await t(URL(fileURLWithPath: "/y"))
        XCTAssertEqual([a.model, b.model], ["mai-transcribe-2", "mai-transcribe-2"])
        XCTAssertEqual(n.v, 1, "403 之后这场会不再试 2.5")
        // 偶发失败（超时 / 5xx）：这一段退回，下一段还试 2.5
        let m = CallCount()
        let flaky: PostTranscript.Transcribe = { _ in m.add(); throw URLError(.timedOut) }
        let t2 = PostTranscript.preferring(flaky, fallback: { _ in "好" })
        _ = try await t2(URL(fileURLWithPath: "/x")); _ = try await t2(URL(fileURLWithPath: "/y"))
        XCTAssertEqual(m.v, 2)
    }

    func testResultModelsAndCostEngine() {
        let r = PostTranscript.Result(segments: [], seconds: 300, failed: 0, total: 3, models: ["MAI-Transcribe-2.5": 240, "mai-transcribe-2": 60])
        XCTAssertEqual(r.model, "MAI-Transcribe-2.5")
        XCTAssertEqual(PostTranscript.costEngine(r.model), "post")
        XCTAssertEqual(PostTranscript.costEngine("mai-transcribe-2"), "post2")
    }

    /// 真连 Azure 转一段真录音（只在设了 AIME_POST_AUDIO 和 AIME_LIVE_AZURE=1 时跑；只打印统计）。
    func testLiveAzure25() async throws {
        let env = ProcessInfo.processInfo.environment
        guard env["AIME_LIVE_AZURE"] == "1", let a = env["AIME_POST_AUDIO"] else { throw XCTSkip("没设 AIME_LIVE_AZURE / AIME_POST_AUDIO") }
        let t0 = Date()
        let got = await PostTranscript.run(app: URL(fileURLWithPath: a), mic: nil, live: [], transcribe: PostTranscript.azure(PostTranscript.AzureOptions()))
        let r = try XCTUnwrap(got)
        print("azure 2.5 live: \(r.segments.count) segs, \(Int(r.seconds))s audio, failed \(r.failed)/\(r.total), models \(r.models.mapValues { Int($0) }), \(Int(Date().timeIntervalSince(t0)))s")
        XCTAssertEqual(r.model, "MAI-Transcribe-2.5")
    }
}

final class CallCount: @unchecked Sendable {
    private let lock = NSLock(); private var n = 0
    var v: Int { lock.lock(); defer { lock.unlock() }; return n }
    func add() { lock.lock(); n += 1; lock.unlock() }
}

/// 2.56 公开版：没有声纹，说话人按模型分离跨段连起来，标「说话人N」。名字都是虚构的。
final class NumberedSpeakerTests: XCTestCase {
    typealias P = PostTranscript.Heard.Piece
    func testLinkAcrossOverlapAndLabelByFirstAppearance() {
        // 段 1：0–130 秒（重叠 30 秒到 100 秒处开始的段 2）。段 2 里编号反过来了。
        let c1 = PostTranscript.Chunk(file: URL(fileURLWithPath: "/a"), start: 0, duration: 130)
        let c2 = PostTranscript.Chunk(file: URL(fileURLWithPath: "/b"), start: 100, duration: 60)
        let h1 = PostTranscript.Heard("", pieces: [P(offset: 2, duration: 5, speaker: 0, text: "预算先按三十万报。"),
                                                   P(offset: 40, duration: 5, speaker: 1, text: "交付放到下个季度。"),
                                                   P(offset: 102, duration: 8, speaker: 0, text: "这个先这样定下来。"),
                                                   P(offset: 115, duration: 8, speaker: 1, text: "好的没有问题的。")], model: "m")
        let h2 = PostTranscript.Heard("", pieces: [P(offset: 2, duration: 8, speaker: 1, text: "这个先这样定下来。"),
                                                   P(offset: 15, duration: 8, speaker: 0, text: "好的没有问题的。"),
                                                   P(offset: 40, duration: 5, speaker: 1, text: "那周五前出方案。"),
                                                   P(offset: 50, duration: 5, speaker: 2, text: "我补充一下风险。")], model: "m")
        let segs = PostTranscript.assemble(remote: [(c1, h1), (c2, h2)], mic: [], live: [], me: "我", numbered: true, overlap: 30)
        XCTAssertEqual(segs.map(\.text), ["预算先按三十万报。", "交付放到下个季度。", "这个先这样定下来。", "好的没有问题的。", "那周五前出方案。", "我补充一下风险。"],
                       "重叠里的句子不重复")
        XCTAssertEqual(segs.map(\.who), ["说话人1", "说话人2", "说话人1", "说话人2", "说话人1", "说话人3"])
        XCTAssertTrue(segs.allSatisfy { !$0.me })
    }

    func testOnlineMicStaysMeAndRoomMicIsNumbered() {
        let c = PostTranscript.Chunk(file: URL(fileURLWithPath: "/m"), start: 0, duration: 60)
        let h = PostTranscript.Heard("", pieces: [P(offset: 1, duration: 3, speaker: 0, text: "我们这边没问题。"),
                                                  P(offset: 10, duration: 3, speaker: 1, text: "报价下周一给到。")], model: "m")
        let online = PostTranscript.assemble(remote: [], mic: [(c, h)], live: [], me: "我", numbered: true, overlap: 30)
        XCTAssertEqual(online.map(\.who), ["我", "我"]); XCTAssertTrue(online.allSatisfy(\.me))
        let room = PostTranscript.assemble(remote: [], mic: [(c, h)], live: [], me: "我", room: true, numbered: true, overlap: 30)
        XCTAssertEqual(room.map(\.who), ["说话人1", "说话人2"])
    }

    func testNotContiguousStartsFreshNumbers() {
        let c1 = PostTranscript.Chunk(file: URL(fileURLWithPath: "/a"), start: 0, duration: 130)
        let c2 = PostTranscript.Chunk(file: URL(fileURLWithPath: "/b"), start: 200, duration: 60)  // 中间一段静音被跳过
        let h = PostTranscript.Heard("", pieces: [P(offset: 2, duration: 5, speaker: 0, text: "预算先按三十万报。")], model: "m")
        let segs = PostTranscript.assemble(remote: [(c1, h), (c2, h)], mic: [], live: [], me: "我", numbered: true, overlap: 30)
        XCTAssertEqual(segs.map(\.who), ["说话人1", "说话人2"])
    }

    /// 长段切成 AAC（带重叠），能被系统读回来。
    func testLongChunksWriteAACWithOverlap() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("lc-\(UUID())")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let url = dir.appendingPathComponent("x_app.flac")
        let fmt = AVAudioFormat(standardFormatWithSampleRate: 16000, channels: 1)!
        do {
            let f = try AVAudioFile(forWriting: url, settings: [AVFormatIDKey: kAudioFormatFLAC, AVSampleRateKey: 16000, AVNumberOfChannelsKey: 1, AVLinearPCMBitDepthKey: 16])
            let b = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: 16000 * 50)!
            b.frameLength = b.frameCapacity
            for i in 0 ..< Int(b.frameLength) { b.floatChannelData![0][i] = Float(sin(Double(i) * 0.05) * 0.3) }
            try f.write(from: b)
        }
        let one = try PostTranscript.longChunks(url, into: dir, tag: "one", seconds: 60, overlap: 5)
        XCTAssertEqual(one.count, 1, "不超过上限就整条一段（说话人编号整场一致）")
        XCTAssertEqual(one[0].duration, 50, accuracy: 0.1)
        let cs = try PostTranscript.longChunks(url, into: dir, tag: "app", seconds: 20, overlap: 5)
        XCTAssertEqual(cs.map { $0.start.rounded() }, [0, 15, 30], "平均切 3 段，每段 ≤ 20 秒")
        XCTAssertEqual(cs[0].duration, 20, accuracy: 0.1)
        XCTAssertEqual(cs[2].duration, 20, accuracy: 0.1)
        XCTAssertTrue(cs.allSatisfy { $0.file.pathExtension == "m4a" })
        XCTAssertTrue(PostTranscript.contiguous(cs[0], cs[1], overlap: 5))
        let back = try AVAudioFile(forReading: cs[0].file)
        XCTAssertEqual(Double(back.length) / back.fileFormat.sampleRate, 20, accuracy: 0.5)
    }
}

/// 2.56 公开版：会议总结写成本机 markdown。名字都是虚构的。
final class MeetingSummaryTests: XCTestCase {
    func testSummaryMarkdownHasSpeakersAndNoVaultLinks() throws {
        let post = [PostTranscript.Segment(at: 3, me: false, who: "说话人1", text: "预算先按三十万报。"),
                    PostTranscript.Segment(at: 9, me: true, who: "我", text: "我们这边没问题。"),
                    PostTranscript.Segment(at: 15, me: false, who: "说话人2", text: "交付放到下个季度。")]
        let md = MeetingSummary.markdown(title: "Contoso 周会", app: "Teams", started: Date(timeIntervalSince1970: 1_790_000_000), stem: "x",
                                         body: "## 会中总结\n\n- 预算三十万", post: post, live: [], overview: true)
        XCTAssertTrue(md.contains("**说话人1** `00:00:03`"))
        XCTAssertTrue(md.contains("**我** `00:00:09`"))
        XCTAssertTrue(md.contains("**说话人2**"))
        XCTAssertTrue(md.contains("## 谁说了多少"))
        XCTAssertTrue(md.contains("![一图流](x_overview.png)"))
        XCTAssertTrue(md.contains("## 会中总结"))
        XCTAssertFalse(md.contains("[["), "没有 Obsidian 链接")
        XCTAssertFalse(md.contains("parent:"))
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("ms-\(UUID())")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let r = PostTranscript.Result(segments: post, seconds: 20, failed: 0, total: 1)
        PostTranscript.write(r, stem: "x", to: dir)
        XCTAssertEqual(MeetingSummary.loadPost(stem: "x", dir: dir), post)
        let url = try XCTUnwrap(MeetingSummary.write(title: "t", app: "a", started: Date(), stem: "x", dir: dir, body: "", post: post, live: []))
        XCTAssertEqual(url.lastPathComponent, "x_summary.md")
    }
}

/// 真连网关：公开版那条路（长段 AAC + 分离 + 跨段编号）。AIME_LIVE_GATEWAY=1 + AIME_POST_AUDIO；只打印统计。
final class NumberedLiveTests: XCTestCase {
    func testLiveGatewayNumbered() async throws {
        let env = ProcessInfo.processInfo.environment
        guard env["AIME_LIVE_GATEWAY"] == "1", let a = env["AIME_POST_AUDIO"], let k = WebIQ.loadKey() else { throw XCTSkip("没设 AIME_LIVE_GATEWAY / AIME_POST_AUDIO / Key") }
        let t0 = Date()
        let tr = PostTranscript.gateway25(endpoint: WebIQ.defaultEndpoint, key: k, options: .init(), timeout: 300)
        let got = await PostTranscript.run(app: URL(fileURLWithPath: a), mic: nil, live: [], transcribe: tr, numbered: true)
        let r = try XCTUnwrap(got)
        let spk = Dictionary(grouping: r.segments, by: \.who).mapValues(\.count)
        print("numbered live: \(r.segments.count) segs, \(Int(r.seconds))s audio, chunks \(r.total) failed \(r.failed), speakers \(spk.keys.sorted()) counts \(spk.values.sorted(by: >)), \(Int(Date().timeIntervalSince(t0)))s")
        XCTAssertEqual(r.failed, 0)
        XCTAssertTrue(r.segments.allSatisfy { $0.who.hasPrefix(PostTranscript.speakerPrefix) })
    }
}
