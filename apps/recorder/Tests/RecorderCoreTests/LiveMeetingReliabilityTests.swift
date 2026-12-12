import Foundation
import XCTest
@testable import RecorderCore

/// 覆盖真实会议场景 4 项体验与可靠性修复的单元测试：
/// 1. Azure AI Foundry 资源原生 MAI-Transcribe-2-Streaming 发现、privateOnly 降权、区域直连 WS、DNS 快速降级、本机离线兜底；
/// 2. ScreenCaptureKit TCC 录屏权限拒绝精准识别与系统设置深链；
/// 3. 手动/一键录音会议 App 智能置顶与无声应用规避；
/// 4. MeetingWindowPicker 共享屏幕专窗优先自动切换。
final class LiveMeetingReliabilityTests: XCTestCase {

    // MARK: 1. Azure Streaming Discovery, PrivateOnly Ranking & DNS Fast-Fail

    func testDiscoverNativeMAIStreamingAndDemotePrivateOnly() {
        let publicFoundry = AzureCognitiveAccount(
            id: "/subscriptions/00000000-0000-0000-0000-000000000001/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/demo-pub",
            name: "demo-pub",
            kind: "AIServices",
            location: "swedencentral",
            endpoint: "https://demo-pub.cognitiveservices.azure.com/",
            customSubDomainName: "demo-pub",
            endpoints: [
                "Azure MAI Realtime API v1.0": "https://demo-pub.services.ai.azure.com/",
                "Speech Services Speech to Text": "https://demo-pub.cognitiveservices.azure.com/",
                "Speech Services Speech to Text 2025-10-15": "https://demo-pub.cognitiveservices.azure.com/",
                "Token": "https://demo-pub.cognitiveservices.azure.com/"
            ],
            publicNetworkAccess: "Enabled"
        )
        let privateFoundry = AzureCognitiveAccount(
            id: "/subscriptions/00000000-0000-0000-0000-000000000001/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/demo-priv",
            name: "demo-priv",
            kind: "AIServices",
            location: "eastus2",
            endpoint: "https://demo-priv.cognitiveservices.azure.com/",
            customSubDomainName: "demo-priv",
            endpoints: [
                "Azure MAI Realtime API v1.0": "https://demo-priv.services.ai.azure.com/",
                "Speech Services Speech to Text": "https://demo-priv.cognitiveservices.azure.com/",
                "Token": "https://demo-priv.cognitiveservices.azure.com/"
            ],
            publicNetworkAccess: "Disabled"
        )

        let noSpeechFoundry = AzureCognitiveAccount(
            id: "/subscriptions/00000000-0000-0000-0000-000000000001/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/demo-nospeech",
            name: "demo-nospeech",
            kind: "AIServices",
            location: "polandcentral",
            endpoint: "https://demo-nospeech.cognitiveservices.azure.com/",
            customSubDomainName: "demo-nospeech",
            endpoints: [
                "Azure MAI Realtime API v1.0": "https://demo-nospeech.services.ai.azure.com/"
            ],
            publicNetworkAccess: "Enabled"
        )

        XCTAssertTrue(publicFoundry.supportsMAIRealtime)
        XCTAssertTrue(privateFoundry.isPrivateOnly)
        XCTAssertFalse(noSpeechFoundry.supportsMAIRealtime, "不含 Speech Services STT 的区域不应误判支持 MAI Realtime 转写")

        let catalog = AzureResourceDiscovery.classifyAzure(
            accounts: [privateFoundry, noSpeechFoundry, publicFoundry],
            deploymentsByAccount: [:]
        )

        // 未部署 MAI-Transcribe-2-Streaming 的资源不得伪造免部署 maiRealtime（实测会触发 DeploymentNotFound），
        // 应稳定回落到公网 Azure Speech Universal v2，且所有 privateOnly 排在公网资源之后。
        XCTAssertFalse(catalog.speechStreaming.contains { $0.wireFormat == .maiRealtime }, "无真实部署时不应合成免部署 MAI Realtime")
        XCTAssertGreaterThanOrEqual(catalog.speechStreaming.count, 2)
        XCTAssertEqual(catalog.speechStreaming.first?.accountName, "demo-pub")
        XCTAssertEqual(catalog.speechStreaming.first?.wireFormat, .speechUniversalV2)

        let firstPrivateIdx = catalog.speechStreaming.firstIndex { $0.privateOnly } ?? -1
        let lastPublicIdx = catalog.speechStreaming.lastIndex { !$0.privateOnly } ?? -1
        XCTAssertTrue(lastPublicIdx >= 0 && firstPrivateIdx > lastPublicIdx, "仅内网资源必须排在所有公网资源之后")
    }

    func testDeployedMAITranscribeDeduplicatesNativeFallbackAndClassifiesMAIThinkingAndAudioTranscriptions() {
        let eastAcc = AzureCognitiveAccount(
            id: "/subscriptions/00000000-0000-0000-0000-000000000001/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/demo-east",
            name: "demo-east",
            kind: "AIServices",
            location: "eastus2",
            endpoint: "https://demo-east.cognitiveservices.azure.com/",
            customSubDomainName: "demo-east",
            endpoints: [
                "Azure MAI Realtime API v1.0": "https://demo-east.services.ai.azure.com/",
                "Speech Services Speech to Text": "https://demo-east.cognitiveservices.azure.com/",
                "Speech Services Speech to Text 2025-10-15": "https://demo-east.cognitiveservices.azure.com/",
                "Token": "https://demo-east.cognitiveservices.azure.com/"
            ],
            publicNetworkAccess: "Enabled"
        )
        let deps: [AzureDeployment] = [
            AzureDeployment(
                name: "MAI-Transcribe-2-Streaming",
                modelName: "MAI-Transcribe-2-Streaming",
                modelFormat: "Microsoft",
                skuName: "GlobalStandard",
                capabilities: ["audio": "true", "chatCompletion": "false", "realtimeTranscription": "true"]
            ),
            AzureDeployment(
                name: "MAI-Thinking-1",
                modelName: "MAI-Thinking-1",
                modelFormat: "Microsoft",
                skuName: "GlobalStandard",
                capabilities: ["chatCompletion": "true", "agentsV2": "true"]
            ),
            AzureDeployment(
                name: "gpt-live-transcribe",
                modelName: "gpt-live-transcribe",
                modelFormat: "OpenAI",
                skuName: "GlobalStandard",
                capabilities: ["chatCompletion": "false", "realtimeTranscription": "true"]
            ),
            AzureDeployment(
                name: "gpt-4o-transcribe",
                modelName: "gpt-4o-transcribe",
                modelFormat: "OpenAI",
                skuName: "GlobalStandard",
                capabilities: ["audio": "true", "audioTranscriptions": "true", "realtime": "true", "chatCompletion": "false"]
            ),
            AzureDeployment(
                name: "gpt-live-1.1",
                modelName: "gpt-live-1.1",
                modelFormat: "OpenAI",
                skuName: "GlobalStandard",
                capabilities: ["chatCompletion": "false", "realtimeLive": "true"]
            ),
        ]

        let catalog = AzureResourceDiscovery.classifyAzure(
            accounts: [eastAcc],
            deploymentsByAccount: [eastAcc.id: deps]
        )

        // 同资源已部署 MAI-Transcribe-2-Streaming 时，不再重复生成免部署版本，且已部署排首位（priority 8）
        let maiStreaming = catalog.speechStreaming.filter { $0.wireFormat == .maiRealtime }
        XCTAssertEqual(maiStreaming.count, 1)
        XCTAssertEqual(maiStreaming.first?.model, "MAI-Transcribe-2-Streaming")
        XCTAssertEqual(maiStreaming.first?.priority, 8)
        XCTAssertTrue(catalog.speechStreaming.contains { $0.model == "gpt-live-transcribe" && $0.wireFormat == .openaiRealtime })

        // gpt-4o-transcribe 虽然同时标了 realtime=true，但有 audioTranscriptions=true，不能被误过滤
        XCTAssertTrue(catalog.fastTranscription.contains { $0.model == "gpt-4o-transcribe" && $0.wireFormat == .openaiAudio })

        // MAI-Thinking-1 归入 aiText 且分组为 Microsoft MAI
        let maiText = catalog.aiText.first { $0.model == "MAI-Thinking-1" }
        XCTAssertNotNil(maiText)
        XCTAssertEqual(maiText?.group, "Microsoft MAI")

        // gpt-live-1.1（realtimeLive=true）归入 filteredDeployments
        XCTAssertTrue(catalog.filteredDeployments.contains { $0.modelName == "gpt-live-1.1" && $0.reason == .conversationalRealtime })
    }

    func testARMPaginationFollowsNextLinkForAccountsAndDeployments() async throws {
        let sub = "00000000-0000-0000-0000-000000000001"
        let page2AccURL = "https://management.azure.com/subscriptions/\(sub)/providers/Microsoft.CognitiveServices/accounts?api-version=2024-10-01&$skiptoken=page2"
        let page2DepURL = "https://management.azure.com/subscriptions/\(sub)/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/acc-page2/deployments?api-version=2024-10-01&$skiptoken=dep2"

        let accPage1 = Data("""
        {
          "value": [{
            "id": "/subscriptions/\(sub)/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/acc-page1",
            "name": "acc-page1", "kind": "AIServices", "location": "swedencentral",
            "properties": { "endpoint": "https://acc-page1.cognitiveservices.azure.com/", "customSubDomainName": "acc-page1" }
          }],
          "nextLink": "\(page2AccURL)"
        }
        """.utf8)
        let accPage2 = Data("""
        {
          "value": [{
            "id": "/subscriptions/\(sub)/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/acc-page2",
            "name": "acc-page2", "kind": "AIServices", "location": "eastus2",
            "properties": { "endpoint": "https://acc-page2.cognitiveservices.azure.com/", "customSubDomainName": "acc-page2" }
          }],
          "nextLink": "https://evil.example/hijack"
        }
        """.utf8)
        let depPage1 = Data("""
        {
          "value": [{
            "name": "MAI-Thinking-1",
            "sku": { "name": "GlobalStandard" },
            "properties": { "provisioningState": "Succeeded", "model": { "name": "MAI-Thinking-1", "format": "Microsoft" }, "capabilities": { "chatCompletion": "true" } }
          }],
          "nextLink": "\(page2DepURL)"
        }
        """.utf8)
        let depPage2 = Data("""
        {
          "value": [{
            "name": "MAI-Transcribe-2-Streaming",
            "sku": { "name": "GlobalStandard" },
            "properties": { "provisioningState": "Succeeded", "model": { "name": "MAI-Transcribe-2-Streaming", "format": "Microsoft" }, "capabilities": { "realtimeTranscription": "true" } }
          }]
        }
        """.utf8)
        let emptyDeps = Data("{\"value\":[]}".utf8)

        let fetcher: AzureResourceDiscovery.HTTPFetcher = { req in
            let u = req.url?.absoluteString ?? ""
            XCTAssertEqual(req.url?.host, "management.azure.com", "不得向非 management.azure.com 的 nextLink 发送 ARM 令牌")
            if u == page2AccURL { return (accPage2, 200) }
            if u.contains("/providers/Microsoft.CognitiveServices/accounts?api-version=") { return (accPage1, 200) }
            if u == page2DepURL { return (depPage2, 200) }
            if u.contains("/accounts/acc-page2/deployments") { return (depPage1, 200) }
            return (emptyDeps, 200)
        }

        let catalog = try await AzureResourceDiscovery.discover(subscriptionId: sub, armToken: "demo-token", fetcher: fetcher)
        XCTAssertEqual(catalog.accountCount, 2, "必须跟踪 ARM nextLink 拉全所有资源页")
        XCTAssertTrue(catalog.speechStreaming.contains { $0.accountName == "acc-page2" && $0.model == "MAI-Transcribe-2-Streaming" })
        XCTAssertTrue(catalog.aiText.contains { $0.accountName == "acc-page2" && $0.model == "MAI-Thinking-1" })
    }

    func testSpeechUniversalWSURLUsesRegionalHostWhenLocationValid() {
        let regional = AzureEndpointHelper.speechUniversalWSURL(
            endpoint: "https://demo-pub.cognitiveservices.azure.com",
            location: "swedencentral",
            locale: "zh-CN"
        )
        XCTAssertEqual(
            regional?.absoluteString,
            "wss://swedencentral.stt.speech.microsoft.com/speech/universal/v2?language=zh-CN"
        )

        let fallback = AzureEndpointHelper.speechUniversalWSURL(
            endpoint: "https://demo-pub.cognitiveservices.azure.com",
            location: "",
            locale: "en-US"
        )
        XCTAssertEqual(
            fallback?.absoluteString,
            "wss://demo-pub.cognitiveservices.azure.com/stt/speech/universal/v2?language=en-US"
        )
    }

    func testPermanentNetworkErrorClassification() {
        XCTAssertTrue(CaptionError.isPermanentNetworkError(URLError(.cannotFindHost)))
        XCTAssertTrue(CaptionError.isPermanentNetworkError(URLError(.dnsLookupFailed)))
        XCTAssertTrue(CaptionError.isPermanentNetworkError(URLError(.notConnectedToInternet)))
        XCTAssertTrue(CaptionError.isPermanentNetworkError(URLError(.cannotConnectToHost)))
        XCTAssertFalse(CaptionError.isPermanentNetworkError(URLError(.timedOut)))
        XCTAssertFalse(CaptionError.isPermanentNetworkError(URLError(.networkConnectionLost)))
    }

    func testLocalSpeechFallbackWorksInAzureScope() async {
        let d = UserDefaults(suiteName: "tapemeet-local-fallback-\(UUID().uuidString)")!
        let localFallback = RoleBinding(
            endpoint: "local://apple-speech",
            model: "apple-speech-local",
            wireFormat: .localSpeech,
            displayName: "Apple 本机离线语音（$0 兜底）"
        )
        RoleSelectionStore.save(localFallback, for: .speechStreaming, scope: .azure, d)
        XCTAssertEqual(d.string(forKey: "captionEngine"), "local")
        XCTAssertEqual(d.string(forKey: "captionRealtimeBackend"), "local")

        let probe = await AzureResourceDiscovery.verifyBinding(
            bucket: .speechStreaming,
            binding: localFallback,
            scope: .azure
        )
        XCTAssertTrue(probe.ok)
        XCTAssertEqual(probe.statusCode, 200)
    }

    // MARK: 2. Screen Recording TCC Permission Detection

    func testScreenCapturePermissionDeniedClassification() {
        let tccError = NSError(
            domain: "com.apple.ScreenCaptureKit.SCStreamErrorDomain",
            code: -3801,
            userInfo: [NSLocalizedDescriptionKey: "The user declined TCCs for application, window, display capture"]
        )
        let windowClosed = NSError(
            domain: "com.apple.ScreenCaptureKit.SCStreamErrorDomain",
            code: -3811,
            userInfo: [NSLocalizedDescriptionKey: "Stream stopped because window closed"]
        )
        XCTAssertTrue(ScreenCaptureErrorClassifier.isPermissionDenied(tccError))
        XCTAssertFalse(ScreenCaptureErrorClassifier.isPermissionDenied(windowClosed))
        XCTAssertEqual(
            ScreenCaptureErrorClassifier.privacySettingsURL.absoluteString,
            "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"
        )
        XCTAssertTrue(ScreenBlindReason.permissionDenied.status.contains("屏幕录制权限"))
        XCTAssertFalse(ScreenBlindReason.permissionDenied.status.contains("最小化"))
    }

    // MARK: 3. Smart Meeting Target App Ranking

    func testMeetingAppRankingPrioritizesMeetingAppsOverSilentApps() {
        let mail = RunningAppCandidate(pid: 101, name: "Mail", bundleID: "com.apple.mail")
        let finder = RunningAppCandidate(pid: 102, name: "Finder", bundleID: "com.apple.finder")
        let safari = RunningAppCandidate(pid: 103, name: "Safari", bundleID: "com.apple.Safari")
        let zoom = RunningAppCandidate(pid: 104, name: "zoom.us", bundleID: "us.zoom.xos")
        let teams = RunningAppCandidate(pid: 105, name: "Microsoft Teams", bundleID: "com.microsoft.teams2")

        XCTAssertTrue(MeetingAppRanking.isKnownMeetingApp(zoom))
        XCTAssertTrue(MeetingAppRanking.isKnownMeetingApp(teams))
        XCTAssertTrue(MeetingAppRanking.isLikelySilentApp(mail))
        XCTAssertTrue(MeetingAppRanking.isLikelySilentApp(finder))
        XCTAssertFalse(MeetingAppRanking.isLikelySilentApp(zoom))

        let sorted = MeetingAppRanking.sortForPicker([mail, safari, finder, zoom, teams])
        XCTAssertEqual(sorted.prefix(2).map(\.bundleID), ["com.microsoft.teams2", "us.zoom.xos"])
        XCTAssertEqual(sorted.last?.bundleID, "com.apple.mail")

        // 日历标题明确提到 Teams 时，即使 Zoom 也在运行，应优先选 Teams
        let calPick = MeetingAppRanking.preferredMeetingApp(
            from: [mail, zoom, teams],
            calendarTitle: "Q4 Architecture Review (Microsoft Teams)"
        )
        XCTAssertEqual(calPick?.bundleID, "com.microsoft.teams2")

        // 只有 Zoom 与无声 App 在运行时，自动锁住 Zoom
        let zoomPick = MeetingAppRanking.preferredMeetingApp(from: [mail, finder, zoom])
        XCTAssertEqual(zoomPick?.bundleID, "us.zoom.xos")
    }

    // MARK: 4. MeetingWindowPicker Shared-Screen Window Priority

    func testMeetingWindowPickerPrefersDedicatedScreenShareWindow() {
        let target = MeetingWindowPicker.Target(appName: "Zoom", pid: 500, bundleID: "us.zoom.xos")
        let lobby = MeetingWindowPicker.Candidate(
            id: 1, pid: 500, bundleID: "us.zoom.xos", owner: "zoom.us",
            title: "Zoom Workplace", width: 900, height: 650, onScreen: true
        )
        let meeting = MeetingWindowPicker.Candidate(
            id: 2, pid: 500, bundleID: "us.zoom.xos", owner: "zoom.us",
            title: "Zoom Meeting", width: 1280, height: 800, onScreen: true
        )
        let share = MeetingWindowPicker.Candidate(
            id: 3, pid: 500, bundleID: "us.zoom.xos", owner: "zoom.us",
            title: "Zoom - Screen Sharing", width: 1200, height: 760, onScreen: true
        )

        let picked = MeetingWindowPicker.pick([lobby, meeting, share], for: target)
        XCTAssertEqual(picked?.id, 3, "独立共享屏幕窗口应优先于普通会议主窗")
        XCTAssertTrue(
            MeetingWindowPicker.shouldSwitch(from: meeting, to: share, all: [lobby, meeting, share], target: target),
            "出现共享屏幕窗口时应自动从普通会议主窗切过去"
        )
    }

    // MARK: 4. Realtime Protocol Hardening & Cross-Platform Subtitle Exports

    func testRealtimeNegotiatedRateAndFatalFailoverCodes() {
        let ev16k: [String: Any] = ["type": "session.created", "session": ["audio": ["input": ["format": ["type": "audio/pcm", "rate": 16000]]]]]
        let ev24k: [String: Any] = ["type": "session.created", "session": ["audio": ["input": ["format": ["type": "audio/pcm", "rate": 24000]]]]]
        let evWeird: [String: Any] = ["type": "session.created", "session": ["audio": ["input": ["format": ["type": "audio/pcm", "rate": 8000]]]]]
        XCTAssertEqual(RealtimeLane.negotiatedRate(from: ev16k, fallback: 24000), 16000)
        XCTAssertEqual(RealtimeLane.negotiatedRate(from: ev24k, fallback: 16000), 24000)
        XCTAssertEqual(RealtimeLane.negotiatedRate(from: evWeird, fallback: 24000), 24000)
        XCTAssertEqual(RealtimeLane.negotiatedRate(from: [:], fallback: 24000), 24000)

        XCTAssertTrue(RealtimeLane.isFatalTranscriptionError(code: "DeploymentNotFound"))
        XCTAssertTrue(RealtimeLane.isFatalTranscriptionError(code: "InvalidDeployment"))
        XCTAssertTrue(RealtimeLane.isFatalTranscriptionError(code: "model_not_found"))
        XCTAssertTrue(RealtimeLane.isFatalTranscriptionError(code: "authentication_error"))
        XCTAssertTrue(RealtimeLane.isFatalTranscriptionError(code: "unauthorized"))
        XCTAssertFalse(RealtimeLane.isFatalTranscriptionError(code: "rate_limit_exceeded"))
        XCTAssertFalse(RealtimeLane.isFatalTranscriptionError(code: ""))
    }

    func testMeetingSummarySubtitleExportsSrtAndVtt() {
        let post = [
            PostTranscript.Segment(at: 1.5, me: true, who: "我", text: "今天先对齐 Q2 路线图"),
            PostTranscript.Segment(at: 5.0, me: false, who: "Speaker 1", text: "A & B <测试> --> 已确认"),
        ]
        let srt = MeetingSummary.srt(post: post, live: [], me: "我")
        XCTAssertTrue(srt.hasPrefix("1\n00:00:01,500 --> 00:00:03,"))
        XCTAssertTrue(srt.contains("我: 今天先对齐 Q2 路线图"))
        XCTAssertTrue(srt.contains("2\n00:00:05,000 --> "))
        XCTAssertTrue(srt.contains("Speaker 1: A & B <测试> --> 已确认"))

        let vtt = MeetingSummary.vtt(post: post, live: [], me: "我")
        XCTAssertTrue(vtt.hasPrefix("WEBVTT\n\n"))
        XCTAssertTrue(vtt.contains("00:00:01.500 --> 00:00:03."))
        XCTAssertTrue(vtt.contains("<v 我>今天先对齐 Q2 路线图"))
        XCTAssertTrue(vtt.contains("<v Speaker 1>A &amp; B &lt;测试&gt; --&gt; 已确认"))

        XCTAssertEqual(MeetingSummary.srt(post: nil, live: []), "")
        XCTAssertEqual(MeetingSummary.vtt(post: nil, live: []), "WEBVTT\n")
    }

    /// 真实订阅 MAI & 音频流式/快转部署逐一实测（仅 AIME_LIVE_AZ_SMOKE=1 执行；只打印模型类别/协议/状态码，不打印任何账号或资源名）。
    func testLiveDeployedMAIAndAudioModelsSmoke() async throws {
        guard ProcessInfo.processInfo.environment["AIME_LIVE_AZ_SMOKE"] == "1" else {
            throw XCTSkip("仅在 AIME_LIVE_AZ_SMOKE=1 时执行真实部署 MAI/音频模型实测")
        }
        let status = await AzureResourceDiscovery.checkCLIStatus()
        guard case .loggedIn(let current, _) = status else {
            return XCTFail("Azure CLI 未登录")
        }
        let catalog = try await AzureResourceDiscovery.discover(subscriptionId: current.id)
        let token = try await AzureCLIToken.shared.token(subscription: current.id)

        // 选取每个代表性模型家族的第一条：已部署 MAI 流式、免部署 MAI 流式、OpenAI Realtime STT、Audio Transcribe、MAI-Thinking
        var targets: [(CapabilityBucket, DiscoveredOption)] = []
        var seenKey = Set<String>()
        func addFirst(_ bucket: CapabilityBucket, where pred: (DiscoveredOption) -> Bool) {
            if let hit = catalog.options(for: bucket).first(where: pred) {
                let k = "\(bucket.rawValue)|\(hit.model)|\(hit.wireFormat.rawValue)|\(hit.group)"
                if seenKey.insert(k).inserted { targets.append((bucket, hit)) }
            }
        }
        addFirst(.speechStreaming) { $0.wireFormat == .maiRealtime && $0.tags.contains("已部署") }
        addFirst(.speechStreaming) { $0.wireFormat == .openaiRealtime && $0.model.lowercased().contains("whisper") }
        addFirst(.speechStreaming) { $0.wireFormat == .openaiRealtime && $0.model.lowercased().contains("live-transcribe") }
        addFirst(.speechStreaming) { $0.wireFormat == .speechUniversalV2 }
        addFirst(.fastTranscription) { $0.wireFormat == .fastTranscription }
        addFirst(.fastTranscription) { $0.model.lowercased().contains("diarize") }
        addFirst(.fastTranscription) { $0.model.lowercased() == "gpt-4o-transcribe" }
        addFirst(.fastTranscription) { $0.model.lowercased() == "gpt-transcribe" }
        addFirst(.aiText) { $0.model.lowercased().contains("mai-thinking") }

        var failed = 0
        for (bucket, opt) in targets {
            let res = await AzureResourceDiscovery.verifyBinding(
                bucket: bucket,
                binding: opt.toBinding(),
                scope: .azure,
                subscription: current.id,
                accessToken: token
            )
            if !res.ok { failed += 1 }
            print("LIVE_MAI_CHECK bucket=\(bucket.rawValue) model=\(opt.model) wire=\(opt.wireFormat.rawValue) group=\(opt.group) ok=\(res.ok) status=\(res.statusCode ?? -1) summary=\(res.summary) detail=\(res.detail)")
        }
        XCTAssertGreaterThan(targets.count, 0)
        XCTAssertEqual(failed, 0, "所有代表性 MAI / 音频流式 / 快转 / MAI-Thinking 部署均应实测通过")
    }
}
