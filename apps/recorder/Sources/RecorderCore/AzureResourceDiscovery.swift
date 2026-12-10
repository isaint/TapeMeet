import Foundation
import os.log

private let discoveryLogger = Logger(subsystem: RecorderLog.subsystem, category: "AzureDiscovery")

// MARK: - 4-Bucket Capability Model

/// AIME 四个能力桶：Azure 资源/部署与 API 网关 `/v1/models` 均归类到这 4 个桶。
public enum CapabilityBucket: String, Sendable, Codable, CaseIterable, Hashable {
    case speechStreaming
    case fastTranscription
    case aiText
    case aiVision

    public var title: String {
        switch self {
        case .speechStreaming: "Speech 实时流式"
        case .fastTranscription: "快速转录 / 说话人分离"
        case .aiText: "AI 文本与推理"
        case .aiVision: "AI 视觉（看屏幕）"
        }
    }

    public var subtitle: String {
        switch self {
        case .speechStreaming: "用于实时字幕（WebSocket 流式识别）"
        case .fastTranscription: "用于会后完整转写与说话人分离"
        case .aiText: "用于实时翻译、点名提醒、会中总结与问 AI"
        case .aiVision: "用于共享屏幕截图理解（多模态模型）"
        }
    }
}

/// 接口协议格式：决定具体请求的 URL 路径和认证/请求头格式。
public enum WireFormat: String, Sendable, Codable, Equatable, Hashable {
    /// OpenAI Chat Completions (`/openai/v1/chat/completions` 或网关 `/v1/chat/completions`)
    case openai
    /// Anthropic Messages (`/anthropic/v1/messages` 或网关 `/v1/messages`，附 `anthropic-version: 2023-06-01`)
    case anthropic
    /// Azure Speech Universal v2 WebSocket (`wss://<host>/stt/speech/universal/v2` + `/sts/v1.0/issueToken`)
    case speechUniversalV2
    /// MAI 流式转写 WebSocket (`wss://<host>/mai/v1/realtime?intent=transcription` 或网关 `/v1/realtime`)
    case maiRealtime
    /// OpenAI Realtime 转写 WebSocket (`wss://<host>/openai/v1/realtime?intent=transcription` 或网关 `/v1/realtime`)
    case openaiRealtime
    /// Azure Speech Fast Transcription (`/speechtotext/transcriptions:transcribe?api-version=2025-10-15` 或网关 `/v1/audio/fast-transcriptions`)
    case fastTranscription
    /// OpenAI Audio Transcriptions (`/openai/v1/audio/transcriptions` 或网关 `/v1/audio/transcriptions`)
    case openaiAudio
}

/// 单个被发现且归类好的模型或资源选项。
public struct DiscoveredOption: Sendable, Codable, Equatable, Hashable, Identifiable {
    public var id: String
    public var bucket: CapabilityBucket
    public var displayName: String
    public var detail: String
    /// 所属资源的基准地址（Azure 为 `https://<subdomain>.cognitiveservices.azure.com` 等；网关为网关 base URL）。
    public var endpoint: String
    /// 部署名或模型 ID（Azure Speech 资源本身用 `"azure-speech-v2"` 或 `"MAI-Transcribe-2.5"`）。
    public var model: String
    /// 底层模型名（通常与 `model` 一致，Azure 部署可自定义部署名）。
    public var modelName: String
    public var wireFormat: WireFormat
    public var accountName: String
    public var accountKind: String
    public var location: String
    /// 越小越靠前推荐。
    public var priority: Int

    public init(id: String? = nil, bucket: CapabilityBucket, displayName: String, detail: String = "",
                endpoint: String, model: String, modelName: String? = nil, wireFormat: WireFormat,
                accountName: String = "", accountKind: String = "", location: String = "", priority: Int = 50) {
        self.id = id ?? "\(bucket.rawValue)|\(endpoint)|\(model)|\(wireFormat.rawValue)"
        self.bucket = bucket
        self.displayName = displayName
        self.detail = detail
        self.endpoint = endpoint
        self.model = model
        self.modelName = modelName ?? model
        self.wireFormat = wireFormat
        self.accountName = accountName
        self.accountKind = accountKind
        self.location = location
        self.priority = priority
    }

    public func toBinding() -> RoleBinding {
        RoleBinding(endpoint: endpoint, model: model, wireFormat: wireFormat,
                    displayName: displayName, accountName: accountName, location: location)
    }
}

/// 按 4 个能力桶分组的发现结果。
public struct DiscoveryCatalog: Sendable, Codable, Equatable {
    public var speechStreaming: [DiscoveredOption]
    public var fastTranscription: [DiscoveredOption]
    public var aiText: [DiscoveredOption]
    public var aiVision: [DiscoveredOption]
    public var accountCount: Int
    public var deploymentCount: Int

    public init(speechStreaming: [DiscoveredOption] = [], fastTranscription: [DiscoveredOption] = [],
                aiText: [DiscoveredOption] = [], aiVision: [DiscoveredOption] = [],
                accountCount: Int = 0, deploymentCount: Int = 0) {
        self.speechStreaming = speechStreaming
        self.fastTranscription = fastTranscription
        self.aiText = aiText
        self.aiVision = aiVision
        self.accountCount = accountCount
        self.deploymentCount = deploymentCount
    }

    public func options(for bucket: CapabilityBucket) -> [DiscoveredOption] {
        switch bucket {
        case .speechStreaming: speechStreaming
        case .fastTranscription: fastTranscription
        case .aiText: aiText
        case .aiVision: aiVision
        }
    }

    public func recommended(for bucket: CapabilityBucket) -> DiscoveredOption? {
        options(for: bucket).first
    }

    public var totalOptions: Int {
        speechStreaming.count + fastTranscription.count + aiText.count + aiVision.count
    }

    public var isEmpty: Bool { totalOptions == 0 }
}

// MARK: - Persisted Role Binding

/// 持久化到 UserDefaults 的单个角色绑定（记录所属资源 endpoint、模型/部署名、协议格式）。
public struct RoleBinding: Sendable, Codable, Equatable, Hashable {
    public var endpoint: String
    public var model: String
    public var wireFormat: WireFormat
    public var displayName: String
    public var accountName: String
    public var location: String

    public init(endpoint: String, model: String, wireFormat: WireFormat,
                displayName: String = "", accountName: String = "", location: String = "") {
        self.endpoint = endpoint
        self.model = model
        self.wireFormat = wireFormat
        self.displayName = displayName.isEmpty ? model : displayName
        self.accountName = accountName
        self.location = location
    }

    public var isConfigured: Bool { !endpoint.isEmpty && !model.isEmpty }

    /// 供 Azure Speech / Fast Transcription 使用的主机名（不含 scheme）。
    public var speechHost: String {
        AzureEndpointHelper.host(of: endpoint)
    }

    /// 供 Azure Realtime WebSocket 使用的主机名（MAI 用 `.services.ai.azure.com`，OpenAI 用 `.openai.azure.com`）。
    public var realtimeHost: String {
        switch wireFormat {
        case .maiRealtime:
            return AzureEndpointHelper.servicesAIHost(from: endpoint)
        case .openaiRealtime:
            return AzureEndpointHelper.openAIHost(from: endpoint)
        default:
            return AzureEndpointHelper.host(of: endpoint)
        }
    }
}

/// UserDefaults 读写：Azure 订阅 ID + 4 个能力桶的选中绑定（Azure 模式与网关模式分开保存，切换不丢失）。
public enum RoleSelectionStore {
    public enum Scope: String, Sendable { case azure, gateway }

    public static let subscriptionKey = "azureSubscriptionId"
    public static let legacySubscriptionKey = "captionAzureSubscription"

    public static func key(scope: Scope, bucket: CapabilityBucket) -> String {
        "\(scope.rawValue)Role.\(bucket.rawValue)"
    }

    public static func catalogKey(scope: Scope) -> String {
        "\(scope.rawValue)DiscoveredCatalog"
    }

    public static func subscription(_ d: UserDefaults = .standard) -> String {
        if let s = d.string(forKey: subscriptionKey), !s.isEmpty { return s }
        if let s = d.string(forKey: legacySubscriptionKey), !s.isEmpty { return s }
        return ""
    }

    public static func setSubscription(_ id: String, _ d: UserDefaults = .standard) {
        let trimmed = id.trimmingCharacters(in: .whitespacesAndNewlines)
        d.set(trimmed, forKey: subscriptionKey)
        d.set(trimmed, forKey: legacySubscriptionKey)
    }

    public static func load(_ bucket: CapabilityBucket, scope: Scope, _ d: UserDefaults = .standard) -> RoleBinding? {
        guard let data = d.data(forKey: key(scope: scope, bucket: bucket)) else { return nil }
        return try? JSONDecoder().decode(RoleBinding.self, from: data)
    }

    public static func save(_ binding: RoleBinding?, for bucket: CapabilityBucket, scope: Scope, _ d: UserDefaults = .standard) {
        let k = key(scope: scope, bucket: bucket)
        if let binding, let data = try? JSONEncoder().encode(binding) {
            d.set(data, forKey: k)
            syncLegacyDefaults(binding: binding, bucket: bucket, scope: scope, defaults: d)
        } else {
            d.removeObject(forKey: k)
        }
    }

    public static func loadCatalog(scope: Scope, _ d: UserDefaults = .standard) -> DiscoveryCatalog? {
        guard let data = d.data(forKey: catalogKey(scope: scope)) else { return nil }
        return try? JSONDecoder().decode(DiscoveryCatalog.self, from: data)
    }

    public static func saveCatalog(_ catalog: DiscoveryCatalog, scope: Scope, _ d: UserDefaults = .standard) {
        if let data = try? JSONEncoder().encode(catalog) {
            d.set(data, forKey: catalogKey(scope: scope))
        }
    }

    /// 发现完成后，为尚未配置（或当前值不在新列表里）的桶自动填入首个推荐项，并同步旧键。
    @discardableResult
    public static func applyDefaults(from catalog: DiscoveryCatalog, scope: Scope, _ d: UserDefaults = .standard) -> [CapabilityBucket: RoleBinding] {
        saveCatalog(catalog, scope: scope, d)
        var result: [CapabilityBucket: RoleBinding] = [:]
        for bucket in CapabilityBucket.allCases {
            let opts = catalog.options(for: bucket)
            if let existing = load(bucket, scope: scope, d),
               opts.contains(where: { $0.endpoint == existing.endpoint && $0.model == existing.model && $0.wireFormat == existing.wireFormat }) {
                result[bucket] = existing
                syncLegacyDefaults(binding: existing, bucket: bucket, scope: scope, defaults: d)
            } else if let best = opts.first {
                let b = best.toBinding()
                save(b, for: bucket, scope: scope, d)
                result[bucket] = b
            }
        }
        return result
    }

    /// 将选中的角色同步到现有设置键，保证所有模块和“实时字幕 / 翻译”标签页读取一致。
    private static func syncLegacyDefaults(binding: RoleBinding, bucket: CapabilityBucket, scope: Scope, defaults d: UserDefaults) {
        switch bucket {
        case .speechStreaming:
            if scope == .azure {
                switch binding.wireFormat {
                case .speechUniversalV2:
                    d.set(binding.endpoint, forKey: "captionAzureEndpoint")
                    d.set("speech", forKey: "captionRealtimeBackend")
                    d.set("azure", forKey: "captionEngine")
                case .maiRealtime:
                    d.set(binding.realtimeHost, forKey: "captionMaiHost")
                    d.set(binding.model, forKey: "captionMaiDeployment")
                    d.set("mai", forKey: "captionRealtimeBackend")
                    d.set("realtime", forKey: "captionEngine")
                case .openaiRealtime:
                    let isLive = binding.model.lowercased().contains("live")
                    d.set(binding.realtimeHost, forKey: "captionWhisperHost")
                    d.set(binding.model, forKey: isLive ? "captionLiveDeployment" : "captionWhisperDeployment")
                    d.set(isLive ? "live" : "whisper", forKey: "captionRealtimeBackend")
                    d.set("realtime", forKey: "captionEngine")
                default: break
                }
            } else {
                let low = binding.model.lowercased()
                if low.contains("mai") {
                    d.set("mai", forKey: "captionRealtimeBackend")
                    d.set("realtime", forKey: "captionEngine")
                } else if low.contains("live") {
                    d.set("live", forKey: "captionRealtimeBackend")
                    d.set("realtime", forKey: "captionEngine")
                } else {
                    d.set("whisper", forKey: "captionRealtimeBackend")
                    d.set("realtime", forKey: "captionEngine")
                }
            }
        case .fastTranscription:
            if scope == .azure {
                d.set(binding.speechHost, forKey: "postAzureHost")
                if d.string(forKey: "captionAzureEndpoint")?.isEmpty ?? true {
                    d.set(binding.endpoint, forKey: "captionAzureEndpoint")
                }
            }
        case .aiText:
            if scope == .azure {
                d.set(binding.endpoint, forKey: "captionTranslateLLMEndpoint")
            }
            d.set(binding.model, forKey: "companionRecapModel")
            d.set(binding.model, forKey: "companionModel")
            d.set(binding.model, forKey: "captionTranslateLLMModel")
        case .aiVision:
            d.set(binding.model, forKey: "screenModel")
        }
    }
}

// MARK: - Azure ARM Data Models

public struct AzureSubscription: Sendable, Codable, Equatable, Hashable, Identifiable {
    public var id: String
    public var name: String
    public var tenantId: String
    public var userName: String
    public var isDefault: Bool
    public var state: String

    public init(id: String, name: String, tenantId: String = "", userName: String = "", isDefault: Bool = false, state: String = "Enabled") {
        self.id = id
        self.name = name
        self.tenantId = tenantId
        self.userName = userName
        self.isDefault = isDefault
        self.state = state
    }

    public var displayLabel: String {
        let shortId = id.count > 8 ? String(id.prefix(8)) + "…" : id
        return name.isEmpty ? id : "\(name) (\(shortId))"
    }
}

public enum AzureCLIStatus: Sendable, Equatable {
    case notInstalled
    case notLoggedIn(String)
    case loggedIn(current: AzureSubscription, subscriptions: [AzureSubscription])

    public var isLoggedIn: Bool {
        if case .loggedIn = self { return true }
        return false
    }
}

public struct AzureCognitiveAccount: Sendable, Codable, Equatable {
    public var id: String
    public var name: String
    public var kind: String
    public var location: String
    public var endpoint: String
    public var customSubDomainName: String
    public var endpoints: [String: String]

    public init(id: String, name: String, kind: String, location: String,
                endpoint: String, customSubDomainName: String = "", endpoints: [String: String] = [:]) {
        self.id = id
        self.name = name
        self.kind = kind
        self.location = location
        self.endpoint = endpoint
        self.customSubDomainName = customSubDomainName
        self.endpoints = endpoints
    }

    /// 从 ARM resource ID 提取 resourceGroup 名。
    public var resourceGroup: String {
        let parts = id.split(separator: "/")
        for i in 0 ..< parts.count where parts[i].lowercased() == "resourcegroups" && i + 1 < parts.count {
            return String(parts[i + 1])
        }
        return ""
    }

    /// 规范化后的资源基础地址（Entra ID 要求自定义域名；若 `endpoint` 是区域通用地址且有 `customSubDomainName`，自动拼成自定义域名）。
    public var canonicalEndpoint: String {
        let trimmed = endpoint.trimmingCharacters(in: CharacterSet(charactersIn: " /\n\t"))
        if !customSubDomainName.isEmpty {
            if trimmed.isEmpty || trimmed.contains(".api.cognitive.microsoft.com") {
                return "https://\(customSubDomainName).cognitiveservices.azure.com"
            }
        }
        return trimmed
    }

    /// 能否托管模型部署（AIServices / OpenAI / CognitiveServices）。
    public var supportsDeployments: Bool {
        let k = kind.lowercased()
        return k == "aiservices" || k == "openai" || k == "cognitiveservices"
    }

    /// 能否作为 Azure Speech（Universal v2 实时流式 / Fast Transcription）资源使用。
    public var supportsSpeech: Bool {
        let k = kind.lowercased()
        return (k == "speechservices" || k == "aiservices" || k == "cognitiveservices") && !canonicalEndpoint.isEmpty
    }
}

public struct AzureDeployment: Sendable, Codable, Equatable {
    public var name: String
    public var modelName: String
    public var modelFormat: String
    public var modelVersion: String
    public var provisioningState: String
    public var skuName: String
    public var skuCapacity: Int

    public init(name: String, modelName: String, modelFormat: String = "", modelVersion: String = "",
                provisioningState: String = "Succeeded", skuName: String = "", skuCapacity: Int = 0) {
        self.name = name
        self.modelName = modelName
        self.modelFormat = modelFormat
        self.modelVersion = modelVersion
        self.provisioningState = provisioningState
        self.skuName = skuName
        self.skuCapacity = skuCapacity
    }

    public var isReady: Bool {
        let s = provisioningState.lowercased()
        return s.isEmpty || s == "succeeded" || s == "accepted" || s == "updating"
    }
}

// MARK: - Endpoint Normalization Helpers

public enum AzureEndpointHelper {
    /// 提取不含 scheme 与路径的主机名。
    public static func host(of endpoint: String) -> String {
        let trimmed = endpoint.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return "" }
        let withScheme = trimmed.contains("://") ? trimmed : "https://" + trimmed
        guard let u = URL(string: withScheme), let h = u.host else { return "" }
        return h + (u.port.map { ":\($0)" } ?? "")
    }

    /// 从任意 Azure Cognitive Services / OpenAI / AI Foundry 域名提取自定义子域名。
    public static func customSubdomain(of endpoint: String) -> String? {
        let h = host(of: endpoint).lowercased()
        for suffix in [".cognitiveservices.azure.com", ".openai.azure.com", ".services.ai.azure.com"] {
            if h.hasSuffix(suffix) {
                let sub = String(h.dropLast(suffix.count))
                return sub.isEmpty ? nil : sub
            }
        }
        return nil
    }

    /// OpenAI Realtime WebSocket 域名（`<subdomain>.openai.azure.com`）。
    public static func openAIHost(from endpoint: String) -> String {
        if let sub = customSubdomain(of: endpoint) { return "\(sub).openai.azure.com" }
        return host(of: endpoint)
    }

    /// MAI Realtime WebSocket 域名（`<subdomain>.services.ai.azure.com`）。
    public static func servicesAIHost(from endpoint: String) -> String {
        if let sub = customSubdomain(of: endpoint) { return "\(sub).services.ai.azure.com" }
        return host(of: endpoint)
    }

    /// 去掉尾部 `/`、`/openai/v1`、`/v1`、`/anthropic/v1/messages`，得到资源根地址。
    public static func resourceBase(_ endpoint: String) -> String {
        var t = endpoint.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return "" }
        if !t.contains("://") { t = "https://" + t }
        while t.hasSuffix("/") { t.removeLast() }
        for suffix in ["/anthropic/v1/messages", "/openai/v1/chat/completions", "/openai/v1", "/v1"] {
            if t.hasSuffix(suffix) { t.removeLast(suffix.count); break }
        }
        return t
    }
}

// MARK: - Discovery & 4-Bucket Classification

public enum AzureResourceDiscovery {
    public typealias CLIRunner = @Sendable (_ args: [String], _ timeout: Double) async -> (exitCode: Int32, stdout: Data, stderr: Data)
    public typealias HTTPFetcher = @Sendable (_ request: URLRequest) async throws -> (Data, Int)

    public static let armAPIVersion = "2024-10-01"
    public static let armBaseURL = "https://management.azure.com"

    public static var azExecutable: String? {
        Connection.azPaths.first { FileManager.default.isExecutableFile(atPath: $0) }
    }

    public static let defaultRunner: CLIRunner = { args, timeout in
        guard let az = azExecutable else {
            return (-1, Data(), Data("Azure CLI (az) not installed".utf8))
        }
        return await withCheckedContinuation { cont in
            DispatchQueue.global(qos: .userInitiated).async {
                let p = Process()
                p.executableURL = URL(fileURLWithPath: az)
                p.arguments = args
                var env = ProcessInfo.processInfo.environment
                env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
                p.environment = env
                let out = Pipe(), err = Pipe()
                p.standardOutput = out
                p.standardError = err
                do { try p.run() } catch {
                    cont.resume(returning: (-1, Data(), Data(error.localizedDescription.utf8)))
                    return
                }
                let killer = DispatchWorkItem { if p.isRunning { p.terminate() } }
                DispatchQueue.global().asyncAfter(deadline: .now() + timeout, execute: killer)
                let outData = out.fileHandleForReading.readDataToEndOfFile()
                let errData = err.fileHandleForReading.readDataToEndOfFile()
                p.waitUntilExit()
                killer.cancel()
                cont.resume(returning: (p.terminationStatus, outData, errData))
            }
        }
    }

    public static let defaultFetcher: HTTPFetcher = { request in
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 20
        cfg.httpCookieStorage = nil
        cfg.urlCredentialStorage = nil
        let (data, resp) = try await URLSession(configuration: cfg).data(for: request)
        return (data, (resp as? HTTPURLResponse)?.statusCode ?? 0)
    }

    // MARK: CLI Status & Subscriptions

    public static func checkCLIStatus(azExists: Bool? = nil, runner: CLIRunner = defaultRunner) async -> AzureCLIStatus {
        let installed = azExists ?? (azExecutable != nil)
        guard installed else { return .notInstalled }
        let show = await runner(["account", "show", "-o", "json"], 15)
        if show.exitCode == -1 || show.exitCode == 127 { return .notInstalled }
        guard show.exitCode == 0, let current = parseSubscription(show.stdout) else {
            let msg = String(decoding: show.stderr, as: UTF8.self)
                .split(separator: "\n")
                .last
                .map(String.init) ?? "尚未登录 Azure CLI（请先在终端运行 az login）"
            return .notLoggedIn(msg)
        }
        let list = await runner(["account", "list", "-o", "json"], 20)
        var subs = list.exitCode == 0 ? parseSubscriptions(list.stdout) : []
        if !subs.contains(where: { $0.id == current.id }) { subs.insert(current, at: 0) }
        subs.sort {
            if $0.isDefault != $1.isDefault { return $0.isDefault }
            return $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending
        }
        return .loggedIn(current: current, subscriptions: subs)
    }

    public static func armToken(subscriptionId: String? = nil, runner: CLIRunner = defaultRunner) async throws -> String {
        var args = ["account", "get-access-token", "--resource", "https://management.azure.com/", "-o", "json"]
        if let sub = subscriptionId, !sub.isEmpty { args += ["--subscription", sub] }
        let res = await runner(args, 20)
        guard res.exitCode == 0,
              let obj = try? JSONSerialization.jsonObject(with: res.stdout) as? [String: Any],
              let token = obj["accessToken"] as? String, !token.isEmpty else {
            let err = String(decoding: res.stderr, as: UTF8.self).split(separator: "\n").last.map(String.init) ?? "获取 ARM 令牌失败"
            throw CaptionError.azureLogin(err)
        }
        return token
    }

    // MARK: ARM Resource & Parallel Deployment Discovery

    public static func discover(subscriptionId: String, runner: CLIRunner = defaultRunner,
                                fetcher: @escaping HTTPFetcher = defaultFetcher) async throws -> DiscoveryCatalog {
        let token = try await armToken(subscriptionId: subscriptionId, runner: runner)
        return try await discover(subscriptionId: subscriptionId, armToken: token, fetcher: fetcher)
    }

    public static func discover(subscriptionId: String, armToken: String,
                                fetcher: @escaping HTTPFetcher = defaultFetcher) async throws -> DiscoveryCatalog {
        let accounts = try await listAccounts(subscriptionId: subscriptionId, armToken: armToken, fetcher: fetcher)
        let deployable = accounts.filter { $0.supportsDeployments && !$0.resourceGroup.isEmpty }

        var deploymentsByAccount: [String: [AzureDeployment]] = [:]
        await withTaskGroup(of: (String, [AzureDeployment]).self) { group in
            for acc in deployable {
                group.addTask {
                    do {
                        let deps = try await listDeployments(subscriptionId: subscriptionId, account: acc,
                                                             armToken: armToken, fetcher: fetcher)
                        return (acc.id, deps)
                    } catch {
                        discoveryLogger.notice("deployments skipped for \(acc.name, privacy: .public): \(error.localizedDescription, privacy: .public)")
                        return (acc.id, [])
                    }
                }
            }
            for await (id, deps) in group {
                deploymentsByAccount[id] = deps
            }
        }
        return classifyAzure(accounts: accounts, deploymentsByAccount: deploymentsByAccount)
    }

    public static func listAccounts(subscriptionId: String, armToken: String,
                                    fetcher: HTTPFetcher = defaultFetcher) async throws -> [AzureCognitiveAccount] {
        guard let encodedSub = subscriptionId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(armBaseURL)/subscriptions/\(encodedSub)/providers/Microsoft.CognitiveServices/accounts?api-version=\(armAPIVersion)") else {
            throw CaptionError.connect("订阅 ID 无效")
        }
        var req = URLRequest(url: url)
        req.httpMethod = "GET"
        req.timeoutInterval = 20
        req.setValue("Bearer \(armToken)", forHTTPHeaderField: "Authorization")
        let (data, code) = try await fetcher(req)
        guard code == 200 else {
            throw CaptionError.connect("查询 Cognitive Services 资源失败（HTTP \(code)）")
        }
        return parseAccounts(data)
    }

    public static func listDeployments(subscriptionId: String, account: AzureCognitiveAccount, armToken: String,
                                       fetcher: HTTPFetcher = defaultFetcher) async throws -> [AzureDeployment] {
        guard let sub = subscriptionId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let rg = account.resourceGroup.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let name = account.name.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(armBaseURL)/subscriptions/\(sub)/resourceGroups/\(rg)/providers/Microsoft.CognitiveServices/accounts/\(name)/deployments?api-version=\(armAPIVersion)") else {
            return []
        }
        var req = URLRequest(url: url)
        req.httpMethod = "GET"
        req.timeoutInterval = 20
        req.setValue("Bearer \(armToken)", forHTTPHeaderField: "Authorization")
        let (data, code) = try await fetcher(req)
        guard code == 200 else {
            if code == 400 || code == 404 { return [] }
            throw CaptionError.connect("查询部署失败（HTTP \(code)）")
        }
        return parseDeployments(data)
    }

    // MARK: JSON Parsers

    public static func parseSubscription(_ data: Data) -> AzureSubscription? {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
        return subscription(from: obj)
    }

    public static func parseSubscriptions(_ data: Data) -> [AzureSubscription] {
        guard let arr = try? JSONSerialization.jsonObject(with: data) as? [[String: Any]] else { return [] }
        return arr.compactMap { subscription(from: $0) }.filter { $0.state.lowercased() == "enabled" || $0.state.isEmpty }
    }

    private static func subscription(from obj: [String: Any]) -> AzureSubscription? {
        guard let id = obj["id"] as? String, !id.isEmpty else { return nil }
        let name = obj["name"] as? String ?? ""
        let tenant = obj["tenantId"] as? String ?? ""
        let user = (obj["user"] as? [String: Any])?["name"] as? String ?? ""
        let isDef = obj["isDefault"] as? Bool ?? false
        let state = obj["state"] as? String ?? "Enabled"
        return AzureSubscription(id: id, name: name, tenantId: tenant, userName: user, isDefault: isDef, state: state)
    }

    public static func parseAccounts(_ data: Data) -> [AzureCognitiveAccount] {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let values = obj["value"] as? [[String: Any]] else { return [] }
        return values.compactMap { item in
            guard let id = item["id"] as? String, let name = item["name"] as? String else { return nil }
            let kind = item["kind"] as? String ?? ""
            let location = item["location"] as? String ?? ""
            let props = item["properties"] as? [String: Any] ?? [:]
            let endpoint = props["endpoint"] as? String ?? ""
            let customSub = props["customSubDomainName"] as? String ?? ""
            let endpoints = props["endpoints"] as? [String: String] ?? [:]
            return AzureCognitiveAccount(id: id, name: name, kind: kind, location: location,
                                         endpoint: endpoint, customSubDomainName: customSub, endpoints: endpoints)
        }
    }

    public static func parseDeployments(_ data: Data) -> [AzureDeployment] {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let values = obj["value"] as? [[String: Any]] else { return [] }
        return values.compactMap { item in
            guard let name = item["name"] as? String, !name.isEmpty else { return nil }
            let props = item["properties"] as? [String: Any] ?? [:]
            let model = props["model"] as? [String: Any] ?? [:]
            let modelName = model["name"] as? String ?? name
            let format = model["format"] as? String ?? ""
            let version = model["version"] as? String ?? ""
            let state = props["provisioningState"] as? String ?? "Succeeded"
            let sku = item["sku"] as? [String: Any] ?? [:]
            let skuName = sku["name"] as? String ?? ""
            let skuCap = sku["capacity"] as? Int ?? 0
            return AzureDeployment(name: name, modelName: modelName, modelFormat: format, modelVersion: version,
                                   provisioningState: state, skuName: skuName, skuCapacity: skuCap)
        }.filter(\.isReady)
    }

    // MARK: 4-Bucket Classification (Azure & Gateway)

    /// 把 Azure 订阅中发现的 Cognitive Services 资源和模型部署归类到 4 个能力桶。
    public static func classifyAzure(accounts: [AzureCognitiveAccount],
                                     deploymentsByAccount: [String: [AzureDeployment]]) -> DiscoveryCatalog {
        var speech: [DiscoveredOption] = []
        var fast: [DiscoveredOption] = []
        var text: [DiscoveredOption] = []
        var vision: [DiscoveredOption] = []
        var totalDeployments = 0

        for acc in accounts {
            let ep = acc.canonicalEndpoint
            guard !ep.isEmpty else { continue }
            let regionTag = acc.location.isEmpty ? acc.name : "\(acc.name) · \(acc.location)"

            // 1) 资源本身支持 Speech Universal v2 与 Fast Transcription（SpeechServices / AIServices / CognitiveServices）
            if acc.supportsSpeech {
                speech.append(DiscoveredOption(
                    bucket: .speechStreaming,
                    displayName: "Azure Speech 实时转写（\(regionTag)）",
                    detail: "\(acc.kind) · Universal v2 WebSocket · Entra ID",
                    endpoint: ep,
                    model: "azure-speech-v2",
                    modelName: "azure-speech-v2",
                    wireFormat: .speechUniversalV2,
                    accountName: acc.name,
                    accountKind: acc.kind,
                    location: acc.location,
                    priority: acc.kind.lowercased() == "speechservices" ? 28 : 30
                ))
                fast.append(DiscoveredOption(
                    bucket: .fastTranscription,
                    displayName: "Azure Speech 快速转录 · MAI-Transcribe-2.5（\(regionTag)）",
                    detail: "\(acc.kind) · Fast Transcription + 说话人分离",
                    endpoint: ep,
                    model: PostTranscript.azureModel,
                    modelName: PostTranscript.azureModel,
                    wireFormat: .fastTranscription,
                    accountName: acc.name,
                    accountKind: acc.kind,
                    location: acc.location,
                    priority: acc.kind.lowercased() == "aiservices" ? 10 : 12
                ))
            }

            // 2) 资源下的模型部署
            let deps = deploymentsByAccount[acc.id] ?? []
            totalDeployments += deps.count
            for dep in deps {
                let classes = classifyModel(id: dep.name, modelName: dep.modelName, format: dep.modelFormat)
                for c in classes {
                    let label: String
                    if dep.name.lowercased() == dep.modelName.lowercased() {
                        label = "\(dep.name)（\(regionTag)）"
                    } else {
                        label = "\(dep.name) [\(dep.modelName)]（\(regionTag)）"
                    }
                    let wireNote = wireDescription(c.wireFormat)
                    let opt = DiscoveredOption(
                        bucket: c.bucket,
                        displayName: label,
                        detail: [acc.kind, dep.modelFormat, wireNote].filter { !$0.isEmpty }.joined(separator: " · "),
                        endpoint: ep,
                        model: dep.name,
                        modelName: dep.modelName,
                        wireFormat: c.wireFormat,
                        accountName: acc.name,
                        accountKind: acc.kind,
                        location: acc.location,
                        priority: c.priority
                    )
                    switch c.bucket {
                    case .speechStreaming: speech.append(opt)
                    case .fastTranscription: fast.append(opt)
                    case .aiText: text.append(opt)
                    case .aiVision: vision.append(opt)
                    }
                }
            }
        }

        return DiscoveryCatalog(
            speechStreaming: sortAndDedupe(speech),
            fastTranscription: sortAndDedupe(fast),
            aiText: sortAndDedupe(text),
            aiVision: sortAndDedupe(vision),
            accountCount: accounts.count,
            deploymentCount: totalDeployments
        )
    }

    /// 把 OpenAI 兼容网关 `/v1/models` 返回的模型列表归类到 4 个能力桶。
    public static func classifyGateway(endpoint: String, models: [String]) -> DiscoveryCatalog {
        let base = Connection.normalize(endpoint)
        var speech: [DiscoveredOption] = []
        var fast: [DiscoveredOption] = []
        var text: [DiscoveredOption] = []
        var vision: [DiscoveredOption] = []

        for id in models {
            let trimmed = id.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty else { continue }
            let classes = classifyModel(id: trimmed, modelName: trimmed, format: "")
            for c in classes {
                let opt = DiscoveredOption(
                    bucket: c.bucket,
                    displayName: trimmed,
                    detail: "网关 · " + wireDescription(c.wireFormat),
                    endpoint: base,
                    model: trimmed,
                    modelName: trimmed,
                    wireFormat: c.wireFormat,
                    priority: c.priority
                )
                switch c.bucket {
                case .speechStreaming: speech.append(opt)
                case .fastTranscription: fast.append(opt)
                case .aiText: text.append(opt)
                case .aiVision: vision.append(opt)
                }
            }
        }

        return DiscoveryCatalog(
            speechStreaming: sortAndDedupe(speech),
            fastTranscription: sortAndDedupe(fast),
            aiText: sortAndDedupe(text),
            aiVision: sortAndDedupe(vision),
            accountCount: base.isEmpty ? 0 : 1,
            deploymentCount: models.count
        )
    }

    // MARK: Classification Heuristics

    private struct ModelMatch {
        let bucket: CapabilityBucket
        let wireFormat: WireFormat
        let priority: Int
    }

    /// 单个模型/部署归类规则：一个模型可同时出现在 `aiText` 和 `aiVision`（如 Claude Sonnet / GPT-4o / GPT-5）。
    private static func classifyModel(id: String, modelName: String, format: String) -> [ModelMatch] {
        let n = "\(id) \(modelName)".lowercased()
        let fmt = format.lowercased()

        // 明确排除：向量、生图、TTS、视频、审核、重排
        if isExcludedNonInteractiveModel(n) { return [] }

        // 1) Speech 实时流式
        if isMAIStreaming(n) {
            let prio = n.contains("2.5") || n.contains("2-5") ? 5 : 8
            return [ModelMatch(bucket: .speechStreaming, wireFormat: .maiRealtime, priority: prio)]
        }
        if isOpenAIRealtime(n) {
            let prio = n.contains("whisper") ? 18 : n.contains("live-transcribe") ? 22 : 25
            return [ModelMatch(bucket: .speechStreaming, wireFormat: .openaiRealtime, priority: prio)]
        }

        // 2) 快速转录 / 说话人分离（批量转写，非流式）
        if isFastTranscriptionModel(n) {
            let isMAI = n.contains("mai-transcribe") || n.contains("mai_transcribe")
            let prio: Int
            if n.contains("mai-transcribe-2.5") || n.contains("mai-transcribe-2-5") { prio = 8 }
            else if isMAI { prio = 14 }
            else if n.contains("diarize") { prio = 18 }
            else if n.contains("transcribe") { prio = 22 }
            else { prio = 28 } // whisper
            return [ModelMatch(bucket: .fastTranscription, wireFormat: isMAI ? .fastTranscription : .openaiAudio, priority: prio)]
        }

        // 3) AI 文本与推理 + 4) AI 视觉（看屏幕）
        guard isChatOrReasoningModel(n, format: fmt) else { return [] }
        let wire: WireFormat = (n.contains("claude") || fmt.contains("anthropic")) ? .anthropic : .openai
        var matches = [ModelMatch(bucket: .aiText, wireFormat: wire, priority: textPriority(n, wire: wire))]
        if isVisionCapable(n, format: fmt) {
            matches.append(ModelMatch(bucket: .aiVision, wireFormat: wire, priority: visionPriority(n, wire: wire)))
        }
        return matches
    }

    private static func isExcludedNonInteractiveModel(_ n: String) -> Bool {
        let excluded = [
            "embedding", "embed-", "text-embedding", "ada-002", "bge-",
            "dall-e", "gpt-image", "flux", "stable-diffusion", "sdxl", "imagen",
            "sora", "veo",
            "tts", "text-to-speech", "audio-preview", "gpt-4o-audio",
            "moderation", "rerank", "content-safety", "document-intelligence",
            "computer-vision", "text-davinci", "babbage", "davinci", "curie",
        ]
        return excluded.contains { n.contains($0) }
    }

    private static func isMAIStreaming(_ n: String) -> Bool {
        (n.contains("mai-transcribe") || n.contains("mai_transcribe")) && n.contains("stream")
    }

    private static func isOpenAIRealtime(_ n: String) -> Bool {
        if n.contains("gpt-live-transcribe") { return true }
        if n.contains("realtime") && (n.contains("gpt") || n.contains("whisper") || n.contains("transcribe")) { return true }
        return false
    }

    private static func isFastTranscriptionModel(_ n: String) -> Bool {
        if n.contains("stream") || n.contains("realtime") || n.contains("live-transcribe") { return false }
        if n.contains("mai-transcribe") || n.contains("mai_transcribe") { return true }
        if n.contains("transcribe") { return true }
        if n.contains("whisper") { return true }
        return false
    }

    private static func isChatOrReasoningModel(_ n: String, format fmt: String) -> Bool {
        let prefixes = [
            "claude", "gpt-4", "gpt-5", "gpt-6", "gpt-3.5", "gpt-35", "gpt-oss",
            "o1", "o3", "o4",
            "deepseek", "kimi", "mistral", "ministral", "codestral", "pixtral",
            "phi-", "phi3", "phi4", "llama", "grok", "mai-thinking", "mai-ds", "mai-1", "mai-2",
            "gemini", "qwen", "command-", "jamba", "cohere", "moonshot",
        ]
        if prefixes.contains(where: { n.contains($0) }) { return true }
        let knownFormats = ["anthropic", "openai", "deepseek", "mistral", "meta", "xai", "moonshot", "cohere", "google"]
        return knownFormats.contains { fmt.contains($0) }
    }

    private static func isVisionCapable(_ n: String, format fmt: String) -> Bool {
        // 所有现代 Claude 模型支持视觉
        if n.contains("claude") || fmt.contains("anthropic") { return true }
        // GPT-4o / 4.1 / 4-turbo / 4-vision / 5 / 6（排除纯 codex 变体）
        if (n.contains("gpt-4o") || n.contains("gpt-4.1") || n.contains("gpt-4-1") || n.contains("gpt-4-turbo")
            || n.contains("gpt-4-vision") || n.contains("gpt-5") || n.contains("gpt-6"))
            && !n.contains("codex") {
            return true
        }
        // o3 / o4-mini（支持多模态图像输入，排除 o1-mini / o3-mini）
        if (n.contains("o3") && !n.contains("o3-mini")) || n.contains("o4-mini") { return true }
        // Gemini 全系列（1.5 / 2.x / 3.x）
        if n.contains("gemini") { return true }
        // Llama 4 Maverick / Scout、Llama 3.2 Vision
        if n.contains("llama-4-maverick") || n.contains("llama-4-scout") || (n.contains("llama") && n.contains("vision")) { return true }
        // Phi-4-multimodal / Phi-3.5-vision
        if n.contains("phi-4-multimodal") || (n.contains("phi") && (n.contains("vision") || n.contains("multimodal"))) { return true }
        // Pixtral / Qwen-VL / Grok-vision / Grok-4 / Kimi-VL
        if n.contains("pixtral") || n.contains("-vl") || n.contains("grok-2-vision") || n.contains("grok-4") { return true }
        return false
    }

    private static func textPriority(_ n: String, wire: WireFormat) -> Int {
        if n.contains("claude-sonnet") { return 10 }
        if n.contains("claude-opus") { return 12 }
        if n.contains("gpt-5.4") || n.contains("gpt-5-4") || n.contains("gpt-6") { return 15 }
        if n.contains("gpt-5") { return 18 }
        if n.contains("gpt-4.1") || n.contains("gpt-4-1") || n.contains("gpt-4o") { return 20 }
        if n.contains("claude-haiku") { return 22 }
        if wire == .anthropic { return 24 }
        if n.contains("deepseek") || n.contains("kimi") || n.contains("gemini") { return 28 }
        return 35
    }

    private static func visionPriority(_ n: String, wire: WireFormat) -> Int {
        if n.contains("claude-sonnet") { return 10 }
        if n.contains("gpt-5.4") || n.contains("gpt-5-4") || n.contains("gpt-6") { return 14 }
        if n.contains("gpt-4.1") || n.contains("gpt-4-1") || n.contains("gpt-4o") { return 18 }
        if n.contains("claude-opus") { return 20 }
        if n.contains("gpt-5") { return 22 }
        if n.contains("claude-haiku") { return 24 }
        if n.contains("gemini") { return 26 }
        return 32
    }

    private static func wireDescription(_ w: WireFormat) -> String {
        switch w {
        case .anthropic: "Anthropic Messages (/anthropic/v1/messages)"
        case .openai: "OpenAI Chat (/openai/v1/chat/completions)"
        case .speechUniversalV2: "Speech Universal v2"
        case .maiRealtime: "MAI Realtime WebSocket"
        case .openaiRealtime: "OpenAI Realtime WebSocket"
        case .fastTranscription: "Fast Transcription + 说话人分离"
        case .openaiAudio: "Audio Transcriptions"
        }
    }

    private static func sortAndDedupe(_ items: [DiscoveredOption]) -> [DiscoveredOption] {
        var seen = Set<String>()
        let unique = items.filter { seen.insert($0.id).inserted }
        return unique.sorted {
            if $0.priority != $1.priority { return $0.priority < $1.priority }
            return $0.displayName.localizedCaseInsensitiveCompare($1.displayName) == .orderedAscending
        }
    }
}
