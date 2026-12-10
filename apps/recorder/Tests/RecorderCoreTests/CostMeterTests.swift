import XCTest
@testable import RecorderCore

/// 2.31：每场会议的 AI 成本
final class CostMeterTests: XCTestCase {
    func testUsageParsesThreeResponseShapes() {
        let chat: [String: Any] = ["usage": ["prompt_tokens": 1000, "completion_tokens": 50, "prompt_tokens_details": ["cached_tokens": 400]]]
        XCTAssertEqual(CostMeter.usage(chat), CostMeter.Usage(input: 600, cached: 400, output: 50))
        let resp: [String: Any] = ["usage": ["input_tokens": 900, "output_tokens": 300, "input_tokens_details": ["cached_tokens": 0]]]
        XCTAssertEqual(CostMeter.usage(resp), CostMeter.Usage(input: 900, output: 300))
        let anth: [String: Any] = ["usage": ["input_tokens": 700, "output_tokens": 40, "cache_read_input_tokens": 2000, "cache_creation_input_tokens": 100]]
        XCTAssertEqual(CostMeter.usage(anth), CostMeter.Usage(input: 700, cached: 2000, cacheWrite: 100, output: 40))
        XCTAssertNil(CostMeter.usage(["choices": []]))
    }

    func testReportAddsAudioTokensTranslatorAndSearch() {
        let m = CostMeter()
        let t0 = Date(timeIntervalSince1970: 1_800_000_000)
        m.reset(now: t0)
        m.addAudio(engine: "mai", seconds: 7200)                                 // 两路各 1 小时
        m.addLLM("translate", model: "claude-sonnet-5-5", CostMeter.Usage(input: 1_000_000, output: 100_000))
        m.addLLM("translate", model: "claude-sonnet-5-5", CostMeter.Usage(input: 0, output: 0))
        m.addTranslator(chars: 100_000)
        m.addSearch()
        let r = m.report(now: t0.addingTimeInterval(3600))
        XCTAssertEqual(r.lines.first?.item, "实时字幕 · MAI-Transcribe-2")
        XCTAssertEqual(r.lines.first?.usd ?? 0, 1.08, accuracy: 0.001)
        let tr = r.lines.first { $0.item.hasPrefix("精译") }
        XCTAssertEqual(tr?.usd ?? 0, 3.0, accuracy: 0.001)                     // 1M×$2 + 0.1M×$10
        XCTAssertTrue(tr?.detail.hasPrefix("2 次") == true)
        XCTAssertEqual(r.total, 1.08 + 3.0 + 1.0 + 0.01, accuracy: 0.001)
        XCTAssertEqual(r.perHour, r.total, accuracy: 0.001)
        XCTAssertTrue(r.markdown().contains("本场 AI 成本"))
        XCTAssertEqual((r.json()["items"] as? [[String: Any]])?.count, 4)
    }

    func testUnknownModelPricedAsSonnetAndMoneyText() {
        XCTAssertEqual(CostMeter.cost(model: "something-new", CostMeter.Usage(input: 1_000_000)), 2.0, accuracy: 0.001)
        XCTAssertEqual(CostMeter.money(0.001), "<$0.01")
        XCTAssertTrue(CostMeter.money(2).hasPrefix("$2.00"))
    }
}

/// 2.31.1：省钱的几处规则
final class CostSavingTests: XCTestCase {
    func testShortSentencesSkipRefine() {
        XCTAssertTrue(CaptionTranslator.tooShortToRefine("好的"))
        XCTAssertTrue(CaptionTranslator.tooShortToRefine("OK, thanks."))
        XCTAssertFalse(CaptionTranslator.tooShortToRefine("我们下周把三个订阅收敛到一个租户"))
        XCTAssertFalse(CaptionTranslator.tooShortToRefine("Can we move the PTU to Sweden Central?"))
    }

    func testSpokenCharsIgnoreStampsAndSpeakers() {
        XCTAssertEqual(ScreenSession.spoken("〔01:02〕对方1: 好的\n〔01:05〕我：嗯 嗯"), 4)
        XCTAssertEqual(ScreenSession.spoken(""), 0)
        XCTAssertEqual(ScreenReader.maxSide(for: "claude-sonnet-5-5"), 2048)
    }
}
