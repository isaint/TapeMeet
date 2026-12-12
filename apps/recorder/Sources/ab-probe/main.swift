import CryptoKit
import Foundation
import RecorderCore

// 2.44 回声消除 A/B：同一场录音，2.43.1 的会后管线（文字回声过滤）vs 再加声学 AEC。
//   ab-probe <录音目录> <stem> <输出目录> <raw|aec> [refine]
// 网关转写结果按音频内容缓存在 <输出目录>/cache（对方那一路两次跑一样，只付一次钱）；原始 JSON（含 phrases 时间）也留着。
// 只读录音目录，不写回。refine 走网关（connectionMode=key 只写进本探针自己的 defaults）。
let a = CommandLine.arguments
guard a.count >= 5 else { print("usage: ab-probe dir stem outdir raw|aec [refine]"); exit(2) }
let dir = URL(fileURLWithPath: a[1]), stem = a[2], out = URL(fileURLWithPath: a[3]), mode = a[4]
let doRefine = a.count > 5 && a[5] == "refine"
UserDefaults.standard.set("key", forKey: Connection.modeKey)
guard let key = WebIQ.loadKey() else { print("no gateway key"); exit(1) }
let cache = out.appendingPathComponent("cache")
try? FileManager.default.createDirectory(at: cache, withIntermediateDirectories: true)

final class Log: @unchecked Sendable {
    let lock = NSLock(); var chunks: [[String: Any]] = []; var calls = 0; var hits = 0
    func add(_ d: [String: Any], hit: Bool) { lock.lock(); chunks.append(d); if hit { hits += 1 } else { calls += 1 }; lock.unlock() }
}
let log = Log()
let base = Connection.normalize(WebIQ.defaultEndpoint)

@Sendable
func parse(_ data: Data) -> String {
    guard let j = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return "" }
    if let c = j["combinedPhrases"] as? [[String: Any]] {
        let t = c.compactMap { $0["text"] as? String }.joined()
        if !t.isEmpty { return t }
    }
    return (j["phrases"] as? [[String: Any]] ?? []).compactMap { $0["text"] as? String }.joined()
}

// 和 PostTranscript.gateway 一样的请求，多一层按内容缓存
let transcribe: PostTranscript.Transcribe = { file in
    let audio = try Data(contentsOf: file)
    let h = SHA256.hash(data: audio).map { String(format: "%02x", $0) }.joined().prefix(24)
    let cf = cache.appendingPathComponent("\(h).json")
    let name = file.deletingPathExtension().lastPathComponent   // app_3 / mic_7
    if let d = try? Data(contentsOf: cf) {
        log.add(["chunk": name, "hash": String(h)], hit: true)
        return PostTranscript.Heard(parse(d))
    }
    let b = UUID().uuidString
    var body = Data()
    func field(_ k: String, _ v: String) { body.append("--\(b)\r\nContent-Disposition: form-data; name=\"\(k)\"\r\n\r\n\(v)\r\n".data(using: .utf8)!) }
    field("model", PostTranscript.model)
    field("definition", #"{"locales":["zh-CN"]}"#)
    body.append("--\(b)\r\nContent-Disposition: form-data; name=\"audio\"; filename=\"\(file.lastPathComponent)\"\r\nContent-Type: audio/flac\r\n\r\n".data(using: .utf8)!)
    body.append(audio)
    body.append("\r\n--\(b)--\r\n".data(using: .utf8)!)
    var req = URLRequest(url: URL(string: base + "/v1/audio/fast-transcriptions")!)
    req.httpMethod = "POST"; req.timeoutInterval = 120
    req.setValue("Bearer " + key, forHTTPHeaderField: "Authorization")
    req.setValue("multipart/form-data; boundary=" + b, forHTTPHeaderField: "Content-Type")
    req.httpBody = body
    let (data, resp) = try await URLSession.shared.data(for: req)
    guard (resp as? HTTPURLResponse)?.statusCode == 200 else { throw URLError(.badServerResponse) }
    try data.write(to: cf)
    log.add(["chunk": name, "hash": String(h)], hit: false)
    return PostTranscript.Heard(parse(data))
}

let sem = DispatchSemaphore(value: 0)
Task {
    defer { sem.signal() }
    do {
        let names = MyNames.load()
        var rec = try PostRefine.load(dir: dir, stem: stem)
        if let md = try? String(contentsOf: dir.appendingPathComponent("\(stem)_captions.md"), encoding: .utf8) {
            rec.captions = PostRefine.liveCaptions(md, me: rec.companion["me"] as? String ?? "", names: names)
        }
        let t0 = Date()
        guard let r = await PostTranscript.run(app: rec.app, mic: rec.mic, live: rec.captions, me: "我", transcribe: transcribe,
                                               echoCancel: mode == "aec") else { print("transcribe failed"); return }
        let took = Date().timeIntervalSince(t0)
        var res: [String: Any] = [
            "mode": mode, "stem": stem, "audio_seconds": r.seconds, "chunks": r.total, "failed": r.failed, "took": took,
            "gateway_calls": log.calls, "cache_hits": log.hits, "chunk_map": log.chunks,
            "segments": r.segments.map { ["at": $0.at, "me": $0.me, "who": $0.who, "text": $0.text] },
            "live": rec.captions.map { ["at": $0.seconds, "me": $0.source == .me, "who": $0.speaker ?? "我", "text": $0.text] },
        ]
        if let e = r.echo { res["echo"] = ["db": e.echoReductionDB, "active": e.remoteActive] }
        if doRefine {
            let comp = MeetingCompanion(names: names, title: rec.title, attendees: [], started: rec.started)
            await comp.restore(state: rec.state.canonicalNames(names))
            await comp.setScreen(rec.pages)
            let t1 = Date()
            if let st = await comp.refine(post: r.segments), let d = try? JSONEncoder().encode(st),
               let o = try? JSONSerialization.jsonObject(with: d) {
                res["refined"] = o; res["refine_took"] = Date().timeIntervalSince(t1)
            } else { res["refined"] = NSNull() }
            res["cost"] = CostMeter.shared.report().json()
            res["me_name"] = names.first ?? "我"
        }
        let tag = a.count > 6 ? a[6] : ""
        let f = out.appendingPathComponent("\(stem)_\(mode)\(doRefine ? "_refine" : "")\(tag).json")
        try JSONSerialization.data(withJSONObject: res, options: [.prettyPrinted, .sortedKeys]).write(to: f)
        print("\(mode): \(r.segments.filter(\.me).count) me / \(r.segments.count) segs, audio \(Int(r.seconds))s, calls \(log.calls) hits \(log.hits), echo \(r.echo.map { String(format: "%.1f dB", $0.echoReductionDB) } ?? "-"), took \(Int(took))s -> \(f.lastPathComponent)")
    } catch { print("error: \(error)") }
}
sem.wait()
