import AudioTapLib
import AVFoundation
import Foundation
import XCTest
@testable import RecorderCore

/// 2.44 外放回声消除：合成一段「对方说话 → 扬声器 → 房间 → 我的麦克风」的回声，加上我自己说的一段，
/// 看回声被压掉、我说的留下。
final class EchoCancellerTests: XCTestCase {
    private func write(_ s: [Float], to url: URL) throws {
        let fmt = AVAudioFormat(standardFormatWithSampleRate: 16000, channels: 1)!
        let f = try AVAudioFile(forWriting: url, settings: [AVFormatIDKey: kAudioFormatFLAC, AVSampleRateKey: 16000,
                                                            AVNumberOfChannelsKey: 1, AVLinearPCMBitDepthKey: 16])
        let b = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: AVAudioFrameCount(s.count))!
        b.frameLength = b.frameCapacity
        for (i, v) in s.enumerated() { b.floatChannelData![0][i] = v }
        try f.write(from: b)
    }

    private func read(_ url: URL) throws -> [Float] {
        let f = try AVAudioFile(forReading: url)
        let b = AVAudioPCMBuffer(pcmFormat: f.processingFormat, frameCapacity: AVAudioFrameCount(f.length))!
        try f.read(into: b)
        return Array(UnsafeBufferPointer(start: b.floatChannelData![0], count: Int(b.frameLength)))
    }

    private func db(_ s: ArraySlice<Float>) -> Double {
        10 * log10(s.reduce(0) { $0 + Double($1 * $1) } / Double(max(s.count, 1)) + 1e-10)
    }

    func testRemovesEchoKeepsNearEnd() throws {
        let sr = 16000, n = sr * 12
        var g = SystemRandomNumberGenerator()
        // 对方：0–8 秒有声（低通过的噪声，像说话的频谱），8–12 秒安静
        var far = [Float](repeating: 0, count: n), lp: Float = 0
        for i in 0 ..< sr * 8 {
            lp = 0.7 * lp + 0.3 * Float.random(in: -1 ... 1, using: &g)
            far[i] = lp * 0.5 * Float(0.6 + 0.4 * sin(Double(i) / 800))
        }
        // 录到的对方那一路比麦克风里的回声晚 50 ms（真实录音里量出来就是这样）
        let fileLag = sr / 20
        var app = [Float](repeating: 0, count: n)
        for i in fileLag ..< n { app[i] = far[i - fileLag] }
        // 麦克风 = 房间回声（20 ms 后直达 + 一次反射）+ 9–11 秒我说话（一段 220 Hz 的声音）
        var mic = [Float](repeating: 0, count: n)
        let d = sr / 50
        for i in d + 120 ..< n { mic[i] = 0.4 * far[i - d] + 0.15 * far[i - d - 120] }
        for i in sr * 9 ..< sr * 11 { mic[i] += Float(0.1 * sin(2 * Double.pi * 220 * Double(i) / Double(sr))) }

        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("aec-\(UUID())")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let a = dir.appendingPathComponent("x_app.flac"), m = dir.appendingPathComponent("x_mic.flac"),
            o = dir.appendingPathComponent("x_mic_aec.flac")
        try write(app, to: a)
        try write(mic, to: m)

        let stats = try EchoCanceller.process(mic: m, reference: a, to: o)
        let out = try read(o)
        XCTAssertEqual(out.count, n, accuracy: 160, "长度不变（最多差一帧）")
        XCTAssertGreaterThan(stats.echoReductionDB, 15, "回声应压掉 15 dB 以上，实际 \(stats.echoReductionDB)")
        // 后 4 秒（已收敛）单独量一次
        let late = db(mic[sr * 4 ..< sr * 8]) - db(out[sr * 4 ..< sr * 8])
        XCTAssertGreaterThan(late, 15, "收敛后应压掉 15 dB 以上，实际 \(late)")
        // 我说的那段基本不动（±3 dB）
        let keep = db(out[sr * 9 + 1600 ..< sr * 11 - 1600]) - db(mic[sr * 9 + 1600 ..< sr * 11 - 1600])
        XCTAssertEqual(keep, 0, accuracy: 3, "近端语音应保留，实际变化 \(keep) dB")
    }

    func testStreamingCaptureKeepsLength() throws {
        let aec = try XCTUnwrap(EchoCanceller())
        var total = 0
        for k in [100, 333, 160, 7, 400] {
            aec.render([Float](repeating: 0, count: k))
            total += aec.capture([Float](repeating: 0.01, count: k)).count
        }
        XCTAssertEqual(total, 960, "1000 个样本按 160 一帧出 960，剩下 40 个等下一次")
    }

    /// 会后转录开了回声消除：麦克风那路只有回声 → 消完低于 0.01 峰值的段直接跳过，不送转写；结果里带 echo 数据。
    func testPostTranscriptUsesCleanedMic() async throws {
        let sr = 16000, n = sr * 130
        var far = [Float](repeating: 0, count: n), lp: Float = 0
        var g = SystemRandomNumberGenerator()
        for i in 0 ..< n where (i / 4000) % 5 != 4 {   // 像说话：一句一句，中间有停顿
            lp = 0.7 * lp + 0.3 * Float.random(in: -1 ... 1, using: &g)
            far[i] = lp * 0.5 * Float(0.6 + 0.4 * sin(Double(i) / 800))
        }
        var app = [Float](repeating: 0, count: n), mic = [Float](repeating: 0, count: n)
        for i in 800 ..< n { app[i] = far[i - 800] }
        for i in 320 ..< n { mic[i] = 0.3 * far[i - 320] }
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("aecpt-\(UUID())")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let a = dir.appendingPathComponent("x_app.flac"), m = dir.appendingPathComponent("x_mic.flac")
        try write(app, to: a)
        try write(mic, to: m)
        let r = await PostTranscript.run(app: a, mic: m, live: [Caption(source: .remote, text: "x", isFinal: true, seconds: 10, speaker: "周明")],
                                         transcribe: { _ in "我们接着说预算。" }, echoCancel: true)
        let res = try XCTUnwrap(r)
        let e = try XCTUnwrap(res.echo)
        XCTAssertGreaterThan(e.echoReductionDB, 10, "管道接通即可；压多少看真实录音")
        XCTAssertGreaterThan(e.remoteActive, 0.5)
        PostTranscript.write(res, stem: "x", to: dir)
        let j = try JSONSerialization.jsonObject(with: Data(contentsOf: dir.appendingPathComponent("x_post_transcript.json"))) as? [String: Any]
        XCTAssertNotNil(j?["echo_cancel"])
        let off = await PostTranscript.run(app: a, mic: m, live: [], transcribe: { _ in "我们接着说预算。" })
        XCTAssertNil(off?.echo, "默认关")
    }
}

/// 2.44 会中实时回声消除：按真机回调的样子（麦克风 100 ms 一块、对方 10–30 ms 一块、时刻有抖动）喂给 CaptionRouter。
final class LiveEchoCancellerTests: XCTestCase {
    private struct SeededGenerator: RandomNumberGenerator {
        private var state: UInt64
        init(seed: UInt64) { state = seed }
        mutating func next() -> UInt64 {
            state = state &* 6364136223846793005 &+ 1442695040888963407
            return state
        }
    }

    /// 对方说话 0–20 秒，我在 14–18 秒同时说（双讲）。返回 (mic, app)。
    private func scene(seconds: Int = 20) -> ([Float], [Float]) {
        let sr = 16000, n = sr * seconds
        var g = SeededGenerator(seed: 0x5461_7065_4D65_6574) // "TapeMeet" — deterministic CI audio scene
        var far = [Float](repeating: 0, count: n), lp: Float = 0
        for i in 0 ..< n where (i / 4000) % 5 != 4 {
            lp = 0.7 * lp + 0.3 * Float.random(in: -1 ... 1, using: &g)
            far[i] = lp * 0.5 * Float(0.6 + 0.4 * sin(Double(i) / 800))
        }
        var app = [Float](repeating: 0, count: n), mic = [Float](repeating: 0, count: n)
        for i in 800 ..< n { app[i] = far[i - 800] }                       // 对方那一路比回声晚 50 ms
        for i in 440 ..< n { mic[i] = 0.4 * far[i - 320] + 0.15 * far[i - 440] }
        for i in sr * 14 ..< sr * 18 { mic[i] += Float(0.1 * sin(2 * Double.pi * 220 * Double(i) / Double(sr))) }
        return (mic, app)
    }

    private func replay(_ r: CaptionRouter, mic: [Float], app: [Float]) -> [Float] {
        final class Box: @unchecked Sendable { var s: [Float] = [] }
        let out = Box()
        r.set(.remote, { _ in })
        r.set(.me, { out.s += $0.samples })
        let remote = r.provider(for: .remote)()!, me = r.provider(for: .me)()!
        var tb = mach_timebase_info_data_t(); mach_timebase_info(&tb)
        let base = mach_absolute_time()
        func host(_ s: Double) -> UInt64 { base + UInt64(s * 1e9 * Double(tb.denom) / Double(tb.numer)) }
        var ev: [(Double, Bool, Int, Int)] = []
        var rng = SeededGenerator(seed: 0x4145_4333_5245_504C) // "AEC3REPL" — deterministic jitter
        var i = 0
        while i < mic.count { let j = min(mic.count, i + 1600); ev.append((Double(j) / 16000 + Double.random(in: 0 ... 0.02, using: &rng), false, i, j)); i = j }
        i = 0
        while i < app.count { let j = min(app.count, i + [160, 320, 480].randomElement(using: &rng)!); ev.append((Double(j) / 16000 + Double.random(in: 0 ... 0.02, using: &rng), true, i, j)); i = j }
        for e in ev.sorted(by: { $0.0 < $1.0 }) {
            let b = LiveAudioBuffer(samples: Array((e.1 ? app : mic)[e.2 ..< e.3]), channelCount: 1, sampleRate: 16000, hostTime: host(e.0))
            e.1 ? remote(b) : me(b)
        }
        return out.s
    }

    private func db(_ s: ArraySlice<Float>) -> Double {
        10 * log10(s.reduce(0) { $0 + Double($1 * $1) } / Double(max(s.count, 1)) + 1e-10)
    }

    func testRouterCancelsEchoAndKeepsDoubleTalk() throws {
        let (mic, app) = scene()
        let r = CaptionRouter(echoCancel: true)
        let out = replay(r, mic: mic, app: app)
        let e = try XCTUnwrap(r.echo?.stats)
        XCTAssertEqual(out.count, mic.count, accuracy: 16000 / 2, "排队最多晚几百毫秒，长度基本不变")
        XCTAssertGreaterThan(e.reductionDB, 12, "实时回声应压掉 12 dB 以上，实际 \(e.reductionDB)")
        XCTAssertLessThan(e.meanDelay, 0.3, "平均延迟 \(e.meanDelay)")
        XCTAssertTrue(r.echo!.healthy, "收敛后体检通过，不再加能量门")
        // 输出比输入晚约 lead；双讲那段（14–18 秒）往后挪一点量：我的声音还在，没被换成静音
        let shift = mic.count - out.count
        let k0 = 16000 * 15 - shift, k1 = 16000 * 17 - shift
        let keep = db(out[k0 ..< k1]) - db(mic[16000 * 15 ..< 16000 * 17])
        XCTAssertGreaterThan(keep, -10, "双讲时我的声音不该被静音，实际变化 \(keep) dB")
        XCTAssertLessThan(r.gatedSeconds, 5, "AEC 正常时能量门基本不出手，实际 \(r.gatedSeconds) s")
    }

    func testRouterWithoutEchoCancelStillGates() {
        let (mic, app) = scene()
        let r = CaptionRouter()
        _ = replay(r, mic: mic, app: app)
        XCTAssertNil(r.echo)
        XCTAssertGreaterThan(r.gatedSeconds, 10, "没开回声消除：对方说话时照旧静音")
    }

    /// 回声消不掉（参考和麦克风里的回声对不上：节奏一样、内容不同，像接错了设备）→ 体检不通过，退回能量门。
    func testFallsBackToGateWhenReferenceIsWrong() {
        let (mic, app) = scene()
        var g = SystemRandomNumberGenerator()
        let wrong = app.map { v in v == 0 ? 0 : abs(v) * Float.random(in: -1.5 ... 1.5, using: &g) }
        let r = CaptionRouter(echoCancel: true)
        let out = replay(r, mic: mic, app: wrong)
        let s = r.echo!.stats
        XCTAssertLessThan(s.healthySeconds, s.seconds - 5, "体检至少有 5 秒判为漏回声")
        XCTAssertGreaterThan(r.gatedSeconds, 5, "AEC3 一开始靠非线性抑制还压得住；发散后体检发现漏回声，退回能量门")
    }

    func testEchoCancelIsOnByDefault() {
        let key = "echoCancel", d = UserDefaults.standard, old = d.object(forKey: key)
        defer { d.set(old, forKey: key) }
        d.removeObject(forKey: key)
        XCTAssertTrue(PostTranscript.echoCancelOn)
        d.set(false, forKey: key)
        XCTAssertFalse(PostTranscript.echoCancelOn)
    }
}
