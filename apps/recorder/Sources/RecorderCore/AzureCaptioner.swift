import AudioTapLib
import Foundation
import os.log

private let logger = Logger(subsystem: RecorderLog.subsystem, category: "AzureCaptions")

/// 实时字幕的设置（菜单「字幕设置」里改；存在 UserDefaults）。缺省：Azure Speech（Azure CLI 登录），失败退回本机识别。
public struct CaptionSettings: Sendable {
    public var engine: String          // "azure" | "local"
    public var endpoint: String        // Azure Speech 资源（自定义域名）
    public var location: String = ""   // Azure 区域（如 swedencentral），用于直连 <region>.stt.speech.microsoft.com
    public var subscription: String    // az --subscription（决定租户）
    public var locale: String          // zh-CN …
    public var tokenEndpoint: String?  // 留空 = endpoint
    public var phrases: [String] = []  // 本场会议的专有名词（会议引擎 glossary 生成）

    public static func load(_ d: UserDefaults = .standard) -> CaptionSettings {
        let speechRole = RoleSelectionStore.load(.speechStreaming, scope: .azure, d)
        let fastRole = RoleSelectionStore.load(.fastTranscription, scope: .azure, d)
        let endpoint: String = {
            if let r = speechRole, r.wireFormat == .speechUniversalV2, !r.endpoint.isEmpty { return r.endpoint }
            if let ep = d.string(forKey: "captionAzureEndpoint"), !ep.isEmpty { return ep }
            if let r = fastRole, (r.wireFormat == .fastTranscription || r.wireFormat == .fastTranscriptionStandard), !r.endpoint.isEmpty { return r.endpoint }
            return Personal.speechHost
        }()
        let location: String = {
            if let r = speechRole, r.wireFormat == .speechUniversalV2, !r.location.isEmpty { return r.location }
            if let r = fastRole, !r.location.isEmpty { return r.location }
            return ""
        }()
        return CaptionSettings(
            engine: d.string(forKey: "captionEngine") ?? "realtime",
            endpoint: endpoint,
            location: location,
            subscription: RoleSelectionStore.subscription(d),
            locale: d.string(forKey: "liveCaptionLanguage").map { $0 == "zh" ? "zh-CN" : $0 } ?? "zh-CN",
            tokenEndpoint: nil
        )
    }
}

/// Azure 令牌：`az account get-access-token`（Entra 令牌，直接用于 Cognitive Services / AI Foundry / Speech 自定义域名）。
/// 缓存到过期前 5 分钟。拿不到就抛错，由调用方退回本机识别。
public actor AzureCLIToken {
    public static let shared = AzureCLIToken()
    private var cache: [String: (String, Date)] = [:]

    public func token(subscription: String, scope: String = "https://cognitiveservices.azure.com/.default") async throws -> String {
        let key = "\(scope)|\(subscription)"
        if let (t, exp) = cache[key], exp.timeIntervalSinceNow > 300 { return t }
        let az = ["/opt/homebrew/bin/az", "/usr/local/bin/az", "/usr/bin/az"].first(where: { FileManager.default.isExecutableFile(atPath: $0) })
        guard let az else { throw CaptionError.noAzureCLI }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: az)
        var args = ["account", "get-access-token", "--scope", scope, "-o", "json"]
        let sub = subscription.trimmingCharacters(in: .whitespacesAndNewlines)
        if !sub.isEmpty { args += ["--subscription", sub] }
        p.arguments = args
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
        p.environment = env
        let out = Pipe(), err = Pipe()
        p.standardOutput = out
        p.standardError = err
        try p.run()
        let data: Data = try await withCheckedThrowingContinuation { c in
            DispatchQueue.global().async {
                let d = out.fileHandleForReading.readDataToEndOfFile()
                p.waitUntilExit()
                c.resume(returning: d)
            }
        }
        guard p.terminationStatus == 0,
              let j = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let t = j["accessToken"] as? String else {
            let e = String(decoding: err.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
            throw CaptionError.azureLogin(e.split(separator: "\n").last.map(String.init) ?? "az 失败")
        }
        let exp = (j["expires_on"] as? Double).map { Date(timeIntervalSince1970: $0) }
            ?? (j["expires_on"] as? Int).map { Date(timeIntervalSince1970: Double($0)) } ?? Date().addingTimeInterval(3000)
        cache[key] = (t, exp)
        return t
    }

    public func clearCache() { cache.removeAll() }
}

public enum CaptionError: LocalizedError {
    case noAzureCLI, azureLogin(String), connect(String)
    public var errorDescription: String? {
        switch self {
        case .noAzureCLI: "没有 Azure CLI（az）"
        case let .azureLogin(m): "Azure 登录不可用（需要 az login）：\(m)"
        case let .connect(m): "连不上 Azure Speech：\(m)"
        }
    }

    /// 判断是否为不可快速自愈的网络/DNS 永久故障（如主机名无法解析、断网、TLS 握手失败），
    /// 命中时应迅速降级到本机离线字幕，而不是反复退避等待 30+ 秒。
    public static func isPermanentNetworkError(_ error: Error) -> Bool {
        if let urlErr = error as? URLError {
            switch urlErr.code {
            case .cannotFindHost, .dnsLookupFailed, .notConnectedToInternet,
                 .cannotConnectToHost, .secureConnectionFailed, .serverCertificateUntrusted,
                 .unsupportedURL, .badURL:
                return true
            default:
                return false
            }
        }
        let ns = error as NSError
        if ns.domain == NSURLErrorDomain {
            switch ns.code {
            case NSURLErrorCannotFindHost, NSURLErrorDNSLookupFailed, NSURLErrorNotConnectedToInternet,
                 NSURLErrorCannotConnectToHost, NSURLErrorSecureConnectionFailed,
                 NSURLErrorUnsupportedURL, NSURLErrorBadURL:
                return true
            default:
                return false
            }
        }
        return false
    }
}

/// 一路 Azure Speech 实时识别（对方或我）。
///
/// 稳定性：
/// - 音频线程只把样本 `yield` 进有界缓冲（约 4 秒，满了丢最旧），发送在单独的任务里串行进行，绝不阻塞录音。
/// - 断线 / 令牌过期：自动重连（0.5 s 起指数退避，最多 30 s），每 8 分钟主动换新令牌重连（Entra 令牌 1 小时有效，Speech 连接 10 分钟上限）。
/// - 连续 5 次重连失败才放弃，通知上层退回本机识别；录音不受影响。
final class AzureCaptionLane: @unchecked Sendable {
    let source: Caption.Source
    private let settings: CaptionSettings
    private let handler: @Sendable (Caption) -> Void
    private let onGiveUp: @Sendable (Error) -> Void
    private let started: Date
    private let stream: AsyncStream<[Float]>
    private let input: AsyncStream<[Float]>.Continuation
    private var task: Task<Void, Never>?
    private let rollLock = NSLock()
    private var _needsRoll = false
    /// 服务端每段话结束会发 turn.end；之后要用新的 X-RequestId 重发 speech.config / speech.context / WAV 头才继续识别
    /// （同一连接，不用重连；原 AIMeetings 的 rollTurn 做法）。
    private var needsRoll: Bool {
        get { rollLock.lock(); defer { rollLock.unlock() }; return _needsRoll }
        set { rollLock.lock(); _needsRoll = newValue; rollLock.unlock() }
    }

    init(source: Caption.Source, settings: CaptionSettings, started: Date,
         handler: @escaping @Sendable (Caption) -> Void, onGiveUp: @escaping @Sendable (Error) -> Void) {
        self.source = source
        self.settings = settings
        self.started = started
        self.handler = handler
        self.onGiveUp = onGiveUp
        (stream, input) = AsyncStream.makeStream(of: [Float].self, bufferingPolicy: .bufferingNewest(200))
    }

    func feed(_ buf: LiveAudioBuffer) {
        guard buf.sampleRate > 0, !buf.samples.isEmpty else { return }
        let mono = Recorder.downmix(buf.samples, channels: max(1, buf.channelCount))
        input.yield(buf.sampleRate == 16000 ? mono : AudioMixer.resample(mono, from: buf.sampleRate, to: 16000))
    }

    func start() { task = Task.detached(priority: .utility) { [self] in await run() } }

    func stop() {
        input.finish()
        task?.cancel()
    }

    private static let session: URLSession = {
        let c = URLSessionConfiguration.ephemeral          // 不带旧 App 容器里的 Cookie / 凭据缓存
        c.httpCookieStorage = nil
        c.urlCredentialStorage = nil
        return URLSession(configuration: c)
    }()

    /// Entra 令牌 → Speech 资源的 10 分钟 Speech 令牌（issueToken；原 AIMeetings 做法，实时接口最稳）。
    private func speechToken() async throws -> String {
        let entra = try await AzureCLIToken.shared.token(subscription: settings.subscription)
        let base = AzureEndpointHelper.resourceBase(settings.endpoint)
        guard !base.isEmpty, let url = URL(string: base + "/sts/v1.0/issueToken") else {
            throw CaptionError.connect("endpoint 无效")
        }
        var r = URLRequest(url: url)
        r.httpMethod = "POST"
        r.setValue("Bearer \(entra)", forHTTPHeaderField: "Authorization")
        r.httpBody = Data()
        let (d, resp) = try await Self.session.data(for: r)
        guard (resp as? HTTPURLResponse)?.statusCode == 200, let t = String(data: d, encoding: .utf8), t.hasPrefix("ey") else {
            throw CaptionError.connect("issueToken HTTP \((resp as? HTTPURLResponse)?.statusCode ?? -1)")
        }
        return t
    }

    private func connect() async throws -> URLSessionWebSocketTask {
        let token = try await speechToken()
        guard let url = AzureEndpointHelper.speechUniversalWSURL(
            endpoint: settings.endpoint,
            location: settings.location,
            locale: settings.locale
        ) else {
            throw CaptionError.connect("endpoint 无效")
        }
        var req = URLRequest(url: url)
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        req.setValue(AzureSpeechUSP.requestID(), forHTTPHeaderField: "X-ConnectionId")
        let ws = Self.session.webSocketTask(with: req)
        ws.resume()
        return ws
    }

    private func run() async {
        var failures = 0
        var iterator = stream.makeAsyncIterator()
        var pending: [Float] = []
        while !Task.isCancelled {
            let ws: URLSessionWebSocketTask
            do { ws = try await connect() } catch {
                failures += 1
                logger.error("\(self.source.rawValue, privacy: .public) connect: \(error.localizedDescription, privacy: .public)")
                if CaptionError.isPermanentNetworkError(error) || failures >= 5 || (error is CaptionError && failures >= 2) {
                    onGiveUp(error)
                    return
                }
                try? await Task.sleep(nanoseconds: UInt64(min(30, 0.5 * pow(2, Double(failures))) * 1e9))
                continue
            }
            var rid = AzureSpeechUSP.requestID()
            let session = AzureSpeechUSP.requestID()           // 同一连接里说话人编号保持一致
            let opened = Date()
            needsRoll = false
            let receiver = Task.detached { [self] in await receive(ws) }
            do {
                try await ws.send(.data(AzureSpeechUSP.speechConfigFrame(requestID: rid)))
                try await ws.send(.data(AzureSpeechUSP.speechContextFrame(requestID: rid, audioSessionId: session, phrases: settings.phrases)))
                try await ws.send(.data(AzureSpeechUSP.audioFrame(requestID: rid, payload: AzureSpeechUSP.wavHeader())))
                failures = 0
                // 每 100 ms 左右发一帧；8 分钟后换新连接（连接上限 10 分钟）
                while Date().timeIntervalSince(opened) < 8 * 60, receiver.isCancelled == false {
                    guard let chunk = await iterator.next() else {
                        try? await ws.send(.data(AzureSpeechUSP.audioFrame(requestID: rid, payload: Data())))
                        try? await Task.sleep(nanoseconds: 1_500_000_000)
                        ws.cancel(with: .normalClosure, reason: nil)
                        receiver.cancel()
                        return
                    }
                    pending += chunk
                    if needsRoll {
                        needsRoll = false
                        rid = AzureSpeechUSP.requestID()
                        try await ws.send(.data(AzureSpeechUSP.speechConfigFrame(requestID: rid)))
                        try await ws.send(.data(AzureSpeechUSP.speechContextFrame(requestID: rid, audioSessionId: session, phrases: settings.phrases)))
                        try await ws.send(.data(AzureSpeechUSP.audioFrame(requestID: rid, payload: AzureSpeechUSP.wavHeader())))
                    }
                    if pending.count >= 1600 {
                        try await ws.send(.data(AzureSpeechUSP.audioFrame(requestID: rid, payload: AzureSpeechUSP.pcm16(pending))))
                        CostMeter.shared.addAudio(engine: "speech", seconds: Double(pending.count) / 16000)
                        pending.removeAll(keepingCapacity: true)
                    }
                }
                try? await ws.send(.data(AzureSpeechUSP.audioFrame(requestID: rid, payload: Data())))
                try? await Task.sleep(nanoseconds: 800_000_000)
            } catch {
                failures += 1
                let http = (ws.response as? HTTPURLResponse).map { "HTTP \($0.statusCode) \($0.value(forHTTPHeaderField: "x-ms-error") ?? "")" } ?? "-"
                logger.error("\(self.source.rawValue, privacy: .public) send: \(error.localizedDescription, privacy: .public) \(http, privacy: .public) url=\(ws.originalRequest?.url?.absoluteString ?? "", privacy: .public)")
                if CaptionError.isPermanentNetworkError(error) || failures >= 5 {
                    ws.cancel(with: .normalClosure, reason: nil)
                    receiver.cancel()
                    onGiveUp(CaptionError.connect(error.localizedDescription))
                    return
                }
                try? await Task.sleep(nanoseconds: UInt64(min(30, 0.5 * pow(2, Double(failures))) * 1e9))
            }
            ws.cancel(with: .normalClosure, reason: nil)
            receiver.cancel()
        }
    }

    private func receive(_ ws: URLSessionWebSocketTask) async {
        while !Task.isCancelled {
            guard let m = try? await ws.receive() else { return }
            let text: String
            switch m {
            case let .string(s): text = s
            case let .data(d): text = String(decoding: d, as: UTF8.self)
            @unknown default: continue
            }
            let sec = Date().timeIntervalSince(started)
            switch AzureSpeechUSP.parse(text) {
            case .turnEnd?: needsRoll = true
            case let .hypothesis(h)?: handler(Caption(source: source, text: h, isFinal: false, seconds: sec))
            case let .phrase(p, spk)?: handler(Caption(source: source, text: p, isFinal: true, seconds: sec,
                                                            speaker: spk.map { $0.replacingOccurrences(of: "Guest-", with: "对方") }))
            default: break
            }
        }
    }
}

/// 两路 Azure 字幕；任何一路放弃时回调 `onGiveUp`（上层改用本机识别）。
public final class AzureCaptioner: @unchecked Sendable {
    private var lanes: [Caption.Source: AzureCaptionLane] = [:]

    public init(settings: CaptionSettings = .load(), handler: @escaping @Sendable (Caption) -> Void,
                onGiveUp: @escaping @Sendable (Caption.Source, Error) -> Void) {
        let t0 = Date()
        for s in [Caption.Source.remote, .me] {
            lanes[s] = AzureCaptionLane(source: s, settings: settings, started: t0, handler: handler,
                                        onGiveUp: { onGiveUp(s, $0) })
        }
    }

    /// 先确认能拿到 Azure 令牌（失败就直接抛错，调用方用本机识别），再开两路。
    public func start(settings: CaptionSettings = .load()) async throws {
        _ = try await AzureCLIToken.shared.token(subscription: settings.subscription)
        lanes.values.forEach { $0.start() }
    }

    public func sink(for source: Caption.Source) -> LiveAudioSink {
        let lane = lanes[source]
        return { buf in lane?.feed(buf) }
    }

    public func stop() { lanes.values.forEach { $0.stop() } }
}
