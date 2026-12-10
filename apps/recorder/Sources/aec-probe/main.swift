import Foundation
import RecorderCore

// 2.44：外放回声消除离线验证。
//   swift run -c release aec-probe <stem>_mic.flac <stem>_app.flac [out.flac] [lead秒] [ns]
// 输出处理后的麦克风文件和压低的 dB；拿 out.flac 去网关转写，跟原麦克风比字数即可（见 docs/ECHO-CANCELLATION.md）。
let a = CommandLine.arguments
guard a.count >= 3 else {
    FileHandle.standardError.write("usage: aec-probe mic.flac app.flac [out.flac] [lead_seconds] [ns]\n".data(using: .utf8)!)
    exit(2)
}
let mic = URL(fileURLWithPath: a[1]), app = URL(fileURLWithPath: a[2])
let out = URL(fileURLWithPath: a.count > 3 ? a[3] : mic.deletingPathExtension().path + "_aec.flac")
let lead = a.count > 4 ? Double(a[4]) ?? EchoCanceller.referenceLead : EchoCanceller.referenceLead
let t0 = Date()
do {
    let s = try EchoCanceller.process(mic: mic, reference: app, to: out, lead: lead, noiseSuppression: a.count > 5 && a[5] == "ns")
    print(String(format: "audio %.0fs  remote-active %.0f%%  echo reduction %.1f dB  lead %.0f ms  took %.1fs  -> %@",
                 s.seconds, s.remoteActive * 100, s.echoReductionDB, lead * 1000, Date().timeIntervalSince(t0), out.path))
} catch {
    FileHandle.standardError.write("failed: \(error.localizedDescription)\n".data(using: .utf8)!)
    exit(1)
}
