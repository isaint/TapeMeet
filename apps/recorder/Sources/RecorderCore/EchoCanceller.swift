import AimeAECC
import AVFoundation
import Foundation
import os

/// 2.44：外放回声消除（声学上消掉，不是按文字删）。
///
/// 用扬声器开会时，麦克风会把对方的声音再收一遍（2.43.1 那场外放的 Teams 会，我这一路九成以上是回声）。
/// 这里用 WebRTC AudioProcessing 的 AEC3（BSD，静态编进 App，Vendor/aec3）：参考信号就是我们本来就录着的
/// 「对方」那一路（Core Audio 进程 tap 抓的会议软件声音），从麦克风里减掉它在房间里的回声，留下我说的话。
///
/// 为什么不是 Azure 的 Microsoft Audio Stack（MAS）：它只有 Windows / Linux 的 C++ / C# / Java 版，
/// macOS 和 Swift / Objective-C SDK 都没有；见 docs/ECHO-CANCELLATION.md。
/// 为什么不是 AVAudioEngine 的 voice processing：它会压低别的 App 的声音、可能抢 Teams 的麦克风，
/// 也不能离线跑、不能指定参考信号。
///
/// 只处理 16 kHz 单声道 Float；内部按 10 ms 一帧攒着送。参考和麦克风两边各有自己的锁，可以在不同线程喂。
public final class EchoCanceller: @unchecked Sendable {
    public static let sampleRate = 16000
    /// 离线处理时参考信号（对方那一路文件）提前多少：录音文件里对方那一路比麦克风里的回声晚约 50 ms，
    /// AEC 要求参考先到。实测提前 100–400 ms 都能压 24–27 dB，0 ms 只有 9 dB；取 200 ms 留余量。
    public static let referenceLead = 0.2

    private let handle: OpaquePointer
    private let frame: Int
    private let renderLock = NSLock(), captureLock = NSLock()
    private var renderPending: [Float] = []
    private var capturePending: [Float] = []

    public init?(noiseSuppression: Bool = false) {
        guard let h = aime_aec_create(Int32(Self.sampleRate), noiseSuppression ? 1 : 0) else { return nil }
        handle = h
        frame = Int(aime_aec_frame(h))
    }

    deinit { aime_aec_destroy(handle) }

    /// 参考信号（对方 / 扬声器那一路）。
    public func render(_ samples: [Float]) {
        renderLock.lock(); defer { renderLock.unlock() }
        renderPending.append(contentsOf: samples)
        var i = 0
        renderPending.withUnsafeBufferPointer { p in
            while i + frame <= p.count {
                aime_aec_render(handle, p.baseAddress! + i)
                i += frame
            }
        }
        renderPending.removeFirst(i)
    }

    /// 麦克风：返回消除后的样本。按 10 ms 攒帧，所以输出比输入最多晚 10 ms，长度总数相同（不足一帧的留到下次）。
    public func capture(_ samples: [Float]) -> [Float] {
        captureLock.lock(); defer { captureLock.unlock() }
        capturePending.append(contentsOf: samples)
        let n = capturePending.count / frame * frame
        guard n > 0 else { return [] }
        var out = Array(capturePending[0 ..< n])
        out.withUnsafeMutableBufferPointer { p in
            var i = 0
            while i < n {
                aime_aec_capture(handle, p.baseAddress! + i)
                i += frame
            }
        }
        capturePending.removeFirst(n)
        return out
    }

    // MARK: 离线：整场录音

    public struct Stats: Sendable, Equatable {
        public var seconds: Double
        /// 对方在说话的帧里，麦克风能量降了多少 dB（越大回声消得越干净）。
        public var echoReductionDB: Double
        /// 对方在说话的帧占比。
        public var remoteActive: Double
    }

    /// 两路 16 kHz 录音 → 去掉回声的麦克风文件（FLAC）。对方那一路提前 `lead` 秒当参考。
    public static func process(mic: URL, reference: URL, to out: URL, lead: Double = referenceLead,
                               noiseSuppression: Bool = false) throws -> Stats {
        let mf = try AVAudioFile(forReading: mic), rf = try AVAudioFile(forReading: reference)
        let fmt = AVAudioFormat(standardFormatWithSampleRate: Double(sampleRate), channels: 1)!
        guard mf.processingFormat.sampleRate == fmt.sampleRate, rf.processingFormat.sampleRate == fmt.sampleRate,
              mf.processingFormat.channelCount == 1, rf.processingFormat.channelCount == 1 else {
            throw CocoaError(.fileReadCorruptFile, userInfo: [NSLocalizedDescriptionKey: "echo cancel: need 16 kHz mono"])
        }
        guard let aec = EchoCanceller(noiseSuppression: noiseSuppression) else {
            throw CocoaError(.featureUnsupported, userInfo: [NSLocalizedDescriptionKey: "echo cancel: init failed"])
        }
        let w = try AVAudioFile(forWriting: out, settings: [AVFormatIDKey: kAudioFormatFLAC, AVSampleRateKey: fmt.sampleRate,
                                                             AVNumberOfChannelsKey: 1, AVLinearPCMBitDepthKey: 16],
                                commonFormat: .pcmFormatFloat32, interleaved: false)
        let skip = AVAudioFramePosition(lead * fmt.sampleRate)
        rf.framePosition = min(skip, rf.length)
        let block = AVAudioFrameCount(sampleRate * 10)
        guard let mb = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: block),
              let rb = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: block) else { throw CocoaError(.fileReadUnknown) }
        var meter = Meter()
        while mf.framePosition < mf.length {
            try mf.read(into: mb, frameCount: block)
            let n = Int(mb.frameLength)
            guard n > 0 else { break }
            var ref = [Float](repeating: 0, count: n)
            if rf.framePosition < rf.length {
                try rf.read(into: rb, frameCount: AVAudioFrameCount(n))
                for i in 0 ..< Int(rb.frameLength) { ref[i] = rb.floatChannelData![0][i] }
            }
            let raw = Array(UnsafeBufferPointer(start: mb.floatChannelData![0], count: n))
            // 一帧一帧交替喂，保证参考总在对应的麦克风帧之前
            var cleaned: [Float] = []
            cleaned.reserveCapacity(n)
            var i = 0
            while i < n {
                let j = min(n, i + aec.frame)
                aec.render(Array(ref[i ..< j]))
                cleaned += aec.capture(Array(raw[i ..< j]))
                i = j
            }
            meter.add(mic: raw, ref: ref, out: cleaned)
            guard let ob = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: AVAudioFrameCount(max(cleaned.count, 1))) else { break }
            ob.frameLength = AVAudioFrameCount(cleaned.count)
            for (k, v) in cleaned.enumerated() { ob.floatChannelData![0][k] = v }
            if ob.frameLength > 0 { try w.write(from: ob) }
        }
        return meter.stats
    }

    /// 回声消除效果：按 20 ms 一格，对方那一路有声（> -45 dBFS）的格子里，麦克风原声和处理后的平均能量差。
    struct Meter {
        var micDB = 0.0, outDB = 0.0, active = 0, total = 0
        mutating func add(mic: [Float], ref: [Float], out: [Float]) {
            let w = 320
            var i = 0
            while i + w <= min(mic.count, ref.count, out.count) {
                total += 1
                if Self.db(ref[i ..< i + w]) > -45 {
                    active += 1
                    micDB += Self.db(mic[i ..< i + w])
                    outDB += Self.db(out[i ..< i + w])
                }
                i += w
            }
        }
        static func db(_ s: ArraySlice<Float>) -> Double {
            var e: Double = 0
            for x in s { e += Double(x * x) }
            return 10 * log10(e / Double(max(s.count, 1)) + 1e-10)
        }
        var stats: Stats {
            Stats(seconds: Double(total) * 0.02, echoReductionDB: active > 0 ? (micDB - outDB) / Double(active) : 0,
                  remoteActive: total > 0 ? Double(active) / Double(total) : 0)
        }
    }
}
