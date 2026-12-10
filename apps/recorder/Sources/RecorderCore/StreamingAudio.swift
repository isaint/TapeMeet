@preconcurrency import AVFoundation
import Foundation

/// 2.8 稳定性：录音收尾改成分块流式处理，内存只和块大小有关（约 10 秒音频），不再和会议长度成正比。
/// 以前 2 小时的会议要把约 2.8 GB 的原始 app 音轨读进内存两份，并在主线程上做完，菜单栏会卡住。
/// 输出与原来的一次性实现相同：16 kHz 单声道 16 位 WAV；混音规则（回声门限、延迟对齐、重叠区取平均、长的一轨补尾）不变。
enum StreamingAudio {
    static let chunkSeconds = 10

    private static func wavSettings(_ rate: Int) -> [String: Any] {
        [AVFormatIDKey: kAudioFormatLinearPCM, AVSampleRateKey: rate, AVNumberOfChannelsKey: 1,
         AVLinearPCMBitDepthKey: 16, AVLinearPCMIsFloatKey: false]
    }

    /// 进程 tap 写的原始交错 Float32（rate / channels）→ 16 kHz 单声道 WAV。返回写出的帧数；没有可用数据时不建文件、返回 0。
    static func convertRawApp(raw: URL, rate: Int, channels: Int, to out: URL,
                              target: Int = AudioConstants.targetSampleRate) throws -> Int {
        guard rate > 0, let h = try? FileHandle(forReadingFrom: raw) else { return 0 }
        defer { try? h.close() }
        let ch = max(1, channels)
        let frameBytes = MemoryLayout<Float>.size * ch
        let chunkFrames = rate * chunkSeconds
        guard let src = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: Double(rate), channels: 1, interleaved: false),
              let dst = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: Double(target), channels: 1, interleaved: false),
              let conv = AVAudioConverter(from: src, to: dst) else { throw AudioMixerError.formatCreationFailed }

        final class State: @unchecked Sendable { var pending: AVAudioPCMBuffer?; var eof = false }
        let st = State()
        var file: AVAudioFile?
        var written = 0
        let outCap = AVAudioFrameCount(Double(chunkFrames) * Double(target) / Double(rate)) + 4096

        func readChunk() throws {
            let data = try h.read(upToCount: chunkFrames * frameBytes) ?? Data()
            let frames = data.count / frameBytes
            guard frames > 0 else { st.eof = true; return }
            guard let buf = AVAudioPCMBuffer(pcmFormat: src, frameCapacity: AVAudioFrameCount(frames)) else {
                throw AudioMixerError.bufferCreationFailed
            }
            buf.frameLength = AVAudioFrameCount(frames)
            let dstPtr = buf.floatChannelData![0]   // swiftlint:disable:this force_unwrapping
            data.withUnsafeBytes { raw in
                let f = raw.bindMemory(to: Float.self)
                if ch == 1 {
                    for i in 0..<frames { dstPtr[i] = f[i] }
                } else {
                    let scale = 1 / Float(ch)
                    for i in 0..<frames {
                        var s: Float = 0
                        for c in 0..<ch { s += f[i * ch + c] }
                        dstPtr[i] = s * scale
                    }
                }
            }
            st.pending = buf
        }

        while true {
            let stop: Bool = try autoreleasepool {
            if st.pending == nil && !st.eof { try readChunk() }
            guard let outBuf = AVAudioPCMBuffer(pcmFormat: dst, frameCapacity: outCap) else { throw AudioMixerError.bufferCreationFailed }
            var err: NSError?
            let status = conv.convert(to: outBuf, error: &err) { _, s in
                if let p = st.pending { st.pending = nil; s.pointee = .haveData; return p }
                s.pointee = st.eof ? .endOfStream : .noDataNow
                return nil
            }
            if status == .error { throw err ?? AudioMixerError.bufferCreationFailed }
            if outBuf.frameLength > 0 {
                if file == nil { file = try AVAudioFile(forWriting: out, settings: wavSettings(target)) }
                try file?.write(from: outBuf)
                written += Int(outBuf.frameLength)
            }
            if status == .endOfStream { return true }
            if status == .inputRanDry && st.eof && st.pending == nil && outBuf.frameLength == 0 { return true }
            return false
            }
            if stop { break }
        }
        file = nil
        if written > 0 { try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: out.path) }
        return written
    }

    static func frames(_ url: URL) -> Int {
        guard let f = try? AVAudioFile(forReading: url) else { return 0 }
        return Int(f.length)
    }

    /// 从 file 读 [start, start+count) 的单声道样本；范围外补 0（用来表达延迟对齐时前面补的零）。
    private static func readRange(_ file: AVAudioFile, length: Int, start: Int, count: Int) throws -> [Float] {
        var out = [Float](repeating: 0, count: count)
        let lo = max(0, start), hi = min(length, start + count)
        guard hi > lo else { return out }
        let fmt = file.processingFormat
        guard let buf = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: AVAudioFrameCount(hi - lo)) else {
            throw AudioMixerError.bufferCreationFailed
        }
        file.framePosition = AVAudioFramePosition(lo)
        try file.read(into: buf, frameCount: AVAudioFrameCount(hi - lo))
        guard let d = buf.floatChannelData else { throw AudioMixerError.noFloatData }
        let chs = Int(fmt.channelCount), n = Int(buf.frameLength)
        for i in 0..<n {
            var s: Float = 0
            for c in 0..<chs { s += d[c][i] }
            out[lo - start + i] = chs == 1 ? s : s / Float(chs)
        }
        return out
    }

    /// 与 `AudioMixer.mix` 同样的规则，分块完成。
    static func mix(app: URL, mic: URL, out: URL, micDelay: TimeInterval,
                    sampleRate: Int = AudioConstants.targetSampleRate, threshold: Float = 0.01) throws {
        let appFile = try AVAudioFile(forReading: app), micFile = try AVAudioFile(forReading: mic)
        let appCount = Int(appFile.length), micCount = Int(micFile.length)
        let delay = AudioMixer.clampMicDelay(micDelay)
        let window = sampleRate / 50
        let chunk = sampleRate * chunkSeconds

        // 第 1 遍：对方音轨每 20 ms 的能量 → 门限掩码（前 40 ms、后 200 ms），与 suppressEcho 相同。
        let appWindows = window > 0 ? appCount / window : 0
        var gate = [Bool](repeating: false, count: appWindows)
        if appWindows > 0 {
            var w = 0
            var pos = 0
            while pos < appWindows * window {
                try autoreleasepool {
                let n = min(chunk - chunk % window, appWindows * window - pos)
                let s = try readRange(appFile, length: appCount, start: pos, count: n)
                var k = 0
                while k + window <= s.count {
                    var sq: Float = 0
                    for j in k..<(k + window) { sq += s[j] * s[j] }
                    if sqrt(sq / Float(window)) > threshold {
                        for g in max(0, w - 2)...min(appWindows - 1, w + 10) { gate[g] = true }
                    }
                    w += 1; k += window
                }
                pos += n
                }
            }
        }
        let delayWindows = window > 0 ? Int(delay * Double(sampleRate)) / window : 0
        let micWindows = window > 0 ? micCount / window : 0

        // 延迟对齐：与原实现一样，只有补零长度小于该轨长度时才补。
        let shift = Int(abs(delay) * Double(sampleRate))
        let micShift = delay > 0 && shift > 0 && shift < micCount ? shift : 0
        let appShift = delay < 0 && shift > 0 && shift < appCount ? shift : 0
        let A = appCount + appShift, M = micCount + micShift
        let total = max(A, M), overlap = min(A, M)

        let file = try AVAudioFile(forWriting: out, settings: wavSettings(sampleRate))
        guard let fmt = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: Double(sampleRate), channels: 1, interleaved: false)
        else { throw AudioMixerError.formatCreationFailed }
        var t = 0
        while t < total {
            try autoreleasepool {
            let n = min(chunk, total - t)
            let a = try readRange(appFile, length: appCount, start: t - appShift, count: n)
            var m = try readRange(micFile, length: micCount, start: t - micShift, count: n)
            if appWindows > 0 {
                for i in 0..<n {
                    let k = t - micShift + i                      // 原始（未移位）麦克风样本序号
                    guard k >= 0, k < micCount, window > 0 else { continue }
                    let wi = k / window
                    guard wi < micWindows else { continue }
                    let ai = wi + delayWindows
                    if ai >= 0 && ai < appWindows && gate[ai] { m[i] = 0 }
                }
            }
            guard let buf = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: AVAudioFrameCount(n)) else {
                throw AudioMixerError.bufferCreationFailed
            }
            buf.frameLength = AVAudioFrameCount(n)
            let o = buf.floatChannelData![0]   // swiftlint:disable:this force_unwrapping
            for i in 0..<n {
                let g = t + i
                if g < overlap { o[i] = (a[i] + m[i]) / 2 }
                else if g < A { o[i] = a[i] }
                else { o[i] = m[i] }
            }
            try file.write(from: buf)
            t += n
            }
        }
        try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: out.path)
    }
}
