import Foundation
import os.log

private let discoveryLogger = Logger(subsystem: RecorderLog.subsystem, category: "AzureDiscovery")

// MARK: - 4-Bucket Capability Model

/// TapeMeet 四个能力桶：Azure 资源/部署与 API 网关 `/v1/models` 均归类到这 4 个桶。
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
    /// Azure Speech Fast Transcription 增强模式 (`/speechtotext/transcriptions:transcribe?api-version=2025-10-15`, MAI-Transcribe-2.5)
    case fastTranscription
    /// Azure Speech Fast Transcription 标准模式 (`/speechtotext/transcriptions:transcribe?api-version=2024-11-15`，支持说话人分离、不含 enhancedMode)
    case fastTranscriptionStandard
    /// OpenAI Audio Transcriptions (`/openai/v1/audio/transcriptions` 或网关 `/v1/audio/transcriptions`)
    case openaiAudio
    /// 本机离线实时语音识别（Apple Speech Framework，零联网、成本 $0）
    case localSpeech
}

/// 模型部署被自动过滤的原因分类（用于设置页透明展示）。
public enum FilterReason: String, Sendable, Codable, Equatable, Hashable, CaseIterable {
    case notReady
    case batchSku
    case excludedTask
    case nonChatCapability
    case conversationalRealtime
    case unsupportedModel

    public var label: String {
        switch self {
        case .notReady: "已停用 / 未就绪"
        case .batchSku: "批处理 SKU"
        case .excludedTask: "非交互模型（生图/向量/重排/OCR/TTS）"
        case .nonChatCapability: "不支持 Chat（如 Codex / Responses 专用）"
        case .conversationalRealtime: "对话型 Realtime（非纯字幕转写）"
        case .unsupportedModel: "未识别的交互模型"
        }
    }

    public var shortLabel: String {
        switch self {
        case .notReady: "已停用"
        case .batchSku: "批处理 SKU"
        case .excludedTask: "非交互模型"
        case .nonChatCapability: "非 Chat/Codex"
        case .conversationalRealtime: "对话型 Realtime"
        case .unsupportedModel: "未识别"
        }
    }
}

/// 单条被自动过滤的模型部署记录。
public struct FilteredDeployment: Sendable, Codable, Equatable, Hashable, Identifiable {
    public var id: String
    public var deploymentName: String
    public var modelName: String
    public var modelFormat: String
    public var skuName: String
    public var accountName: String
    public var location: String
    public var reason: FilterReason
    public var reasonDetail: String

    public init(id: String? = nil, deploymentName: String, modelName: String, modelFormat: String = "",
                skuName: String = "", accountName: String = "", location: String = "",
                reason: FilterReason, reasonDetail: String = "") {
        self.id = id ?? "\(accountName)|\(deploymentName)|\(reason.rawValue)"
        self.deploymentName = deploymentName
        self.modelName = modelName
        self.modelFormat = modelFormat
        self.skuName = skuName
        self.accountName = accountName
        self.location = location
        self.reason = reason
        self.reasonDetail = reasonDetail.isEmpty ? reason.label : reasonDetail
    }
}

/// 因不符合 Entra ID 准入条件而被跳过的 Azure 资源记录。
public struct SkippedAccount: Sendable, Codable, Equatable, Hashable, Identifiable {
    public var id: String
    public var name: String
    public var kind: String
    public var location: String
    public var reason: String

    public init(id: String? = nil, name: String, kind: String, location: String = "", reason: String) {
        self.id = id ?? "\(name)|\(kind)|\(location)"
        self.name = name
        self.kind = kind
        self.location = location
        self.reason = reason
    }
}

/// 单个被发现且归类好的模型或资源选项。
public struct DiscoveredOption: Sendable, Codable, Equatable, Hashable, Identifiable {
    public var id: String
    public var bucket: CapabilityBucket
    public var displayName: String
    public var detail: String
    /// 所属资源的基准地址（Azure 为 `https://<subdomain>.cognitiveservices.azure.com` 等；网关为网关 base URL）。
    public var endpoint: String
    /// 部署名或模型 ID（Azure Speech 资源本身用 `"azure-speech-v2"` / `"MAI-Transcribe-2.5"` / `"azure-speech-fast"`）。
    public var model: String
    /// 底层模型名（通常与 `model` 一致，Azure 部署可自定义部署名）。
    public var modelName: String
    public var wireFormat: WireFormat
    public var accountName: String
    public var accountKind: String
    public var location: String
    /// 越小越靠前推荐。
    public var priority: Int
    /// 下拉分组标题（如 "模型部署（MAI / OpenAI）" / "Azure Speech 原生服务（免部署）"）。
    public var group: String
    /// 部署 SKU 名称（如 GlobalStandard / DataZoneStandard）。
    public var skuName: String
    /// 能力徽标（如 ["低延迟", "说话人分离"]）。
    public var tags: [String]
    /// 是否支持说话人分离（仅对 fastTranscription / speechStreaming 有意义）。
    public var supportsDiarization: Bool?
    /// 资源是否禁用了公网访问（仅 Private Endpoint）。
    public var privateOnly: Bool

    public init(id: String? = nil, bucket: CapabilityBucket, displayName: String, detail: String = "",
                endpoint: String, model: String, modelName: String? = nil, wireFormat: WireFormat,
                accountName: String = "", accountKind: String = "", location: String = "", priority: Int = 50,
                group: String = "", skuName: String = "", tags: [String] = [],
                supportsDiarization: Bool? = nil, privateOnly: Bool = false) {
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
        self.group = group
        self.skuName = skuName
        self.tags = tags
        self.supportsDiarization = supportsDiarization
        self.privateOnly = privateOnly
    }

    private enum CodingKeys: String, CodingKey {
        case id, bucket, displayName, detail, endpoint, model, modelName, wireFormat
        case accountName, accountKind, location, priority
        case group, skuName, tags, supportsDiarization, privateOnly
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        bucket = try c.decode(CapabilityBucket.self, forKey: .bucket)
        displayName = try c.decode(String.self, forKey: .displayName)
        detail = try c.decodeIfPresent(String.self, forKey: .detail) ?? ""
        endpoint = try c.decode(String.self, forKey: .endpoint)
        model = try c.decode(String.self, forKey: .model)
        modelName = try c.decodeIfPresent(String.self, forKey: .modelName) ?? model
        wireFormat = try c.decode(WireFormat.self, forKey: .wireFormat)
        accountName = try c.decodeIfPresent(String.self, forKey: .accountName) ?? ""
        accountKind = try c.decodeIfPresent(String.self, forKey: .accountKind) ?? ""
        location = try c.decodeIfPresent(String.self, forKey: .location) ?? ""
        priority = try c.decodeIfPresent(Int.self, forKey: .priority) ?? 50
        group = try c.decodeIfPresent(String.self, forKey: .group) ?? ""
        skuName = try c.decodeIfPresent(String.self, forKey: .skuName) ?? ""
        tags = try c.decodeIfPresent([String].self, forKey: .tags) ?? []
        supportsDiarization = try c.decodeIfPresent(Bool.self, forKey: .supportsDiarization)
        privateOnly = try c.decodeIfPresent(Bool.self, forKey: .privateOnly) ?? false
    }

    public func toBinding() -> RoleBinding {
        RoleBinding(endpoint: endpoint, model: model, wireFormat: wireFormat,
                    displayName: displayName, accountName: accountName, location: location)
    }
}

/// 按 4 个能力桶分组的发现结果，附带过滤透明度、自动识别的 Translator 端点及 RBAC 警告。
public struct DiscoveryCatalog: Sendable, Codable, Equatable {
    public var speechStreaming: [DiscoveredOption]
    public var fastTranscription: [DiscoveredOption]
    public var aiText: [DiscoveredOption]
    public var aiVision: [DiscoveredOption]
    public var accountCount: Int
    public var deploymentCount: Int
    public var translatorEndpoint: String
    public var filteredDeployments: [FilteredDeployment]
    public var skippedAccounts: [SkippedAccount]
    public var rbacWarnings: [String]

    public init(speechStreaming: [DiscoveredOption] = [], fastTranscription: [DiscoveredOption] = [],
                aiText: [DiscoveredOption] = [], aiVision: [DiscoveredOption] = [],
                accountCount: Int = 0, deploymentCount: Int = 0,
                translatorEndpoint: String = "",
                filteredDeployments: [FilteredDeployment] = [],
                skippedAccounts: [SkippedAccount] = [],
                rbacWarnings: [String] = []) {
        self.speechStreaming = speechStreaming
        self.fastTranscription = fastTranscription
        self.aiText = aiText
        self.aiVision = aiVision
        self.accountCount = accountCount
        self.deploymentCount = deploymentCount
        self.translatorEndpoint = translatorEndpoint
        self.filteredDeployments = filteredDeployments
        self.skippedAccounts = skippedAccounts
        self.rbacWarnings = rbacWarnings
    }

    private enum CodingKeys: String, CodingKey {
        case speechStreaming, fastTranscription, aiText, aiVision
        case accountCount, deploymentCount
        case translatorEndpoint, filteredDeployments, skippedAccounts, rbacWarnings
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        speechStreaming = try c.decodeIfPresent([DiscoveredOption].self, forKey: .speechStreaming) ?? []
        fastTranscription = try c.decodeIfPresent([DiscoveredOption].self, forKey: .fastTranscription) ?? []
        aiText = try c.decodeIfPresent([DiscoveredOption].self, forKey: .aiText) ?? []
        aiVision = try c.decodeIfPresent([DiscoveredOption].self, forKey: .aiVision) ?? []
        accountCount = try c.decodeIfPresent(Int.self, forKey: .accountCount) ?? 0
        deploymentCount = try c.decodeIfPresent(Int.self, forKey: .deploymentCount) ?? 0
        translatorEndpoint = try c.decodeIfPresent(String.self, forKey: .translatorEndpoint) ?? ""
        filteredDeployments = try c.decodeIfPresent([FilteredDeployment].self, forKey: .filteredDeployments) ?? []
        skippedAccounts = try c.decodeIfPresent([SkippedAccount].self, forKey: .skippedAccounts) ?? []
        rbacWarnings = try c.decodeIfPresent([String].self, forKey: .rbacWarnings) ?? []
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

    /// 按原因统计被过滤部署数量（按 FilterReason 定义顺序）。
    public var filteredCountByReason: [(reason: FilterReason, count: Int)] {
        var counts: [FilterReason: Int] = [:]
        for item in filteredDeployments { counts[item.reason, default: 0] += 1 }
        return FilterReason.allCases.compactMap { r in
            guard let n = counts[r], n > 0 else { return nil }
            return (r, n)
        }
    }

    /// 紧凑的过滤原因摘要（如 `"批处理 SKU 1 · 非 Chat/Codex 2 · 非交互模型 12"`）。
    public var filteredSummary: String {
        var parts = filteredCountByReason.map { "\($0.reason.shortLabel) \($0.count)" }
        if !skippedAccounts.isEmpty {
            parts.append("跳过资源 \(skippedAccounts.count)")
        }
        return parts.joined(separator: " · ")
    }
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
    public enum Scope: String, Sendable { case azure, gateway, local }

    public static let subscriptionKey = "azureSubscriptionId"
    public static let legacySubscriptionKey = "captionAzureSubscription"
    public static let translatorEndpointKey = "azureDiscoveredTranslatorEndpoint"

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

    public static func translatorEndpoint(_ d: UserDefaults = .standard) -> String? {
        d.string(forKey: translatorEndpointKey).flatMap { $0.isEmpty ? nil : $0 }
    }

    public static func setTranslatorEndpoint(_ endpoint: String, _ d: UserDefaults = .standard) {
        let trimmed = endpoint.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            d.removeObject(forKey: translatorEndpointKey)
        } else {
            d.set(trimmed, forKey: translatorEndpointKey)
        }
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

    /// 查找指定部署/模型 ID 已绑定的 WireFormat（支持自定义非 claude 别名的 Anthropic 部署路由）。
    public static func wireFormat(forModel model: String, _ d: UserDefaults = .standard) -> WireFormat? {
        let target = model.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !target.isEmpty else { return nil }
        for scope in [Scope.azure, .gateway, .local] {
            for bucket in [CapabilityBucket.aiText, .aiVision] {
                if let b = load(bucket, scope: scope, d), b.model == target {
                    return b.wireFormat
                }
            }
        }
        return nil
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

    /// 发现完成后，为尚未配置（或当前值不在新列表里）的桶自动填入首个推荐项，并同步旧键与 Translator 端点。
    @discardableResult
    public static func applyDefaults(from catalog: DiscoveryCatalog, scope: Scope, _ d: UserDefaults = .standard) -> [CapabilityBucket: RoleBinding] {
        saveCatalog(catalog, scope: scope, d)
        if scope == .azure {
            setTranslatorEndpoint(catalog.translatorEndpoint, d)
        }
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
                case .localSpeech:
                    d.set("local", forKey: "captionRealtimeBackend")
                    d.set("local", forKey: "captionEngine")
                default: break
                }
            } else if scope == .local {
                d.set("local", forKey: "captionRealtimeBackend")
                d.set("local", forKey: "captionEngine")
            } else {
                if binding.wireFormat == .localSpeech {
                    d.set("local", forKey: "captionRealtimeBackend")
                    d.set("local", forKey: "captionEngine")
                    return
                }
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
                if d.string(forKey: "captionAzureEndpoint")?.isEmpty ?? true,
                   binding.wireFormat == .fastTranscription || binding.wireFormat == .fastTranscriptionStandard {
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

/// Azure Speech 资源级快速转录支持级别。
public enum FastTranscriptionTier: Sendable, Equatable {
    case none
    /// `2024-11-15` 标准快速转录（含说话人分离，不含 MAI-Transcribe-2.5 enhancedMode）
    case standard2024
    /// `2025-10-15` 增强快速转录（支持 MAI-Transcribe-2.5 enhancedMode + 自动语言 + clean 模式）
    case enhanced2025
}

public struct AzureCognitiveAccount: Sendable, Codable, Equatable {
    public var id: String
    public var name: String
    public var kind: String
    public var location: String
    public var endpoint: String
    public var customSubDomainName: String
    public var endpoints: [String: String]
    public var publicNetworkAccess: String
    public var disableLocalAuth: Bool?
    public var skuName: String

    public init(id: String, name: String, kind: String, location: String,
                endpoint: String, customSubDomainName: String = "", endpoints: [String: String] = [:],
                publicNetworkAccess: String = "Enabled", disableLocalAuth: Bool? = nil, skuName: String = "") {
        self.id = id
        self.name = name
        self.kind = kind
        self.location = location
        self.endpoint = endpoint
        self.customSubDomainName = customSubDomainName
        self.endpoints = endpoints
        self.publicNetworkAccess = publicNetworkAccess
        self.disableLocalAuth = disableLocalAuth
        self.skuName = skuName
    }

    /// 从 ARM resource ID 提取 resourceGroup 名。
    public var resourceGroup: String {
        let parts = id.split(separator: "/")
        for i in 0 ..< parts.count where parts[i].lowercased() == "resourcegroups" && i + 1 < parts.count {
            return String(parts[i + 1])
        }
        return ""
    }

    /// 是否具备 Entra ID 所需的自定义子域名（区域通用 `.api.cognitive.microsoft.com` 无法使用 Entra ID 令牌）。
    public var hasCustomSubdomain: Bool {
        if !customSubDomainName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { return true }
        return AzureEndpointHelper.customSubdomain(of: endpoint) != nil
    }

    /// 是否仅限内网 / Private Endpoint 访问。
    public var isPrivateOnly: Bool {
        publicNetworkAccess.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() == "disabled"
    }

    /// 规范化后的资源基础地址；若未开启自定义域名则返回空串（不可用于 Entra ID）。
    public var canonicalEndpoint: String {
        guard hasCustomSubdomain else { return "" }
        let trimmed = endpoint.trimmingCharacters(in: CharacterSet(charactersIn: " /\n\t"))
        let sub = customSubDomainName.trimmingCharacters(in: .whitespacesAndNewlines)
        if !sub.isEmpty {
            if trimmed.isEmpty || trimmed.lowercased().contains(".api.cognitive.microsoft.com") {
                return "https://\(sub).cognitiveservices.azure.com"
            }
        }
        return trimmed
    }

    /// 与 TapeMeet 相关的账号类型（用于区分是否需要报告未开启自定义域名）。
    public var isRelevantKind: Bool {
        let k = kind.lowercased()
        return k == "aiservices" || k == "openai" || k == "cognitiveservices" || k == "speechservices" || k == "texttranslation"
    }

    /// 能否托管模型部署（AIServices / OpenAI / CognitiveServices）。
    public var supportsDeployments: Bool {
        let k = kind.lowercased()
        return (k == "aiservices" || k == "openai" || k == "cognitiveservices") && hasCustomSubdomain
    }

    private var lowerEndpointKeys: [String] {
        endpoints.keys.map { $0.lowercased() }
    }

    /// 能否作为资源原生 MAI Realtime 流式转写使用（ARM `properties.endpoints` 含 `Azure MAI Realtime API v1.0` 且具备 Speech STT 能力，免部署）。
    /// 实测部分区域虽列出 `Azure MAI Realtime API v1.0` 但不含 Speech Services STT，调用 `/mai/v1/realtime?intent=transcription` 会返回 404。
    public var supportsMAIRealtime: Bool {
        guard hasCustomSubdomain, !canonicalEndpoint.isEmpty else { return false }
        guard kind.lowercased() == "aiservices" else { return false }
        guard !endpoints.isEmpty else { return false }
        return supportsSpeechUniversalV2 && lowerEndpointKeys.contains { $0.contains("mai realtime") }
    }

    /// 能否作为 Azure Speech Universal v2 实时流式资源使用（精确检查 `properties.endpoints`）。
    public var supportsSpeechUniversalV2: Bool {
        guard hasCustomSubdomain, !canonicalEndpoint.isEmpty else { return false }
        let k = kind.lowercased()
        guard k == "speechservices" || k == "aiservices" || k == "cognitiveservices" else { return false }
        if endpoints.isEmpty {
            // 兼容简化 mock / 未返回 endpoints 字段的场景
            return true
        }
        let keys = lowerEndpointKeys
        let hasSTT = keys.contains { $0 == "speech services speech to text" || $0.contains("speech to text") }
        let hasToken = keys.contains { $0 == "token" || $0 == "speech services speech to text" }
        if k == "speechservices" { return hasSTT }
        return hasSTT && keys.contains("token") && hasToken
    }

    /// 该资源原生支持的 Azure Speech Fast Transcription 级别。
    public var fastTranscriptionTier: FastTranscriptionTier {
        guard hasCustomSubdomain, !canonicalEndpoint.isEmpty else { return .none }
        let k = kind.lowercased()
        guard k == "speechservices" || k == "aiservices" || k == "cognitiveservices" else { return .none }
        if endpoints.isEmpty {
            return .enhanced2025
        }
        let keys = lowerEndpointKeys
        if keys.contains(where: { $0.contains("speech to text 2025-10-15") }) {
            return .enhanced2025
        }
        if keys.contains(where: { $0.contains("speech to text 2024-11-15") || $0 == "speech services speech to text" }) {
            return .standard2024
        }
        return .none
    }

    /// 兼容旧属性名：是否支持任意一种 Azure Speech 原生能力。
    public var supportsSpeech: Bool {
        supportsSpeechUniversalV2 || fastTranscriptionTier != .none
    }

    /// 是否支持 Azure Translator 文本快译端点。
    public var supportsTextTranslation: Bool {
        guard hasCustomSubdomain, !canonicalEndpoint.isEmpty else { return false }
        let k = kind.lowercased()
        if k == "texttranslation" { return true }
        guard k == "aiservices" || k == "cognitiveservices" else { return false }
        return lowerEndpointKeys.contains { $0 == "texttranslation" }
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
    public var capabilities: [String: String]

    public init(name: String, modelName: String, modelFormat: String = "", modelVersion: String = "",
                provisioningState: String = "Succeeded", skuName: String = "", skuCapacity: Int = 0,
                capabilities: [String: String] = [:]) {
        self.name = name
        self.modelName = modelName
        self.modelFormat = modelFormat
        self.modelVersion = modelVersion
        self.provisioningState = provisioningState
        self.skuName = skuName
        self.skuCapacity = skuCapacity
        self.capabilities = capabilities
    }

    public var isReady: Bool {
        let s = provisioningState.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return s.isEmpty || s == "succeeded" || s == "accepted" || s == "updating"
    }

    public func capFlag(_ key: String) -> Bool? {
        for (k, v) in capabilities where k.caseInsensitiveCompare(key) == .orderedSame {
            let low = v.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            if low == "true" { return true }
            if low == "false" { return false }
        }
        return nil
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

    /// Azure Speech Universal v2 实时流式 WebSocket 地址。
    /// 当已知合法 Azure 区域（如 `swedencentral`）时直连 `<region>.stt.speech.microsoft.com/speech/universal/v2`，
    /// 避免自定义域名的 301 重定向在某些 DNS/代理环境下被 `URLSessionWebSocketTask` 报无法解析主机。
    public static func speechUniversalWSURL(endpoint: String, location: String = "", locale: String = "zh-CN") -> URL? {
        let loc = location.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let validRegion = !loc.isEmpty && loc.allSatisfy { $0.isASCII && ($0.isLetter || $0.isNumber) }
        if validRegion {
            var comps = URLComponents()
            comps.scheme = "wss"
            comps.host = "\(loc).stt.speech.microsoft.com"
            comps.path = "/speech/universal/v2"
            comps.queryItems = [URLQueryItem(name: "language", value: locale)]
            if let u = comps.url { return u }
        }
        let base = resourceBase(endpoint)
        guard !base.isEmpty, var comps = URLComponents(string: base) else { return nil }
        comps.scheme = "wss"
        comps.path = "/stt/speech/universal/v2"
        comps.queryItems = [URLQueryItem(name: "language", value: locale)]
        return comps.url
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
        var rbacWarnings: [String] = []

        await withTaskGroup(of: (String, [AzureDeployment], String?).self) { group in
            for acc in deployable {
                group.addTask {
                    do {
                        let deps = try await listDeployments(subscriptionId: subscriptionId, account: acc,
                                                             armToken: armToken, fetcher: fetcher)
                        return (acc.id, deps, nil)
                    } catch {
                        let msg = error.localizedDescription
                        discoveryLogger.notice("deployments skipped for \(acc.name, privacy: .public): \(msg, privacy: .public)")
                        if msg.contains("HTTP 403") {
                            return (acc.id, [], "资源 \(acc.name) 缺少部署读取权限（HTTP 403），请在 Azure 门户授予当前账号 Cognitive Services User / Reader 角色")
                        }
                        return (acc.id, [], nil)
                    }
                }
            }
            for await (id, deps, warning) in group {
                deploymentsByAccount[id] = deps
                if let warning { rbacWarnings.append(warning) }
            }
        }
        rbacWarnings.sort()
        return classifyAzure(accounts: accounts, deploymentsByAccount: deploymentsByAccount, rbacWarnings: rbacWarnings)
    }

    /// 提取 ARM 分页响应中的 `nextLink`（仅允许继续请求同一 ARM 管理主机，防止把令牌发往外部域名）。
    private static func nextLinkURL(from data: Data) -> URL? {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let raw = obj["nextLink"] as? String, !raw.isEmpty,
              let url = URL(string: raw),
              url.scheme?.lowercased() == "https",
              url.host?.lowercased() == "management.azure.com" else {
            return nil
        }
        return url
    }

    public static func listAccounts(subscriptionId: String, armToken: String,
                                    fetcher: HTTPFetcher = defaultFetcher) async throws -> [AzureCognitiveAccount] {
        guard let encodedSub = subscriptionId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              var nextURL = URL(string: "\(armBaseURL)/subscriptions/\(encodedSub)/providers/Microsoft.CognitiveServices/accounts?api-version=\(armAPIVersion)") else {
            throw CaptionError.connect("订阅 ID 无效")
        }
        var all: [AzureCognitiveAccount] = []
        var visited = Set<String>()
        for _ in 0 ..< 50 {
            guard visited.insert(nextURL.absoluteString).inserted else { break }
            var req = URLRequest(url: nextURL)
            req.httpMethod = "GET"
            req.timeoutInterval = 20
            req.setValue("Bearer \(armToken)", forHTTPHeaderField: "Authorization")
            let (data, code) = try await fetcher(req)
            if code == 403 {
                throw CaptionError.connect("无权限列出该订阅的 Cognitive Services 资源（HTTP 403），请确认当前 Entra ID 账号具备订阅或资源组的 Reader 权限")
            }
            guard code == 200 else {
                throw CaptionError.connect("查询 Cognitive Services 资源失败（HTTP \(code)）")
            }
            all.append(contentsOf: parseAccounts(data))
            guard let more = nextLinkURL(from: data) else { break }
            nextURL = more
        }
        return all
    }

    public static func listDeployments(subscriptionId: String, account: AzureCognitiveAccount, armToken: String,
                                       fetcher: HTTPFetcher = defaultFetcher) async throws -> [AzureDeployment] {
        guard let sub = subscriptionId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let rg = account.resourceGroup.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let name = account.name.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              var nextURL = URL(string: "\(armBaseURL)/subscriptions/\(sub)/resourceGroups/\(rg)/providers/Microsoft.CognitiveServices/accounts/\(name)/deployments?api-version=\(armAPIVersion)") else {
            return []
        }
        var all: [AzureDeployment] = []
        var visited = Set<String>()
        for _ in 0 ..< 50 {
            guard visited.insert(nextURL.absoluteString).inserted else { break }
            var req = URLRequest(url: nextURL)
            req.httpMethod = "GET"
            req.timeoutInterval = 20
            req.setValue("Bearer \(armToken)", forHTTPHeaderField: "Authorization")
            let (data, code) = try await fetcher(req)
            guard code == 200 else {
                if code == 400 || code == 404 { return all }
                throw CaptionError.connect("查询部署失败（HTTP \(code)）")
            }
            all.append(contentsOf: parseDeployments(data))
            guard let more = nextLinkURL(from: data) else { break }
            nextURL = more
        }
        return all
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
            let skuName = (item["sku"] as? [String: Any])?["name"] as? String ?? ""
            let props = item["properties"] as? [String: Any] ?? [:]
            let endpoint = props["endpoint"] as? String ?? ""
            let customSub = props["customSubDomainName"] as? String ?? ""
            let endpoints = props["endpoints"] as? [String: String] ?? [:]
            let pubNet = props["publicNetworkAccess"] as? String ?? "Enabled"
            let disableLocal = props["disableLocalAuth"] as? Bool
            return AzureCognitiveAccount(id: id, name: name, kind: kind, location: location,
                                         endpoint: endpoint, customSubDomainName: customSub, endpoints: endpoints,
                                         publicNetworkAccess: pubNet, disableLocalAuth: disableLocal, skuName: skuName)
        }
    }

    /// 解析 ARM `/deployments` 列表（保留非 Succeeded 部署，以便在分类阶段透明报告为 `notReady`）。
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
            var caps: [String: String] = [:]
            if let rawCaps = props["capabilities"] as? [String: Any] {
                for (k, v) in rawCaps {
                    caps[k] = "\(v)"
                }
            }
            return AzureDeployment(name: name, modelName: modelName, modelFormat: format, modelVersion: version,
                                   provisioningState: state, skuName: skuName, skuCapacity: skuCap, capabilities: caps)
        }
    }

    // MARK: 4-Bucket Classification (Azure & Gateway)

    /// 把 Azure 订阅中发现的 Cognitive Services 资源和模型部署按 4 层规则归类到 4 个能力桶。
    public static func classifyAzure(accounts: [AzureCognitiveAccount],
                                     deploymentsByAccount: [String: [AzureDeployment]],
                                     rbacWarnings: [String] = []) -> DiscoveryCatalog {
        var speech: [DiscoveredOption] = []
        var fast: [DiscoveredOption] = []
        var text: [DiscoveredOption] = []
        var vision: [DiscoveredOption] = []
        var filtered: [FilteredDeployment] = []
        var skipped: [SkippedAccount] = []
        var translatorCandidates: [(endpoint: String, priority: Int)] = []
        var totalDeployments = 0

        for acc in accounts {
            if !acc.hasCustomSubdomain {
                if acc.isRelevantKind {
                    skipped.append(SkippedAccount(
                        name: acc.name,
                        kind: acc.kind,
                        location: acc.location,
                        reason: "未开启自定义域名（Entra ID 令牌要求 customSubDomainName）"
                    ))
                }
                continue
            }

            let ep = acc.canonicalEndpoint
            guard !ep.isEmpty else { continue }
            let regionTag = acc.location.isEmpty ? acc.name : "\(acc.name) · \(acc.location)"
            let privatePenalty = acc.isPrivateOnly ? 100 : 0
            let privateTags = acc.isPrivateOnly ? ["仅内网"] : []

            // 0) 隐式自动识别 Azure Translator 快译端点
            if acc.supportsTextTranslation {
                let prio = (acc.kind.lowercased() == "texttranslation" ? 10 : 20) + privatePenalty
                translatorCandidates.append((ep, prio))
            }

            // 1a) 资源原生 MAI-Transcribe-2-Streaming（AI Foundry 含 Azure MAI Realtime API v1.0，Entra ID 免部署直连）
            // 若该资源下已显式部署 MAI-Transcribe-*-Streaming，则以真实部署为准，避免同资源出现两条重复选项。
            let accountDeps = deploymentsByAccount[acc.id] ?? []
            let hasDeployedMAIStreaming = accountDeps.contains { dep in
                guard dep.isReady, !dep.skuName.lowercased().contains("batch") else { return false }
                let low = "\(dep.modelName) \(dep.name)".lowercased()
                return isMAIStreaming(low) || (dep.capFlag("realtimeTranscription") == true && low.contains("mai"))
            }
            if acc.supportsMAIRealtime && !hasDeployedMAIStreaming {
                let privateNote = acc.isPrivateOnly ? " · 仅内网" : ""
                let tags = ["免部署", "低延迟", "中间临时字幕"] + privateTags
                speech.append(DiscoveredOption(
                    bucket: .speechStreaming,
                    displayName: "MAI-Transcribe-2-Streaming（\(regionTag)\(privateNote)）",
                    detail: ([acc.kind, "MAI Realtime WebSocket", "免部署 · 低延迟"] + privateTags).joined(separator: " · "),
                    endpoint: ep,
                    model: "mai-transcribe-2-streaming",
                    modelName: "mai-transcribe-2-streaming",
                    wireFormat: .maiRealtime,
                    accountName: acc.name,
                    accountKind: acc.kind,
                    location: acc.location,
                    priority: 12 + privatePenalty,
                    group: "MAI 流式转写（免部署）",
                    skuName: acc.skuName,
                    tags: tags,
                    supportsDiarization: false,
                    privateOnly: acc.isPrivateOnly
                ))
            }

            // 1b) 资源原生 Speech Universal v2（严格依据 endpoints 能力）
            if acc.supportsSpeechUniversalV2 {
                let privateNote = acc.isPrivateOnly ? " · 仅内网" : ""
                let tags = ["免部署", "实时说话人分离", "热词表"] + privateTags
                speech.append(DiscoveredOption(
                    bucket: .speechStreaming,
                    displayName: "Azure Speech 实时转写（\(regionTag)\(privateNote)）",
                    detail: ([acc.kind, "Universal v2 WebSocket", "免部署 · 说话人分离"] + privateTags).joined(separator: " · "),
                    endpoint: ep,
                    model: "azure-speech-v2",
                    modelName: "azure-speech-v2",
                    wireFormat: .speechUniversalV2,
                    accountName: acc.name,
                    accountKind: acc.kind,
                    location: acc.location,
                    priority: (acc.kind.lowercased() == "speechservices" ? 28 : 30) + privatePenalty,
                    group: "Azure Speech 原生服务（免部署）",
                    skuName: acc.skuName,
                    tags: tags,
                    supportsDiarization: true,
                    privateOnly: acc.isPrivateOnly
                ))
            }

            // 2) 资源原生 Fast Transcription（区分 2025-10-15 增强模式 vs 2024-11-15 标准模式）
            switch acc.fastTranscriptionTier {
            case .enhanced2025:
                let tags = ["推荐", "说话人分离", "自动语言", "clean 模式"] + privateTags
                fast.append(DiscoveredOption(
                    bucket: .fastTranscription,
                    displayName: "Azure Speech 快速转录 · MAI-Transcribe-2.5（\(regionTag)）",
                    detail: ([acc.kind, "增强模式 2025-10-15", "说话人分离 · 自动语言"] + privateTags).joined(separator: " · "),
                    endpoint: ep,
                    model: PostTranscript.azureModel,
                    modelName: PostTranscript.azureModel,
                    wireFormat: .fastTranscription,
                    accountName: acc.name,
                    accountKind: acc.kind,
                    location: acc.location,
                    priority: (acc.kind.lowercased() == "aiservices" ? 10 : 12) + privatePenalty,
                    group: "增强快速转录（含说话人分离）",
                    skuName: acc.skuName,
                    tags: tags,
                    supportsDiarization: true,
                    privateOnly: acc.isPrivateOnly
                ))
            case .standard2024:
                let tags = ["说话人分离", "标准模式 2024-11-15"] + privateTags
                fast.append(DiscoveredOption(
                    bucket: .fastTranscription,
                    displayName: "Azure Speech 快速转录 · 标准模式（\(regionTag)）",
                    detail: ([acc.kind, "标准快速转录 2024-11-15", "说话人分离"] + privateTags).joined(separator: " · "),
                    endpoint: ep,
                    model: "azure-speech-fast",
                    modelName: "azure-speech-fast",
                    wireFormat: .fastTranscriptionStandard,
                    accountName: acc.name,
                    accountKind: acc.kind,
                    location: acc.location,
                    priority: (acc.kind.lowercased() == "speechservices" ? 16 : 18) + privatePenalty,
                    group: "标准快速转录（含说话人分离）",
                    skuName: acc.skuName,
                    tags: tags,
                    supportsDiarization: true,
                    privateOnly: acc.isPrivateOnly
                ))
            case .none:
                break
            }

            // 3) 资源下的模型部署（4 级筛选流水线）
            let deps = deploymentsByAccount[acc.id] ?? []
            totalDeployments += deps.count
            for dep in deps {
                switch classifyDeployment(dep) {
                case .filtered(let reason, let detail):
                    filtered.append(FilteredDeployment(
                        deploymentName: dep.name,
                        modelName: dep.modelName,
                        modelFormat: dep.modelFormat,
                        skuName: dep.skuName,
                        accountName: acc.name,
                        location: acc.location,
                        reason: reason,
                        reasonDetail: detail
                    ))
                case .matched(let classes):
                    for c in classes {
                        let baseName: String
                        if dep.name.lowercased() == dep.modelName.lowercased() {
                            baseName = dep.name
                        } else {
                            baseName = "\(dep.name) [\(dep.modelName)]"
                        }
                        let skuSuffix = dep.skuName.isEmpty ? "" : " · \(dep.skuName)"
                        let diarizeNote = c.supportsDiarization == false ? " · 无说话人分离" : ""
                        let privateNote = acc.isPrivateOnly ? " · 仅内网" : ""
                        let label = "\(baseName)\(diarizeNote)（\(regionTag)\(skuSuffix)\(privateNote)）"

                        let wireNote = wireDescription(c.wireFormat)
                        let tags = c.tags + (dep.skuName.isEmpty ? [] : [dep.skuName]) + privateTags
                        let detailParts = [acc.kind, dep.modelFormat, dep.skuName, wireNote] + c.tags + privateTags
                        let opt = DiscoveredOption(
                            bucket: c.bucket,
                            displayName: label,
                            detail: detailParts.filter { !$0.isEmpty }.joined(separator: " · "),
                            endpoint: ep,
                            model: dep.name,
                            modelName: dep.modelName,
                            wireFormat: c.wireFormat,
                            accountName: acc.name,
                            accountKind: acc.kind,
                            location: acc.location,
                            priority: c.priority + privatePenalty,
                            group: c.group,
                            skuName: dep.skuName,
                            tags: tags,
                            supportsDiarization: c.supportsDiarization,
                            privateOnly: acc.isPrivateOnly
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
        }

        let translatorEp = translatorCandidates
            .sorted { $0.priority != $1.priority ? $0.priority < $1.priority : $0.endpoint < $1.endpoint }
            .first?.endpoint ?? ""

        filtered.sort {
            if $0.reason != $1.reason {
                return (FilterReason.allCases.firstIndex(of: $0.reason) ?? 99) < (FilterReason.allCases.firstIndex(of: $1.reason) ?? 99)
            }
            return $0.deploymentName.localizedCaseInsensitiveCompare($1.deploymentName) == .orderedAscending
        }

        return DiscoveryCatalog(
            speechStreaming: sortAndDedupe(speech),
            fastTranscription: sortAndDedupe(fast),
            aiText: sortAndDedupe(text),
            aiVision: sortAndDedupe(vision),
            accountCount: accounts.count,
            deploymentCount: totalDeployments,
            translatorEndpoint: translatorEp,
            filteredDeployments: filtered,
            skippedAccounts: skipped,
            rbacWarnings: rbacWarnings
        )
    }

    /// 把 OpenAI 兼容网关 `/v1/models` 返回的模型列表归类到 4 个能力桶。
    public static func classifyGateway(endpoint: String, models: [String]) -> DiscoveryCatalog {
        let base = Connection.normalize(endpoint)
        var speech: [DiscoveredOption] = []
        var fast: [DiscoveredOption] = []
        var text: [DiscoveredOption] = []
        var vision: [DiscoveredOption] = []
        var filtered: [FilteredDeployment] = []

        for id in models {
            let trimmed = id.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty else { continue }
            let dep = AzureDeployment(name: trimmed, modelName: trimmed)
            switch classifyDeployment(dep) {
            case .filtered(let reason, let detail):
                filtered.append(FilteredDeployment(deploymentName: trimmed, modelName: trimmed, reason: reason, reasonDetail: detail))
            case .matched(let classes):
                for c in classes {
                    let diarizeNote = c.supportsDiarization == false ? "（无说话人分离）" : ""
                    let opt = DiscoveredOption(
                        bucket: c.bucket,
                        displayName: trimmed + diarizeNote,
                        detail: (["网关", wireDescription(c.wireFormat)] + c.tags).joined(separator: " · "),
                        endpoint: base,
                        model: trimmed,
                        modelName: trimmed,
                        wireFormat: c.wireFormat,
                        priority: c.priority,
                        group: c.group,
                        tags: c.tags,
                        supportsDiarization: c.supportsDiarization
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
            accountCount: base.isEmpty ? 0 : 1,
            deploymentCount: models.count,
            filteredDeployments: filtered
        )
    }

    /// 把本机离线模型服务（ASR：whisper.cpp / faster-whisper / mlx-audio / Qwen-ASR / SenseVoice；
    /// LLM/VLM：Ollama / LM Studio / mlx-lm / Qwen3 / Qwen2.5-VL）归类到同一套 4 能力桶。
    public static func classifyLocal(asrEndpoint: String,
                                     asrModels: [String],
                                     llmEndpoint: String,
                                     llmModels: [String],
                                     customASRModel: String = "") -> DiscoveryCatalog {
        let asrBase = Connection.normalize(asrEndpoint)
        let llmBase = Connection.normalize(llmEndpoint)

        // 1) 本机实时字幕：Apple 本机离线语音（$0，零联网）
        let speech: [DiscoveredOption] = [
            DiscoveredOption(
                bucket: .speechStreaming,
                displayName: "Apple 本机离线语音识别（实时字幕）",
                detail: "macOS On-Device Speech · 完全离线 · 成本 $0",
                endpoint: "local://apple-speech",
                model: "apple-speech-local",
                modelName: "apple-speech-local",
                wireFormat: .localSpeech,
                accountName: "This Mac",
                accountKind: "LocalSpeech",
                location: "local",
                priority: 10,
                group: "本机离线语音（无需云端）",
                tags: ["本机离线", "成本 $0"],
                supportsDiarization: false
            )
        ]

        var fast: [DiscoveredOption] = []
        var text: [DiscoveredOption] = []
        var vision: [DiscoveredOption] = []
        var filtered: [FilteredDeployment] = []

        // 2) 本机语音转写模型（ASR）
        var asrList = asrModels.map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
        let customTrim = customASRModel.trimmingCharacters(in: .whitespacesAndNewlines)
        if !customTrim.isEmpty && !asrList.contains(where: { $0.caseInsensitiveCompare(customTrim) == .orderedSame }) {
            asrList.insert(customTrim, at: 0)
        }
        if !asrBase.isEmpty {
            for id in asrList {
                let low = id.lowercased()
                let isKnownASR = isFastTranscriptionModel(low) || id == customTrim || low == "whisper-1"
                guard isKnownASR else { continue }
                let prio: Int = {
                    if low.contains("qwen") && (low.contains("asr") || low.contains("audio")) { return 10 }
                    if low.contains("sensevoice") || low.contains("paraformer") || low.contains("funasr") { return 12 }
                    if low.contains("large-v3-turbo") || low.contains("turbo") { return 14 }
                    if low.contains("large-v3") || low.contains("whisper") { return 16 }
                    return 22
                }()
                let familyNote: String = {
                    if low.contains("qwen") { return "Qwen 本机语音转写" }
                    if low.contains("sensevoice") || low.contains("paraformer") || low.contains("funasr") { return "SenseVoice / FunASR 本机转写" }
                    return "Whisper 本机语音转写"
                }()
                fast.append(DiscoveredOption(
                    bucket: .fastTranscription,
                    displayName: "\(id)（本机离线）",
                    detail: "\(familyNote) · /v1/audio/transcriptions · 双轨自动标「我」 · 成本 $0",
                    endpoint: asrBase,
                    model: id,
                    modelName: id,
                    wireFormat: .openaiAudio,
                    accountName: URL(string: asrBase)?.host ?? "localhost",
                    accountKind: "LocalASR",
                    location: "local",
                    priority: prio,
                    group: "本机语音转写（Whisper / Qwen / SenseVoice）",
                    tags: ["本机离线", "双轨标「我」", "成本 $0"],
                    supportsDiarization: false
                ))
            }
        }

        // 3) 本机大模型（LLM & VLM，例如 Ollama / LM Studio / mlx-lm）
        if !llmBase.isEmpty {
            for rawId in llmModels {
                let id = rawId.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !id.isEmpty else { continue }
                let low = id.lowercased()
                if isFastTranscriptionModel(low) {
                    // 统一端口（如 mlx-audio / speaches）同时暴露 ASR 模型时，也收入快转桶
                    fast.append(DiscoveredOption(
                        bucket: .fastTranscription,
                        displayName: "\(id)（本机离线）",
                        detail: "本机语音转写 · /v1/audio/transcriptions · 成本 $0",
                        endpoint: llmBase,
                        model: id,
                        modelName: id,
                        wireFormat: .openaiAudio,
                        accountName: URL(string: llmBase)?.host ?? "localhost",
                        accountKind: "LocalASR",
                        location: "local",
                        priority: 15,
                        group: "本机语音转写（Whisper / Qwen / SenseVoice）",
                        tags: ["本机离线", "成本 $0"],
                        supportsDiarization: false
                    ))
                    continue
                }
                if let taskReason = excludedTaskReason(modelLow: low, combined: low) {
                    filtered.append(FilteredDeployment(deploymentName: id, modelName: id, reason: .excludedTask, reasonDetail: taskReason))
                    continue
                }
                let textPrio: Int = {
                    if low.contains("qwen3") { return 10 }
                    if low.contains("qwen2.5") || low.contains("qwen") { return 12 }
                    if low.contains("deepseek") { return 15 }
                    if low.contains("llama") || low.contains("gemma") || low.contains("mistral") { return 18 }
                    return 25
                }()
                text.append(DiscoveredOption(
                    bucket: .aiText,
                    displayName: "\(id)（本机）",
                    detail: "本机大模型 · /v1/chat/completions · 完全离线 · 成本 $0",
                    endpoint: llmBase,
                    model: id,
                    modelName: id,
                    wireFormat: .openai,
                    accountName: URL(string: llmBase)?.host ?? "localhost",
                    accountKind: "LocalLLM",
                    location: "local",
                    priority: textPrio,
                    group: "本机大模型（Qwen / DeepSeek / Llama）",
                    tags: ["本机离线", "成本 $0"],
                    supportsDiarization: nil
                ))
                if isVisionCapable(low, combined: low, format: "") {
                    let vPrio = low.contains("qwen") ? 10 : 18
                    vision.append(DiscoveredOption(
                        bucket: .aiVision,
                        displayName: "\(id)（本机视觉）",
                        detail: "本机多模态视觉 · /v1/chat/completions · 看屏幕离线解读 · 成本 $0",
                        endpoint: llmBase,
                        model: id,
                        modelName: id,
                        wireFormat: .openai,
                        accountName: URL(string: llmBase)?.host ?? "localhost",
                        accountKind: "LocalVision",
                        location: "local",
                        priority: vPrio,
                        group: "本机视觉模型（Qwen-VL / LLaVA / Gemma3）",
                        tags: ["本机离线", "多模态视觉", "成本 $0"],
                        supportsDiarization: nil
                    ))
                }
            }
        }

        let accounts = (asrBase.isEmpty ? 0 : 1) + (llmBase.isEmpty || llmBase == asrBase ? 0 : 1)
        return DiscoveryCatalog(
            speechStreaming: sortAndDedupe(speech),
            fastTranscription: sortAndDedupe(fast),
            aiText: sortAndDedupe(text),
            aiVision: sortAndDedupe(vision),
            accountCount: accounts,
            deploymentCount: asrList.count + llmModels.count,
            filteredDeployments: filtered
        )
    }

    // MARK: 4-Gate Deployment Classification Pipeline

    private struct ModelMatch {
        let bucket: CapabilityBucket
        let wireFormat: WireFormat
        let priority: Int
        let group: String
        let tags: [String]
        let supportsDiarization: Bool?
    }

    private enum ClassificationOutcome {
        case matched([ModelMatch])
        case filtered(FilterReason, String)
    }

    private static func classifyDeployment(_ dep: AzureDeployment) -> ClassificationOutcome {
        let modelLow = dep.modelName.lowercased()
        let combined = "\(dep.modelName) \(dep.name)".lowercased()
        let fmt = dep.modelFormat.lowercased()

        // Gate 1: 生命周期 & 异步批处理 SKU 硬过滤
        if !dep.isReady {
            return .filtered(.notReady, "部署状态为 \(dep.provisioningState)")
        }
        if dep.skuName.lowercased().contains("batch") {
            return .filtered(.batchSku, "SKU \(dep.skuName) 仅支持异步批处理，不可用于实时交互")
        }

        // Gate 2: 任务类型硬黑名单（先于 ARM capabilities 评估，拦截脏元数据如 Cohere-rerank 标 chatCompletion=true）
        if let taskReason = excludedTaskReason(modelLow: modelLow, combined: combined) {
            return .filtered(.excludedTask, taskReason)
        }

        // Gate 3: 语音与转写部署（严格区分纯流式转写 vs 批量转写 vs 对话型 Realtime）
        let isRealtimeTranscriptionCap = dep.capFlag("realtimeTranscription") == true
        if isMAIStreaming(combined) || (isRealtimeTranscriptionCap && combined.contains("mai")) {
            let prio = combined.contains("2.5") || combined.contains("2-5") ? 5 : 8
            return .matched([ModelMatch(
                bucket: .speechStreaming,
                wireFormat: .maiRealtime,
                priority: prio,
                group: "MAI 流式转写（已部署 · 推荐）",
                tags: ["已部署", "低延迟", "中间临时字幕", "自动语言"],
                supportsDiarization: false
            )])
        }
        if isPureOpenAIRealtimeSTT(combined) || isRealtimeTranscriptionCap {
            let prio = combined.contains("whisper") ? 18 : 22
            return .matched([ModelMatch(
                bucket: .speechStreaming,
                wireFormat: .openaiRealtime,
                priority: prio,
                group: "OpenAI 流式转写（已部署）",
                tags: ["低延迟", "支持热词 Prompt"],
                supportsDiarization: false
            )])
        }

        // 先判定批量音频转写（如 gpt-4o-transcribe / gpt-transcribe 在 ARM 上同时标了 audioTranscriptions=true 与 realtime=true，
        // 不能误当作对话型 Realtime 丢弃）。
        if dep.capFlag("audioTranscriptions") == true || isFastTranscriptionModel(combined) {
            let isMAI = combined.contains("mai-transcribe") || combined.contains("mai_transcribe")
            let hasDiarize = isMAI || combined.contains("diarize")
            let prio: Int
            let group: String
            let tags: [String]
            if combined.contains("mai-transcribe-2.5") || combined.contains("mai-transcribe-2-5") {
                prio = 8; group = "增强快速转录（含说话人分离）"; tags = ["推荐", "说话人分离", "自动语言"]
            } else if isMAI {
                prio = 14; group = "增强快速转录（含说话人分离）"; tags = ["说话人分离"]
            } else if combined.contains("diarize") {
                prio = 18; group = "音频模型部署（含说话人分离）"; tags = ["说话人分离", "diarized_json"]
            } else if combined.contains("transcribe") {
                prio = 26; group = "音频模型部署（无说话人分离）"; tags = ["无说话人分离", "仅文本"]
            } else {
                prio = 30; group = "音频模型部署（无说话人分离）"; tags = ["无说话人分离", "仅文本+时间戳"]
            }
            return .matched([ModelMatch(
                bucket: .fastTranscription,
                wireFormat: isMAI ? .fastTranscription : .openaiAudio,
                priority: prio,
                group: group,
                tags: tags,
                supportsDiarization: hasDiarize
            )])
        }

        if dep.capFlag("realtime") == true
            || dep.capFlag("realtimeLive") == true
            || dep.capFlag("realtimeTranslation") == true
            || combined.contains("realtime") {
            return .filtered(.conversationalRealtime, "全双工语音对话 / 实时同传模型（非纯字幕转写）")
        }

        // Gate 4: ARM capabilities 权威闸门 + 协议与多模态判定
        if dep.capFlag("embeddings") == true {
            return .filtered(.excludedTask, "向量嵌入模型")
        }
        if (dep.capFlag("imageGenerations") == true || dep.capFlag("imageEdits") == true)
            && dep.capFlag("chatCompletion") != true {
            return .filtered(.excludedTask, "图像生成 / 编辑模型")
        }
        if dep.capFlag("chatCompletion") == false {
            let detail = dep.capFlag("responses") == true
                ? "仅支持 Responses API（不支持 Chat Completions）"
                : "ARM capabilities 标记 chatCompletion=false"
            return .filtered(.nonChatCapability, detail)
        }

        let chatEligible = dep.capFlag("chatCompletion") == true || isChatOrReasoningModel(combined, format: fmt)
        guard chatEligible else {
            return .filtered(.unsupportedModel, "非聊天 / 推理交互模型")
        }

        let wire: WireFormat = (fmt.contains("anthropic") || modelLow.contains("claude") || dep.name.lowercased().contains("claude"))
            ? .anthropic : .openai
        let group = wire == .anthropic ? "Anthropic（Claude）"
            : (modelLow.contains("mai-") || combined.contains("mai-thinking") ? "Microsoft MAI" : "OpenAI / AI Foundry")
        let textTags = wire == .anthropic ? ["Anthropic Messages"]
            : (modelLow.contains("mai-") ? ["MAI 推理", "Chat Completions"] : ["Chat Completions"])
        var matches = [ModelMatch(
            bucket: .aiText,
            wireFormat: wire,
            priority: textPriority(combined, wire: wire),
            group: group,
            tags: textTags,
            supportsDiarization: nil
        )]

        let visionCap = dep.capFlag("vision") == true || dep.capFlag("multimodal") == true
        let visionAllowed = visionCap || isVisionCapable(modelLow, combined: combined, format: fmt)
        if visionAllowed {
            matches.append(ModelMatch(
                bucket: .aiVision,
                wireFormat: wire,
                priority: visionPriority(combined, wire: wire),
                group: group,
                tags: ["多模态视觉"] + textTags,
                supportsDiarization: nil
            ))
        }
        return .matched(matches)
    }

    private static func excludedTaskReason(modelLow: String, combined: String) -> String? {
        let categories: [(tokens: [String], reason: String)] = [
            (["embedding", "embed-", "text-embedding", "ada-002", "bge-"], "向量嵌入模型"),
            (["rerank"], "重排（Rerank）模型"),
            (["dall-e", "dalle", "gpt-image", "mai-image", "flux", "stable-diffusion", "sdxl", "imagen"], "图像生成 / 编辑模型"),
            (["sora", "veo"], "视频生成模型"),
            (["-ocr", "ocr-", "document-ai", "document-intelligence", "-parse-", "computer-vision"], "OCR / 文档解析模型"),
            (["decision", "moderation", "content-safety"], "决策 / 内容安全审核模型"),
            (["tts", "text-to-speech", "audio-preview", "gpt-4o-audio"], "语音合成（TTS）/ 纯音频输出模型"),
            (["text-davinci", "davinci", "curie", "babbage"], "旧版补全（Legacy Completion）模型"),
        ]
        for cat in categories {
            if cat.tokens.contains(where: { modelLow.contains($0) || combined.contains($0) }) {
                return cat.reason
            }
        }
        return nil
    }

    private static func isMAIStreaming(_ n: String) -> Bool {
        (n.contains("mai-transcribe") || n.contains("mai_transcribe")) && n.contains("stream")
    }

    /// 仅匹配纯字幕转写型 OpenAI Realtime 模型（排除全双工对话模型 gpt-realtime / gpt-realtime-mini / gpt-4o-realtime）。
    private static func isPureOpenAIRealtimeSTT(_ n: String) -> Bool {
        if n.contains("gpt-live-transcribe") { return true }
        if n.contains("realtime") && (n.contains("whisper") || n.contains("transcribe")) { return true }
        return false
    }

    private static func isFastTranscriptionModel(_ n: String) -> Bool {
        if n.contains("stream") || n.contains("realtime") || n.contains("live-transcribe") { return false }
        if n.contains("mai-transcribe") || n.contains("mai_transcribe") { return true }
        if n.contains("transcribe") { return true }
        if n.contains("whisper") { return true }
        if n.contains("sensevoice") || n.contains("paraformer") || n.contains("funasr") { return true }
        if n.contains("qwen") && (n.contains("asr") || n.contains("audio")) { return true }
        if n.contains("voxtral") || n.contains("parakeet") || n.contains("moonshine") { return true }
        return false
    }

    private static func isChatOrReasoningModel(_ n: String, format fmt: String) -> Bool {
        let prefixes = [
            "claude", "gpt-4", "gpt-5", "gpt-6", "gpt-3.5", "gpt-35", "gpt-oss",
            "o1", "o3", "o4",
            "deepseek", "kimi", "mistral", "ministral", "codestral", "pixtral",
            "phi-", "phi3", "phi4", "llama", "grok", "mai-thinking", "mai-ds", "mai-1", "mai-2",
            "gemini", "gemma", "qwen", "glm-", "command-", "jamba", "cohere", "moonshot",
            "yi-", "internlm", "minicpm", "smollm",
        ]
        if prefixes.contains(where: { n.contains($0) }) { return true }
        let knownFormats = ["anthropic", "openai", "deepseek", "mistral", "meta", "xai", "moonshot", "cohere", "google", "fireworks"]
        return knownFormats.contains { fmt.contains($0) }
    }

    private static func isVisionCapable(_ modelLow: String, combined n: String, format fmt: String) -> Bool {
        // 明确排除纯代码模型
        if modelLow.contains("codex") || n.contains("codex") { return false }
        // 所有现代 Claude 模型支持视觉
        if modelLow.contains("claude") || n.contains("claude") || fmt.contains("anthropic") { return true }
        // GPT-4o / 4.1 / 4-turbo / 4-vision / 5 / 6
        if modelLow.contains("gpt-4o") || modelLow.contains("gpt-4.1") || modelLow.contains("gpt-4-1")
            || modelLow.contains("gpt-4-turbo") || modelLow.contains("gpt-4-vision")
            || modelLow.contains("gpt-5") || modelLow.contains("gpt-6") {
            return true
        }
        // o3（非 o3-mini）/ o4-mini
        if (modelLow.contains("o3") && !modelLow.contains("o3-mini")) || modelLow.contains("o4-mini") { return true }
        // Gemini 全系列
        if modelLow.contains("gemini") { return true }
        // Llama 4 Maverick / Scout、Llama 3.2 Vision
        if modelLow.contains("llama-4-maverick") || modelLow.contains("llama-4-scout")
            || (modelLow.contains("llama") && modelLow.contains("vision")) { return true }
        // Phi-4-multimodal / Phi-3.5-vision
        if modelLow.contains("phi-4-multimodal") || (modelLow.contains("phi") && (modelLow.contains("vision") || modelLow.contains("multimodal"))) { return true }
        // Pixtral / Qwen-VL (含 Ollama qwen2.5vl 无连字符写法) / Grok-2-vision / Grok-4 / Kimi-VL / 本机多模态 LLaVA / MiniCPM-V / InternVL / Gemma3 / Moondream
        if modelLow.contains("pixtral") || modelLow.contains("-vl") || (modelLow.contains("qwen") && modelLow.contains("vl"))
            || modelLow.contains("grok-2-vision") || modelLow.contains("grok-4")
            || modelLow.contains("llava") || modelLow.contains("minicpm-v") || modelLow.contains("internvl")
            || modelLow.contains("gemma3") || modelLow.contains("gemma-3") || modelLow.contains("moondream") { return true }
        return false
    }

    private static func textPriority(_ n: String, wire: WireFormat) -> Int {
        if n.contains("claude-sonnet") { return 10 }
        if n.contains("claude-opus") { return 12 }
        if n.contains("gpt-6") { return 14 }
        if n.contains("gpt-5.4") || n.contains("gpt-5-4") || n.contains("gpt-5.5") { return 15 }
        if n.contains("gpt-5") { return 18 }
        if n.contains("gpt-4.1") || n.contains("gpt-4-1") || n.contains("gpt-4o") { return 20 }
        if n.contains("claude-haiku") { return 22 }
        if n.contains("mai-thinking") || n.contains("mai-ds") { return 23 }
        if wire == .anthropic { return 24 }
        if n.contains("deepseek") || n.contains("kimi") || n.contains("gemini") || n.contains("grok") { return 28 }
        return 35
    }

    private static func visionPriority(_ n: String, wire: WireFormat) -> Int {
        if n.contains("claude-sonnet") { return 10 }
        if n.contains("gpt-6") { return 13 }
        if n.contains("gpt-5.4") || n.contains("gpt-5-4") || n.contains("gpt-5.5") { return 14 }
        if n.contains("gpt-4.1") || n.contains("gpt-4-1") || n.contains("gpt-4o") { return 18 }
        if n.contains("claude-opus") { return 20 }
        if n.contains("gpt-5") { return 22 }
        if n.contains("claude-haiku") { return 24 }
        if n.contains("gemini") || n.contains("grok-4") { return 26 }
        return 32
    }

    private static func wireDescription(_ w: WireFormat) -> String {
        switch w {
        case .anthropic: "Anthropic Messages (/anthropic/v1/messages)"
        case .openai: "OpenAI Chat (/openai/v1/chat/completions)"
        case .speechUniversalV2: "Speech Universal v2"
        case .maiRealtime: "MAI Realtime WebSocket"
        case .openaiRealtime: "OpenAI Realtime WebSocket"
        case .fastTranscription: "Fast Transcription 2025-10-15 (MAI-Transcribe-2.5)"
        case .fastTranscriptionStandard: "Fast Transcription 2024-11-15 (标准)"
        case .openaiAudio: "Audio Transcriptions"
        case .localSpeech: "Apple 本机离线语音（$0）"
        }
    }

    private static func sortAndDedupe(_ items: [DiscoveredOption]) -> [DiscoveredOption] {
        var seen = Set<String>()
        let unique = items.filter { seen.insert($0.id).inserted }
        return unique.sorted {
            // 始终把公网可达资源排在仅内网（privateOnly）资源之前，避免自动选到公网不可达节点
            if $0.privateOnly != $1.privateOnly { return !$0.privateOnly }
            if $0.priority != $1.priority { return $0.priority < $1.priority }
            return $0.displayName.localizedCaseInsensitiveCompare($1.displayName) == .orderedAscending
        }
    }

    // MARK: Live Per-Bucket Connectivity Verification

    /// 单个能力桶（或 Translator）的真实端到端连通性探测结果。
    public struct LiveProbeResult: Sendable, Equatable {
        public let ok: Bool
        public let statusCode: Int?
        public let seconds: Double
        /// 简短徽章文案（如 `0.9s`、`400 unknown_model`、`403 RBAC`）
        public let summary: String
        /// 详细诊断或通过说明（用于 UI 悬停或错误提示行）
        public let detail: String

        public init(ok: Bool, statusCode: Int? = nil, seconds: Double, summary: String, detail: String) {
            self.ok = ok
            self.statusCode = statusCode
            self.seconds = seconds
            self.summary = summary
            self.detail = detail
        }
    }

    /// 整套连接验证汇总结果。
    public struct LiveVerificationReport: Sendable, Equatable {
        public var buckets: [CapabilityBucket: LiveProbeResult] = [:]
        public var translator: LiveProbeResult? = nil

        public init(buckets: [CapabilityBucket: LiveProbeResult] = [:], translator: LiveProbeResult? = nil) {
            self.buckets = buckets
            self.translator = translator
        }

        public var passedCount: Int { buckets.values.filter(\.ok).count }
        public var failedCount: Int { buckets.values.filter { !$0.ok }.count }
        public var totalCount: Int { buckets.count }
    }

    private static let probeSession: URLSession = {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 20
        cfg.timeoutIntervalForResource = 25
        cfg.httpCookieStorage = nil
        cfg.urlCredentialStorage = nil
        return URLSession(configuration: cfg)
    }()

    /// 生成 0.25 秒 16kHz 单声道静音 PCM WAV（8,044 字节），用于真实 Fast Transcription / Audio Transcriptions 探测。
    public static func tinySilentWAV() -> Data {
        let sampleRate: UInt32 = 16_000
        let numChannels: UInt16 = 1
        let bitsPerSample: UInt16 = 16
        let numSamples: UInt32 = 4_000 // 0.25s
        let dataSize = numSamples * UInt32(numChannels) * UInt32(bitsPerSample / 8)
        let byteRate = sampleRate * UInt32(numChannels) * UInt32(bitsPerSample / 8)
        let blockAlign = numChannels * (bitsPerSample / 8)

        var out = Data(capacity: 44 + Int(dataSize))
        func appendLE<T: FixedWidthInteger>(_ v: T) {
            var le = v.littleEndian
            withUnsafeBytes(of: &le) { out.append(contentsOf: $0) }
        }
        out.append(contentsOf: "RIFF".utf8)
        appendLE(UInt32(36 + dataSize))
        out.append(contentsOf: "WAVE".utf8)
        out.append(contentsOf: "fmt ".utf8)
        appendLE(UInt32(16))
        appendLE(UInt16(1)) // PCM
        appendLE(numChannels)
        appendLE(sampleRate)
        appendLE(byteRate)
        appendLE(blockAlign)
        appendLE(bitsPerSample)
        out.append(contentsOf: "data".utf8)
        appendLE(dataSize)
        out.append(Data(count: Int(dataSize)))
        return out
    }

    /// 32×32 纯紫色合法 PNG（99 字节，1024 像素满足 xAI Grok ≥512 像素下限，经 zlib CRC 校验；用于真实多模态视觉探活）。
    public static let tinyProbePNGBase64 =
        "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAAKklEQVR4nGOIslhAU8QwasGoBaMWjFowasGoBaMWjFowasGoBaMWDBULACbzyD26A8gIAAAAAElFTkSuQmCC"

    /// 从 Azure / OpenAI / Anthropic HTTP 错误体中提取结构化错误码与人类可读建议。
    public static func parseHTTPError(status: Int, data: Data) -> (short: String, detail: String) {
        var code = ""
        var message = ""
        if let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            if let err = obj["error"] as? [String: Any] {
                code = (err["code"] as? String ?? err["type"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                message = (err["message"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            } else if let errStr = obj["error"] as? String {
                message = errStr
            } else if let msg = obj["message"] as? String {
                message = msg
            }
        } else if let raw = String(data: data, encoding: .utf8) {
            message = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        let cleanMsg = message.replacingOccurrences(of: "\n", with: " ").prefix(140)
        switch status {
        case 401:
            return ("401 未认证", "身份令牌被拒绝，请重新运行 az login 或检查 API Key。")
        case 403:
            let suffix = cleanMsg.isEmpty ? "" : "（\(cleanMsg)）"
            return ("403 缺少权限", "缺少数据面 RBAC 权限：请在资源上授予 Cognitive Services User / OpenAI User / Speech User\(suffix)")
        case 404:
            return ("404 不存在", code.isEmpty ? "端点或模型部署不可用，请刷新资源或更换模型。" : "\(code)：\(cleanMsg)")
        case 429:
            return ("429 限流", "触发配额或速率限制，请稍后重试或切换其他部署。")
        default:
            let short = code.isEmpty ? "HTTP \(status)" : "\(status) \(code)"
            if code.lowercased() == "unknown_model" {
                return (short, "ARM 列出了该部署但数据面无法路由（unknown_model），请改选其他模型。")
            }
            let detail = cleanMsg.isEmpty ? "请求返回 HTTP \(status)" : String(cleanMsg)
            return (short, detail)
        }
    }

    /// 并行验证所有已配置能力桶（以及 Azure Translator 端点）的真实端到端连通性。
    public static func verifyAll(bindings: [CapabilityBucket: RoleBinding],
                                 scope: RoleSelectionStore.Scope,
                                 subscription: String = "",
                                 gatewayKey: String? = nil,
                                 translatorEndpoint: String = "") async -> LiveVerificationReport {
        // Azure 模式下先统一取一次 Cognitive Services 令牌（复用缓存，避免 5 个并发任务重复拉起 az）
        var prefetchedToken: String? = nil
        var tokenError: String? = nil
        if scope == .azure {
            do {
                prefetchedToken = try await AzureCLIToken.shared.token(subscription: subscription)
            } catch {
                tokenError = error.localizedDescription
            }
        }

        let configured = CapabilityBucket.allCases.compactMap { bucket -> (CapabilityBucket, RoleBinding)? in
            guard let b = bindings[bucket], b.isConfigured else { return nil }
            return (bucket, b)
        }

        var report = LiveVerificationReport()
        await withTaskGroup(of: (CapabilityBucket?, LiveProbeResult).self) { group in
            for (bucket, binding) in configured {
                group.addTask {
                    if scope == .azure, let err = tokenError {
                        return (bucket, LiveProbeResult(ok: false, seconds: 0, summary: "令牌失败", detail: err))
                    }
                    let res = await verifyBinding(bucket: bucket, binding: binding, scope: scope,
                                                  subscription: subscription, accessToken: prefetchedToken,
                                                  gatewayKey: gatewayKey)
                    return (bucket, res)
                }
            }
            if scope == .azure, !translatorEndpoint.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                group.addTask {
                    if let err = tokenError {
                        return (nil, LiveProbeResult(ok: false, seconds: 0, summary: "令牌失败", detail: err))
                    }
                    let res = await verifyTranslator(endpoint: translatorEndpoint, subscription: subscription,
                                                     accessToken: prefetchedToken)
                    return (nil, res)
                }
            }
            for await (bucket, res) in group {
                if let bucket {
                    report.buckets[bucket] = res
                } else {
                    report.translator = res
                }
            }
        }
        return report
    }

    /// 真实端到端探测单个能力桶绑定。
    public static func verifyBinding(bucket: CapabilityBucket,
                                     binding: RoleBinding,
                                     scope: RoleSelectionStore.Scope,
                                     subscription: String = "",
                                     accessToken: String? = nil,
                                     gatewayKey: String? = nil) async -> LiveProbeResult {
        let t0 = Date()
        if binding.wireFormat == .localSpeech || (scope == .local && bucket == .speechStreaming) {
            return await probeSpeechStreaming(base: binding.endpoint, binding: binding, scope: scope, bearer: "", startedAt: t0)
        }
        let base = scope == .local ? Connection.normalize(binding.endpoint) : AzureEndpointHelper.resourceBase(binding.endpoint)
        guard !base.isEmpty else {
            return LiveProbeResult(ok: false, seconds: 0, summary: "无端点", detail: "未配置有效 Endpoint 地址")
        }

        let bearer: String
        if scope == .local {
            bearer = ""
        } else if scope == .gateway {
            guard let k = gatewayKey, !k.isEmpty else {
                return LiveProbeResult(ok: false, seconds: 0, summary: "缺少 Key", detail: "请先保存 API 网关 Key")
            }
            bearer = k
        } else {
            if let accessToken, !accessToken.isEmpty {
                bearer = accessToken
            } else {
                do {
                    bearer = try await AzureCLIToken.shared.token(subscription: subscription)
                } catch {
                    return LiveProbeResult(ok: false, seconds: Date().timeIntervalSince(t0),
                                           summary: "令牌失败", detail: error.localizedDescription)
                }
            }
        }

        switch bucket {
        case .speechStreaming:
            return await probeSpeechStreaming(base: base, binding: binding, scope: scope, bearer: bearer, startedAt: t0)
        case .fastTranscription:
            return await probeFastTranscription(base: base, binding: binding, scope: scope, bearer: bearer, startedAt: t0)
        case .aiText:
            return await probeAIText(base: base, binding: binding, scope: scope, bearer: bearer, startedAt: t0)
        case .aiVision:
            return await probeAIVision(base: base, binding: binding, scope: scope, bearer: bearer, startedAt: t0)
        }
    }

    /// 真实探测 Azure Translator 快译端点（/translator/text/v3.0/translate）。
    public static func verifyTranslator(endpoint: String,
                                        subscription: String = "",
                                        accessToken: String? = nil) async -> LiveProbeResult {
        let t0 = Date()
        let base = AzureEndpointHelper.resourceBase(endpoint)
        guard let url = URL(string: base + "/translator/text/v3.0/translate?api-version=3.0&to=zh-Hans") else {
            return LiveProbeResult(ok: false, seconds: 0, summary: "地址无效", detail: "Translator Endpoint 格式无效")
        }
        let bearer: String
        if let accessToken, !accessToken.isEmpty {
            bearer = accessToken
        } else {
            do { bearer = try await AzureCLIToken.shared.token(subscription: subscription) }
            catch { return LiveProbeResult(ok: false, seconds: Date().timeIntervalSince(t0), summary: "令牌失败", detail: error.localizedDescription) }
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("Bearer \(bearer)", forHTTPHeaderField: "Authorization")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: [["Text": "OK"]])
        do {
            let (data, resp) = try await probeSession.data(for: req)
            let secs = Date().timeIntervalSince(t0)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            if code == 200 {
                return LiveProbeResult(ok: true, statusCode: 200, seconds: secs,
                                       summary: String(format: "%.1fs", secs),
                                       detail: "Translator v3.0 快译连通正常")
            }
            let (short, detail) = parseHTTPError(status: code, data: data)
            return LiveProbeResult(ok: false, statusCode: code, seconds: secs, summary: short, detail: detail)
        } catch {
            let secs = Date().timeIntervalSince(t0)
            return LiveProbeResult(ok: false, seconds: secs, summary: "网络失败", detail: error.localizedDescription)
        }
    }

    // MARK: Private Live Probe Implementations

    private static func probeSpeechStreaming(base: String, binding: RoleBinding, scope: RoleSelectionStore.Scope,
                                             bearer: String, startedAt t0: Date) async -> LiveProbeResult {
        if scope == .local || binding.wireFormat == .localSpeech {
            return LiveProbeResult(ok: true, statusCode: 200, seconds: Date().timeIntervalSince(t0),
                                   summary: "本机就绪",
                                   detail: "macOS 本机离线语音识别就绪（零联网、成本 $0）")
        }
        if scope == .gateway {
            guard let url = URL(string: base + "/v1/models") else {
                return LiveProbeResult(ok: false, seconds: 0, summary: "地址无效", detail: "网关地址无效")
            }
            var req = URLRequest(url: url)
            req.setValue("Bearer \(bearer)", forHTTPHeaderField: "Authorization")
            do {
                let (data, resp) = try await probeSession.data(for: req)
                let secs = Date().timeIntervalSince(t0)
                let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
                guard code == 200 else {
                    let (short, detail) = parseHTTPError(status: code, data: data)
                    return LiveProbeResult(ok: false, statusCode: code, seconds: secs, summary: short, detail: detail)
                }
                return LiveProbeResult(ok: true, statusCode: 200, seconds: secs,
                                       summary: String(format: "%.1fs", secs),
                                       detail: "网关 Realtime 模型「\(binding.model)」可用")
            } catch {
                return LiveProbeResult(ok: false, seconds: Date().timeIntervalSince(t0), summary: "网络失败", detail: error.localizedDescription)
            }
        }

        if binding.wireFormat == .speechUniversalV2 {
            // 1) 真实换取 Speech STS 令牌（POST /sts/v1.0/issueToken）
            guard let stsURL = URL(string: base + "/sts/v1.0/issueToken") else {
                return LiveProbeResult(ok: false, seconds: 0, summary: "地址无效", detail: "Speech Endpoint 无效")
            }
            var stsReq = URLRequest(url: stsURL)
            stsReq.httpMethod = "POST"
            stsReq.setValue("Bearer \(bearer)", forHTTPHeaderField: "Authorization")
            stsReq.httpBody = Data()
            let sts: String
            do {
                let (data, resp) = try await probeSession.data(for: stsReq)
                let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
                guard code == 200, let token = String(data: data, encoding: .utf8), token.hasPrefix("ey") else {
                    let secs = Date().timeIntervalSince(t0)
                    let (short, detail) = parseHTTPError(status: code, data: data)
                    return LiveProbeResult(ok: false, statusCode: code, seconds: secs, summary: short, detail: detail)
                }
                sts = token
            } catch {
                let secs = Date().timeIntervalSince(t0)
                return LiveProbeResult(ok: false, seconds: secs, summary: "STS 失败",
                                       detail: "无法连接 Speech STS 端点（请检查网络/私网配置）：\(error.localizedDescription)")
            }

            // 2) 真实 WebSocket 握手测试：优先直连区域端点 wss://<region>.stt.speech.microsoft.com/speech/universal/v2，
            //    避免自定义域名 301 重定向在某些 DNS/代理下失败；必要时回退自定义域名。
            let primaryURL = AzureEndpointHelper.speechUniversalWSURL(endpoint: base, location: binding.location, locale: "zh-CN")
            let fallbackURL = binding.location.isEmpty ? nil : AzureEndpointHelper.speechUniversalWSURL(endpoint: base, location: "", locale: "zh-CN")
            let candidates = [primaryURL, fallbackURL].compactMap { $0 }
            guard !candidates.isEmpty else {
                return LiveProbeResult(ok: false, seconds: Date().timeIntervalSince(t0), summary: "地址无效", detail: "无法构造 WebSocket 地址")
            }
            var lastError: Error?
            for wsURL in candidates {
                var wsReq = URLRequest(url: wsURL)
                wsReq.setValue("Bearer \(sts)", forHTTPHeaderField: "Authorization")
                wsReq.setValue(AzureSpeechUSP.requestID(), forHTTPHeaderField: "X-ConnectionId")
                let ws = probeSession.webSocketTask(with: wsReq)
                ws.resume()
                defer { ws.cancel(with: .normalClosure, reason: nil) }
                do {
                    try await ws.send(.data(AzureSpeechUSP.speechConfigFrame(requestID: AzureSpeechUSP.requestID())))
                    let secs = Date().timeIntervalSince(t0)
                    return LiveProbeResult(ok: true, statusCode: 101, seconds: secs,
                                           summary: String(format: "%.1fs", secs),
                                           detail: "STS 令牌 + Universal v2 WebSocket 握手通过")
                } catch {
                    lastError = error
                }
            }
            let secs = Date().timeIntervalSince(t0)
            let errText = lastError?.localizedDescription ?? "未知 WebSocket 握手错误"
            return LiveProbeResult(ok: false, seconds: secs, summary: "WS 握手失败",
                                   detail: "\(errText)（可改选 MAI-Transcribe-2-Streaming 或切到本机离线语音）")
        }

        // MAI Realtime / OpenAI Realtime 部署：走与 RealtimeCaptioner 完全一致的真实地址与 session.update 握手
        // 注意：发一帧 120ms 静音 + commit 以便服务端真正校验部署是否存在（捕获 DeploymentNotFound）。
        let rtHost = binding.realtimeHost
        let rtPath = binding.wireFormat == .maiRealtime
            ? "/mai/v1/realtime?intent=transcription"
            : "/openai/v1/realtime?intent=transcription"
        guard !rtHost.isEmpty, let wsURL = URL(string: "wss://\(rtHost)\(rtPath)") else {
            return LiveProbeResult(ok: false, seconds: 0, summary: "地址无效", detail: "Realtime Endpoint 无效")
        }
        var wsReq = URLRequest(url: wsURL)
        wsReq.setValue("Bearer \(bearer)", forHTTPHeaderField: "Authorization")
        let ws = probeSession.webSocketTask(with: wsReq)
        ws.resume()
        defer { ws.cancel(with: .normalClosure, reason: nil) }
        do {
            // 读取 session.created 服务端通告的默认采样率（Azure AI Foundry MAI 当前默认 24000Hz）
            let createdMsg = try await ws.receive()
            let createdData: Data = switch createdMsg {
            case let .string(s): Data(s.utf8)
            case let .data(d): d
            @unknown default: Data()
            }
            let createdObj = (try? JSONSerialization.jsonObject(with: createdData) as? [String: Any]) ?? [:]
            let negotiatedRate = ((((createdObj["session"] as? [String: Any])?["audio"] as? [String: Any])?["input"] as? [String: Any])?["format"] as? [String: Any])?["rate"] as? Int
            let rtRate = negotiatedRate ?? 24000
            let upd: [String: Any] = [
                "type": "session.update",
                "session": [
                    "type": "transcription",
                    "audio": ["input": [
                        "format": ["type": "audio/pcm", "rate": rtRate],
                        "transcription": ["model": binding.model, "language": "zh"],
                        "turn_detection": NSNull()
                    ]]
                ]
            ]
            let updData = try JSONSerialization.data(withJSONObject: upd)
            try await ws.send(.string(String(decoding: updData, as: UTF8.self)))
            let replyMsg = try await ws.receive()
            let replyData: Data
            switch replyMsg {
            case let .string(s): replyData = Data(s.utf8)
            case let .data(d): replyData = d
            @unknown default: replyData = Data()
            }
            let ev = (try? JSONSerialization.jsonObject(with: replyData) as? [String: Any]) ?? [:]
            if (ev["type"] as? String) == "error" {
                let secs = Date().timeIntervalSince(t0)
                let errMsg = ((ev["error"] as? [String: Any])?["message"] as? String) ?? "session.update 失败"
                return LiveProbeResult(ok: false, seconds: secs, summary: "会话拒绝", detail: errMsg)
            }
            // Append 120ms silent PCM16 + commit so Azure actually resolves the deployment (catches DeploymentNotFound).
            let silenceB64 = Data(count: rtRate * 2 * 12 / 100).base64EncodedString()
            let appendData = try JSONSerialization.data(withJSONObject: ["type": "input_audio_buffer.append", "audio": silenceB64])
            try await ws.send(.string(String(decoding: appendData, as: UTF8.self)))
            let commitData = try JSONSerialization.data(withJSONObject: ["type": "input_audio_buffer.commit"])
            try await ws.send(.string(String(decoding: commitData, as: UTF8.self)))
            for _ in 0..<8 {
                let nextMsg = try await ws.receive()
                let nextData: Data
                switch nextMsg {
                case let .string(s): nextData = Data(s.utf8)
                case let .data(d): nextData = d
                @unknown default: nextData = Data()
                }
                let nextEv = (try? JSONSerialization.jsonObject(with: nextData) as? [String: Any]) ?? [:]
                let nextType = nextEv["type"] as? String ?? ""
                if nextType == "error" || nextType == "conversation.item.input_audio_transcription.failed" {
                    let secs = Date().timeIntervalSince(t0)
                    let errObj = nextEv["error"] as? [String: Any]
                    let code = errObj?["code"] as? String ?? ""
                    let msg = errObj?["message"] as? String ?? "实时转写部署不可用"
                    return LiveProbeResult(ok: false, seconds: secs,
                                           summary: code.isEmpty ? "转写失败" : code,
                                           detail: msg)
                }
                if nextType == "conversation.item.input_audio_transcription.completed" {
                    break
                }
            }
            let secs = Date().timeIntervalSince(t0)
            return LiveProbeResult(ok: true, statusCode: 101, seconds: secs,
                                   summary: String(format: "%.1fs", secs),
                                   detail: binding.wireFormat == .maiRealtime
                                       ? "MAI Realtime WebSocket (\(rtRate / 1000)kHz) 音频实测通过"
                                       : "OpenAI Realtime WebSocket (\(rtRate / 1000)kHz) 音频实测通过")
        } catch {
            let secs = Date().timeIntervalSince(t0)
            let http = (ws.response as? HTTPURLResponse)?.statusCode
            if let http {
                let (short, detail) = parseHTTPError(status: http, data: Data())
                return LiveProbeResult(ok: false, statusCode: http, seconds: secs, summary: short, detail: detail)
            }
            return LiveProbeResult(ok: false, seconds: secs, summary: "WS 失败", detail: error.localizedDescription)
        }
    }

    private static func probeFastTranscription(base: String, binding: RoleBinding, scope: RoleSelectionStore.Scope,
                                               bearer: String, startedAt t0: Date) async -> LiveProbeResult {
        let wav = tinySilentWAV()
        let boundary = "TapeMeetProbe-\(UUID().uuidString)"
        var body = Data()
        func appendField(_ name: String, _ value: String) {
            body.append(contentsOf: "--\(boundary)\r\nContent-Disposition: form-data; name=\"\(name)\"\r\n\r\n\(value)\r\n".utf8)
        }
        func appendFile(_ name: String, filename: String, mime: String, content: Data) {
            body.append(contentsOf: "--\(boundary)\r\nContent-Disposition: form-data; name=\"\(name)\"; filename=\"\(filename)\"\r\nContent-Type: \(mime)\r\n\r\n".utf8)
            body.append(content)
            body.append(contentsOf: "\r\n".utf8)
        }

        let targetURL: URL?
        let okLabel: String
        if scope == .local {
            targetURL = URL(string: base + "/v1/audio/transcriptions")
            appendField("model", binding.model.isEmpty ? "whisper-1" : binding.model)
            appendFile("file", filename: "probe.wav", mime: "audio/wav", content: wav)
            okLabel = "本机语音转写服务（\(binding.model.isEmpty ? "whisper-1" : binding.model)）实测正常"
        } else if scope == .gateway {
            if binding.wireFormat == .openaiAudio {
                targetURL = URL(string: base + "/v1/audio/transcriptions")
                appendField("model", binding.model)
                appendFile("file", filename: "probe.wav", mime: "audio/wav", content: wav)
                okLabel = "网关 Audio Transcriptions 正常"
            } else {
                targetURL = URL(string: base + "/v1/audio/fast-transcriptions")
                appendField("model", binding.model)
                appendField("definition", #"{"locales":["zh-CN"],"diarization":{"enabled":true}}"#)
                appendFile("audio", filename: "probe.wav", mime: "audio/wav", content: wav)
                okLabel = "网关 Fast Transcription 正常"
            }
        } else if binding.wireFormat == .openaiAudio {
            targetURL = PostTranscript.azureOpenAIAudioURL(endpoint: base, deployment: binding.model)
            appendField("response_format", PostTranscript.openAIAudioResponseFormat(for: binding.model))
            appendFile("file", filename: "probe.wav", mime: "audio/wav", content: wav)
            okLabel = "Azure OpenAI Audio 部署转录正常"
        } else if binding.wireFormat == .fastTranscriptionStandard {
            targetURL = URL(string: base + "/speechtotext/transcriptions:transcribe?api-version=2024-11-15")
            appendField("definition", #"{"locales":["zh-CN"],"diarization":{"enabled":true}}"#)
            appendFile("audio", filename: "probe.wav", mime: "audio/wav", content: wav)
            okLabel = "标准快速转录 (2024-11-15 · 含说话人分离) 正常"
        } else {
            targetURL = URL(string: base + "/speechtotext/transcriptions:transcribe?api-version=2025-10-15")
            let def: [String: Any] = [
                "diarization": ["enabled": true],
                "enhancedMode": [
                    "enabled": true,
                    "model": binding.model.isEmpty ? PostTranscript.azureModel : binding.model,
                    "modelOptions": ["timestamps": "segment", "transcribeStyle": "clean"]
                ]
            ]
            let defStr = (try? String(data: JSONSerialization.data(withJSONObject: def, options: [.sortedKeys]), encoding: .utf8)) ?? "{}"
            appendField("definition", defStr)
            appendFile("audio", filename: "probe.wav", mime: "audio/wav", content: wav)
            okLabel = "增强快速转录 (2025-10-15 · 含说话人分离) 正常"
        }
        body.append(contentsOf: "--\(boundary)--\r\n".utf8)

        guard let url = targetURL else {
            return LiveProbeResult(ok: false, seconds: 0, summary: "地址无效", detail: "Fast Transcription Endpoint 无效")
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        if !bearer.isEmpty {
            req.setValue("Bearer \(bearer)", forHTTPHeaderField: "Authorization")
        }
        req.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        do {
            let (data, resp) = try await probeSession.data(for: req)
            let secs = Date().timeIntervalSince(t0)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            if code == 200 {
                return LiveProbeResult(ok: true, statusCode: 200, seconds: secs,
                                       summary: String(format: "%.1fs", secs), detail: okLabel)
            }
            let (short, detail) = parseHTTPError(status: code, data: data)
            return LiveProbeResult(ok: false, statusCode: code, seconds: secs, summary: short, detail: detail)
        } catch {
            return LiveProbeResult(ok: false, seconds: Date().timeIntervalSince(t0), summary: "网络失败", detail: error.localizedDescription)
        }
    }

    private static func probeAIText(base: String, binding: RoleBinding, scope: RoleSelectionStore.Scope,
                                    bearer: String, startedAt t0: Date) async -> LiveProbeResult {
        let isAnthropic = binding.wireFormat == .anthropic
            || TranslationSettings.api(for: binding.model, wireFormat: binding.wireFormat) == "anthropic"
        let path: String
        if scope == .local {
            path = "/v1/chat/completions"
        } else if scope == .gateway {
            path = isAnthropic ? "/v1/messages" : "/v1/chat/completions"
        } else {
            path = isAnthropic ? "/anthropic/v1/messages" : "/openai/v1/chat/completions"
        }
        guard let url = URL(string: base + path) else {
            return LiveProbeResult(ok: false, seconds: 0, summary: "地址无效", detail: "AI 文本 Endpoint 无效")
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        if !bearer.isEmpty {
            req.setValue("Bearer \(bearer)", forHTTPHeaderField: "Authorization")
        }
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        let payload: [String: Any]
        if scope != .local && isAnthropic {
            req.setValue("2023-06-01", forHTTPHeaderField: "anthropic-version")
            payload = [
                "model": binding.model,
                "max_tokens": 16,
                "messages": [["role": "user", "content": "Reply OK"]]
            ]
        } else if scope == .local {
            payload = [
                "model": binding.model,
                "max_tokens": 64,
                "messages": [["role": "user", "content": "Reply OK"]]
            ]
        } else {
            var p: [String: Any] = [
                "model": binding.model,
                "max_completion_tokens": 256,
                "messages": [["role": "user", "content": "Reply OK"]]
            ]
            if let eff = TranslationSettings.effort(for: binding.model) {
                p["reasoning_effort"] = eff
            }
            payload = p
        }
        req.httpBody = try? JSONSerialization.data(withJSONObject: payload)
        do {
            let (data, resp) = try await probeSession.data(for: req)
            let secs = Date().timeIntervalSince(t0)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            guard code == 200 else {
                let (short, detail) = parseHTTPError(status: code, data: data)
                return LiveProbeResult(ok: false, statusCode: code, seconds: secs, summary: short, detail: detail)
            }
            let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
            let text = CaptionTranslator.llmText(obj)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            if text.isEmpty {
                return LiveProbeResult(ok: false, statusCode: 200, seconds: secs,
                                       summary: "返回空内容",
                                       detail: "HTTP 200 但返回正文为空（可能为推理模型耗尽 token），建议换用响应更快的模型。")
            }
            return LiveProbeResult(ok: true, statusCode: 200, seconds: secs,
                                   summary: String(format: "%.1fs", secs),
                                   detail: isAnthropic ? "Anthropic Messages 推理正常" : "Chat Completions 推理正常")
        } catch {
            return LiveProbeResult(ok: false, seconds: Date().timeIntervalSince(t0), summary: "网络失败", detail: error.localizedDescription)
        }
    }

    private static func probeAIVision(base: String, binding: RoleBinding, scope: RoleSelectionStore.Scope,
                                      bearer: String, startedAt t0: Date) async -> LiveProbeResult {
        let isAnthropic = binding.wireFormat == .anthropic
            || TranslationSettings.api(for: binding.model, wireFormat: binding.wireFormat) == "anthropic"
        let path: String
        if scope == .local {
            path = "/v1/chat/completions"
        } else if scope == .gateway {
            path = isAnthropic ? "/v1/messages" : "/v1/chat/completions"
        } else {
            path = isAnthropic ? "/anthropic/v1/messages" : "/openai/v1/chat/completions"
        }
        guard let url = URL(string: base + path) else {
            return LiveProbeResult(ok: false, seconds: 0, summary: "地址无效", detail: "AI 视觉 Endpoint 无效")
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        if !bearer.isEmpty {
            req.setValue("Bearer \(bearer)", forHTTPHeaderField: "Authorization")
        }
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        let payload: [String: Any]
        if scope != .local && isAnthropic {
            req.setValue("2023-06-01", forHTTPHeaderField: "anthropic-version")
            payload = [
                "model": binding.model,
                "max_tokens": 32,
                "messages": [[
                    "role": "user",
                    "content": [
                        ["type": "image", "source": ["type": "base64", "media_type": "image/png", "data": tinyProbePNGBase64]],
                        ["type": "text", "text": "Reply OK"]
                    ]
                ]]
            ]
        } else if scope == .local {
            payload = [
                "model": binding.model,
                "max_tokens": 64,
                "messages": [[
                    "role": "user",
                    "content": [
                        ["type": "image_url", "image_url": ["url": "data:image/png;base64,\(tinyProbePNGBase64)", "detail": "low"]],
                        ["type": "text", "text": "Reply OK"]
                    ]
                ]]
            ]
        } else {
            var p: [String: Any] = [
                "model": binding.model,
                "max_completion_tokens": 256,
                "messages": [[
                    "role": "user",
                    "content": [
                        ["type": "image_url", "image_url": ["url": "data:image/png;base64,\(tinyProbePNGBase64)", "detail": "low"]],
                        ["type": "text", "text": "Reply OK"]
                    ]
                ]]
            ]
            if let eff = TranslationSettings.effort(for: binding.model) {
                p["reasoning_effort"] = eff
            }
            payload = p
        }
        req.httpBody = try? JSONSerialization.data(withJSONObject: payload)
        do {
            let (data, resp) = try await probeSession.data(for: req)
            let secs = Date().timeIntervalSince(t0)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            guard code == 200 else {
                let (short, detail) = parseHTTPError(status: code, data: data)
                return LiveProbeResult(ok: false, statusCode: code, seconds: secs, summary: short, detail: detail)
            }
            let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
            let text = CaptionTranslator.llmText(obj)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            if text.isEmpty {
                return LiveProbeResult(ok: false, statusCode: 200, seconds: secs,
                                       summary: "返回空内容",
                                       detail: "视觉请求返回 HTTP 200 但正文为空，请换用其他多模态视觉模型。")
            }
            return LiveProbeResult(ok: true, statusCode: 200, seconds: secs,
                                   summary: String(format: "%.1fs", secs),
                                   detail: "多模态视觉读图正常")
        } catch {
            return LiveProbeResult(ok: false, seconds: Date().timeIntervalSince(t0), summary: "网络失败", detail: error.localizedDescription)
        }
    }
}
