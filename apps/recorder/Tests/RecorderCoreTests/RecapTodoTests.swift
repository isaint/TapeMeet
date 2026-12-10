import XCTest
@testable import RecorderCore

final class RecapTodoTests: XCTestCase {
    func testSecondsParsesClock() {
        XCTAssertEqual(MeetingCompanion.seconds("03:10"), 190)
        XCTAssertEqual(MeetingCompanion.seconds("1:02:03"), 3723)
        XCTAssertNil(MeetingCompanion.seconds(""))
        XCTAssertNil(MeetingCompanion.seconds("约 3 分钟"))
    }

    func testParseStateReadsTodos() {
        let raw = #"好的 {"topic":"上线","todos":[{"who":"周明","what":"定预算明细","due":"下周五","at":"08:12"},{"who":"","what":"  ","due":"","at":""},{"what":"联系第三方"}]}"#
        let s = MeetingCompanion.parseState(raw)
        XCTAssertEqual(s?.todos.count, 2)
        XCTAssertEqual(s?.todos.first, MeetingState.Todo(who: "周明", what: "定预算明细", due: "下周五", at: "08:12"))
        XCTAssertEqual(s?.todos.last?.who, "")
    }

    func testOldStateWithoutTodosStillDecodes() throws {
        let s = try JSONDecoder().decode(MeetingState.self, from: Data(#"{"topic":"x","lines":3}"#.utf8))
        XCTAssertEqual(s.todos, [])
    }

    func testSummarySectionListsTodosAsTasks() {
        var st = MeetingState()
        st.lines = 10; st.updatedAt = 60
        st.todos = [MeetingState.Todo(who: "李娜", what: "确认联调时间", due: "明天", at: "05:00")]
        let md = MeetingCompanion.summarySection(st)
        XCTAssertTrue(md.contains("### 待办"))
        XCTAssertTrue(md.contains("- [ ] 确认联调时间（李娜） 📅 明天"))
    }

    func testParseStateReadsBriefAndKeywords() {
        let raw = #"{"topic":"x","brief":"定了预算 120 万","keywords":[" 预算 ","","上线"]}"#
        let s = MeetingCompanion.parseState(raw)
        XCTAssertEqual(s?.brief, "定了预算 120 万")
        XCTAssertEqual(s?.keywords, ["预算", "上线"])
        let old = try? JSONDecoder().decode(MeetingState.self, from: Data(#"{"topic":"x"}"#.utf8))
        XCTAssertEqual(old?.brief, "")
        XCTAssertEqual(old?.keywords, [])
    }

    func testSummarySectionLeadsWithBrief() {
        var st = MeetingState()
        st.lines = 5; st.brief = "定了上线日期"; st.keywords = ["上线", "灰度"]
        st.chapters = [MeetingState.Chapter(at: "00:10", title: "开场", summary: "")]
        let md = MeetingCompanion.summarySection(st)
        XCTAssertTrue(md.contains("> 定了上线日期"))
        XCTAssertTrue(md.contains("关键词：上线 · 灰度"))
    }
}
