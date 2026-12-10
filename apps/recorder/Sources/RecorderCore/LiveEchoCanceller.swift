import Foundation

/// 2.44：会中实时回声消除（字幕用）。两路音频各自从采集线程进来：对方 = 会议 App 的进程 tap，我 = 麦克风；
/// 时间戳是回调时刻（秒，同一个时钟）。
///
/// 对齐：录音文件里对方那一路比麦克风里的回声晚约 50 ms（实测 21–52 ms），实时回调的先后也不固定。AEC3 要求参考先到，
/// 所以麦克风这一路先排队：处理麦克风第 x 秒之前，参考要先喂到 x + `lead`。replay 两场外放会实测：
/// 提前 100 ms 和 200 ms 一样压 21–24 dB，60 ms 其中一场掉到 12.5 dB；取 100 ms（「我」的字幕平均晚约 150 ms）。
/// 对方没出声时 tap 可能不回调，等 `maxWait` 还没来就当参考是静音，所以「我」的字幕最多晚 lead + maxWait。
///
/// 体检（决定要不要退回 2.10 的能量门）：每 3 秒看一次，对方在出声的帧里，处理后的麦克风还跟着对方的起伏走
/// （包络相关 > 0.5）而且还够响（> -40 dBFS）= 回声没消掉（刚开始还没收敛、外接设备延迟太大、参考丢了）；
/// 或者原始麦克风明显跟着对方走、却只压掉不到 10 dB（参考接错了，AEC3 的非线性抑制只是在乱压）。
/// 戴耳机时麦克风本来就不跟对方走，双讲时跟的是我自己的声音，都算正常。
public final class LiveEchoCanceller: @unchecked Sendable {
    public static let rate = EchoCanceller.sampleRate
    public static let defaultLead = 0.1
    public let lead: Double
    public static let maxWait = 0.15
    static let frame = 160                       // 10 ms

    private let aec: EchoCanceller
    private let lock = NSLock()
    private var t0: Double?
    private var refPos = 0                       // 已经喂进 AEC 的参考到时间轴第几个样本
    private var refLevel = [Float](repeating: -100, count: 1024)   // 每 10 ms 一格的参考电平（dB），按时间轴取模
    private var micQueue: [Float] = []
    private var micStart = 0                     // micQueue[0] 在时间轴上的位置
    private var micStarted = false

    // 体检：最近 3 秒，每 10 ms 一格
    private var winIn: [Float] = [], winOut: [Float] = [], winRef: [Float] = []
    private var sinceCheck = 0
    public private(set) var healthy = false      // 第一次体检之前按「没消干净」算（对方不出声时门本来也不关）

    // 统计（写进 meta，也给 replay 用）
    public struct Stats: Sendable, Equatable {
        public var seconds = 0.0                 // 处理了多少秒麦克风
        public var remoteActive = 0.0            // 其中对方在出声的秒数
        public var reductionDB = 0.0             // 对方在出声时平均压低多少 dB
        public var healthySeconds = 0.0          // 体检通过（不加门）的秒数
        public var cpuSeconds = 0.0
        public var meanDelay = 0.0               // 麦克风排队的平均延迟（秒）
        public var maxDelay = 0.0
        public var refGaps = 0                   // 对方那一路断开补静音的次数
        public var refPadded = 0.0               // 等不到参考、当静音补的秒数
    }
    private var st = Stats()
    private var reductionSum = 0.0, activeFrames = 0, delaySum = 0.0, delayN = 0

    public init?(lead: Double = defaultLead) {
        guard let a = EchoCanceller() else { return nil }
        aec = a
        self.lead = lead
    }

    public var stats: Stats {
        lock.lock(); defer { lock.unlock() }
        var s = st
        s.reductionDB = activeFrames > 0 ? reductionSum / Double(activeFrames) : 0
        s.meanDelay = delayN > 0 ? delaySum / Double(delayN) : 0
        return s
    }

    private func pos(_ t: Double) -> Int {
        if t0 == nil { t0 = t - 1 }              // 时间轴从第一块之前 1 秒起算，位置永远是正数
        return Int(((t - t0!) * Double(Self.rate)).rounded())
    }

    /// 对方那一路（16 kHz 单声道）。`at` = 这一块最后一个样本的时刻。
    public func render(_ samples: [Float], at t: Double) {
        guard !samples.isEmpty else { return }
        lock.lock(); defer { lock.unlock() }
        let c0 = DispatchTime.now().uptimeNanoseconds
        let end = pos(t), start = end - samples.count
        var s = samples[...]
        if start - refPos > 320 {                // 断过（对方没声音时 tap 不回调）：补静音，保持时间轴
            feedRef(ArraySlice(repeating: 0, count: start - refPos))
            st.refGaps += 1
        } else if refPos - end > Self.rate / 10 { // 参考比时钟超前 100 ms 以上（回调扎堆 / 时钟漂移）：丢掉重复的部分
            s = s.dropFirst(min(s.count, refPos - end))
        }
        feedRef(s)
        st.cpuSeconds += Double(DispatchTime.now().uptimeNanoseconds - c0) / 1e9
    }

    private func feedRef(_ s: ArraySlice<Float>) {
        guard !s.isEmpty else { return }
        aec.render(Array(s))
        // 记电平：按 10 ms 一格
        var i = s.startIndex, p = refPos
        while i < s.endIndex {
            let j = min(s.endIndex, i + Self.frame - p % Self.frame)
            let k = (p / Self.frame) % refLevel.count
            let d = Float(EchoCanceller.Meter.db(s[i ..< j]))
            refLevel[k] = p % Self.frame == 0 ? d : max(refLevel[k], d)
            p += j - i; i = j
        }
        refPos = p
    }

    /// 麦克风（16 kHz 单声道）→ 消掉回声后的样本。先排队，所以返回的比送进来的晚 lead 左右，总长度一致。
    public func capture(_ samples: [Float], at t: Double) -> [Float] {
        guard !samples.isEmpty else { return [] }
        lock.lock(); defer { lock.unlock() }
        let c0 = DispatchTime.now().uptimeNanoseconds
        let end = pos(t), start = end - samples.count
        if !micStarted { micStart = start; micStarted = true }
        let expected = micStart + micQueue.count
        if start - expected > Self.rate / 10 {                // 麦克风断过：补静音
            micQueue += [Float](repeating: 0, count: start - expected)
        } else if expected - start > Self.rate / 10 {         // 时钟漂移：只挪时间轴
            micStart -= expected - start
        }
        micQueue += samples
        let leadN = Int(lead * Double(Self.rate)), waitN = Int(Self.maxWait * Double(Self.rate))
        var out: [Float] = []
        var used = 0
        while micQueue.count - used >= Self.frame {
            let x = micStart + used
            let need = x + Self.frame + leadN
            if refPos < need {
                guard end - (x + Self.frame) >= leadN + waitN else { break }
                st.refPadded += Double(need - refPos) / Double(Self.rate)
                feedRef(ArraySlice(repeating: 0, count: need - refPos))
            }
            let raw = Array(micQueue[used ..< used + Self.frame])
            let clean = aec.capture(raw)
            out += clean
            track(raw: raw, clean: clean, at: x)
            delaySum += Double(end - x) / Double(Self.rate); delayN += 1
            st.maxDelay = max(st.maxDelay, Double(end - x) / Double(Self.rate))
            used += Self.frame
        }
        micQueue.removeFirst(used)
        micStart += used
        st.cpuSeconds += Double(DispatchTime.now().uptimeNanoseconds - c0) / 1e9
        return out
    }

    private func track(raw: [Float], clean: [Float], at x: Int) {
        let di = Float(EchoCanceller.Meter.db(raw[...])), dout = Float(EchoCanceller.Meter.db(clean[...]))
        // 回声对应的参考在 x 之后 0–100 ms（文件里参考比回声晚 21–52 ms）
        var dr: Float = -100
        for k in 0 ... 10 { dr = max(dr, refLevel[((x / Self.frame) + k) % refLevel.count]) }
        st.seconds += 0.01
        if dr > -45 {
            st.remoteActive += 0.01
            reductionSum += Double(di - dout); activeFrames += 1
        }
        if healthy { st.healthySeconds += 0.01 }
        winIn.append(di); winOut.append(dout); winRef.append(dr)
        if winIn.count > 300 { winIn.removeFirst(); winOut.removeFirst(); winRef.removeFirst() }
        sinceCheck += 1
        if sinceCheck >= 50, winIn.count >= 150 { sinceCheck = 0; check() }
    }

    /// 体检：见类注释。
    private func check() {
        let act = winRef.indices.filter { winRef[$0] > -45 }
        guard act.count >= 30 else { return }        // 对方几乎没出声：保持上次结论
        let follow = Self.corr(winOut, winRef)
        var e: Float = 0
        for i in act { e += pow(10, winOut[i] / 10) }
        let level = 10 * log10(e / Float(act.count) + 1e-10)
        // 第二条：麦克风原声跟着对方走（有回声），但对方出声时只压掉不到 10 dB（参考不对 / 延迟超出范围）
        let echoIn = Self.corr(winIn, winRef)
        var red: Float = 0, ein: Float = 0
        for i in act { red += winIn[i] - winOut[i]; ein += pow(10, winIn[i] / 10) }
        red /= Float(act.count)
        let inLevel = 10 * log10(ein / Float(act.count) + 1e-10)
        healthy = !((follow > 0.5 && level > -40) || (echoIn > 0.5 && red < 10 && inLevel > -45))
    }

    static func corr(_ a: [Float], _ b: [Float]) -> Float {
        let n = Float(a.count)
        guard n > 1 else { return 0 }
        let ma = a.reduce(0, +) / n, mb = b.reduce(0, +) / n
        var sab: Float = 0, saa: Float = 0, sbb: Float = 0
        for i in a.indices { let x = a[i] - ma, y = b[i] - mb; sab += x * y; saa += x * x; sbb += y * y }
        return saa > 0 && sbb > 0 ? sab / (saa * sbb).squareRoot() : 0
    }
}
