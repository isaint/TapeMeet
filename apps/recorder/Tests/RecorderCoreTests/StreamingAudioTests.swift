import AVFoundation
@testable import RecorderCore
import XCTest

/// 2.8：流式收尾必须和原来的一次性实现结果一致，且长录音不占大内存。
final class StreamingAudioTests: XCTestCase {
    private var dir: URL!
    override func setUpWithError() throws {
        dir = FileManager.default.temporaryDirectory.appendingPathComponent("lite-stream-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    }
    override func tearDownWithError() throws { try? FileManager.default.removeItem(at: dir) }

    /// 讲话一阵、停一阵的信号，让回声门限有开有关。
    private func bursts(_ hz: Float, seconds: Double, rate: Int, channels: Int, period: Double, phase: Double) -> [Float] {
        let n = Int(seconds * Double(rate))
        var out = [Float](repeating: 0, count: n * channels)
        for i in 0..<n {
            let t = Double(i) / Double(rate)
            let on = (t + phase).truncatingRemainder(dividingBy: period) < period / 2
            let v: Float = on ? 0.3 * sin(2 * .pi * hz * Float(i) / Float(rate)) : 0
            for c in 0..<channels { out[i * channels + c] = v }
        }
        return out
    }

    private func read(_ url: URL) throws -> [Float] { try AudioMixer.loadAudioFileAsFloat32(url: url) }

    func testConvertMatchesOldResampleWithinTolerance() throws {
        let raw = dir.appendingPathComponent("app.raw")
        let stereo = bursts(440, seconds: 25, rate: 48000, channels: 2, period: 3, phase: 0)
        try stereo.withUnsafeBytes { try Data($0).write(to: raw) }
        let out = dir.appendingPathComponent("app.wav")
        let n = try StreamingAudio.convertRawApp(raw: raw, rate: 48000, channels: 2, to: out)
        let old = AudioMixer.resample(Recorder.downmix(stereo, channels: 2), from: 48000, to: 16000)
        XCTAssertEqual(Double(n), Double(old.count), accuracy: 64, "frame count")
        let new = try read(out)
        // 两种实现的滤波器状态在块边界上可能有极小差别；16 位量化后误差应很小。
        var maxErr: Float = 0
        for i in 200..<(min(new.count, old.count) - 200) { maxErr = max(maxErr, abs(new[i] - old[i])) }
        XCTAssertLessThan(maxErr, 0.01)
    }

    func testMixMatchesOldImplementationExactly() throws {
        for delay in [0.0, 0.35, -0.5] {
            let app = dir.appendingPathComponent("a\(delay).wav"), mic = dir.appendingPathComponent("m\(delay).wav")
            try AudioMixer.saveWAV(samples: bursts(440, seconds: 23, rate: 16000, channels: 1, period: 2, phase: 0), sampleRate: 16000, url: app)
            try AudioMixer.saveWAV(samples: bursts(220, seconds: 21.3, rate: 16000, channels: 1, period: 1.4, phase: 0.3), sampleRate: 16000, url: mic)
            let oldOut = dir.appendingPathComponent("old\(delay).wav"), newOut = dir.appendingPathComponent("new\(delay).wav")
            try AudioMixer.mix(appAudioPath: app, micAudioPath: mic, outputPath: oldOut, micDelay: delay, sampleRate: 16000)
            try StreamingAudio.mix(app: app, mic: mic, out: newOut, micDelay: delay)
            let o = try read(oldOut), n = try read(newOut)
            XCTAssertEqual(o.count, n.count, "length, delay \(delay)")
            var diff = 0
            for i in 0..<min(o.count, n.count) where abs(o[i] - n[i]) > 1.0 / 32768 { diff += 1 }
            XCTAssertEqual(diff, 0, "samples differ, delay \(delay)")
        }
    }

    func testLongRecordingFinalizeKeepsMemoryBounded() throws {
        // 30 分钟 48 kHz 立体声 ≈ 690 MB 原始数据；分块写，避免测试本身占内存。
        let stem = "20261115_090000_long"
        let w = dir.appendingPathComponent(".\(stem).recording")
        try FileManager.default.createDirectory(at: w, withIntermediateDirectories: true)
        let raw = w.appendingPathComponent("app.raw")
        FileManager.default.createFile(atPath: raw.path, contents: nil)
        let h = try FileHandle(forWritingTo: raw)
        let block = bursts(440, seconds: 10, rate: 48000, channels: 2, period: 3, phase: 0)
        let blockData = block.withUnsafeBytes { Data($0) }
        for _ in 0..<180 { try h.write(contentsOf: blockData) }
        try h.close()
        let micURL = w.appendingPathComponent("mic.wav")
        let micFile = try AVAudioFile(forWriting: micURL, settings: [AVFormatIDKey: kAudioFormatLinearPCM, AVSampleRateKey: 16000,
                                                                    AVNumberOfChannelsKey: 1, AVLinearPCMBitDepthKey: 16, AVLinearPCMIsFloatKey: false])
        let micBlock = bursts(220, seconds: 10, rate: 16000, channels: 1, period: 1.4, phase: 0.3)
        let fmt = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 16000, channels: 1, interleaved: false)!
        let buf = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: AVAudioFrameCount(micBlock.count))!
        buf.frameLength = AVAudioFrameCount(micBlock.count)
        micBlock.withUnsafeBufferPointer { buf.floatChannelData![0].update(from: $0.baseAddress!, count: micBlock.count) }
        for _ in 0..<180 { try micFile.write(from: buf) }

        let before = residentMB()
        var peak = before
        let done = expectation(description: "finalize")
        let sampler = Timer(timeInterval: 0.05, repeats: true) { _ in peak = max(peak, self.residentMB()) }
        RunLoop.main.add(sampler, forMode: .common)
        var result: Recorder.Result?
        DispatchQueue.global().async {
            result = try? Recorder.finalize(work: w, stem: stem, into: self.dir, appRate: 48000, appChannels: 2, micDelay: 0.2, meta: [:])
            done.fulfill()
        }
        wait(for: [done], timeout: 600)
        sampler.invalidate()
        XCTAssertNotNil(result)
        XCTAssertEqual(result?.seconds ?? 0, 1800, accuracy: 1)
        XCTAssertLessThan(peak - before, 100, "peak extra memory \(peak - before) MB (measured 9 MB; the old in-memory path needed > 1.5 GB)")
    }

    private func residentMB() -> Double {
        var info = mach_task_basic_info()
        var count = mach_msg_type_number_t(MemoryLayout<mach_task_basic_info>.size) / 4
        let r = withUnsafeMutablePointer(to: &info) { $0.withMemoryRebound(to: integer_t.self, capacity: Int(count)) {
            task_info(mach_task_self_, task_flavor_t(MACH_TASK_BASIC_INFO), $0, &count) } }
        return r == KERN_SUCCESS ? Double(info.resident_size) / 1_048_576 : 0
    }
}
