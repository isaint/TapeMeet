import AudioTapLib
import CoreGraphics
import Foundation
import ImageIO
import XCTest
@testable import RecorderCore

/// Azure CLI (Entra ID / AAD) 资源发现、4 桶分类、持久化与跨资源路由测试。
/// 全部使用虚构订阅 ID、虚构账号与虚构资源名。
final class AzureResourceDiscoveryTests: XCTestCase {
    private let demoSub1 = "00000000-0000-0000-0000-000000000001"
    private let demoSub2 = "00000000-0000-0000-0000-000000000002"
    private let demoTenant = "00000000-0000-0000-0000-000000000099"

    private func freshDefaults() -> UserDefaults {
        UserDefaults(suiteName: "azure-discovery-test-\(UUID().uuidString)")!
    }

    // MARK: CLI Status

    func testCheckCLIStatusNotInstalled() async {
        let runner: AzureResourceDiscovery.CLIRunner = { _, _ in
            (-1, Data(), Data("not found".utf8))
        }
        let status = await AzureResourceDiscovery.checkCLIStatus(runner: runner)
        XCTAssertEqual(status, .notInstalled)
        XCTAssertFalse(status.isLoggedIn)
    }

    func testCheckCLIStatusNotLoggedIn() async {
        let runner: AzureResourceDiscovery.CLIRunner = { args, _ in
            if args == ["account", "show", "-o", "json"] {
                return (1, Data(), Data("Please run 'az login' to setup account.".utf8))
            }
            return (0, Data(), Data())
        }
        let status = await AzureResourceDiscovery.checkCLIStatus(runner: runner)
        if case .notLoggedIn(let msg) = status {
            XCTAssertTrue(msg.contains("az login"))
        } else {
            XCTFail("Expected .notLoggedIn, got \(status)")
        }
    }

    func testCheckCLIStatusLoggedInParsesSubscriptions() async {
        let showJSON = """
        {
          "id": "\(demoSub1)",
          "name": "Contoso AI Dev",
          "tenantId": "\(demoTenant)",
          "isDefault": true,
          "state": "Enabled",
          "user": { "name": "alex@contoso.com", "type": "user" }
        }
        """
        let listJSON = """
        [
          {
            "id": "\(demoSub2)",
            "name": "Contoso AI Prod",
            "tenantId": "\(demoTenant)",
            "isDefault": false,
            "state": "Enabled",
            "user": { "name": "alex@contoso.com" }
          },
          {
            "id": "\(demoSub1)",
            "name": "Contoso AI Dev",
            "tenantId": "\(demoTenant)",
            "isDefault": true,
            "state": "Enabled",
            "user": { "name": "alex@contoso.com" }
          },
          {
            "id": "00000000-0000-0000-0000-000000000003",
            "name": "Disabled Sub",
            "tenantId": "\(demoTenant)",
            "isDefault": false,
            "state": "Disabled",
            "user": { "name": "alex@contoso.com" }
          }
        ]
        """
        let runner: AzureResourceDiscovery.CLIRunner = { args, _ in
            if args.prefix(2) == ["account", "show"] {
                return (0, Data(showJSON.utf8), Data())
            }
            if args.prefix(2) == ["account", "list"] {
                return (0, Data(listJSON.utf8), Data())
            }
            return (1, Data(), Data())
        }
        let status = await AzureResourceDiscovery.checkCLIStatus(runner: runner)
        guard case .loggedIn(let current, let subs) = status else {
            return XCTFail("Expected .loggedIn, got \(status)")
        }
        XCTAssertEqual(current.id, demoSub1)
        XCTAssertEqual(current.userName, "alex@contoso.com")
        XCTAssertEqual(subs.count, 2, "Disabled 订阅应被过滤")
        XCTAssertEqual(subs.first?.id, demoSub1, "默认订阅排第一")
    }

    // MARK: ARM Resource & Parallel Deployment Discovery

    func testDiscoverAccountsAndDeploymentsInParallel() async throws {
        let accountsJSON = """
        {
          "value": [
            {
              "id": "/subscriptions/\(demoSub1)/resourceGroups/rg-ai/providers/Microsoft.CognitiveServices/accounts/demo-foundry",
              "name": "demo-foundry",
              "kind": "AIServices",
              "location": "swedencentral",
              "properties": {
                "endpoint": "https://demo-foundry.cognitiveservices.azure.com/",
                "customSubDomainName": "demo-foundry"
              }
            },
            {
              "id": "/subscriptions/\(demoSub1)/resourceGroups/rg-ai/providers/Microsoft.CognitiveServices/accounts/demo-speech",
              "name": "demo-speech",
              "kind": "SpeechServices",
              "location": "eastus",
              "properties": {
                "endpoint": "https://demo-speech.cognitiveservices.azure.com/",
                "customSubDomainName": "demo-speech"
              }
            },
            {
              "id": "/subscriptions/\(demoSub1)/resourceGroups/rg-ai/providers/Microsoft.CognitiveServices/accounts/demo-openai",
              "name": "demo-openai",
              "kind": "OpenAI",
              "location": "eastus2",
              "properties": {
                "endpoint": "https://demo-openai.openai.azure.com/",
                "customSubDomainName": "demo-openai"
              }
            },
            {
              "id": "/subscriptions/\(demoSub1)/resourceGroups/rg-other/providers/Microsoft.CognitiveServices/accounts/demo-face",
              "name": "demo-face",
              "kind": "Face",
              "location": "westus",
              "properties": {
                "endpoint": "https://demo-face.cognitiveservices.azure.com/"
              }
            }
          ]
        }
        """

        let foundryDeploymentsJSON = """
        {
          "value": [
            {
              "name": "claude-sonnet-5-5",
              "properties": {
                "provisioningState": "Succeeded",
                "model": { "name": "claude-sonnet-5-5", "format": "Anthropic", "version": "1" },
                "capabilities": { "chatCompletion": "true", "vision": "true" }
              }
            },
            {
              "name": "mai-transcribe-2-streaming",
              "properties": {
                "provisioningState": "Succeeded",
                "model": { "name": "mai-transcribe-2-streaming", "format": "Microsoft" }
              }
            },
            {
              "name": "text-embedding-3-large",
              "properties": {
                "provisioningState": "Succeeded",
                "model": { "name": "text-embedding-3-large", "format": "OpenAI" },
                "capabilities": { "embeddings": "true" }
              }
            },
            {
              "name": "deepseek-r1",
              "properties": {
                "provisioningState": "Succeeded",
                "model": { "name": "DeepSeek-R1", "format": "DeepSeek" },
                "capabilities": { "chatCompletion": "true" }
              }
            }
          ]
        }
        """

        let openaiDeploymentsJSON = """
        {
          "value": [
            {
              "name": "gpt-5.4-mini",
              "properties": {
                "provisioningState": "Succeeded",
                "model": { "name": "gpt-5.4-mini", "format": "OpenAI" },
                "capabilities": { "chatCompletion": "true" }
              }
            },
            {
              "name": "gpt-4o-transcribe-diarize",
              "properties": {
                "provisioningState": "Succeeded",
                "model": { "name": "gpt-4o-transcribe-diarize", "format": "OpenAI" }
              }
            },
            {
              "name": "gpt-realtime-whisper",
              "properties": {
                "provisioningState": "Succeeded",
                "model": { "name": "gpt-realtime-whisper", "format": "OpenAI" }
              }
            },
            {
              "name": "dall-e-3",
              "properties": {
                "provisioningState": "Succeeded",
                "model": { "name": "dall-e-3", "format": "OpenAI" }
              }
            }
          ]
        }
        """

        let fetcher: AzureResourceDiscovery.HTTPFetcher = { req in
            let url = req.url?.absoluteString ?? ""
            XCTAssertEqual(req.value(forHTTPHeaderField: "Authorization"), "Bearer fake-arm-token")
            if url.contains("/accounts/demo-foundry/deployments") {
                return (Data(foundryDeploymentsJSON.utf8), 200)
            }
            if url.contains("/accounts/demo-openai/deployments") {
                return (Data(openaiDeploymentsJSON.utf8), 200)
            }
            if url.contains("/providers/Microsoft.CognitiveServices/accounts?") {
                return (Data(accountsJSON.utf8), 200)
            }
            return (Data(), 404)
        }

        let catalog = try await AzureResourceDiscovery.discover(subscriptionId: demoSub1, armToken: "fake-arm-token", fetcher: fetcher)

        XCTAssertEqual(catalog.accountCount, 4)
        XCTAssertEqual(catalog.deploymentCount, 8)

        // Bucket 1: speechStreaming
        XCTAssertTrue(catalog.speechStreaming.contains { $0.wireFormat == .maiRealtime && $0.model == "mai-transcribe-2-streaming" && $0.toBinding().realtimeHost == "demo-foundry.services.ai.azure.com" })
        XCTAssertTrue(catalog.speechStreaming.contains { $0.wireFormat == .openaiRealtime && $0.model == "gpt-realtime-whisper" })
        XCTAssertTrue(catalog.speechStreaming.contains { $0.wireFormat == .speechUniversalV2 && $0.accountName == "demo-speech" })

        // Bucket 2: fastTranscription
        XCTAssertTrue(catalog.fastTranscription.contains { $0.wireFormat == .fastTranscription && $0.accountName == "demo-speech" })
        XCTAssertTrue(catalog.fastTranscription.contains { $0.wireFormat == .openaiAudio && $0.model == "gpt-4o-transcribe-diarize" })

        // Bucket 3: aiText
        let claudeOpt = catalog.aiText.first { $0.model == "claude-sonnet-5-5" }
        XCTAssertEqual(claudeOpt?.wireFormat, .anthropic)
        XCTAssertEqual(claudeOpt?.endpoint, "https://demo-foundry.cognitiveservices.azure.com")
        let gptOpt = catalog.aiText.first { $0.model == "gpt-5.4-mini" }
        XCTAssertEqual(gptOpt?.wireFormat, .openai)
        XCTAssertEqual(gptOpt?.endpoint, "https://demo-openai.openai.azure.com")
        XCTAssertTrue(catalog.aiText.contains { $0.model == "deepseek-r1" && $0.wireFormat == .openai })
        XCTAssertFalse(catalog.aiText.contains { $0.model == "text-embedding-3-large" }, "embedding 不应进入文本桶")
        XCTAssertFalse(catalog.aiText.contains { $0.model == "dall-e-3" }, "生图模型不应进入文本桶")

        // Bucket 4: aiVision
        XCTAssertTrue(catalog.aiVision.contains { $0.model == "claude-sonnet-5-5" && $0.wireFormat == .anthropic })
        XCTAssertTrue(catalog.aiVision.contains { $0.model == "gpt-5.4-mini" && $0.wireFormat == .openai })
        XCTAssertFalse(catalog.aiVision.contains { $0.model == "deepseek-r1" }, "纯文本推理模型不应进入视觉桶")
        XCTAssertFalse(catalog.aiVision.contains { $0.model == "text-embedding-3-large" })
    }

    func testDiscoverGracefullySkipsForbiddenAccountDeployments() async throws {
        let accountsJSON = """
        {
          "value": [
            {
              "id": "/subscriptions/\(demoSub1)/resourceGroups/rg-1/providers/Microsoft.CognitiveServices/accounts/locked-ai",
              "name": "locked-ai",
              "kind": "OpenAI",
              "location": "eastus",
              "properties": { "endpoint": "https://locked-ai.openai.azure.com/" }
            },
            {
              "id": "/subscriptions/\(demoSub1)/resourceGroups/rg-1/providers/Microsoft.CognitiveServices/accounts/open-ai",
              "name": "open-ai",
              "kind": "OpenAI",
              "location": "eastus",
              "properties": { "endpoint": "https://open-ai.openai.azure.com/" }
            }
          ]
        }
        """
        let openDepsJSON = """
        {
          "value": [
            { "name": "gpt-4o", "properties": { "provisioningState": "Succeeded", "model": { "name": "gpt-4o", "format": "OpenAI" } } }
          ]
        }
        """
        let fetcher: AzureResourceDiscovery.HTTPFetcher = { req in
            let url = req.url?.absoluteString ?? ""
            if url.contains("locked-ai/deployments") { return (Data("Forbidden".utf8), 403) }
            if url.contains("open-ai/deployments") { return (Data(openDepsJSON.utf8), 200) }
            return (Data(accountsJSON.utf8), 200)
        }
        let catalog = try await AzureResourceDiscovery.discover(subscriptionId: demoSub1, armToken: "tok", fetcher: fetcher)
        XCTAssertEqual(catalog.accountCount, 2)
        XCTAssertEqual(catalog.aiText.map(\.model), ["gpt-4o"])
        XCTAssertEqual(catalog.rbacWarnings.count, 1)
        XCTAssertTrue(catalog.rbacWarnings[0].contains("HTTP 403"))
    }

    // MARK: Shared Parity Fixture (macOS + Windows)

    func testSharedParityFixtureFilteringAndSpeechTaxonomy() async throws {
        // Locate tests/fixtures/azure_discovery_parity.json relative to this test file
        let thisFile = URL(fileURLWithPath: #filePath)
        let repoRoot = thisFile
            .deletingLastPathComponent() // RecorderCoreTests
            .deletingLastPathComponent() // Tests
            .deletingLastPathComponent() // recorder
            .deletingLastPathComponent() // apps
            .deletingLastPathComponent() // repo root
        let fixtureURL = repoRoot.appendingPathComponent("tests/fixtures/azure_discovery_parity.json")
        let raw = try Data(contentsOf: fixtureURL)
        let fixture = try XCTUnwrap(JSONSerialization.jsonObject(with: raw) as? [String: Any])
        let subId = try XCTUnwrap(fixture["subscriptionId"] as? String)
        let accountsData = try JSONSerialization.data(withJSONObject: fixture["accounts"] as Any)
        let deploymentsMap = try XCTUnwrap(fixture["deployments"] as? [String: Any])
        var depPayloads: [String: Data] = [:]
        for (accName, payload) in deploymentsMap {
            depPayloads[accName] = try JSONSerialization.data(withJSONObject: payload)
        }
        let expected = try XCTUnwrap(fixture["expected"] as? [String: Any])

        let fetcher: AzureResourceDiscovery.HTTPFetcher = { req in
            let url = req.url?.absoluteString ?? ""
            if url.contains("/providers/Microsoft.CognitiveServices/accounts?") {
                return (accountsData, 200)
            }
            for (accName, body) in depPayloads where url.contains("/accounts/\(accName)/deployments") {
                return (body, 200)
            }
            return (Data("{\"value\":[]}".utf8), 200)
        }

        let catalog = try await AzureResourceDiscovery.discover(subscriptionId: subId, armToken: "parity-token", fetcher: fetcher)

        // 1. Account eligibility & Translator auto-discovery
        XCTAssertEqual(catalog.translatorEndpoint, expected["translatorEndpoint"] as? String)
        XCTAssertEqual(catalog.skippedAccounts.map(\.name), expected["skippedAccountNames"] as? [String])

        // 2. Speech Streaming taxonomy (no false native Speech for nospeech/nosubdomain, and no gpt-realtime-mini)
        let absentAccounts = Set(expected["speechStreamingAbsentAccounts"] as? [String] ?? [])
        for opt in catalog.speechStreaming where opt.wireFormat == .speechUniversalV2 {
            XCTAssertFalse(absentAccounts.contains(opt.accountName), "Account \(opt.accountName) should not offer native speechUniversalV2")
        }
        XCTAssertFalse(catalog.speechStreaming.contains { $0.accountName == "demo-speech-nosubdomain" })
        XCTAssertFalse(catalog.speechStreaming.contains { $0.model == "gpt-realtime-mini" }, "Conversational realtime must be filtered")
        XCTAssertEqual(catalog.speechStreaming.first?.model, "mai-transcribe-2-streaming")
        XCTAssertEqual(catalog.speechStreaming.first?.wireFormat, .maiRealtime)
        XCTAssertTrue(catalog.speechStreaming.contains { $0.model == "gpt-realtime-whisper" && $0.wireFormat == .openaiRealtime })
        XCTAssertTrue(catalog.speechStreaming.contains { $0.wireFormat == .speechUniversalV2 && $0.accountName == "demo-foundry-speech" })
        XCTAssertTrue(catalog.speechStreaming.contains { $0.wireFormat == .speechUniversalV2 && $0.accountName == "demo-speech-std" })

        // 3. Fast Transcription taxonomy (enhanced 2025-10-15 vs standard 2024-11-15 vs diarized vs whisper no-diarize)
        XCTAssertTrue(catalog.fastTranscription.contains {
            $0.accountName == "demo-foundry-speech" && $0.wireFormat == .fastTranscription && $0.supportsDiarization == true
        })
        XCTAssertTrue(catalog.fastTranscription.contains {
            $0.accountName == "demo-speech-std" && $0.wireFormat == .fastTranscriptionStandard && $0.supportsDiarization == true
        })
        XCTAssertFalse(catalog.fastTranscription.contains { $0.accountName == "demo-foundry-nospeech" && $0.wireFormat == .fastTranscription })
        XCTAssertTrue(catalog.fastTranscription.contains {
            $0.model == "gpt-4o-transcribe-diarize" && $0.wireFormat == .openaiAudio && $0.supportsDiarization == true
        })
        XCTAssertTrue(catalog.fastTranscription.contains {
            $0.model == "whisper-legacy" && $0.wireFormat == .openaiAudio && $0.supportsDiarization == false
        })

        // 4. AI Text & Vision filtering + custom Anthropic alias + privateOnly deprioritization
        let expectedText = Set(expected["aiTextModels"] as? [String] ?? [])
        XCTAssertEqual(Set(catalog.aiText.map(\.model)), expectedText)
        let expectedVision = Set(expected["aiVisionModels"] as? [String] ?? [])
        XCTAssertEqual(Set(catalog.aiVision.map(\.model)), expectedVision)

        let customClaude = try XCTUnwrap(catalog.aiText.first { $0.model == "my-prod-writer" })
        XCTAssertEqual(customClaude.wireFormat, .anthropic)
        XCTAssertEqual(customClaude.modelName, "claude-sonnet-5-5")

        // Verify custom Anthropic alias routes to /anthropic/v1/messages via persisted RoleBinding
        let d = freshDefaults()
        RoleSelectionStore.save(customClaude.toBinding(), for: .aiText, scope: .azure, d)
        XCTAssertEqual(TranslationSettings.api(for: "my-prod-writer", defaults: d), "anthropic")
        XCTAssertEqual(CaptionTranslator.llmURL(model: "my-prod-writer", endpoint: customClaude.endpoint, wireFormat: customClaude.wireFormat)?.absoluteString,
                       "https://demo-foundry-speech.cognitiveservices.azure.com/anthropic/v1/messages")

        // Private-only OpenAI account is tagged & ranked below public deployments
        let privateGpt = try XCTUnwrap(catalog.aiText.first { $0.model == "gpt-5.5" })
        XCTAssertTrue(privateGpt.privateOnly)
        XCTAssertGreaterThan(privateGpt.priority, 100)

        // 5. Filtered deployment audit trail matches exact reasons
        let expectedFiltered = try XCTUnwrap(expected["filteredDeployments"] as? [String: String])
        let actualFiltered = Dictionary(uniqueKeysWithValues: catalog.filteredDeployments.map { ($0.deploymentName, $0.reason.rawValue) })
        XCTAssertEqual(actualFiltered, expectedFiltered)
    }

    // MARK: Gateway /v1/models Classification

    func testClassifyGatewayModels() {
        let models = [
            "claude-sonnet-5-5",
            "gpt-5.4-mini",
            "MAI-Transcribe-2-Streaming",
            "gpt-realtime-whisper",
            "mai-transcribe-2.5",
            "whisper-1",
            "text-embedding-3-large",
            "tts-1-hd",
            "dall-e-3",
            "deepseek-r1"
        ]
        let cat = AzureResourceDiscovery.classifyGateway(endpoint: "https://gw.contoso.example/v1", models: models)
        XCTAssertEqual(cat.speechStreaming.first?.model, "MAI-Transcribe-2-Streaming")
        XCTAssertEqual(cat.speechStreaming.first?.wireFormat, .maiRealtime)
        XCTAssertTrue(cat.speechStreaming.contains { $0.model == "gpt-realtime-whisper" && $0.wireFormat == .openaiRealtime })

        XCTAssertEqual(cat.fastTranscription.first?.model, "mai-transcribe-2.5")
        XCTAssertEqual(cat.fastTranscription.first?.wireFormat, .fastTranscription)
        XCTAssertTrue(cat.fastTranscription.contains { $0.model == "whisper-1" && $0.wireFormat == .openaiAudio })

        XCTAssertTrue(cat.aiText.contains { $0.model == "claude-sonnet-5-5" && $0.wireFormat == .anthropic })
        XCTAssertTrue(cat.aiText.contains { $0.model == "gpt-5.4-mini" && $0.wireFormat == .openai })
        XCTAssertTrue(cat.aiText.contains { $0.model == "deepseek-r1" && $0.wireFormat == .openai })
        XCTAssertFalse(cat.aiText.contains { $0.model == "text-embedding-3-large" })
        XCTAssertFalse(cat.aiText.contains { $0.model == "tts-1-hd" })
        XCTAssertFalse(cat.aiText.contains { $0.model == "dall-e-3" })

        XCTAssertTrue(cat.aiVision.contains { $0.model == "claude-sonnet-5-5" })
        XCTAssertTrue(cat.aiVision.contains { $0.model == "gpt-5.4-mini" })
        XCTAssertFalse(cat.aiVision.contains { $0.model == "deepseek-r1" })
    }

    // MARK: Endpoint Helpers

    func testAzureEndpointHelper() {
        XCTAssertEqual(AzureEndpointHelper.resourceBase("https://demo-foundry.cognitiveservices.azure.com/openai/v1/"),
                       "https://demo-foundry.cognitiveservices.azure.com")
        XCTAssertEqual(AzureEndpointHelper.host(of: "https://demo-speech.cognitiveservices.azure.com/"),
                       "demo-speech.cognitiveservices.azure.com")
        XCTAssertEqual(AzureEndpointHelper.servicesAIHost(from: "https://demo-foundry.cognitiveservices.azure.com"),
                       "demo-foundry.services.ai.azure.com")
        XCTAssertEqual(AzureEndpointHelper.openAIHost(from: "https://demo-foundry.cognitiveservices.azure.com"),
                       "demo-foundry.openai.azure.com")
        XCTAssertEqual(AzureEndpointHelper.customSubdomain(of: "https://demo-foundry.services.ai.azure.com"),
                       "demo-foundry")
        XCTAssertEqual(CaptionTranslator.llmURL(model: "claude-sonnet-5-5", endpoint: "https://demo-foundry.cognitiveservices.azure.com")?.absoluteString,
                       "https://demo-foundry.cognitiveservices.azure.com/anthropic/v1/messages")
        XCTAssertEqual(CaptionTranslator.llmURL(model: "gpt-5.4-mini", endpoint: "https://demo-foundry.cognitiveservices.azure.com")?.absoluteString,
                       "https://demo-foundry.cognitiveservices.azure.com/openai/v1/chat/completions")
    }

    // MARK: Persistence & Cross-Resource Routing

    func testRoleSelectionStoreIsolationAndCrossResourceWiring() throws {
        let d = freshDefaults()
        RoleSelectionStore.setSubscription(demoSub1, d)
        XCTAssertEqual(RoleSelectionStore.subscription(d), demoSub1)

        let textBinding = RoleBinding(endpoint: "https://demo-foundry-a.cognitiveservices.azure.com",
                                      model: "claude-sonnet-5-5", wireFormat: .anthropic, displayName: "claude-sonnet-5-5")
        let visionBinding = RoleBinding(endpoint: "https://demo-foundry-b.cognitiveservices.azure.com",
                                        model: "gpt-5.4-mini", wireFormat: .openai, displayName: "gpt-5.4-mini")
        let streamBinding = RoleBinding(endpoint: "https://demo-speech-c.cognitiveservices.azure.com",
                                        model: "mai-transcribe-2-streaming", wireFormat: .maiRealtime, displayName: "mai-transcribe-2-streaming")
        let fastBinding = RoleBinding(endpoint: "https://demo-speech-d.cognitiveservices.azure.com",
                                      model: "mai-transcribe-2.5", wireFormat: .fastTranscription, displayName: "mai-transcribe-2.5")

        RoleSelectionStore.save(textBinding, for: .aiText, scope: .azure, d)
        RoleSelectionStore.save(visionBinding, for: .aiVision, scope: .azure, d)
        RoleSelectionStore.save(streamBinding, for: .speechStreaming, scope: .azure, d)
        RoleSelectionStore.save(fastBinding, for: .fastTranscription, scope: .azure, d)

        // Gateway scope stays completely separate
        let gwText = RoleBinding(endpoint: "https://gw.contoso.example", model: "gpt-5.4", wireFormat: .openai, displayName: "gpt-5.4")
        RoleSelectionStore.save(gwText, for: .aiText, scope: .gateway, d)
        XCTAssertEqual(RoleSelectionStore.load(.aiText, scope: .azure, d)?.model, "claude-sonnet-5-5")
        XCTAssertEqual(RoleSelectionStore.load(.aiText, scope: .gateway, d)?.model, "gpt-5.4")

        // Verify downstream consumers pick up the persisted cross-resource bindings
        let comp = CompanionSettings.load(d)
        XCTAssertEqual(comp.endpoint, "https://demo-foundry-a.cognitiveservices.azure.com")
        XCTAssertEqual(comp.recapModel, "claude-sonnet-5-5")
        XCTAssertEqual(comp.subscription, demoSub1)

        let trans = TranslationSettings.load(d)
        XCTAssertEqual(trans.llmEndpoint, "https://demo-foundry-a.cognitiveservices.azure.com")
        XCTAssertEqual(trans.llmModel, "claude-sonnet-5-5")

        let rt = RealtimeSettings.load(d)
        XCTAssertEqual(rt.host, "demo-speech-c.services.ai.azure.com")
        XCTAssertEqual(rt.model, "mai-transcribe-2-streaming")
        XCTAssertEqual(rt.rate, 24000)
        XCTAssertEqual(rt.subscription, demoSub1)

        let post = try XCTUnwrap(PostTranscript.AzureOptions.load(d))
        XCTAssertEqual(post.host, "demo-speech-d.cognitiveservices.azure.com")
        XCTAssertEqual(post.subscription, demoSub1)

        XCTAssertEqual(ScreenReader.model(d), "gpt-5.4-mini")
    }

    func testApplyDefaultsPreservesExistingValidSelection() {
        let d = freshDefaults()
        let cat = AzureResourceDiscovery.classifyGateway(endpoint: "https://gw.contoso.example",
                                                         models: ["claude-sonnet-5-5", "gpt-5.4-mini", "mai-transcribe-2.5", "mai-transcribe-2-streaming"])
        let custom = RoleBinding(endpoint: "https://gw.contoso.example", model: "gpt-5.4-mini", wireFormat: .openai, displayName: "gpt-5.4-mini")
        RoleSelectionStore.save(custom, for: .aiText, scope: .gateway, d)

        let applied = RoleSelectionStore.applyDefaults(from: cat, scope: .gateway, d)
        XCTAssertEqual(applied[.aiText]?.model, "gpt-5.4-mini", "已选的有效模型不应被覆盖")
        XCTAssertEqual(applied[.speechStreaming]?.model, "mai-transcribe-2-streaming", "未选的桶应自动填入默认选项")
        XCTAssertEqual(applied[.fastTranscription]?.model, "mai-transcribe-2.5")
        XCTAssertNotNil(applied[.aiVision])
    }

    /// 只读联调冒烟测试（仅当设置 AIME_LIVE_AZ_SMOKE=1 时执行）：只输出数量与分类统计，不打印任何订阅 ID、账号或资源名。
    func testLiveAzureCLIDiscoverySmoke() async throws {
        guard ProcessInfo.processInfo.environment["AIME_LIVE_AZ_SMOKE"] == "1" else {
            throw XCTSkip("仅在 AIME_LIVE_AZ_SMOKE=1 时执行本机只读 Azure CLI 发现冒烟测试")
        }
        let status = await AzureResourceDiscovery.checkCLIStatus()
        guard case .loggedIn(let current, let subs) = status else {
            return XCTFail("Azure CLI 未登录或不可用：\(status)")
        }
        let catalog = try await AzureResourceDiscovery.discover(subscriptionId: current.id)
        let anthropicCount = catalog.aiText.filter { $0.wireFormat == .anthropic }.count
        let openaiCount = catalog.aiText.filter { $0.wireFormat == .openai }.count
        let maiStreamCount = catalog.speechStreaming.filter { $0.wireFormat == .maiRealtime }.count
        let oaiStreamCount = catalog.speechStreaming.filter { $0.wireFormat == .openaiRealtime }.count
        let speechV2Count = catalog.speechStreaming.filter { $0.wireFormat == .speechUniversalV2 }.count
        print("LIVE_AZ_SMOKE_COUNTS: subscriptions=\(subs.count) accounts=\(catalog.accountCount) deployments=\(catalog.deploymentCount) "
              + "speechStreaming=\(catalog.speechStreaming.count) (speechV2=\(speechV2Count), mai=\(maiStreamCount), openaiRealtime=\(oaiStreamCount)) "
              + "fastTranscription=\(catalog.fastTranscription.count) "
              + "aiText=\(catalog.aiText.count) (anthropic=\(anthropicCount), openai=\(openaiCount)) "
              + "aiVision=\(catalog.aiVision.count)")
        XCTAssertGreaterThan(subs.count, 0)
        XCTAssertGreaterThan(catalog.accountCount, 0)
    }

    func testLiveProbeHelpersAndEffortRules() throws {
        // 1. tinySilentWAV produces valid 44-byte RIFF/WAVE header + 8000 bytes 16kHz mono PCM
        let wav = AzureResourceDiscovery.tinySilentWAV()
        XCTAssertEqual(wav.count, 8044)
        XCTAssertEqual(String(data: wav.prefix(4), encoding: .ascii), "RIFF")
        XCTAssertEqual(String(data: wav.subdata(in: 8 ..< 12), encoding: .ascii), "WAVE")

        // 2. tinyProbePNGBase64 decodes to a valid 32×32 PNG (>=512 px for xAI Grok)
        let png = try XCTUnwrap(Data(base64Encoded: AzureResourceDiscovery.tinyProbePNGBase64))
        XCTAssertEqual(Array(png.prefix(8)), [0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A])
        let width = png[16..<20].reduce(0) { ($0 << 8) | Int($1) }
        let height = png[20..<24].reduce(0) { ($0 << 8) | Int($1) }
        XCTAssertEqual(width, 32)
        XCTAssertEqual(height, 32)

        // 2b. Azure OpenAI Audio deployment-scoped URL & multipart fileField="file"
        let audioURL = PostTranscript.azureOpenAIAudioURL(endpoint: "https://demo-foundry.cognitiveservices.azure.com/openai/v1/",
                                                          deployment: "whisper")
        XCTAssertEqual(audioURL?.absoluteString,
                       "https://demo-foundry.cognitiveservices.azure.com/openai/deployments/whisper/audio/transcriptions?api-version=2024-06-01")
        let tmpWav = FileManager.default.temporaryDirectory.appendingPathComponent("tapemeet-probe-\(UUID().uuidString).wav")
        try wav.write(to: tmpWav)
        defer { try? FileManager.default.removeItem(at: tmpWav) }
        let mpReq = try PostTranscript.multipart(url: try XCTUnwrap(audioURL),
                                                 fields: [("response_format", "verbose_json")],
                                                 audio: tmpWav,
                                                 fileField: "file")
        let mpBody = String(decoding: mpReq.httpBody ?? Data(), as: UTF8.self)
        XCTAssertTrue(mpBody.contains("name=\"file\""))
        XCTAssertTrue(mpBody.contains("Content-Type: audio/wav"))

        // 3. Structured HTTP error parsing
        let unknownModelErr = Data(#"{"error":{"code":"unknown_model","message":"Unknown model"}}"#.utf8)
        let parsed400 = AzureResourceDiscovery.parseHTTPError(status: 400, data: unknownModelErr)
        XCTAssertEqual(parsed400.short, "400 unknown_model")
        XCTAssertTrue(parsed400.detail.contains("unknown_model"))

        let parsed403 = AzureResourceDiscovery.parseHTTPError(status: 403, data: Data(#"{"error":{"message":"Forbidden"}}"#.utf8))
        XCTAssertEqual(parsed403.short, "403 缺少权限")
        XCTAssertTrue(parsed403.detail.contains("Cognitive Services User"))

        let parsed429 = AzureResourceDiscovery.parseHTTPError(status: 429, data: Data())
        XCTAssertEqual(parsed429.short, "429 限流")

        // 4. Reasoning effort rules (gpt-6.2* must use "low", never "none")
        XCTAssertEqual(TranslationSettings.effort(for: "gpt-6.2-astra"), "low")
        XCTAssertEqual(TranslationSettings.effort(for: "gpt-6.2-sol"), "low")
        XCTAssertEqual(TranslationSettings.effort(for: "gpt-5.5"), "none")
        XCTAssertEqual(TranslationSettings.effort(for: "gpt-6-luna-dz"), "none")
        XCTAssertEqual(TranslationSettings.effort(for: "claude-sonnet-5-5"), "between_tools")
        XCTAssertNil(TranslationSettings.effort(for: "kimi-k2.6"))

        // 5. LiveVerificationReport counters
        let report = AzureResourceDiscovery.LiveVerificationReport(
            buckets: [
                .speechStreaming: .init(ok: true, statusCode: 101, seconds: 0.9, summary: "0.9s", detail: "ok"),
                .fastTranscription: .init(ok: true, statusCode: 200, seconds: 0.7, summary: "0.7s", detail: "ok"),
                .aiText: .init(ok: false, statusCode: 400, seconds: 0.5, summary: "400 unknown_model", detail: "bad"),
                .aiVision: .init(ok: true, statusCode: 200, seconds: 1.2, summary: "1.2s", detail: "ok"),
            ]
        )
        XCTAssertEqual(report.passedCount, 3)
        XCTAssertEqual(report.failedCount, 1)
        XCTAssertEqual(report.totalCount, 4)

        // 6. OpenAI Audio response_format + form fields (diarize rejects prompt & requires chunking_strategy=auto)
        XCTAssertEqual(PostTranscript.openAIAudioResponseFormat(for: "whisper"), "verbose_json")
        XCTAssertEqual(PostTranscript.openAIAudioResponseFormat(for: "gpt-4o-transcribe"), "json")
        XCTAssertEqual(PostTranscript.openAIAudioResponseFormat(for: "gpt-transcribe"), "json")
        XCTAssertEqual(PostTranscript.openAIAudioResponseFormat(for: "gpt-4o-transcribe-diarize"), "diarized_json")

        let diarizeFields = Dictionary(uniqueKeysWithValues: PostTranscript.openAIAudioFormFields(
            model: "gpt-4o-transcribe-diarize", phrases: ["Fabric", "Azure"]
        ))
        XCTAssertEqual(diarizeFields["response_format"], "diarized_json")
        XCTAssertEqual(diarizeFields["chunking_strategy"], "auto")
        XCTAssertNil(diarizeFields["prompt"], "diarize 模型必须省略 prompt 参数")

        let gptFields = Dictionary(uniqueKeysWithValues: PostTranscript.openAIAudioFormFields(
            model: "gpt-4o-transcribe", phrases: ["Fabric", "Azure"]
        ))
        XCTAssertEqual(gptFields["response_format"], "json")
        XCTAssertNil(gptFields["chunking_strategy"])
        XCTAssertEqual(gptFields["prompt"], "Fabric, Azure")

        let whisperFields = Dictionary(uniqueKeysWithValues: PostTranscript.openAIAudioFormFields(
            model: "whisper", phrases: ["Fabric"]
        ))
        XCTAssertEqual(whisperFields["response_format"], "verbose_json")
        XCTAssertEqual(whisperFields["prompt"], "Fabric")
    }

    /// 真实端到端 4 能力桶 + Translator 实测（仅当设置 AIME_LIVE_AZ_SMOKE=1 时执行；只输出状态码与耗时，不打印账号/订阅/资源名）。
    func testLiveAzureCLIVerifyAllSmoke() async throws {
        guard ProcessInfo.processInfo.environment["AIME_LIVE_AZ_SMOKE"] == "1" else {
            throw XCTSkip("仅在 AIME_LIVE_AZ_SMOKE=1 时执行真实端到端连接验证")
        }
        let status = await AzureResourceDiscovery.checkCLIStatus()
        guard case .loggedIn(let current, _) = status else {
            return XCTFail("Azure CLI 未登录或不可用")
        }
        let catalog = try await AzureResourceDiscovery.discover(subscriptionId: current.id)
        var bindings: [CapabilityBucket: RoleBinding] = [:]
        for bucket in CapabilityBucket.allCases {
            if let top = catalog.options(for: bucket).first {
                bindings[bucket] = top.toBinding()
            }
        }
        let report = await AzureResourceDiscovery.verifyAll(
            bindings: bindings,
            scope: .azure,
            subscription: current.id,
            translatorEndpoint: catalog.translatorEndpoint
        )
        for bucket in CapabilityBucket.allCases {
            if let r = report.buckets[bucket] {
                print("LIVE_VERIFY bucket=\(bucket.rawValue) ok=\(r.ok) status=\(r.statusCode ?? -1) summary=\(r.summary)")
            }
        }
        if let tr = report.translator {
            print("LIVE_VERIFY bucket=translator ok=\(tr.ok) status=\(tr.statusCode ?? -1) summary=\(tr.summary)")
        }
        XCTAssertGreaterThan(report.totalCount, 0)
        XCTAssertEqual(report.failedCount, 0, "所有推荐能力桶均应实测通过")
        if let tr = report.translator {
            XCTAssertTrue(tr.ok, "自动发现的 Translator 端点应实测通过")
        }
    }

    /// 全量逐一实测：对当前订阅发现的每一个可选项调用生产代码 `verifyBinding`（仅在 AIME_LIVE_AZ_SMOKE=1 时执行；不打印任何账号/订阅/资源名）。
    func testLiveAzureCLIVerifyEveryDiscoveredOption() async throws {
        guard ProcessInfo.processInfo.environment["AIME_LIVE_AZ_SMOKE"] == "1" else {
            throw XCTSkip("仅在 AIME_LIVE_AZ_SMOKE=1 时执行全量逐一模型实测")
        }
        let status = await AzureResourceDiscovery.checkCLIStatus()
        guard case .loggedIn(let current, _) = status else {
            return XCTFail("Azure CLI 未登录或不可用")
        }
        let catalog = try await AzureResourceDiscovery.discover(subscriptionId: current.id)
        for bucket in CapabilityBucket.allCases {
            let opts = catalog.options(for: bucket)
            var passed = 0
            for (idx, opt) in opts.enumerated() {
                let res = await AzureResourceDiscovery.verifyBinding(
                    bucket: bucket,
                    binding: opt.toBinding(),
                    scope: .azure,
                    subscription: current.id
                )
                if res.ok { passed += 1 }
                print("LIVE_EVERY bucket=\(bucket.rawValue) #\(idx + 1)/\(opts.count) model=\(opt.model) wire=\(opt.wireFormat.rawValue) ok=\(res.ok) status=\(res.statusCode ?? -1) summary=\(res.summary)")
            }
            print("LIVE_EVERY_SUMMARY bucket=\(bucket.rawValue) passed=\(passed)/\(opts.count)")
            XCTAssertGreaterThan(passed, 0, "\(bucket.rawValue) 至少应有一个选项实测通过")
            // Speech streaming & Fast transcription (including whisper) must be 100% pass after deployment-scoped fix
            if bucket == .speechStreaming || bucket == .fastTranscription {
                XCTAssertEqual(passed, opts.count, "\(bucket.rawValue) 中所有发现选项均应 100% 实测通过")
            }
            // Vision (including grok-4.6 with 32x32 PNG) must be 100% pass
            if bucket == .aiVision {
                XCTAssertEqual(passed, opts.count, "aiVision 中所有发现选项（含 grok-4.6）均应 100% 实测通过")
            }
        }
    }

    /// 全链路真实功能端到端验证（仅当设置 AIME_LIVE_E2E=1 时执行；不打印任何订阅/账号/资源名）：
    /// 1. 实时字幕流式识别（AzureCaptioner 真实语音流）
    /// 2. 实时双语翻译（CaptionTranslator：Azure Translator 快译 + LLM 上下文精译）
    /// 3. 会后精转（PostTranscript：MAI-Transcribe-2.5 + whisper 部署级路由）
    /// 4. 会中 AI 助手（MeetingCompanion：到哪了/章节/脑图 + 自由追问 Q&A）
    /// 5. 共享屏幕视觉解读（ScreenReader：本机 OCR + Azure Vision 识图）
    /// 6. 会议纪要导出与原话检索（MeetingSummary Markdown）
    func testLiveTapeMeetFullFeaturePipeline() async throws {
        guard ProcessInfo.processInfo.environment["AIME_LIVE_E2E"] == "1" else {
            throw XCTSkip("仅在 AIME_LIVE_E2E=1 时执行全链路真实功能端到端测试")
        }
        let status = await AzureResourceDiscovery.checkCLIStatus()
        guard case .loggedIn(let current, _) = status else {
            return XCTFail("Azure CLI 未登录")
        }
        let catalog = try await AzureResourceDiscovery.discover(subscriptionId: current.id)
        let speechOpt = try XCTUnwrap(catalog.speechStreaming.first { $0.wireFormat == .speechUniversalV2 })
        let maiOpt = try XCTUnwrap(catalog.fastTranscription.first { $0.wireFormat == .fastTranscription })
        let whisperOpt = catalog.fastTranscription.first { $0.wireFormat == .openaiAudio }
        let textOpt = try XCTUnwrap(catalog.aiText.first)
        let visionOpt = try XCTUnwrap(catalog.aiVision.first)
        let translatorEp = try XCTUnwrap(catalog.translatorEndpoint)

        // 生成一段真实英语朗读 16kHz mono WAV（用 macOS say + afconvert）
        let tmpDir = FileManager.default.temporaryDirectory.appendingPathComponent("tapemeet-e2e-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: tmpDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmpDir) }
        let aiffURL = tmpDir.appendingPathComponent("speech.aiff")
        let wavURL = tmpDir.appendingPathComponent("speech16k.wav")
        let flacURL = tmpDir.appendingPathComponent("speech16k.flac")
        func runTool(_ path: String, _ args: [String]) throws {
            let p = Process()
            p.executableURL = URL(fileURLWithPath: path)
            p.arguments = args
            try p.run(); p.waitUntilExit()
            XCTAssertEqual(p.terminationStatus, 0, "\(path) exited \(p.terminationStatus)")
        }
        try runTool("/usr/bin/say", ["-v", "Samantha", "-o", aiffURL.path,
                                      "Hello TapeMeet. Next quarter we will ship the Android client and finalize the budget."])
        try runTool("/usr/bin/afconvert", ["-f", "WAVE", "-d", "LEI16@16000", "-c", "1", aiffURL.path, wavURL.path])
        try runTool("/usr/bin/afconvert", ["-f", "flac", "-d", "flac", wavURL.path, flacURL.path])

        // 1. 实时字幕流式识别（AzureCaptioner）
        actor CaptionCollector {
            var texts: [String] = []
            func add(_ t: String) { texts.append(t) }
            func all() -> [String] { texts }
        }
        let collector = CaptionCollector()
        let capSettings = CaptionSettings(
            engine: "azure",
            endpoint: AzureEndpointHelper.host(of: speechOpt.endpoint),
            subscription: current.id,
            locale: "en-US",
            tokenEndpoint: nil
        )
        let captioner = AzureCaptioner(settings: capSettings, handler: { cap in
            Task { await collector.add(cap.text) }
        }, onGiveUp: { src, err in
            print("E2E_1_CAPTION_GIVEUP src=\(src.rawValue) err=\(err.localizedDescription)")
        })
        try await captioner.start(settings: capSettings)
        // Give Azure Speech WebSocket (issueToken + 301 redirect -> 101) time to establish before streaming
        try await Task.sleep(nanoseconds: 2_000_000_000)
        let wavData = try Data(contentsOf: wavURL)
        let pcmData = wavData.dropFirst(44) // skip 44-byte RIFF/WAVE header
        let samples: [Float] = pcmData.withUnsafeBytes { raw in
            let i16 = raw.bindMemory(to: Int16.self)
            return i16.map { Float($0) / 32768.0 }
        }
        let sink = captioner.sink(for: .remote)
        let chunk = 1600 // 100ms at 16kHz
        for start in stride(from: 0, to: samples.count, by: chunk) {
            let end = min(start + chunk, samples.count)
            sink(LiveAudioBuffer(samples: Array(samples[start..<end]), channelCount: 1, sampleRate: 16000, hostTime: 0))
            try await Task.sleep(nanoseconds: 80_000_000) // near real-time 100ms chunks
        }
        // Append 2s silence and wait up to 8s for Azure Speech phrase finalization
        let silence = [Float](repeating: 0, count: 1600)
        for _ in 0..<20 {
            sink(LiveAudioBuffer(samples: silence, channelCount: 1, sampleRate: 16000, hostTime: 0))
            try await Task.sleep(nanoseconds: 100_000_000)
            if !(await collector.all()).isEmpty { break }
        }
        for _ in 0..<40 {
            if !(await collector.all()).isEmpty { break }
            try await Task.sleep(nanoseconds: 200_000_000)
        }
        captioner.stop()
        let liveTexts = await collector.all()
        print("E2E_1_LIVE_CAPTIONS count=\(liveTexts.count) sample=\(liveTexts.last ?? "<none>")")
        XCTAssertFalse(liveTexts.isEmpty, "Azure Speech Universal v2 实时流式字幕应识别出真实语音")

        // 2. 实时双语翻译（Azure Translator + LLM 精译）
        let trSettings = TranslationSettings(
            mode: "zh-Hans",
            engine: "llm",
            endpoint: AzureEndpointHelper.host(of: translatorEp),
            llmEndpoint: textOpt.endpoint,
            llmModel: textOpt.model,
            llmTimeout: 10,
            subscription: current.id
        )
        let translator = CaptionTranslator(settings: trSettings)
        let probe = await translator.probe("Next quarter we will ship the Android client and finalize the budget.", to: "zh-Hans")
        print("E2E_2_TRANSLATE quick=\(probe.quick ?? "<nil>") refined=\(probe.refined ?? "<nil>") quickSec=\(String(format: "%.2f", probe.quickSeconds)) refinedSec=\(String(format: "%.2f", probe.refinedSeconds)) err=\(probe.error ?? "none")")
        XCTAssertNotNil(probe.quick, "Azure Translator 快译应返回译文")
        XCTAssertNotNil(probe.refined, "Azure LLM 上下文精译应返回译文")

        // 3. 会后精转（MAI-Transcribe-2.5 + whisper）
        var azOpts = PostTranscript.AzureOptions()
        azOpts.host = AzureEndpointHelper.host(of: maiOpt.endpoint)
        azOpts.subscription = current.id
        let maiHeard = try await PostTranscript.azure(azOpts, phrases: ["TapeMeet", "Android"])(wavURL)
        print("E2E_3a_MAI_FAST pieces=\(maiHeard.pieces.count) text=\(maiHeard.text)")
        XCTAssertFalse(maiHeard.text.isEmpty, "MAI-Transcribe-2.5 应对真实音频返回转写文本")

        if let wOpt = whisperOpt, let wURL = PostTranscript.azureOpenAIAudioURL(endpoint: wOpt.endpoint, deployment: wOpt.model) {
            let wHeard = try await PostTranscript.openAIAudio(url: wURL, model: wOpt.model, phrases: ["TapeMeet"]) {
                try await AzureCLIToken.shared.token(subscription: current.id)
            }(wavURL)
            print("E2E_3b_WHISPER pieces=\(wHeard.pieces.count) text=\(wHeard.text)")
            XCTAssertFalse(wHeard.text.isEmpty, "Azure OpenAI whisper 部署应对真实音频返回转写文本")
        }

        // 4. 会中 AI 助手（到哪了 + 脑图 + 自由追问 Q&A）
        let compSettings = CompanionSettings(
            mentions: true,
            notify: false,
            endpoint: textOpt.endpoint,
            model: textOpt.model,
            subscription: current.id,
            recapModel: textOpt.model,
            autoAnswer: true,
            searchModel: textOpt.model
        )
        let companion = MeetingCompanion(settings: compSettings, names: ["Alex"], title: "TapeMeet 跨平台规划评审", attendees: ["Alex", "周明", "李娜"])
        let sampleLines: [(Bool, String, String)] = [
            (false, "周明", "目前 macOS 和 Windows 已经统一为 TapeMeet 品牌，支持 Azure AAD 零 Key 登录。"),
            (true, "我", "对，接下来我们要规划 Android 客户端，复用同一套 Azure 发现和转写协议。"),
            (false, "李娜", "Android 版预计需要多久可以出 Beta？预算大概怎么安排？"),
            (true, "我", "Android Beta 预计 6 周内完成，我本周五把技术方案和预算表发给大家。")
        ]
        for (i, (me, who, txt)) in sampleLines.enumerated() {
            _ = await companion.add(Caption(source: me ? .me : .remote, text: txt, isFinal: true, seconds: 2, speaker: me ? nil : who), at: Double(i) * 30 + 10)
        }
        let state = await companion.refresh(force: true)
        print("E2E_4a_COMPANION topic=\(state.topic) chapters=\(state.chapters.count) decided=\(state.decided.count) todos=\(state.todos.count) hasMap=\(state.map != nil)")
        XCTAssertFalse(state.topic.isEmpty || state.brief.isEmpty, "会中助手应产出真实主题与概要")
        let qa = await companion.askQuestion("Android Beta 预计多久完成？谁来发方案？")
        print("E2E_4b_COMPANION_QA answer=\(qa.answer.prefix(120))")
        XCTAssertFalse(qa.answer.isEmpty, "会中助手 Q&A 应产出真实回答")

        // 5. 共享屏幕视觉解读（本机 OCR + Azure Vision AI）
        let slideW = 640, slideH = 360
        let cs = CGColorSpaceCreateDeviceRGB()
        let ctx = try XCTUnwrap(CGContext(data: nil, width: slideW, height: slideH, bitsPerComponent: 8,
                                          bytesPerRow: 0, space: cs, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
        ctx.setFillColor(red: 0.14, green: 0.08, blue: 0.28, alpha: 1)
        ctx.fill(CGRect(x: 0, y: 0, width: slideW, height: slideH))
        ctx.setFillColor(red: 0.96, green: 0.95, blue: 1.0, alpha: 1)
        ctx.fill(CGRect(x: 40, y: 40, width: 560, height: 280))
        ctx.setFillColor(red: 0.36, green: 0.24, blue: 0.72, alpha: 1)
        ctx.fill(CGRect(x: 60, y: 240, width: 220, height: 50))
        let cgImg = try XCTUnwrap(ctx.makeImage())
        let jpeg = try XCTUnwrap(ScreenReader.jpeg(cgImg, maxSide: 640, quality: 0.85))
        let look = ScreenReader.azure(model: visionOpt.model, endpoint: visionOpt.endpoint, subscription: current.id)
        let visionRaw = try await look(ScreenReader.system, ScreenReader.userText(meeting: "TapeMeet 规划", previous: nil, ocr: "TapeMeet Architecture", captions: "我们在评审跨端方案"), jpeg)
        print("E2E_5_SCREEN_VISION reply=\(visionRaw.prefix(160))")
        var page = ScreenPage(id: 1, no: 1, at: 10, file: "p1.jpg", ocr: "TapeMeet Architecture")
        XCTAssertTrue(ScreenReader.parse(visionRaw, into: &page), "ScreenReader 视觉模型应输出可解析的 JSON 页面结构")

        // 6. 会议纪要 Markdown 导出
        let summaryBody = await companion.summarySection(post: true) + "\n\n" + (await companion.qaSection())
        let segs: [PostTranscript.Segment] = maiHeard.pieces.isEmpty
            ? [.init(at: 0, me: false, who: "对方", text: maiHeard.text)]
            : maiHeard.pieces.map { .init(at: $0.offset, me: false, who: $0.speaker.map { "说话人\($0)" } ?? "对方", text: $0.text) }
        let mdURL = try XCTUnwrap(MeetingSummary.write(title: "TapeMeet 跨平台规划评审", app: "Microsoft Teams", started: Date(), stem: "20261210_e2e", dir: tmpDir, body: summaryBody, post: segs, live: []))
        let mdContent = try String(contentsOf: mdURL, encoding: .utf8)
        print("E2E_6_SUMMARY_MD bytes=\(mdContent.utf8.count) hasSummary=\(mdContent.contains("TapeMeet"))")
        XCTAssertTrue(mdContent.contains("TapeMeet"))
        XCTAssertGreaterThan(mdContent.utf8.count, 100)
    }
}
