import Foundation
import XCTest
@testable import RecorderCore

/// 2.40 真连网关（只在设了 AIME_LIVE_KEY 时跑）：只用 API 地址 + Key，不碰 az。
final class ConnectionLiveTests: XCTestCase {
    private var conn: Connection? {
        guard let k = ProcessInfo.processInfo.environment["AIME_LIVE_KEY"], !k.isEmpty else { return nil }
        return Connection(mode: .key, endpoint: ProcessInfo.processInfo.environment["AIME_LIVE_ENDPOINT"] ?? WebIQ.defaultEndpoint,
                          key: k, azAvailable: false)
    }

    func testLiveEverything() async throws {
        guard let c = conn else { throw XCTSkip("AIME_LIVE_KEY 没设") }
        // 测试连接
        let t = await Connection.test(endpoint: c.endpoint, key: c.key!)
        XCTAssertTrue(t.ok, t.message)
        // 会中助手：Claude（/v1/messages）和 GPT（/v1/chat/completions）
        var cs = CompanionSettings.load(UserDefaults(suiteName: "live-\(UUID())")!)
        cs.gateway = c.endpoint
        for m in ["claude-sonnet-5-5", "gpt-5.4-mini", "gpt-6.2-sol"] {
            let ask = MeetingCompanion.gatewayAsk(cs, key: c.key, model: m, timeout: 30, purpose: "live")!
            let out = try await ask("只输出 JSON：{\"ok\":true}", "回一个 JSON", 200, "none")
            XCTAssertTrue(out.contains("ok"), m + ": " + out)
            var acc = ""
            for try await s in MeetingCompanion.gatewayStream(cs, key: c.key, model: m, timeout: 30, purpose: "live")!("只输出 JSON：{\"say\":\"你好\"}", "回一个 JSON", 200, "none") { acc = s }
            XCTAssertTrue(acc.contains("say"), m + " stream: " + acc)
        }
        // 翻译：只走大模型
        var ts = TranslationSettings.load(UserDefaults(suiteName: "live-\(UUID())")!)
        ts.mode = "auto"; ts.gateway = c
        let pr = await CaptionTranslator(settings: ts).probe("我们下周五之前把预算定下来", to: "en")
        XCTAssertNil(pr.error); XCTAssertTrue((pr.refined ?? "").lowercased().contains("budget"), pr.refined ?? "")
        // 看图（一张 8×8 的白图）
        let jpeg = Data(base64Encoded: "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAAIAAgBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q==")!
        let look = ScreenReader.gateway(model: "claude-sonnet-5-5", connection: c)
        let seen = try await look("只输出 JSON：{\"kind\":\"…\"}", "这是什么颜色的图？", jpeg)
        XCTAssertTrue(seen.contains("kind"), seen)
        // 实时字幕：连上、建好会话、5 秒内不放弃
        let base = RealtimeSettings.load(UserDefaults(suiteName: "live-\(UUID())")!)
        let rs = try XCTUnwrap(c.realtime(base, backend: "mai"))
        let gaveUp = expectation(description: "no give up"); gaveUp.isInverted = true
        let rt = RealtimeCaptioner(settings: rs, handler: { _ in }, onGiveUp: { _, e in print("give up", e); gaveUp.fulfill() })
        try await rt.start()
        await fulfillment(of: [gaveUp], timeout: 5)
        rt.stop()
        // 联网搜索
        let hits = try await WebIQ.search(endpoint: c.base, key: c.key!, maxResults: 3)("Azure OpenAI realtime transcription")
        XCTAssertFalse(hits.isEmpty)
    }
}
