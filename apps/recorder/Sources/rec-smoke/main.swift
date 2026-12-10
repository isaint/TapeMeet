import Foundation
import RecorderCore
// 冒烟测试：录 N 秒（默认 6），可选录某个 App（--app <bundle path>），输出到 argv[1] 目录。
let args = CommandLine.arguments
let dir = URL(fileURLWithPath: args.count > 1 ? args[1] : NSTemporaryDirectory() + "rec-smoke")
let secs = Double(ProcessInfo.processInfo.environment["SECS"] ?? "6") ?? 6
let app = ProcessInfo.processInfo.environment["APP"]
let r = Recorder(directory: dir)
do {
    try r.start(appName: app.map { URL(fileURLWithPath: $0).deletingPathExtension().lastPathComponent }, bundleURL: app.map { URL(fileURLWithPath: $0) }, title: "smoke")
    print("recording micOnly=\(r.micOnly)")
    let end = Date().addingTimeInterval(secs)
    while Date() < end { RunLoop.current.run(until: Date().addingTimeInterval(0.5)) }
    let res = try r.stop()
    print("ok stem=\(res.stem) seconds=\(res.seconds) micOnly=\(res.micOnly)")
} catch { print("ERR \(error)"); exit(1) }
