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

    /// 真实回环 HTTP 端到端集成测试：在 127.0.0.1 启动零依赖测试 ASR(/v1/models + /v1/audio/transcriptions)
    /// 与 Ollama 兼容 LLM(/api/tags + /v1/chat/completions)，验证探测、4 桶归类、实测验证、聊天与会后转写全链路零 Key 通畅。
    func testLiveLoopbackServerEndToEnd() async throws {
        let serverScript = """
        import http.server, json, socketserver, sys, threading

        trace_path = sys.argv[1]
        trace = []
        lock = threading.Lock()
        def record(item):
            with lock:
                trace.append(item)
                with open(trace_path, "w", encoding="utf-8") as f:
                    json.dump(trace, f, ensure_ascii=False)

        class ASRHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_GET(self):
                record({"srv": "asr", "method": "GET", "path": self.path, "auth": self.headers.get("Authorization")})
                if self.path == "/v1/models":
                    body = json.dumps({"data": [
                        {"id": "Qwen/Qwen3-ASR-1.7B"},
                        {"id": "mlx-community/whisper-large-v3-turbo"},
                        {"id": "FunAudioLLM/SenseVoiceSmall"}
                    ]}).encode()
                    self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(body)
                else:
                    self.send_response(404); self.end_headers()
            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                record({"srv": "asr", "method": "POST", "path": self.path, "auth": self.headers.get("Authorization"), "has_wav": b"RIFF" in raw})
                body = json.dumps({
                    "text": "TapeMeet 本机离线转写测试通过。",
                    "segments": [{"start": 0.0, "end": 1.8, "text": "TapeMeet 本机离线转写测试通过。"}]
                }).encode()
                self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(body)

        class OllamaHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_GET(self):
                record({"srv": "llm", "method": "GET", "path": self.path, "auth": self.headers.get("Authorization")})
                if self.path == "/v1/models":
                    self.send_response(404); self.end_headers()
                elif self.path == "/api/tags":
                    body = json.dumps({"models": [
                        {"name": "qwen3:14b"},
                        {"name": "qwen2.5vl:7b"},
                        {"name": "nomic-embed-text:latest"}
                    ]}).encode()
                    self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(body)
                else:
                    self.send_response(404); self.end_headers()
            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                req = json.loads(raw.decode())
                record({
                    "srv": "llm", "method": "POST", "path": self.path,
                    "auth": self.headers.get("Authorization"),
                    "model": req.get("model"),
                    "has_max_tokens": "max_tokens" in req,
                    "has_max_completion_tokens": "max_completion_tokens" in req,
                    "has_img": "image_url" in raw.decode()
                })
                body = json.dumps({"choices": [{"message": {"role": "assistant", "content": "OK"}}]}).encode()
                self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(body)

        asr_srv = socketserver.TCPServer(("127.0.0.1", 0), ASRHandler)
        llm_srv = socketserver.TCPServer(("127.0.0.1", 0), OllamaHandler)
        print(json.dumps({"asr": asr_srv.server_address[1], "llm": llm_srv.server_address[1]}), flush=True)
        threading.Thread(target=asr_srv.serve_forever, daemon=True).start()
        llm_srv.serve_forever()
        """

        let tmpDir = FileManager.default.temporaryDirectory.appendingPathComponent("tapemeet-loopback-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: tmpDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmpDir) }
        let traceURL = tmpDir.appendingPathComponent("trace.json")

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        proc.arguments = ["-c", serverScript, traceURL.path]
        let outPipe = Pipe()
        proc.standardOutput = outPipe
        proc.standardError = Pipe()
        try proc.run()
        defer { if proc.isRunning { proc.terminate() }; proc.waitUntilExit() }

        // Read single JSON line containing bound ephemeral ports
        var portLine = Data()
        let fh = outPipe.fileHandleForReading
        while let ch = try fh.read(upToCount: 1), !ch.isEmpty {
            if ch[0] == 0x0A { break }
            portLine.append(ch)
        }
        let ports = try XCTUnwrap(JSONSerialization.jsonObject(with: portLine) as? [String: Int])
        let asrEP = "http://127.0.0.1:\(try XCTUnwrap(ports["asr"]))"
        let llmEP = "http://127.0.0.1:\(try XCTUnwrap(ports["llm"]))"

        // 1) Probe both local services (/v1/models + Ollama /api/tags fallback)
        let asrTest = await Connection.testLocal(endpoint: asrEP, kind: .asr, timeout: 5)
        let llmTest = await Connection.testLocal(endpoint: llmEP, kind: .llm, timeout: 5)
        XCTAssertTrue(asrTest.ok, asrTest.message)
        XCTAssertEqual(asrTest.models.count, 3)
        XCTAssertTrue(llmTest.ok, llmTest.message)
        XCTAssertEqual(llmTest.models.count, 3)

        // 2) Classify into 4 capability buckets and live-verify all 4 buckets end-to-end
        let catalog = AzureResourceDiscovery.classifyLocal(
            asrEndpoint: asrEP, asrModels: asrTest.models,
            llmEndpoint: llmEP, llmModels: llmTest.models
        )
        var bindings: [CapabilityBucket: RoleBinding] = [:]
        for b in CapabilityBucket.allCases {
            if let top = catalog.options(for: b).first { bindings[b] = top.toBinding() }
        }
        XCTAssertEqual(bindings.count, 4)

        let report = await AzureResourceDiscovery.verifyAll(bindings: bindings, scope: .local)
        XCTAssertEqual(report.passedCount, 4)
        XCTAssertEqual(report.failedCount, 0)

        // 3) Verify PostTranscript.best sends real WAV to local ASR without Authorization header
        let wavURL = tmpDir.appendingPathComponent("sample.wav")
        try Self.makeMinimalWAV().write(to: wavURL)
        let conn = Connection(mode: .local, endpoint: "", key: nil, azAvailable: false,
                              localLLMEndpoint: llmEP, localASREndpoint: asrEP)
        let transcribe = try XCTUnwrap(PostTranscript.best(phrases: [], connection: conn))
        let heard = try await transcribe(wavURL)
        XCTAssertEqual(heard.text, "TapeMeet 本机离线转写测试通过。")

        // 4) Inspect HTTP trace: zero Authorization headers on loopback, vision PNG & WAV both received
        let traceData = try Data(contentsOf: traceURL)
        let events = try XCTUnwrap(JSONSerialization.jsonObject(with: traceData) as? [[String: Any]])
        XCTAssertTrue(events.allSatisfy { ($0["auth"] as? String) == nil }, "回环请求不应携带 Authorization 头")
        XCTAssertTrue(events.contains { ($0["srv"] as? String) == "asr" && ($0["has_wav"] as? Bool) == true })
        XCTAssertTrue(events.contains { ($0["srv"] as? String) == "llm" && ($0["has_img"] as? Bool) == true })
        XCTAssertTrue(events.contains { ($0["srv"] as? String) == "llm" && ($0["path"] as? String) == "/api/tags" })
    }

    private static func makeMinimalWAV() -> Data {
        var d = Data()
        let sampleCount = 1600
        let dataSize = UInt32(sampleCount * 2)
        func le32(_ v: UInt32) { var x = v.littleEndian; d.append(Data(bytes: &x, count: 4)) }
        func le16(_ v: UInt16) { var x = v.littleEndian; d.append(Data(bytes: &x, count: 2)) }
        d.append(contentsOf: "RIFF".utf8); le32(36 + dataSize); d.append(contentsOf: "WAVE".utf8)
        d.append(contentsOf: "fmt ".utf8); le32(16); le16(1); le16(1); le32(16000); le32(32000); le16(2); le16(16)
        d.append(contentsOf: "data".utf8); le32(dataSize); d.append(Data(count: Int(dataSize)))
        return d
    }
}
