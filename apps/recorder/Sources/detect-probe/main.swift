import Foundation
import RecorderCore
// 只读探测：每秒检测一次，打印检测器看到的会议（不录音）。
let w = MeetingWatcher(apps: MeetingWatcher.allApps)
for _ in 0..<Int(CommandLine.arguments.dropFirst().first.flatMap(Double.init) ?? 4) {
    if let m = w.poll() { print("DETECTED", m.appName, "|", m.title, "| bundle:", m.bundleURL?.lastPathComponent ?? "-"); print("active:", w.stillActive()); exit(0) }
    Thread.sleep(forTimeInterval: 1)
}
print("no meeting detected")
