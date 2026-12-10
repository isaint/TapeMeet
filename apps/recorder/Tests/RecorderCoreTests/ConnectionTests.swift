import Foundation
import XCTest
@testable import RecorderCore

/// 连接模式与网关路由测试。地址和 Key 均为虚构数据。
final class ConnectionTests: XCTestCase {
    private let demoGW = "https://gw.example.org"

    func testModeResolution() {
        XCTAssertTrue(Connection(mode: .auto, endpoint: demoGW, key: "k", azAvailable: false).usesKey, "没装 az、填了地址与 Key → 走 Key")
        XCTAssertFalse(Connection(mode: .auto, endpoint: demoGW, key: "k", azAvailable: true).usesKey, "装了 az → 走 Azure")
        XCTAssertTrue(Connection(mode: .key, endpoint: demoGW, key: "k", azAvailable: true).usesKey)
        XCTAssertFalse(Connection(mode: .key, endpoint: demoGW, key: nil, azAvailable: true).usesKey)
        XCTAssertFalse(Connection(mode: .key, endpoint: "", key: "k", azAvailable: true).usesKey, "空地址不走 Key")
        XCTAssertFalse(Connection(mode: .key, endpoint: "", key: "k", azAvailable: true).ready, "空地址未就绪")
        XCTAssertFalse(Connection(mode: .key, endpoint: demoGW, key: nil, azAvailable: true).ready, "只用 Key 却没填")
        XCTAssertFalse(Connection(mode: .azure, endpoint: demoGW, key: "k", azAvailable: false).usesKey)
        XCTAssertFalse(Connection(mode: .auto, endpoint: "", key: nil, azAvailable: false).ready, "什么都没有 → 要打开「连接」页")
        XCTAssertTrue(Connection(mode: .auto, endpoint: "", key: nil, azAvailable: true).ready)
    }

    func testNormalize() {
        XCTAssertEqual(Connection.normalize(" api.example.com/v1/ "), "https://api.example.com")
        XCTAssertEqual(Connection.normalize("https://gw.example.org/openai/v1"), "https://gw.example.org")
        XCTAssertEqual(Connection.normalize("http://localhost:8080/"), "http://localhost:8080")
        XCTAssertEqual(Connection.normalize(""), "")
        XCTAssertEqual(WebIQ.defaultEndpoint, "")
    }

    func testLLMRequestRoutesByModel() throws {
        let c = Connection(mode: .key, endpoint: "https://gw.example.org/v1", key: "test-key", azAvailable: false)
        let claude = try c.llmRequest(model: "claude-sonnet-5-5", body: ["max_tokens": 10], timeout: 5)
        XCTAssertEqual(claude.url?.absoluteString, "https://gw.example.org/v1/messages")
        XCTAssertEqual(claude.value(forHTTPHeaderField: "anthropic-version"), "2023-06-01")
        XCTAssertEqual(claude.value(forHTTPHeaderField: "Authorization"), "Bearer test-key")
        let gpt = try c.llmRequest(model: "gpt-6-sol-new", body: [:], timeout: 5)
        XCTAssertEqual(gpt.url?.absoluteString, "https://gw.example.org/v1/chat/completions")
        XCTAssertNil(gpt.value(forHTTPHeaderField: "anthropic-version"))
        let body = try JSONSerialization.jsonObject(with: gpt.httpBody ?? Data()) as? [String: Any]
        XCTAssertEqual(body?["model"] as? String, "gpt-6-sol", "部署名换成网关上的名字")
        XCTAssertThrowsError(try Connection(mode: .key, endpoint: demoGW, key: nil, azAvailable: false).llmRequest(model: "gpt-5.4-mini", body: [:], timeout: 5))
    }

    func testRealtimeSettings() {
        let base = RealtimeSettings(host: "azure.example", path: "/mai/v1/realtime?intent=transcription", model: "mai",
                                    language: "zh", delay: nil, rate: 16000, commitSeconds: 10, subscription: "sub")
        let c = Connection(mode: .key, endpoint: "https://gw.example.org:8443", key: "test-key", azAvailable: false)
        let s = c.realtime(base, backend: "mai")
        XCTAssertEqual(s?.host, "gw.example.org:8443")
        XCTAssertEqual(s?.path, "/v1/realtime?intent=transcription&model=gpt-realtime-whisper")
        XCTAssertEqual(s?.rate, 24000)
        XCTAssertEqual(s?.delay, "low")
        XCTAssertEqual(s?.bearer, "test-key")
        XCTAssertEqual(s?.language, "zh")
        XCTAssertEqual(c.realtime(base, backend: "live")?.model, "gpt-live-transcribe")
        XCTAssertNil(Connection(mode: .azure, endpoint: demoGW, key: "k", azAvailable: true).realtime(base, backend: "mai"))
        XCTAssertNil(base.bearer, "Azure 路径不带 Key")
        let served = ["gpt-realtime-whisper", "MAI-Transcribe-2-Streaming"]
        let m = c.realtime(base, backend: "mai", served: served)
        XCTAssertEqual(m?.model, "MAI-Transcribe-2-Streaming")
        XCTAssertEqual(m?.path, "/v1/realtime?intent=transcription&model=MAI-Transcribe-2-Streaming")
        XCTAssertEqual(m?.rate, 16000)
        XCTAssertNil(m?.delay)
        XCTAssertEqual(c.realtime(base, backend: "live", served: served)?.model, "gpt-live-transcribe")
        XCTAssertEqual(c.realtime(base, backend: "whisper", served: served)?.model, "gpt-realtime-whisper")
        XCTAssertEqual(Connection.maiStreaming(in: ["mai-transcribe-2-streaming"]), "mai-transcribe-2-streaming")
        XCTAssertNil(Connection.maiStreaming(in: ["mai-transcribe-2"]), "批量转写的 mai-transcribe-2 不是流式")
        XCTAssertNil(Connection.maiStreaming(in: ["mai-transcribe-2.5"]), "批量转写的 2.5 也不是流式")
        XCTAssertEqual(Connection.maiStreaming(in: ["mai-transcribe-2-streaming", "mai-transcribe-2.5-streaming"]), "mai-transcribe-2.5-streaming",
                       "网关挂出更新的流式就用最新的")
    }

    func testParseTestAndModelMatch() {
        let ok = Connection.parseTest(Data(#"{"data":[{"id":"claude-sonnet-5.5"},{"id":"gpt-realtime-whisper"},{"id":"Claude-Haiku-5.5"}]}"#.utf8), code: 200, seconds: 0.3)
        XCTAssertTrue(ok.ok)
        XCTAssertEqual(ok.models.count, 3)
        XCTAssertTrue(Connection.has("claude-sonnet-5-5", in: ok.models))
        XCTAssertTrue(Connection.has("claude-haiku-5-5-dz", in: ok.models))
        XCTAssertFalse(Connection.has("gpt-5.4-mini", in: ok.models))
        XCTAssertFalse(Connection.parseTest(Data(), code: 401, seconds: 0.1).ok)
        XCTAssertTrue(Connection.parseTest(Data(), code: 401, seconds: 0.1).message.contains("Key"))
        XCTAssertFalse(Connection.parseTest(Data("<html>".utf8), code: 200, seconds: 0.1).ok)
        XCTAssertEqual(Connection.required(recapModel: "a", quickModel: "b", screenModel: "a").count, 4)
    }

    func testTranslatorUsesGatewayForShortLines() {
        var s = TranslationSettings.load(UserDefaults(suiteName: "conn-test-\(UUID())")!)
        XCTAssertNil(s.gateway, "测试用的 defaults 不读钥匙串")
        s.gateway = Connection(mode: .key, endpoint: demoGW, key: "k", azAvailable: false)
        XCTAssertNotNil(s.gateway?.keyOnly)
    }
}
