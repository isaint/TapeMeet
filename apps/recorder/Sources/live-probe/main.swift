import AudioTapLib
import AVFoundation
import Foundation
import RecorderCore

// 2.44 会中回声消除 replay：把已有录音的两路按「实时回调」的样子喂给 CaptionRouter（和 App 同一个类），
// 把「我」这一路最终送给字幕引擎的音频写成文件，再拿去转写 / 统计。不录音、不联网。
//   [LEAD_MS=100] live-probe <mic.flac> <app.flac> <out.flac> <gate|aec> [jitter_ms]
// 回调形状照真机：麦克风每 100 ms 一块（1600 样本），会议 App 的 tap 每 10–30 ms 一块；对方那一路整块是数字静音时
// tap 不回调（真机就是这样）；回调时刻 = 这一块最后一个样本的时刻 + 随机抖动。
let a = CommandLine.arguments
guard a.count >= 5 else { print("usage: live-probe mic.flac app.flac out.wav gate|aec [jitter_ms]"); exit(2) }
func read(_ p: String) throws -> [Float] {
    let f = try AVAudioFile(forReading: URL(fileURLWithPath: p))
    let b = AVAudioPCMBuffer(pcmFormat: f.processingFormat, frameCapacity: AVAudioFrameCount(f.length))!
    try f.read(into: b)
    return Array(UnsafeBufferPointer(start: b.floatChannelData![0], count: Int(b.frameLength)))
}
let mic = try read(a[1]), app = try read(a[2])
let aecOn = a[4] == "aec"
let jitter = (a.count > 5 ? Double(a[5]) ?? 20 : 20) / 1000
let lead = ProcessInfo.processInfo.environment["LEAD_MS"].flatMap(Double.init).map { $0 / 1000 } ?? LiveEchoCanceller.defaultLead
let router = CaptionRouter(echoCancel: aecOn, lead: lead)
final class Out: @unchecked Sendable { var s: [Float] = [] }
let out = Out()
router.set(.remote, { _ in })
router.set(.me, { out.s += $0.samples })
let remote = router.provider(for: .remote)()!, me = router.provider(for: .me)()!

var tb = mach_timebase_info_data_t(); mach_timebase_info(&tb)
let base = mach_absolute_time()
func host(_ sec: Double) -> UInt64 { base + UInt64(sec * 1e9 * Double(tb.denom) / Double(tb.numer)) }

// 事件表：(回调时刻, 哪一路, 起, 止)
var ev: [(t: Double, remote: Bool, i: Int, j: Int)] = []
var g = SystemRandomNumberGenerator()
var i = 0
while i < mic.count { let j = min(mic.count, i + 1600); ev.append((Double(j) / 16000 + Double.random(in: 0 ... jitter, using: &g), false, i, j)); i = j }
i = 0
while i < app.count {
    let j = min(app.count, i + [160, 320, 480].randomElement(using: &g)!)
    if app[i ..< j].contains(where: { $0 != 0 }) { ev.append((Double(j) / 16000 + Double.random(in: 0 ... jitter, using: &g), true, i, j)) }
    i = j
}
ev.sort { $0.t < $1.t }
let c0 = clock()
let w0 = Date()
for e in ev {
    let s = Array((e.remote ? app : mic)[e.i ..< e.j])
    let b = LiveAudioBuffer(samples: s, channelCount: 1, sampleRate: 16000, hostTime: host(e.t))
    e.remote ? remote(b) : me(b)
}
let cpu = Double(clock() - c0) / Double(CLOCKS_PER_SEC)
// 输出比输入晚（AEC 排队），尾巴不足的补静音，写成和原始一样长
var o = out.s
let shift = aecOn ? max(0, mic.count - o.count) : 0
if o.count < mic.count { o += [Float](repeating: 0, count: mic.count - o.count) }
let fmt = AVAudioFormat(standardFormatWithSampleRate: 16000, channels: 1)!
do {   // 作用域结束时 AVAudioFile 关闭、写好文件头
    let wf = try AVAudioFile(forWriting: URL(fileURLWithPath: a[3]), settings: [AVFormatIDKey: kAudioFormatFLAC, AVSampleRateKey: 16000, AVNumberOfChannelsKey: 1, AVLinearPCMBitDepthKey: 16])
    let ob = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: AVAudioFrameCount(o.count))!
    ob.frameLength = ob.frameCapacity
    for (k, v) in o.enumerated() { ob.floatChannelData![0][k] = v }
    try wf.write(from: ob)
}
var res: [String: Any] = ["mode": a[4], "seconds": Double(mic.count) / 16000, "gated_seconds": router.gatedSeconds,
                          "cpu_total": cpu, "wall": Date().timeIntervalSince(w0), "output_samples": out.s.count, "tail_shift": shift]
if let e = router.echo?.stats {
    res["aec"] = ["seconds": e.seconds, "remote_active": e.remoteActive, "reduction_db": e.reductionDB, "healthy_seconds": e.healthySeconds,
                  "cpu": e.cpuSeconds, "mean_delay_ms": e.meanDelay * 1000, "max_delay_ms": e.maxDelay * 1000, "ref_gaps": e.refGaps, "ref_padded": e.refPadded]
}
let d = try JSONSerialization.data(withJSONObject: res, options: [.prettyPrinted, .sortedKeys])
try d.write(to: URL(fileURLWithPath: a[3] + ".json"))
print(String(decoding: d, as: UTF8.self))
