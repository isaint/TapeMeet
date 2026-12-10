import XCTest
@testable import RecorderCore

final class MeetingQuotesTests: XCTestCase {
    func segs() -> [PostTranscript.Segment] {
        [
            .init(at: 0, me: false, who: "Lin Zhou", text: "大家好，我们开始。"),
            .init(at: 10, me: false, who: "Lin Zhou", text: "先说合规，所有对外材料必须走法务审核。"),
            .init(at: 20, me: false, who: "Lin Zhou", text: "我们拿到了三千张卡的额度，不能对外说具体数字。"),
            .init(at: 30, me: false, who: "Qiao Wen", text: "明白，那客户问起来怎么回答？"),
            .init(at: 40, me: false, who: "Lin Zhou", text: "就说资源充足，不提数字。"),
            .init(at: 50, me: true, who: "我", text: "好的，我下周一前把口径发给大家。"),
        ]
    }

    func testParseCopiesTextVerbatim() {
        let raw = #"好的 {"quotes":[{"from":1,"to":2,"tag":"合规风险","title":"对外口径","why":"红线"},{"from":9,"to":12,"tag":"决定"}]}"#
        let q = MeetingQuotes.parse(raw, segs: segs(), lo: 0, hi: 5)
        XCTAssertEqual(q.count, 1)        // 越界的扔掉
        XCTAssertEqual(q[0].text, "先说合规，所有对外材料必须走法务审核。我们拿到了三千张卡的额度，不能对外说具体数字。")
        XCTAssertEqual(q[0].who, "Lin Zhou")
        XCTAssertEqual(q[0].at, 10); XCTAssertEqual(q[0].end, 30)
        XCTAssertEqual(q[0].tag, "合规风险")
    }

    func testMultiSpeakerAndUnknownTag() {
        let q = MeetingQuotes.parse(#"{"quotes":[{"from":3,"to":4,"tag":"闲聊"}]}"#, segs: segs(), lo: 0, hi: 5)
        XCTAssertEqual(q[0].text, "Qiao Wen：明白，那客户问起来怎么回答？\nLin Zhou：就说资源充足，不提数字。")
        XCTAssertEqual(q[0].tag, "决定")
    }

    func testTidyDropsOverlap() {
        let s = segs()
        let a = MeetingQuotes.make(s, 1, 3, tag: "合规风险", title: "", why: "")
        let b = MeetingQuotes.make(s, 2, 3, tag: "关键数字", title: "", why: "")
        let c = MeetingQuotes.make(s, 5, 5, tag: "客户承诺", title: "", why: "")
        XCTAssertEqual(MeetingQuotes.tidy([c, b, a]).map(\.at), [10, 50])
    }

    func testWindowsOverlapAndCover() {
        let many = (0 ..< 200).map { PostTranscript.Segment(at: Double($0), me: false, who: "A", text: String(repeating: "字", count: 50)) }
        let w = MeetingQuotes.windows(many, limit: 3000)
        XCTAssertGreaterThan(w.count, 1)
        XCTAssertEqual(w.first?.lo, 0); XCTAssertEqual(w.last?.hi, 199)
        for k in 1 ..< w.count { XCTAssertLessThan(w[k].lo, w[k - 1].hi + 1) }
    }

    func testSectionAndReplace() {
        let q = MeetingQuotes.parse(#"{"quotes":[{"from":1,"to":2,"tag":"合规风险","title":"对外口径"}]}"#, segs: segs(), lo: 0, hi: 5)
        let md = "# 会\n\n**A** `00:00:01`\n你好\n\n## 会中总结（x）\n\n- a\n\n## 会上问 AI\n\n- q\n"
        let out = MeetingQuotes.replaceSection(in: md, with: MeetingQuotes.section(q))
        XCTAssertTrue(out.contains("## 原话摘录（1 段"))
        XCTAssertLessThan(out.range(of: "## 原话摘录")!.lowerBound, out.range(of: "## 会上问 AI")!.lowerBound)
        XCTAssertGreaterThan(out.range(of: "## 原话摘录")!.lowerBound, out.range(of: "## 会中总结")!.lowerBound)
        // 再换一次不重复
        let again = MeetingQuotes.replaceSection(in: out, with: MeetingQuotes.section(q))
        XCTAssertEqual(again.components(separatedBy: "## 原话摘录").count, 2)
    }

    func testSearchFindsAcrossRecordingsAndClips() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("quotes-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let stem = "20260101_100000_teams"
        let rows = segs().map { ["at": $0.at, "who": $0.who, "me": $0.me, "text": $0.text] as [String: Any] }
        try JSONSerialization.data(withJSONObject: ["segments": rows]).write(to: dir.appendingPathComponent("\(stem)_post_transcript.json"))
        try JSONSerialization.data(withJSONObject: ["title": "季度会"]).write(to: dir.appendingPathComponent("\(stem)_companion.json"))
        // 另一场只有会中字幕
        let s2 = "20260102_100000_zoom"
        try "# 周会\n\n**Qiao Wen** `00:01:00`\n合规这块我们再对一下\n".write(to: dir.appendingPathComponent("\(s2)_captions.md"), atomically: true, encoding: .utf8)

        let h = MeetingQuotes.search("合规 卡", recordings: dir)
        XCTAssertEqual(h.count, 1)
        XCTAssertEqual(h[0].stem, stem); XCTAssertEqual(h[0].title, "季度会"); XCTAssertEqual(h[0].basis, "post_transcript")
        XCTAssertTrue(h[0].text.contains("三千张卡"))
        XCTAssertEqual(MeetingQuotes.search("合规", recordings: dir).count, 2)
        XCTAssertTrue(MeetingQuotes.search("不存在的词", recordings: dir).isEmpty)

        // 原话摘录命中的排前面，且不和全文重复
        let q = MeetingQuotes.parse(#"{"quotes":[{"from":1,"to":2,"tag":"合规风险","title":"对外口径"}]}"#, segs: segs(), lo: 0, hi: 5)
        MeetingQuotes.write(q, stem: stem, to: dir)
        let h2 = MeetingQuotes.search("合规 卡", recordings: dir)
        XCTAssertEqual(h2.count, 1); XCTAssertEqual(h2[0].basis, "quote")
    }
}
