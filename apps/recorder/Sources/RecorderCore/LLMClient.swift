import Foundation

/// 2.34：会中模型请求的传输层：连接复用 + 预热、流式、对冲（降时延、提稳定）。
///
/// 实测（新加坡 → 瑞典中部，gpt-5.4-mini，快稿提示词）：
/// - 新连接要先做 DNS + TLS，约 1–3 秒；复用连接首字约 1.9 秒，新连接 2.5–3.9 秒。
/// - 流式后「say」（能照着说的那句）约 2.5 秒就写完，整段 JSON 要 3.5–4.8 秒。
/// - 偶发慢 / 失败（az 令牌、单个区域抖动）：主路超过几秒没出字就同时走网关备路，谁先出字用谁。
public enum LLMClient {
    /// 会中所有模型请求共用一个 URLSession（HTTP/2 复用连接；每个请求自己设超时）。
    static let session: URLSession = {
        let c = URLSessionConfiguration.ephemeral
        c.timeoutIntervalForRequest = 60
        c.httpMaximumConnectionsPerHost = 6
        return URLSession(configuration: c)
    }()

    /// 一路流：每次给到目前为止的全文。
    public typealias Stream = @Sendable (_ system: String, _ user: String, _ maxTokens: Int, _ effort: String?) -> AsyncThrowingStream<String, Error>

    // MARK: 预热

    private static let warmLock = NSLock()
    nonisolated(unsafe) private static var warmed: [String: Date] = [:]

    /// 先把连接建好（HEAD 一下主机根路径，结果不管）。同一主机 45 秒内只做一次。
    public static func prewarm(_ urls: [URL?]) {
        for u in urls.compactMap({ $0 }) {
            guard let host = u.host, let scheme = u.scheme, let root = URL(string: scheme + "://" + host + "/") else { continue }
            warmLock.lock()
            let fresh = (warmed[host].map { Date().timeIntervalSince($0) > 45 } ?? true)
            if fresh { warmed[host] = Date() }
            warmLock.unlock()
            guard fresh else { continue }
            var req = URLRequest(url: root)
            req.httpMethod = "HEAD"
            req.timeoutInterval = 10
            session.dataTask(with: req).resume()
        }
    }

    // MARK: 请求

    /// Azure（az 令牌）上的 chat completions / Anthropic messages 请求。
    static func azureRequest(_ s: CompanionSettings, model: String, body: [String: Any], timeout: Double) async throws -> URLRequest {
        let token = try await AzureCLIToken.shared.token(subscription: s.subscription)
        guard let url = CaptionTranslator.llmURL(model: model, endpoint: s.endpoint) else { throw CaptionError.connect("llm: bad url") }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.timeoutInterval = timeout
        req.setValue("Bearer " + token, forHTTPHeaderField: "Authorization")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        if TranslationSettings.api(for: model) == "anthropic" { req.setValue("2023-06-01", forHTTPHeaderField: "anthropic-version") }
        req.httpBody = try JSONSerialization.data(withJSONObject: body)
        return req
    }

    /// AI 网关或本机离线模型（OpenAI 兼容）：网关 GPT 走 /v1/chat/completions，Claude 走 /v1/messages；本机模式免 Key。
    static func gatewayRequest(endpoint: String, key: String?, model: String, body: [String: Any], timeout: Double, local: Bool = false) throws -> URLRequest {
        if local {
            return try Connection(mode: .local, endpoint: endpoint, key: nil, azAvailable: false,
                                  localLLMEndpoint: endpoint).llmRequest(model: model, body: body, timeout: timeout)
        }
        return try Connection(mode: .key, endpoint: endpoint, key: key, azAvailable: false).llmRequest(model: model, body: body, timeout: timeout)
    }

    /// 一次性（不流式）请求 → 文本。
    static func once(_ make: @escaping @Sendable () async throws -> URLRequest, purpose: String, model: String) -> MeetingCompanion.Ask {
        { _, _, _, _ in
            let (data, resp) = try await session.data(for: try await make())
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            guard code == 200 else { throw CaptionError.connect("\(purpose) HTTP \(code)") }
            let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any]
            CostMeter.shared.addLLM(purpose, model: model, response: obj)
            guard let msg = CaptionTranslator.llmText(obj), !msg.isEmpty else { throw CaptionError.connect("\(purpose): empty") }
            return msg
        }
    }

    /// OpenAI 格式的 SSE 流（Azure 和网关一样）。
    static func sse(_ make: @escaping @Sendable () async throws -> URLRequest, purpose: String, model: String) -> AsyncThrowingStream<String, Error> {
        AsyncThrowingStream { cont in
            let task = Task {
                do {
                    let (bytes, resp) = try await session.bytes(for: try await make())
                    let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
                    guard code == 200 else { throw CaptionError.connect("\(purpose) HTTP \(code)") }
                    var acc = ""
                    var usage: [String: Any]?
                    for try await line in bytes.lines {
                        guard line.hasPrefix("data:") else { continue }
                        let d = line.dropFirst(5).trimmingCharacters(in: .whitespaces)
                        if d == "[DONE]" { break }
                        guard let j = try? JSONSerialization.jsonObject(with: Data(d.utf8)) as? [String: Any] else { continue }
                        if let u = j["usage"] as? [String: Any] { usage = ["usage": u] }
                        for ch in j["choices"] as? [[String: Any]] ?? [] {
                            if let t = (ch["delta"] as? [String: Any])?["content"] as? String, !t.isEmpty {
                                acc += t
                                cont.yield(acc)
                            }
                        }
                    }
                    if let usage { CostMeter.shared.addLLM(purpose, model: model, response: usage) }
                    guard !acc.isEmpty else { throw CaptionError.connect("\(purpose): empty") }
                    cont.finish()
                } catch {
                    cont.finish(throwing: error)
                }
            }
            cont.onTermination = { _ in task.cancel() }
        }
    }

    static func streamBody(_ body: [String: Any]) -> [String: Any] {
        var b = body
        b["stream"] = true
        b["stream_options"] = ["include_usage": true]
        return b
    }

    /// 一次性的 Ask 当成只出一次的流（测试里注入的 ask、Claude 走这条）。
    public static func asStream(_ ask: @escaping MeetingCompanion.Ask) -> Stream {
        { system, user, maxTokens, effort in
            AsyncThrowingStream { cont in
                let task = Task {
                    do { cont.yield(try await ask(system, user, maxTokens, effort)); cont.finish() } catch { cont.finish(throwing: error) }
                }
                cont.onTermination = { _ in task.cancel() }
            }
        }
    }

    // MARK: 对冲

    /// 主路 `after` 秒还没出第一个字（或先出错）就同时开备路；谁先出字就用谁，另一路取消。两路都失败才报错。
    public static func hedged(_ primary: @escaping Stream, _ backup: Stream?, after: Double) -> Stream {
        guard let backup else { return primary }
        return { system, user, maxTokens, effort in
            AsyncThrowingStream { cont in
                let h = Hedge()
                let lanes: [Stream] = [primary, backup]
                @Sendable func start(_ lane: Int) {
                    guard h.begin(lane) else { return }
                    let t = Task {
                        do {
                            var any = false
                            for try await acc in lanes[lane](system, user, maxTokens, effort) {
                                guard h.claim(lane) else { return }
                                any = true
                                cont.yield(acc)
                            }
                            if !any { throw CaptionError.connect("empty") }
                            if h.claim(lane) { h.cancelAll(); cont.finish() }
                        } catch {
                            guard !Task.isCancelled else { return }
                            switch h.fail(lane) {
                            case .owner: h.cancelAll(); cont.finish(throwing: error)
                            case .startBackup: start(1)
                            case .allFailed: cont.finish(throwing: error)
                            case .ignore: break
                            }
                        }
                    }
                    h.add(t)
                }
                start(0)
                h.add(Task {
                    try? await Task.sleep(nanoseconds: UInt64(after * 1_000_000_000))
                    if !Task.isCancelled, h.unowned { start(1) }
                })
                cont.onTermination = { _ in h.cancelAll() }
            }
        }
    }

    /// 一次性 Ask 的对冲版（点名判断、联网版作答）。
    public static func hedged(_ primary: @escaping MeetingCompanion.Ask, _ backup: MeetingCompanion.Ask?, after: Double) -> MeetingCompanion.Ask {
        guard let backup else { return primary }
        let s = hedged(asStream(primary), asStream(backup), after: after)
        return { system, user, maxTokens, effort in
            var last = ""
            for try await acc in s(system, user, maxTokens, effort) { last = acc }
            return last
        }
    }

    /// 给流加总时限：到点还没写完就报超时（底下的请求跟着取消）。
    public static func deadline(_ s: AsyncThrowingStream<String, Error>, _ seconds: Double) -> AsyncThrowingStream<String, Error> {
        AsyncThrowingStream { cont in
            let pump = Task {
                do { for try await x in s { cont.yield(x) }; cont.finish() } catch { cont.finish(throwing: error) }
            }
            let timer = Task {
                try? await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000))
                if !Task.isCancelled { cont.finish(throwing: CaptionError.connect("timeout \(seconds)s")); pump.cancel() }  // 先报超时再取消，免得被取消的流先「正常结束」
            }
            cont.onTermination = { _ in pump.cancel(); timer.cancel() }
        }
    }
}

extension LLMClient {
    /// 2.35：提前开跑的流：先在后台收着，之后要用时从「目前为止」接着给（只给一个消费者；它不要了就取消）。
    public final class Replay: @unchecked Sendable {
        private let lock = NSLock()
        private var acc: String?
        private var ended = false
        private var failure: Error?
        private var waiter: AsyncThrowingStream<String, Error>.Continuation?
        private var task: Task<Void, Never>?

        public init(_ s: AsyncThrowingStream<String, Error>) {
            // 强引用自己：取走后没人再持有 Replay 时也要把流收完（任务结束就释放）
            let t = Task { [self] in
                do { for try await x in s { push(x) }; end(nil) } catch { end(error) }
            }
            lock.withLock { task = t }
        }

        private func push(_ x: String) {
            let w = lock.withLock { () -> AsyncThrowingStream<String, Error>.Continuation? in acc = x; return waiter }
            w?.yield(x)
        }
        private func end(_ e: Error?) {
            let w = lock.withLock { () -> AsyncThrowingStream<String, Error>.Continuation? in
                ended = true; failure = e
                defer { waiter = nil }
                return waiter
            }
            if let e { w?.finish(throwing: e) } else { w?.finish() }
        }

        public func cancel() { lock.withLock { task }?.cancel() }

        public func stream() -> AsyncThrowingStream<String, Error> {
            AsyncThrowingStream { cont in
                cont.onTermination = { [weak self] reason in if case .cancelled = reason { self?.cancel() } }
                let (a, done, err) = lock.withLock { () -> (String?, Bool, Error?) in
                    if !ended { waiter = cont }
                    return (acc, ended, failure)
                }
                if let a { cont.yield(a) }
                if done { if let err { cont.finish(throwing: err) } else { cont.finish() } }
            }
        }
    }
}

/// 对冲的两路状态（谁先出字、谁失败了）。
private final class Hedge: @unchecked Sendable {
    enum Failure { case owner, startBackup, allFailed, ignore }
    private let lock = NSLock()
    private var owner: Int?
    private var started = Set<Int>()
    private var failed = Set<Int>()
    private var tasks: [Task<Void, Never>] = []
    private var cancelled = false

    func begin(_ lane: Int) -> Bool { lock.withLock { !cancelled && started.insert(lane).inserted } }
    var unowned: Bool { lock.withLock { owner == nil && !cancelled } }
    func claim(_ lane: Int) -> Bool { lock.withLock { if owner == nil { owner = lane }; return owner == lane } }
    func add(_ t: Task<Void, Never>) {
        let c = lock.withLock { () -> Bool in if !cancelled { tasks.append(t) }; return cancelled }
        if c { t.cancel() }
    }
    func fail(_ lane: Int) -> Failure {
        lock.withLock {
            if owner == lane { return .owner }
            if owner != nil { return .ignore }
            failed.insert(lane)
            if !started.contains(1) { return .startBackup }
            return failed.count == started.count ? .allFailed : .ignore
        }
    }
    func cancelAll() {
        let ts = lock.withLock { () -> [Task<Void, Never>] in cancelled = true; defer { tasks = [] }; return tasks }
        ts.forEach { $0.cancel() }
    }
}
