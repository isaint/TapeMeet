import XCTest
@testable import RecorderCore

/// 2.32：会中快速检索 + 建议应答方案（快稿 → 完整版）
final class MeetingSearchTests: XCTestCase {
    func testTermsSplitHanBigramsAndWords() {
        XCTAssertEqual(MeetingSearch.terms("迁移时间"), ["迁移", "移时", "时间"])
        XCTAssertEqual(MeetingSearch.terms("SLA 是多少"), ["sla"])
        XCTAssertTrue(MeetingSearch.terms("GPU 配额 2026").contains("2026"))
    }

    func testSearchRanksRelevantCaptionAndPage() {
        let docs: [MeetingSearch.Doc] = [
            .init(kind: .caption, at: 10, who: "周明", text: "我们先看一下今天的议程"),
            .init(kind: .caption, at: 60, who: "我", text: "迁移时间大概需要六周，分三个阶段"),
            .init(kind: .page, at: 90, text: "第 2 页《迁移计划》：三阶段迁移，六周完成"),
            .init(kind: .caption, at: 120, who: "周明", text: "价格方面我们回去再看"),
        ]
        let hits = MeetingSearch.search("迁移要多久", in: docs)
        XCTAssertEqual(Set(hits.map(\.doc.at)), [60, 90])
        XCTAssertTrue(MeetingSearch.search("天气", in: docs).isEmpty)
        let ex = MeetingSearch.excerpt("迁移时间", in: docs)
        XCTAssertTrue(ex.contains("〔01:00〕我: 迁移时间"))
        XCTAssertTrue(ex.contains("【屏幕】"))
    }

    func testQuickDraftThenFullPlanReplacesSameItem() async {
        var s = CompanionSettings.load(UserDefaults(suiteName: "plan-\(UUID().uuidString)")!)
        s.mentions = true
        let c = MeetingCompanion(settings: s, names: ["林一舟"], title: "客户交流", attendees: ["周明"], started: Date(),
            ask: { sys, user, _, _ in
                if sys.contains("应答方案") && sys.contains("worth") {
                    XCTAssertTrue(user.contains("相关的内容（检索）"), "draft gets retrieved context")
                    return #"{"worth":true,"question":"迁移要多久？","web":false,"say":"大概六周。","points":["分三个阶段〔01:00〕"],"caution":"","ask_back":"您说的是全部系统吗？"}"#
                }
                return #"{"say":"六周左右，分三阶段。","points":["第一阶段两周〔01:00〕","第二阶段三周"],"caution":"别承诺上线日期"}"#
            }, searchAsk: { _, _, _ in XCTFail("no web"); return ("", []) })
        _ = await c.add(Caption(source: .remote, text: "迁移时间大概需要六周", isFinal: true, seconds: 0, speaker: "周明"), at: 60)
        let box = DraftBox()
        let full = await c.answerQuestion(who: "周明", text: "你们迁移大概要多久？", at: 70, onDraft: { d in await box.set(d) })
        let d = await box.value
        XCTAssertEqual(d?.say, "大概六周。")
        XCTAssertEqual(d?.pending, true)
        XCTAssertEqual(d?.askBack, "您说的是全部系统吗？")
        XCTAssertEqual(full?.id, d?.id, "full version replaces the draft")
        XCTAssertEqual(full?.say, "六周左右，分三阶段。")
        XCTAssertEqual(full?.caution, "别承诺上线日期")
        XCTAssertNil(full?.pending)
        XCTAssertEqual(full?.asker, "周明")
        let qa = await c.qa
        XCTAssertEqual(qa.count, 1)
        XCTAssertTrue(qa[0].answer.contains("⚠️ 别承诺上线日期"))
        let hits = await c.search("迁移")
        XCTAssertFalse(hits.isEmpty)
    }

    func testDraftKeptWhenFullFails() async {
        var s = CompanionSettings.load(UserDefaults(suiteName: "plan2-\(UUID().uuidString)")!)
        s.mentions = true
        let c = MeetingCompanion(settings: s, names: ["林一舟"], title: "t", attendees: [], started: Date(),
            ask: { sys, _, _, _ in
                if sys.contains("worth") { return #"{"worth":true,"question":"价格？","web":true,"say":"按量计费，会后给报价。","points":[]}"# }
                throw CaptionError.connect("x")
            }, searchAsk: { _, _, _ in throw CaptionError.connect("search down") })
        let a = await c.answerQuestion(who: "周明", text: "价格怎么算？", at: 5)
        XCTAssertEqual(a?.say, "按量计费，会后给报价。")
        XCTAssertNil(a?.pending)
        XCTAssertEqual(a?.failed, false)
        let qa = await c.qa
        XCTAssertEqual(qa.count, 1)
    }
}

private actor DraftBox {
    var value: MeetingQA?
    func set(_ v: MeetingQA) { value = v }
}
