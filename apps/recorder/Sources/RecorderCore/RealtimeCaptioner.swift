import AudioTapLib
import Foundation
import os.log

private let logger = Logger(subsystem: RecorderLog.subsystem, category: "RealtimeCaptions")

/// Azure 实时转写（OpenAI Realtime 协议的 transcription 会话）。
///
/// 两种后端，同一协议（`session.update` type=transcription → `input_audio_buffer.append` / `commit` →
/// `conversation.item.input_audio_transcription.delta / intermediate / completed`）：
/// - `MAI-Transcribe-2-Streaming`（`wss://<res>.services.ai.azure.com/mai/v1/realtime?intent=transcription`），
///   低延迟、有 `intermediate` 临时结果。
/// - `gpt-realtime-whisper` / `gpt-live-transcribe`（`wss://<res>.openai.azure.com/openai/v1/realtime?intent=transcription`）。
/// 认证：Azure CLI 的 Entra ID 令牌（`--subscription` 决定租户）或网关 Bearer Key。
public struct RealtimeSettings: Sendable {
    public var host: String          // <resource>.openai.azure.com 或 <resource>.services.ai.azure.com
    public var path: String          // /openai/v1/realtime?intent=transcription 或 /mai/v1/realtime?intent=transcription
    public var model: String         // 部署名或模型 ID
    public var language: String?     // zh
    public var delay: String?        // low
    public var rate: Int             // 24000（whisper）/ 16000（MAI）
    public var commitSeconds: Double // 一段最长 N 秒（缺省 10）；平时按标点和停顿提交，见 CommitPolicy
    public var subscription: String
    public var phrases: [String] = []   // 专有名词：whisper 用 prompt；MAI 流式目前不收短语表，不传
    /// 用 API Key 连网关（Connection.realtime）时的 Bearer；nil = 用 Azure CLI 令牌。
    public var bearer: String? = nil
    public var secure: Bool = true

    /// 识别语言提示。"" = 不给提示（模型自己判断，中英夹杂时用）；缺省 zh。
    public static func languageHint(_ d: UserDefaults = .standard) -> String? {
        let l = d.string(forKey: "captionLanguage") ?? "zh"
        return l.isEmpty ? nil : l
    }

    public static func load(_ d: UserDefaults = .standard) -> RealtimeSettings {
        let sub = RoleSelectionStore.subscription(d)
        let commit = d.object(forKey: "captionMaxSegmentSeconds") as? Double ?? 10
        let backend = d.string(forKey: "captionRealtimeBackend") ?? "mai"

        // 优先使用「连接」页通过 Azure CLI 发现并选中的 Speech 实时流式部署
        if let role = RoleSelectionStore.load(.speechStreaming, scope: .azure, d), role.isConfigured {
            switch role.wireFormat {
            case .maiRealtime:
                return RealtimeSettings(
                    host: role.realtimeHost,
                    path: "/mai/v1/realtime?intent=transcription",
                    model: role.model,
                    language: languageHint(d), delay: nil, rate: 24000,
                    commitSeconds: commit, subscription: sub)
            case .openaiRealtime:
                let isLive = role.model.lowercased().contains("live")
                return RealtimeSettings(
                    host: role.realtimeHost,
                    path: "/openai/v1/realtime?intent=transcription",
                    model: role.model,
                    language: languageHint(d),
                    delay: isLive ? nil : (d.string(forKey: "captionDelay") ?? "low"),
                    rate: 24000, commitSeconds: commit, subscription: sub)
            default:
                break
            }
        }

        if backend == "live" {
            return RealtimeSettings(
                host: d.string(forKey: "captionWhisperHost") ?? Personal.swcOpenAI,
                path: "/openai/v1/realtime?intent=transcription",
                model: d.string(forKey: "captionLiveDeployment") ?? "gpt-live-transcribe",
                language: languageHint(d), delay: nil, rate: 24000,
                commitSeconds: commit, subscription: sub)
        }
        if backend == "mai" || backend == "speech" || backend == "local" {
            return RealtimeSettings(
                host: d.string(forKey: "captionMaiHost") ?? Personal.swcServices,
                path: "/mai/v1/realtime?intent=transcription",
                model: d.string(forKey: "captionMaiDeployment") ?? "mai-transcribe-2-streaming",
                language: languageHint(d), delay: nil, rate: 24000,
                commitSeconds: commit, subscription: sub)
        }
        return RealtimeSettings(
            host: d.string(forKey: "captionWhisperHost") ?? Personal.swcOpenAI,
            path: "/openai/v1/realtime?intent=transcription",
            model: d.string(forKey: "captionWhisperDeployment") ?? "gpt-realtime-whisper",
            language: languageHint(d),
            delay: d.string(forKey: "captionDelay") ?? "low", rate: 24000,
            commitSeconds: commit, subscription: sub)
    }
}

/// 一路实时转写连接。音频线程只入有界缓冲；发送 / 接收在后台任务；断线重连；每 55 分钟换新会话（上限 1 小时）。
final class RealtimeLane: @unchecked Sendable {
    let source: Caption.Source
    private let s: RealtimeSettings
    private let handler: @Sendable (Caption) -> Void
    private let onGiveUp: @Sendable (Error) -> Void
    private let started: Date
    private let stream: AsyncStream<[Float]>
    private let input: AsyncStream<[Float]>.Continuation
    private var task: Task<Void, Never>?
    private let text = LaneText()       // 2.15：已定稿 / 临时文字、待合并的碎片（发送和接收任务都读）
    private let policy: CommitPolicy
    private var lastLevelAt = Date()

    private var activeRate: Int
    private var stopWatchdog: Task<Void, Never>?

    init(source: Caption.Source, settings: RealtimeSettings, started: Date,
         handler: @escaping @Sendable (Caption) -> Void, onGiveUp: @escaping @Sendable (Error) -> Void) {
        self.source = source
        s = settings
        activeRate = settings.rate
        self.started = started
        self.handler = handler
        self.onGiveUp = onGiveUp
        policy = CommitPolicy(maxSeconds: settings.commitSeconds)
        (stream, input) = AsyncStream.makeStream(of: [Float].self, bufferingPolicy: .bufferingNewest(400))
    }

    /// 从服务端 `session.created` 事件协商 PCM16 采样率（仅接受 16000 / 24000，其他情况沿用本地配置）。
    static func negotiatedRate(from sessionCreated: [String: Any], fallback: Int) -> Int {
        if let session = sessionCreated["session"] as? [String: Any],
           let audio = session["audio"] as? [String: Any],
           let inp = audio["input"] as? [String: Any],
           let fmt = inp["format"] as? [String: Any],
           let rate = fmt["rate"] as? Int,
           (rate == 16000 || rate == 24000) {
            return rate
        }
        return fallback
    }

    /// 哪些转写失败错误码属于不可恢复的部署/鉴权错误，应立即切换兜底引擎而不是保持静默。
    static func isFatalTranscriptionError(code: String) -> Bool {
        let low = code.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return low == "deploymentnotfound"
            || low == "invaliddeployment"
            || low == "model_not_found"
            || low == "invalid_model"
            || low == "authentication_error"
            || low == "unauthorized"
            || low == "forbidden"
    }

    /// 2.31：成本统计用的引擎名（价格表 CostMeter.audioPerHour）
    private var costEngine: String {
        s.model.lowercased().hasPrefix("mai") ? "mai" : s.model.hasPrefix("gpt-live") ? "live" : "whisper"
    }

    func feed(_ buf: LiveAudioBuffer) {
        guard buf.sampleRate > 0, !buf.samples.isEmpty else { return }
        let targetRate = activeRate
        let mono = Recorder.downmix(buf.samples, channels: max(1, buf.channelCount))
        input.yield(buf.sampleRate == targetRate ? mono : AudioMixer.resample(mono, from: buf.sampleRate, to: targetRate))
    }

    func start() { task = Task.detached(priority: .utility) { [self] in await run() } }
    func stop() {
        // 先关闭音频输入流，让 run() 有 1.5s 优雅提交并刷出最后一句；仅设置 2.5s 安全兜底取消。
        input.finish()
        nextSession?.cancel()
        stopWatchdog?.cancel()
        let t = task
        stopWatchdog = Task.detached(priority: .utility) {
            try? await Task.sleep(nanoseconds: 2_500_000_000)
            t?.cancel()
        }
    }

    private func connect() async throws -> URLSessionWebSocketTask {
        let token: String
        if let b = s.bearer { token = b } else { token = try await AzureCLIToken.shared.token(subscription: s.subscription) }
        guard let url = URL(string: "\(s.secure ? "wss" : "ws")://\(s.host)\(s.path)") else { throw CaptionError.connect("地址无效") }
        var req = URLRequest(url: url)
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        let cfg = URLSessionConfiguration.ephemeral
        cfg.httpCookieStorage = nil
        cfg.urlCredentialStorage = nil
        let ws = URLSession(configuration: cfg).webSocketTask(with: req)
        ws.resume()
        return ws
    }

    private func sendJSON(_ ws: URLSessionWebSocketTask, _ obj: [String: Any]) async throws {
        let d = try JSONSerialization.data(withJSONObject: obj)
        try await ws.send(.string(String(decoding: d, as: UTF8.self)))
    }

    private func recvJSON(_ ws: URLSessionWebSocketTask) async throws -> [String: Any] {
        let m = try await ws.receive()
        let data: Data
        switch m {
        case let .string(t): data = Data(t.utf8)
        case let .data(d): data = d
        @unknown default: return [:]
        }
        return (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
    }

    /// 建好一个可用的会话（连接 + session.created 采样率协商 + session.update 确认）。
    private func openSession() async throws -> URLSessionWebSocketTask {
        let ws = try await connect()
        let created = try await recvJSON(ws)                    // session.created
        let rate = Self.negotiatedRate(from: created, fallback: s.rate)
        activeRate = rate
        var tr: [String: Any] = ["model": s.model]
        if let l = s.language { tr["language"] = l }
        if let d = s.delay { tr["delay"] = d }
        if !s.phrases.isEmpty, s.path.hasPrefix("/openai/") { tr["prompt"] = "专有名词：" + s.phrases.prefix(60).joined(separator: "、") }
        try await sendJSON(ws, ["type": "session.update", "session": [
            "type": "transcription",
            "audio": ["input": ["format": ["type": "audio/pcm", "rate": rate],
                                "transcription": tr, "turn_detection": NSNull()]]]])
        for _ in 0..<20 {
            let ev = try await recvJSON(ws)
            let t = ev["type"] as? String ?? ""
            if t == "session.updated" { return ws }
            if t == "error" { ws.cancel(); throw CaptionError.connect("\(ev["error"] ?? "error")") }
        }
        ws.cancel()
        throw CaptionError.connect("没有 session.updated")
    }

    /// 2.9.3：会话到 54 分钟时先在后台建好下一个会话，满 55 分钟直接切过去（以前要断开再连，中间约 2 秒没字幕）。
    private var nextSession: Task<URLSessionWebSocketTask?, Never>?

    private func run() async {
        var failures = 0
        var it = stream.makeAsyncIterator()
        while !Task.isCancelled {
            let ws: URLSessionWebSocketTask
            do {
                if let pre = await nextSession?.value { ws = pre; nextSession = nil }
                else { nextSession = nil; ws = try await openSession() }
            } catch {
                failures += 1
                logger.error("\(self.source.rawValue, privacy: .public) connect: \(error.localizedDescription, privacy: .public)")
                if CaptionError.isPermanentNetworkError(error) || failures >= 4 || (error is CaptionError && failures >= 2) { onGiveUp(error); return }
                try? await Task.sleep(nanoseconds: UInt64(min(20, 0.5 * pow(2, Double(failures))) * 1e9))
                continue
            }
            failures = 0
            let opened = Date()
            let receiver = Task.detached { [self] in await receive(ws) }
            var pending: [Float] = []
            var sinceCommit = 0.0
            var silentFor = 0.0
            let chunk = activeRate / 10                   // 100 ms
            do {
                while Date().timeIntervalSince(opened) < 55 * 60 {
                    if nextSession == nil, Date().timeIntervalSince(opened) > 54 * 60 {
                        nextSession = Task.detached { [self] in try? await openSession() }
                    }
                    guard let samples = await it.next() else {
                        if !pending.isEmpty {
                            try? await sendJSON(ws, ["type": "input_audio_buffer.append",
                                                     "audio": AzureSpeechUSP.pcm16(pending).base64EncodedString()])
                            pending.removeAll()
                        }
                        try? await sendJSON(ws, ["type": "input_audio_buffer.commit"])
                        try? await Task.sleep(nanoseconds: 1_500_000_000)
                        emitFinal(text.flushAll())
                        ws.cancel(with: .normalClosure, reason: nil)
                        receiver.cancel()
                        stopWatchdog?.cancel()
                        return
                    }
                    pending += samples
                    while pending.count >= chunk {
                        let piece = Array(pending.prefix(chunk))
                        pending.removeFirst(chunk)
                        try await sendJSON(ws, ["type": "input_audio_buffer.append",
                                                "audio": AzureSpeechUSP.pcm16(piece).base64EncodedString()])
                        sinceCommit += 0.1
                        CostMeter.shared.addAudio(engine: costEngine, seconds: 0.1)
                        let rms = sqrt(piece.reduce(0) { $0 + $1 * $1 } / Float(piece.count))
                        silentFor = rms < 0.005 ? silentFor + 0.1 : 0
                        // 2.15：句末标点 + 停顿 0.3 秒 / 停顿 0.8 秒 / 说了 6 秒后在逗号或短停顿处 / 最长 10 秒。
                        // 以前停顿 0.6 秒或满 4 秒就提交，长句被切碎（11-16 实测 2 秒更碎：「12月1号」→「12月 / 1月1号」）。
                        let st = text.state
                        if policy.decide(sinceCommit: sinceCommit, silentFor: silentFor, tail: st.tail, provisional: st.provisional) != nil {
                            try await sendJSON(ws, ["type": "input_audio_buffer.commit"])
                            sinceCommit = 0
                        }
                        emitFinal(text.flushIfStale())
                    }
                }
                // 旧会话：提交最后一段，等它的结果在后台收完，不挡住新会话
                try? await sendJSON(ws, ["type": "input_audio_buffer.commit"])
                let old = ws, oldReceiver = receiver
                Task.detached { try? await Task.sleep(nanoseconds: 2_500_000_000); old.cancel(with: .normalClosure, reason: nil); oldReceiver.cancel() }
                continue
            } catch {
                failures += 1
                logger.error("\(self.source.rawValue, privacy: .public) send: \(error.localizedDescription, privacy: .public)")
                if CaptionError.isPermanentNetworkError(error) || failures >= 4 {
                    ws.cancel(with: .normalClosure, reason: nil)
                    receiver.cancel()
                    onGiveUp(CaptionError.connect(error.localizedDescription))
                    return
                }
            }
            ws.cancel(with: .normalClosure, reason: nil)
            receiver.cancel()
        }
    }

    private func emitFinal(_ t: String?) {
        guard let t else { return }
        handler(Caption(source: source, text: t, isFinal: true, seconds: Date().timeIntervalSince(started)))
    }

    private func receive(_ ws: URLSessionWebSocketTask) async {
        let pre = "conversation.item.input_audio_transcription."
        while !Task.isCancelled {
            guard let ev = try? await recvJSON(ws) else { return }
            let t = ev["type"] as? String ?? ""
            let sec = Date().timeIntervalSince(started)
            switch t {
            case pre + "delta":
                let cur = text.delta(ev["delta"] as? String ?? "")
                if !cur.isEmpty { handler(Caption(source: source, text: cur, isFinal: false, seconds: sec, stable: text.stable)) }
            case pre + "intermediate":
                let cur = text.intermediate(ev["intermediate"] as? String ?? "")
                if !cur.isEmpty { handler(Caption(source: source, text: cur, isFinal: false, seconds: sec, stable: text.stable)) }
            case pre + "completed":
                // 太短的碎片（「对」「这么多我觉得」）先留着并到下一句；1.5 秒没人接着说再单独定稿
                if let full = text.completed(ev["transcript"] as? String ?? "") {
                    handler(Caption(source: source, text: full, isFinal: true, seconds: sec))
                }
            case pre + "failed":
                let errObj = ev["error"] as? [String: Any]
                let errCode = errObj?["code"] as? String ?? ""
                let errMsg = errObj?["message"] as? String ?? String(describing: ev["error"])
                logger.error("\(self.source.rawValue, privacy: .public) transcription failed (\(errCode, privacy: .public)): \(errMsg, privacy: .public)")
                if Self.isFatalTranscriptionError(code: errCode) {
                    // Deployment doesn't exist or auth failed on this resource — immediately fail over instead of staying silent.
                    ws.cancel(with: .normalClosure, reason: nil)
                    onGiveUp(CaptionError.connect("流式转写不可用（\(self.s.model) · \(errCode)）"))
                    return
                }
            case "error":
                logger.error("\(self.source.rawValue, privacy: .public) event error: \(String(describing: ev["error"]), privacy: .public)")
            default:
                break
            }
        }
    }
}

/// 两路 Azure 实时转写（对方 / 我）。
public final class RealtimeCaptioner: @unchecked Sendable {
    private var lanes: [Caption.Source: RealtimeLane] = [:]
    public let settings: RealtimeSettings

    public init(settings: RealtimeSettings = .load(), handler: @escaping @Sendable (Caption) -> Void,
                onGiveUp: @escaping @Sendable (Caption.Source, Error) -> Void) {
        self.settings = settings
        let t0 = Date()
        for src in [Caption.Source.remote, .me] {
            lanes[src] = RealtimeLane(source: src, settings: settings, started: t0, handler: handler,
                                      onGiveUp: { onGiveUp(src, $0) })
        }
    }

    public func start() async throws {
        if settings.bearer == nil { _ = try await AzureCLIToken.shared.token(subscription: settings.subscription) }
        lanes.values.forEach { $0.start() }
    }

    public func sink(for source: Caption.Source) -> LiveAudioSink {
        let lane = lanes[source]
        return { buf in lane?.feed(buf) }
    }

    public func stop() { lanes.values.forEach { $0.stop() } }
}
