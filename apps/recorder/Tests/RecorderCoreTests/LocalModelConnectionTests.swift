import Foundation
import XCTest
@testable import RecorderCore

/// 本机离线模型连接模式（Whisper / Qwen-ASR / SenseVoice / Ollama / LM Studio / mlx-audio）单元测试。
final class LocalModelConnectionTests: XCTestCase {

    func testLoopbackDetectionAndNormalization() {
        XCTAssertTrue(Connection.isLoopback("http://127.0.0.1:11434"))
        XCTAssertTrue(Connection.isLoopback("http://localhost:8000/v1"))
        XCTAssertTrue(Connection.isLoopback("127.0.0.1:8080"))
        XCTAssertTrue(Connection.isLoopback("http://[::1]:1234"))
        XCTAssertFalse(Connection.isLoopback("https://gw.example.org"))
        XCTAssertFalse(Connection.isLoopback(""))

        XCTAssertEqual(Connection.normalize("127.0.0.1:11434/api/tags"), "http://127.0.0.1:11434")
        XCTAssertEqual(Connection.normalize("localhost:8000/v1/"), "http://localhost:8000")
        XCTAssertEqual(Connection.normalize("http://127.0.0.1:1234/v1"), "http://127.0.0.1:1234")
        XCTAssertEqual(Connection.normalize("api.example.com/v1"), "https://api.example.com")
    }

    func testLocalModeResolutionAndZeroKeyRequest() throws {
        let local = Connection(
            mode: .local,
            endpoint: "",
            key: nil,
            azAvailable: false,
            localLLMEndpoint: "http://127.0.0.1:11434",
            localASREndpoint: "http://127.0.0.1:8000"
        )
        XCTAssertTrue(local.usesLocal)
        XCTAssertFalse(local.usesKey)
        XCTAssertTrue(local.ready)
        XCTAssertEqual(local.activeScope, .local)

        let req = try local.llmRequest(
            model: "qwen3:14b",
            body: [
                "max_completion_tokens": 512,
                "reasoning_effort": "low",
                "messages": [["role": "user", "content": "Hello"]]
            ],
            timeout: 15
        )
        XCTAssertEqual(req.url?.absoluteString, "http://127.0.0.1:11434/v1/chat/completions")
        XCTAssertNil(req.value(forHTTPHeaderField: "Authorization"), "本机模式无 Key 时不发送 Authorization 头")
        XCTAssertNil(req.value(forHTTPHeaderField: "anthropic-version"))

        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: try XCTUnwrap(req.httpBody)) as? [String: Any])
        XCTAssertEqual(json["model"] as? String, "qwen3:14b")
        XCTAssertEqual(json["max_tokens"] as? Int, 512, "本机模式自动兼容 max_completion_tokens -> max_tokens")
        XCTAssertNil(json["max_completion_tokens"])
        XCTAssertNil(json["reasoning_effort"])
    }

    func testLocalModeDisablesGatewayRealtime() {
        let local = Connection(
            mode: .local,
            endpoint: "https://gw.example.org",
            key: "unused",
            azAvailable: true,
            localLLMEndpoint: "http://127.0.0.1:11434",
            localASREndpoint: "http://127.0.0.1:8000"
        )
        let base = RealtimeSettings(host: "azure.example", path: "/mai/v1/realtime?intent=transcription", model: "mai",
                                    language: "zh", delay: nil, rate: 16000, commitSeconds: 10, subscription: "sub")
        XCTAssertNil(local.realtime(base, backend: "mai"), "本机模式不走云端网关实时转写")
    }

    func testClassifyLocalModelsIntoFourBuckets() {
        let catalog = AzureResourceDiscovery.classifyLocal(
            asrEndpoint: "127.0.0.1:8000/v1",
            asrModels: [
                "mlx-community/whisper-large-v3-turbo",
                "Qwen/Qwen3-ASR-1.7B",
                "FunAudioLLM/SenseVoiceSmall"
            ],
            llmEndpoint: "localhost:11434/api/tags",
            llmModels: [
                "qwen3:14b",
                "qwen2.5vl:7b",
                "deepseek-r1:14b",
                "nomic-embed-text:latest",
                "llava:13b"
            ],
            customASRModel: "whisper-custom-local"
        )

        // Bucket 1: Apple 本机离线语音
        XCTAssertEqual(catalog.speechStreaming.count, 1)
        XCTAssertEqual(catalog.speechStreaming.first?.wireFormat, .localSpeech)

        // Bucket 2: 本机 ASR（含自定义模型 + Qwen-ASR / SenseVoice / Whisper）
        let fastModels = catalog.fastTranscription.map(\.model)
        XCTAssertTrue(fastModels.contains("Qwen/Qwen3-ASR-1.7B"))
        XCTAssertTrue(fastModels.contains("FunAudioLLM/SenseVoiceSmall"))
        XCTAssertTrue(fastModels.contains("mlx-community/whisper-large-v3-turbo"))
        XCTAssertTrue(fastModels.contains("whisper-custom-local"))
        XCTAssertEqual(catalog.fastTranscription.first?.model, "Qwen/Qwen3-ASR-1.7B")
        XCTAssertEqual(catalog.fastTranscription.first?.endpoint, "http://127.0.0.1:8000")

        // Bucket 3: 本机文本模型（排除 embedding）
        let textModels = catalog.aiText.map(\.model)
        XCTAssertEqual(textModels.first, "qwen3:14b")
        XCTAssertTrue(textModels.contains("deepseek-r1:14b"))
        XCTAssertFalse(textModels.contains("nomic-embed-text:latest"))
        XCTAssertEqual(catalog.filteredDeployments.map(\.modelName), ["nomic-embed-text:latest"])

        // Bucket 4: 本机视觉模型
        let visionModels = catalog.aiVision.map(\.model)
        XCTAssertTrue(visionModels.contains("qwen2.5vl:7b"))
        XCTAssertTrue(visionModels.contains("llava:13b"))
        XCTAssertFalse(visionModels.contains("qwen3:14b"))
        XCTAssertEqual(catalog.aiVision.first?.model, "qwen2.5vl:7b")
    }

    func testLocalSpeechLiveProbePassesOffline() async {
        let binding = RoleBinding(
            endpoint: "local://apple-speech",
            model: "apple-speech-local",
            wireFormat: .localSpeech,
            displayName: "Apple 本机离线语音识别（实时字幕）"
        )
        let res = await AzureResourceDiscovery.verifyBinding(
            bucket: .speechStreaming,
            binding: binding,
            scope: .local
        )
        XCTAssertTrue(res.ok)
        XCTAssertEqual(res.statusCode, 200)
    }

    func testLocalUnifiedPortSplitsASRAndLLM() {
        let catalog = AzureResourceDiscovery.classifyLocal(
            asrEndpoint: "http://127.0.0.1:8000",
            asrModels: [],
            llmEndpoint: "http://127.0.0.1:8000",
            llmModels: ["FunAudioLLM/SenseVoiceSmall", "qwen3:8b", "gemma3:12b"]
        )
        XCTAssertEqual(catalog.accountCount, 1, "同端口不重复计数")
        XCTAssertEqual(catalog.fastTranscription.map(\.model), ["FunAudioLLM/SenseVoiceSmall"])
        XCTAssertEqual(catalog.aiText.map(\.model), ["qwen3:8b", "gemma3:12b"])
        XCTAssertEqual(catalog.aiVision.map(\.model), ["gemma3:12b"])
    }
}
