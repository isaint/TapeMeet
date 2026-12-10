import XCTest
@testable import RecorderCore

final class TranslationTests: XCTestCase {
    func testOffNeverTranslates() {
        XCTAssertNil(TranslationSettings.target(for: "第二阶段十二月启动", mode: "off"))
    }

    func testAutoGoesChineseToEnglishAndBack() {
        XCTAssertEqual(TranslationSettings.target(for: "第二阶段计划十二月一号启动，预算下周确认。", mode: "auto"), "en")
        XCTAssertEqual(TranslationSettings.target(for: "The budget is confirmed next week.", mode: "auto"), "zh-Hans")
    }

    func testMixedChineseWithProductNamesCountsAsChinese() {
        // 会议里常见：中文句子夹 Azure / MACC / GitHub Copilot
        XCTAssertEqual(TranslationSettings.target(for: "这个 MACC 的 Azure 用量下周和 GitHub Copilot 一起看", mode: "auto"), "en")
    }

    func testSkipWhenAlreadyInTargetLanguage() {
        XCTAssertNil(TranslationSettings.target(for: "我来跟进安全审批", mode: "zh-Hans"))
        XCTAssertNil(TranslationSettings.target(for: "I will follow up.", mode: "en"))
        XCTAssertEqual(TranslationSettings.target(for: "我来跟进", mode: "en"), "en")
        XCTAssertEqual(TranslationSettings.target(for: "I will follow up.", mode: "ja"), "ja")
    }

    func testDefaultsAreOff() {
        let d = UserDefaults(suiteName: "translation-tests-\(UUID().uuidString)")!
        XCTAssertFalse(TranslationSettings.load(d).isOn)
    }

    func testCaptionLogWritesTranslationUnderTheLine() {
        let log = CaptionLog()
        log.add(Caption(source: .remote, text: "预算下周确认。", isFinal: true, seconds: 3))
        log.addTranslation(of: "预算下周确认。", "The budget is confirmed next week.")
        let md = log.markdown(title: "t", app: "a", started: Date(), stem: "s")
        XCTAssertTrue(md.contains("预算下周确认。\n> The budget is confirmed next week."))
    }
}

final class LLMTranslationPromptTests: XCTestCase {
    func testDefaultsUseTranslatorAndKeepLLMSettings() {
        let d = UserDefaults(suiteName: "llm-tests-\(UUID().uuidString)")!
        let s = TranslationSettings.load(d)
        XCTAssertEqual(s.engine, "llm")                // 2.15：先快译、再精译
        XCTAssertEqual(s.llmModel, "claude-sonnet-5-5")   // 2.18：11-18 实测译文最自然
        XCTAssertEqual(s.llmTimeout, 3.0)
    }

    func testPromptCarriesPreviousSentencesAndGlossary() {
        let c = TranslationContext(title: "Anker - Microsoft AI recording device bi-weekly", attendees: ["Wayne Liang"],
                                   phrases: ["Azure", "MACC"])
        let p = CaptionTranslator.userPrompt("Escher的用量。", previous: [("预算下周确认，", "The budget is confirmed next week,"),
                                                                            ("我们下周和客户一起看", nil)], context: c)
        XCTAssertTrue(p.contains("Anker - Microsoft"))
        XCTAssertTrue(p.contains("Wayne Liang"))
        XCTAssertTrue(p.contains("Azure, MACC"))
        XCTAssertTrue(p.contains("- 预算下周确认， → The budget is confirmed next week,"))
        XCTAssertTrue(p.contains("- 我们下周和客户一起看\n"))
        XCTAssertTrue(p.hasSuffix("【当前句】Escher的用量。"))
        XCTAssertTrue(CaptionTranslator.systemPrompt(to: "en").contains("English"))
        XCTAssertFalse(p.contains("屏幕上这页"))
    }

    func testPromptCarriesCurrentScreenPage() {   // 2.30：屏幕这页和讲的话融合进翻译上下文
        let c = TranslationContext(title: "季度复盘", screen: "季度预算；云资源 72 万")
        let p = CaptionTranslator.userPrompt("云上这块占六成", previous: [], context: c)
        XCTAssertTrue(p.contains("屏幕上这页：季度预算；云资源 72 万"))
        XCTAssertTrue(p.hasSuffix("【当前句】云上这块占六成"))
    }

    func testCleanStripsQuotesPrefixesAndExtraLines() {
        XCTAssertEqual(CaptionTranslator.clean("\"Azure usage.\""), "Azure usage.")
        XCTAssertEqual(CaptionTranslator.clean("译文：请把最终数字发给我。\n（注：…）"), "请把最终数字发给我。")
        XCTAssertEqual(CaptionTranslator.clean("“好的”"), "好的")
    }

    func testTimeoutThrows() async {
        do {
            _ = try await withTimeout(0.05) { try await Task.sleep(nanoseconds: 2_000_000_000); return 1 }
            XCTFail("should time out")
        } catch {}
    }
}

/// 2.15：实时字幕断句（CommitPolicy）、碎片合并（LaneText）。
final class CaptionSegmentTests: XCTestCase {
    let p = CommitPolicy()

    func testNoCommitBeforeOneSecond() {
        XCTAssertNil(p.decide(sinceCommit: 0.5, silentFor: 2, tail: "好。", provisional: false))
    }

    func testSentenceEndCommitsAfterShortPause() {
        XCTAssertEqual(p.decide(sinceCommit: 2, silentFor: 0.3, tail: "预算下周确认。", provisional: false), .punctuation)
        XCTAssertNil(p.decide(sinceCommit: 2, silentFor: 0.2, tail: "预算下周确认。", provisional: false))
    }

    func testNoPunctuationWaitsLonger() {
        XCTAssertNil(p.decide(sinceCommit: 3, silentFor: 0.6, tail: "预算下周", provisional: true))      // 以前 0.6 秒就切
        XCTAssertEqual(p.decide(sinceCommit: 3, silentFor: 0.8, tail: "预算下周", provisional: false), .silence)
    }

    func testLongSentenceIsNotCutAtFourSeconds() {
        XCTAssertNil(p.decide(sinceCommit: 4.5, silentFor: 0, tail: "第二阶段计划", provisional: true))
    }

    func testAfterSixSecondsCutAtCommaOrShortPause() {
        XCTAssertEqual(p.decide(sinceCommit: 6.5, silentFor: 0, tail: "第二阶段计划十二月启动，", provisional: false), .soft)
        XCTAssertNil(p.decide(sinceCommit: 6.5, silentFor: 0, tail: "第二阶段计划十二月启动，", provisional: true))
        XCTAssertEqual(p.decide(sinceCommit: 6.5, silentFor: 0.3, tail: "第二阶段计划", provisional: true), .soft)
    }

    func testHardMaxTenSeconds() {
        XCTAssertNil(p.decide(sinceCommit: 9.8, silentFor: 0, tail: "一直在说", provisional: true))
        XCTAssertEqual(p.decide(sinceCommit: 10, silentFor: 0, tail: "一直在说", provisional: true), .max)
        XCTAssertEqual(CommitPolicy(maxSeconds: 4).maxSeconds, 4)
    }

    func testFragments() {
        XCTAssertTrue(CaptionText.isFragment("这么多我觉"))                                   // 5 字
        XCTAssertTrue(CaptionText.isFragment("对"))
        XCTAssertFalse(CaptionText.isFragment("对。"))                                    // 有句末标点：是完整的一句
        XCTAssertFalse(CaptionText.isFragment("第二阶段十二月启动"))
        XCTAssertTrue(CaptionText.isFragment("so the"))
        XCTAssertFalse(CaptionText.isFragment("we will ship it"))
        XCTAssertFalse(CaptionText.isFragment(""))
    }

    func testLaneMergesFragmentIntoNextSentence() {
        let l = LaneText(mergeWait: 1.5)
        let t0 = Date()
        XCTAssertNil(l.completed("嗯但是", now: t0))
        XCTAssertEqual(l.delta("预算"), "嗯但是预算")                   // 显示时带上留着的碎片
        XCTAssertEqual(l.intermediate("下周确认"), "嗯但是预算下周确认")
        XCTAssertEqual(l.completed("预算下周确认。", now: t0.addingTimeInterval(2)), "嗯但是预算下周确认。")
        XCTAssertNil(l.flushIfStale(now: t0.addingTimeInterval(10)))
    }

    func testLaneFlushesLoneFragmentAfterWait() {
        let l = LaneText(mergeWait: 1.5)
        let t0 = Date()
        XCTAssertNil(l.completed("对", now: t0))
        XCTAssertNil(l.flushIfStale(now: t0.addingTimeInterval(1)))
        XCTAssertEqual(l.flushIfStale(now: t0.addingTimeInterval(1.6)), "对")
        XCTAssertNil(l.flushAll())
    }

    func testLaneDoesNotFlushWhileSomeoneIsTalking() {
        let l = LaneText(mergeWait: 1.5)
        let t0 = Date()
        XCTAssertNil(l.completed("对", now: t0))
        _ = l.intermediate("然后")
        XCTAssertNil(l.flushIfStale(now: t0.addingTimeInterval(5)))
        XCTAssertEqual(l.state.provisional, true)
    }

    func testLatinJoinAddsSpace() {
        XCTAssertEqual(CaptionText.join("so the", "budget is fine."), "so the budget is fine.")
        XCTAssertEqual(CaptionText.join("对", "预算"), "对预算")
    }
}

final class TranslatorContextTests: XCTestCase {
    func testPreviousKeepsLastThreeOfSameSourceBeforeSeq() async {
        let tr = CaptionTranslator(settings: { var s = TranslationSettings.load(UserDefaults(suiteName: "tc-\(UUID().uuidString)")!); s.mode = "zh-Hans"; return s }())
        // zh-Hans + 中文原文 = 不用翻：只记前文，不发请求
        for (i, t) in ["一", "二", "三", "四"].enumerated() {
            await tr.translate("第\(t)句", seq: i + 1, source: .remote) { _, _, _, _, _ in XCTFail("should not translate") }
        }
        await tr.translate("我说的", seq: 5, source: .me) { _, _, _, _, _ in }
        let prev = await tr.previous(.remote, before: 10)
        XCTAssertEqual(prev.map(\.text), ["第二句", "第三句", "第四句"])
        let prev3 = await tr.previous(.remote, before: 3)
        XCTAssertEqual(prev3.map(\.text), ["第一句", "第二句"])
    }
}

final class PartialTranslationTests: XCTestCase {
    func testGateWaitsForEnoughStableText() {
        var g = PartialTranslationGate()
        let t0 = Date()
        XCTAssertNil(g.next("那从裁员", now: t0))                           // 4 个字，太短
        XCTAssertEqual(g.next("那从裁员的这个份额上", now: t0), "那从裁员的这个份额上")
        XCTAssertNil(g.next("那从裁员的这个份额上就是", now: t0.addingTimeInterval(1)))   // 只多了 2 个字
        XCTAssertNil(g.next("那从裁员的这个份额上就是同比例裁员的", now: t0.addingTimeInterval(0.3)))  // 不到 0.6 秒
        XCTAssertNotNil(g.next("那从裁员的这个份额上就是同比例裁员的", now: t0.addingTimeInterval(1)))
        g.reset()
        XCTAssertNotNil(g.next("下一句话已经有八个字了", now: t0.addingTimeInterval(1.1)))
    }

    func testGateSkipsLateHalfOfFinishedSentenceAndRestartsOnNewSentence() {
        var g = PartialTranslationGate()
        let t0 = Date()
        XCTAssertNotNil(g.next("对，主要你把你现在拆出去了", now: t0))
        g.reset(final: "对，主要你把你现在拆出去了之后你就是要采这么多，我觉得。")
        XCTAssertNil(g.next("对，主要你把你现在拆出去了之后你就是要采这么多", now: t0.addingTimeInterval(2)))
        XCTAssertNotNil(g.next("哎呀，我觉得是挺麻烦的", now: t0.addingTimeInterval(3)))
        // 没定稿就换了一句（例如重连）：不用等「多 8 个字」
        XCTAssertNotNil(g.next("等着看吧这个就一个月了", now: t0.addingTimeInterval(4)))
    }

    func testGateCountsEnglishWordsAsTwo() {
        var g = PartialTranslationGate()
        XCTAssertNil(g.next("we need to"))
        XCTAssertNotNil(g.next("we need to check usage"))
        XCTAssertNil(g.next(nil))
    }

    func testMaskHidesTail() {
        XCTAssertEqual(PartialTranslationGate.mask("So in terms of the layoff share,", target: "en"), "So in terms of the layoff")
        XCTAssertNil(PartialTranslationGate.mask("So in", target: "en"))
        XCTAssertEqual(PartialTranslationGate.mask("我们周五再核对一下。", target: "zh-Hans"), "我们周五再核")
        XCTAssertNil(PartialTranslationGate.mask("好的。", target: "zh-Hans"))
    }

    func testLaneTextStableIsCarryPlusFinalized() {
        let lane = LaneText()
        XCTAssertNil(lane.completed("对吧"))
        _ = lane.delta("我们周五")
        _ = lane.intermediate("再对一下")
        XCTAssertEqual(lane.stable, "对吧我们周五")
    }

    func testPartialDefaultsOn() {
        let d = UserDefaults(suiteName: "partial-tests-\(UUID().uuidString)")!
        XCTAssertTrue(TranslationSettings.load(d).partial)
    }
}
