import XCTest
@testable import RecorderCore

final class MeetingNotesTests: XCTestCase {
    func testAddUpdateRemove() {
        let n = MeetingNotes()
        XCTAssertNil(n.add("   ", at: 3))
        let a = n.add(" 预算 30 万 ", at: 75)!
        n.add("迁移放到 Q2", at: 12)
        XCTAssertEqual(a.text, "预算 30 万")
        XCTAssertEqual(n.all.map(\.at), [12, 75])          // 按时间排
        n.update(a.id, "预算 35 万")
        XCTAssertEqual(n.all.last?.text, "预算 35 万")
        n.update(a.id, "  ")                                // 改成空 = 删掉
        XCTAssertEqual(n.count, 1)
        n.remove(n.all[0].id)
        XCTAssertEqual(n.count, 0)
        XCTAssertEqual(n.add(String(repeating: "长", count: 3000), at: 0)?.text.count, 2000)
    }

    func testJSONAndSection() {
        let ns = [MeetingNote(id: 1, at: 65.04, text: "周明：迁移要等法务"), MeetingNote(id: 2, at: 3725, text: "跟进报价")]
        let j = MeetingNotes.json(stem: "rec-1", ns, enhanced: "### 迁移\n- 等法务", model: "m")
        XCTAssertEqual(j["schema"] as? String, "aimeetings-notes/1")
        let first = (j["notes"] as? [[String: Any]])?.first
        XCTAssertEqual(first?["stamp"] as? String, "01:05")
        XCTAssertEqual(first?["at"] as? Double, 65.0)
        XCTAssertEqual(j["enhanced_model"] as? String, "m")
        XCTAssertNil(MeetingNotes.json(stem: "rec-1", ns)["enhanced"])
        let sec = MeetingNotes.section(ns, enhanced: "### 迁移\n- 等法务")
        XCTAssertTrue(sec.contains("## 我的笔记（AI 按笔记 + 字幕整理，待核对）"))
        XCTAssertTrue(sec.contains("- `1:02:05` 跟进报价"), sec)
        XCTAssertFalse(MeetingNotes.section(ns, enhanced: nil).contains("AI 按笔记"))
        XCTAssertEqual(MeetingNotes.section([], enhanced: "x"), "")
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("notes-\(UUID().uuidString).json")
        MeetingNotes.write(j, to: url)
        XCTAssertNotNil(try? Data(contentsOf: url))
        try? FileManager.default.removeItem(at: url)
    }

    func testQASection() {
        let qs = [MeetingQA(id: 1, at: 61, question: "预算多少？", answer: "30 万〔00:40〕\n还没定稿"),
                  MeetingQA(id: 2, at: 90, question: "坏的", answer: "x", failed: true)]
        let s = MeetingQA.section(qs)
        XCTAssertTrue(s.contains("## 会上问 AI（1 条）"))
        XCTAssertTrue(s.contains("  还没定稿"))
        XCTAssertFalse(s.contains("坏的"))
        XCTAssertEqual(MeetingQA.section([qs[1]]), "")
    }

    private func companion(_ reply: @escaping @Sendable (String, String) throws -> String) -> MeetingCompanion {
        let s = CompanionSettings.load(UserDefaults(suiteName: "notes-\(UUID().uuidString)")!)
        return MeetingCompanion(settings: s, names: [], title: "测试会", attendees: ["周明"], started: Date(),
                                ask: { sys, user, _, _ in try reply(sys, user) })
    }

    func testAskQuestionUsesTranscriptAndNotes() async {
        let seen = Box()
        let c = companion { _, user in
            seen.set(user)
            return #"{"answer":"预算 30 万〔00:05〕","refs":["00:05"]}"#
        }
        _ = await c.add(Caption(source: .remote, text: "预算先按 30 万报", isFinal: true, seconds: 0), at: 5)
        let a = await c.askQuestion("预算多少？", notes: [MeetingNote(id: 1, at: 6, text: "问清楚含不含税")])
        XCTAssertEqual(a.answer, "预算 30 万〔00:05〕")
        XCTAssertEqual(a.refs, ["00:05"])
        XCTAssertFalse(a.failed)
        XCTAssertTrue(seen.v.contains("预算先按 30 万报"))
        XCTAssertTrue(seen.v.contains("问清楚含不含税"))
        let qa = await c.qa
        XCTAssertEqual(qa.count, 1)
        let ex = await c.export()
        XCTAssertEqual((ex["qa"] as? [Any])?.count, 1)
        let sec = await c.qaSection()
        XCTAssertTrue(sec.contains("预算多少？"))
    }

    func testAskQuestionGivesSayFirstPlanFromRetrieval() async {
        let seen = Box()
        let c = companion { _, user in
            seen.set(user)
            return #"{"say":"大家在争交付时间：周明要月底，林青说要下季度","points":["周明：月底上线〔00:05〕","林青：下季度更稳〔00:09〕"],"caution":"","ask_back":"能不能先上试点？","refs":["00:05"]}"#
        }
        _ = await c.add(Caption(source: .remote, text: "交付必须月底上线", isFinal: true, seconds: 0, speaker: "周明"), at: 5)
        _ = await c.add(Caption(source: .remote, text: "交付我觉得下季度更稳", isFinal: true, seconds: 0, speaker: "林青"), at: 9)
        let a = await c.askQuestion("现在在争论什么，各方立场是什么？")
        XCTAssertEqual(a.say, "大家在争交付时间：周明要月底，林青说要下季度")
        XCTAssertEqual(a.points?.count, 2)
        XCTAssertEqual(a.askBack, "能不能先上试点？")
        XCTAssertTrue(seen.v.contains("【最近的对话】"), "带上最近的对话")
        XCTAssertTrue(seen.v.contains("交付必须月底上线"))
    }

    func testAskQuestionFailureIsRecorded() async {
        struct Boom: Error {}
        let c = companion { _, _ in throw Boom() }
        let a = await c.askQuestion("现在在聊什么？")
        XCTAssertTrue(a.failed)
        let sec = await c.qaSection()
        XCTAssertEqual(sec, "")
    }

    func testEnhanceKeepsNotesAsSkeleton() async {
        let seen = Box()
        let c = companion { sys, user in
            seen.set(sys + user)
            return ####"{"markdown":"### 预算\n- 30 万（周明）"}"####
        }
        let none = await c.enhance(notes: [])
        XCTAssertNil(none)
        _ = await c.add(Caption(source: .remote, text: "预算 30 万", isFinal: true, seconds: 0, speaker: "周明"), at: 5)
        let md = await c.enhance(notes: [MeetingNote(id: 1, at: 7, text: "预算")])
        XCTAssertEqual(md, "### 预算\n- 30 万（周明）")
        XCTAssertTrue(seen.v.contains("〔00:07〕预算"))
    }
}

final class RefineTests: XCTestCase {
    func testRefineUsesPostTranscriptAndReplacesState() async {
        let seen = Box()
        let c = MeetingCompanion(settings: CompanionSettings.load(UserDefaults(suiteName: "refine-\(UUID())")!), names: ["我"], title: "测试会",
                                 attendees: [], started: Date(), ask: { sys, user, _, _ in
            seen.set(sys + user)
            return #"{"topic":"预算","brief":"定了 30 万","chapters":[{"at":"00:05","title":"预算","summary":"30 万含税"}],"decided":["预算 30 万"]}"#
        })
        let s = await c.refine(post: [PostTranscript.Segment(at: 5, me: false, who: "周明", text: "预算三十万含税")])
        XCTAssertEqual(s?.chapters.first?.summary, "30 万含税")
        XCTAssertTrue(seen.v.contains("〔00:05〕周明: 预算三十万含税"))
        XCTAssertTrue(seen.v.contains("会议已经结束"))
        let st = await c.state
        XCTAssertEqual(st.decided, ["预算 30 万"])
        let none = await c.refine(post: [])
        XCTAssertNil(none)
    }
}
