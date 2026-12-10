import CoreGraphics
import XCTest
@testable import RecorderCore

/// 2.39 画板：方正分区，不再两侧挂卡片。名字都是虚构的。
final class BoardLayoutTests: XCTestCase {
    private func state() -> MeetingState {
        var s = MeetingState()
        s.brief = "定了 Q3 预算，上线日期待客户确认"
        s.chapters = [.init(at: "03:10", title: "第三季度预算", summary: ""), .init(at: "09:45", title: "招聘计划", summary: ""),
                      .init(at: "21:05", title: "上线时间", summary: "")]
        s.map = MindNode("Q3 预算", [
            MindNode("上线时间", [MindNode("建议 12 月 15 日发布"), MindNode("测试需两周")]),
            MindNode("第三季度预算", [MindNode("总额 120 万"), MindNode("市场 40 万"), MindNode("增长 10.4%")]),
            MindNode("招聘计划", [MindNode("下月招 2 名工程师", [MindNode("前端 1 名"), MindNode("后端 1 名")])]),
            MindNode("客户反馈", [MindNode("希望增加中文支持")]),
        ])
        s.decided = ["预算总额 120 万"]
        s.open = ["上线日期"]
        s.todos = [.init(who: "Lena Hart", what: "下周五前定预算明细", due: "下周五", at: "08:12"),
                   .init(who: "", what: "联系第三方", due: "明天", at: "22:40")]
        return s
    }

    private func measure(_ k: BoardLayout.TextKind, _ t: String, _ w: CGFloat) -> CGSize {
        let per: CGFloat = k == .statValue ? 18 : 13
        let lines = max(1, ceil(CGFloat(t.count) * per / max(w, 1)))
        return CGSize(width: min(w, CGFloat(t.count) * per), height: lines * (k == .statValue ? 26 : 18))
    }

    func testContentSortsByTimeAndCollectsNumbers() {
        let c = BoardContent.make(state(), title: "", now: "上线时间")
        XCTAssertEqual(c.title, "Q3 预算")
        XCTAssertEqual(c.sections.map(\.title), ["上线时间", "第三季度预算", "招聘计划", "客户反馈"], "顺序照脑图")
        XCTAssertEqual(c.sections.map(\.at), ["21:05", "03:10", "09:45", ""], "时间取对得上的章节")
        XCTAssertEqual(c.sections[2].bullets, ["下月招 2 名工程师：前端 1 名；后端 1 名"])
        XCTAssertEqual(c.stats.map(\.value), ["12 月 15 日", "120 万", "2 名", "40 万"], "每个话题轮流取，同一个数只要一次")
        XCTAssertEqual(c.stats[1].label, "总额")
        XCTAssertEqual(c.stats[2].label, "招聘计划", "数在句子中间就用话题名")
        XCTAssertEqual(c.stats[3].label, "市场")
        XCTAssertEqual(c.todos, ["Lena Hart：下周五前定预算明细", "联系第三方（明天）"])
    }

    func testFuzzyChapterMatch() {
        let ch: [MeetingState.Chapter] = [.init(at: "02:53", title: "主持人开场与议程", summary: ""), .init(at: "03:51", title: "Quinn：Top of minds 与成绩", summary: ""),
                                          .init(at: "17:38", title: "Ivo：财务纪律与 macro", summary: "")]
        XCTAssertEqual(BoardContent.chapterIndex("开场与议程", ch, from: 0), 0)
        XCTAssertEqual(BoardContent.chapterIndex("Quinn：成绩回顾", ch, from: 1), 1)
        XCTAssertEqual(BoardContent.chapterIndex("Ivo：财务与 macro", ch, from: 2), 2)
        XCTAssertNil(BoardContent.chapterIndex("抽奖", ch, from: 0))
    }

    func testChaptersOnlyWhenNoMap() {
        var s = MeetingState()
        s.chapters = [.init(at: "00:30", title: "开场", summary: "介绍三项议程"), .init(at: "03:10", title: "预算", summary: "总额 92B，同比 +8%")]
        let c = BoardContent.make(s)
        XCTAssertEqual(c.sections.map(\.title), ["开场", "预算"])
        XCTAssertEqual(c.stats.map(\.value), ["92B"])
    }

    private func check(_ l: BoardLayout, file: StaticString = #filePath, line: UInt = #line) {
        let boxes = l.rects.filter { [.header, .stat, .section, .list].contains($0.kind) }
        for a in boxes { for b in boxes where a.id < b.id {
            XCTAssertFalse(a.frame.insetBy(dx: 0.5, dy: 0.5).intersects(b.frame), "\(a.kind) × \(b.kind)", file: file, line: line)
        } }
        for r in l.rects { XCTAssertLessThanOrEqual(r.frame.maxX, l.size.width + 0.5, file: file, line: line); XCTAssertLessThanOrEqual(r.frame.maxY, l.size.height + 0.5, file: file, line: line) }
        // 每段文字都落在某个框里
        for t in l.labels {
            XCTAssertTrue(boxes.contains { $0.frame.insetBy(dx: -0.5, dy: -0.5).contains(t.frame) }, t.text, file: file, line: line)
        }
    }

    func testWideIsGridRowsAligned() {
        let c = BoardContent.make(state(), now: "上线时间")
        let l = BoardLayout.make(c, width: 900, measure: measure)
        XCTAssertEqual(l.columns, 2)
        check(l)
        let secs = l.rects.filter { $0.kind == .section }
        XCTAssertEqual(secs.count, 4)
        XCTAssertEqual(secs[0].frame.minY, secs[1].frame.minY, "同一行顶对齐")
        XCTAssertEqual(secs[0].frame.height, secs[1].frame.height, "同一行等高")
        XCTAssertLessThan(secs[0].frame.minX, secs[1].frame.minX)
        XCTAssertEqual(l.rects.filter { $0.kind == .list }.count, 3, "已定 / 待定 / 待办")
        XCTAssertEqual(l.rects.first?.kind, .header)
        XCTAssertTrue(l.labels.contains { $0.kind == .now })
    }

    func testNarrowIsSingleColumn() {
        let l = BoardLayout.make(BoardContent.make(state()), width: 420, measure: measure)
        XCTAssertEqual(l.columns, 1)
        check(l)
        let xs = Set(l.rects.filter { $0.kind == .section || $0.kind == .list }.map(\.frame.minX))
        XCTAssertEqual(xs.count, 1, "窄的时候一列")
        XCTAssertFalse(l.labels.contains { $0.kind == .now })
    }

    func testVeryWideThreeColumns() {
        let l = BoardLayout.make(BoardContent.make(state()), width: 1300, measure: measure)
        XCTAssertEqual(l.columns, 3)
        check(l)
    }
}
