import AudioTapLib
import Foundation

/// 录音开始时就固定给 AudioCaptureSession 的两个 live sink；目标识别器可以在会中切换（Azure → 本机），录音不用重启。
///
/// 2.10 回声门：用扬声器开会时，麦克风会把对方的声音再收一遍，字幕里同一句话会在「对方」和「我」各出一次。
/// 对方那一路最近 0.6 秒有声音时，「我」这一路送给字幕的音频换成静音（只影响字幕，录音文件照常写原声）。
/// 代价：两人同时说话时，「我」那几个字字幕里可能少掉，正式转录不受影响。
///
/// 2.44：开了回声消除（设置 `echoCancel`，默认开）时，「我」这一路先过 WebRTC AEC3（参考 = 对方那一路），
/// 消干净了就不再加能量门，双讲时我说的话也能出字幕；体检发现回声没消掉（刚开始还没收敛、参考丢了）才退回能量门兜底。
public final class CaptionRouter: @unchecked Sendable {
    private let lock = NSLock()
    private var targets: [Caption.Source: LiveAudioSink] = [:]
    /// 2.21：会中声纹要原声（回声门之前），两路都要；字幕开没开都照送。
    private var tee: (@Sendable (Caption.Source, LiveAudioBuffer) -> Void)?
    private var remoteActiveUntil: UInt64 = 0          // mach_absolute_time
    public var echoGate = true
    public static let echoThreshold: Float = 0.01     // 约 -40 dBFS
    public static let echoHold: Double = 0.6
    /// 2.44：实时回声消除（nil = 没开 / 初始化失败，照旧只用能量门）
    public let echo: LiveEchoCanceller?
    /// 能量门实际把「我」换成静音的秒数（写进 meta，A/B 用）
    public private(set) var gatedSeconds = 0.0

    public init(echoCancel: Bool = false, lead: Double = LiveEchoCanceller.defaultLead) { echo = echoCancel ? LiveEchoCanceller(lead: lead) : nil }

    public func set(_ source: Caption.Source, _ sink: LiveAudioSink?) {
        lock.lock(); targets[source] = sink; lock.unlock()
    }

    public func clear() { lock.lock(); targets.removeAll(); lock.unlock() }

    public func setTee(_ f: (@Sendable (Caption.Source, LiveAudioBuffer) -> Void)?) { lock.lock(); tee = f; lock.unlock() }

    /// 2.8：录音会话用 provider（没接字幕时返回 nil，采集线程不分配缓冲），这样会中开关字幕不用重启录音。
    public func provider(for source: Caption.Source) -> LiveAudioSinkProvider {
        { [weak self] in
            guard let self else { return nil }
            self.lock.lock()
            let t = self.targets[source], tee = self.tee
            self.lock.unlock()
            guard t != nil || tee != nil else { return nil }
            let gated = t.map { source == .remote ? self.watchRemote($0) : self.gateMe($0) }
            return { buf in tee?(source, buf); gated?(buf) }
        }
    }

    public var isAttached: Bool { lock.lock(); defer { lock.unlock() }; return !targets.isEmpty }   // 只看字幕，不算声纹

    public func sink(for source: Caption.Source) -> LiveAudioSink {
        { [weak self] buf in
            guard let self else { return }
            self.lock.lock(); let t = self.targets[source], tee = self.tee; self.lock.unlock()
            tee?(source, buf)
            guard let t else { return }
            (source == .remote ? self.watchRemote(t) : self.gateMe(t))(buf)
        }
    }

    /// 对方这一路：照常送字幕，同时记下「最近有声音」；开了回声消除就顺便喂给 AEC 当参考。
    private func watchRemote(_ t: @escaping LiveAudioSink) -> LiveAudioSink {
        { [weak self] buf in
            if let self, let e = self.echo { e.render(Self.mono16k(buf), at: Self.seconds(buf.hostTime)) }
            if let self, self.echoGate, CaptionRouter.rms(buf.samples) > CaptionRouter.echoThreshold {
                let until = CaptionRouter.now(buf.hostTime) + CaptionRouter.ticks(CaptionRouter.echoHold)
                self.lock.lock(); self.remoteActiveUntil = until; self.lock.unlock()
            }
            t(buf)
        }
    }

    /// 我这一路：对方正在出声时换成同样长度的静音（保持时间轴，识别器不会以为断线）。
    /// 2.44：先过回声消除；AEC 体检通过就不加门。
    private func gateMe(_ t: @escaping LiveAudioSink) -> LiveAudioSink {
        { [weak self] input in
            guard let self else { t(input); return }
            var buf = input
            if let e = self.echo {
                let clean = e.capture(Self.mono16k(input), at: Self.seconds(input.hostTime))
                guard !clean.isEmpty else { return }
                buf = LiveAudioBuffer(samples: clean, channelCount: 1, sampleRate: LiveEchoCanceller.rate, hostTime: input.hostTime)
                if e.healthy { t(buf); return }
            }
            guard self.echoGate else { t(buf); return }
            self.lock.lock(); let until = self.remoteActiveUntil; self.lock.unlock()
            if Self.now(input.hostTime) < until {
                self.lock.lock(); self.gatedSeconds += Double(buf.samples.count / max(1, buf.channelCount)) / Double(max(1, buf.sampleRate)); self.lock.unlock()
                t(LiveAudioBuffer(samples: [Float](repeating: 0, count: buf.samples.count), channelCount: buf.channelCount,
                                  sampleRate: buf.sampleRate, hostTime: buf.hostTime))
            } else {
                t(buf)
            }
        }
    }

    /// 回调时刻：采集线程填的 hostTime（replay / 测试里没填就是 0 → 用现在）
    static func now(_ hostTime: UInt64) -> UInt64 { hostTime == 0 ? mach_absolute_time() : hostTime }

    static func seconds(_ hostTime: UInt64) -> Double {
        var tb = mach_timebase_info_data_t()
        mach_timebase_info(&tb)
        return Double(now(hostTime)) * Double(tb.numer) / Double(tb.denom) / 1e9
    }

    static func mono16k(_ b: LiveAudioBuffer) -> [Float] {
        let m = Recorder.downmix(b.samples, channels: max(1, b.channelCount))
        return b.sampleRate == LiveEchoCanceller.rate || b.sampleRate <= 0 ? m : AudioMixer.resample(m, from: b.sampleRate, to: LiveEchoCanceller.rate)
    }

    /// 测试用：对方这一路此刻是否算「在出声」。
    public var remoteIsActive: Bool { lock.lock(); defer { lock.unlock() }; return mach_absolute_time() < remoteActiveUntil }

    static func rms(_ s: [Float]) -> Float {
        guard !s.isEmpty else { return 0 }
        var sum: Float = 0
        for x in s { sum += x * x }
        return (sum / Float(s.count)).squareRoot()
    }

    static func ticks(_ seconds: Double) -> UInt64 {
        var tb = mach_timebase_info_data_t()
        mach_timebase_info(&tb)
        return UInt64(seconds * 1_000_000_000 * Double(tb.denom) / Double(tb.numer))
    }
}
