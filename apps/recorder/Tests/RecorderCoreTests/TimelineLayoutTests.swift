import CoreGraphics
import XCTest
@testable import RecorderCore

final class TimelineLayoutTests: XCTestCase {
    private func sample() -> MindNode {
        MindNode("周会", (0..<6).map { i in
            MindNode("话题\(i)", (0..<(i % 3 + 1)).map { j in MindNode("要点\(i)-\(j)", j == 0 ? [MindNode("细节", [])] : []) })
        })
    }
    private func measure(_ k: TimelineLayout.Kind, _ t: String, _ w: CGFloat) -> CGSize {
        CGSize(width: min(w, CGFloat(t.count) * 13 + 24), height: k == .pill ? 24 : 36)
    }
    private func noOverlap(_ l: TimelineLayout, file: StaticString = #filePath, line: UInt = #line) {
        for a in l.items { for b in l.items where a.id < b.id {
            XCTAssertFalse(a.frame.insetBy(dx: 0.5, dy: 0.5).intersects(b.frame), "\(a.text) × \(b.text)", file: file, line: line)
        } }
        for it in l.items { XCTAssertLessThanOrEqual(it.frame.maxX, l.size.width + 0.5); XCTAssertLessThanOrEqual(it.frame.maxY, l.size.height + 0.5) }
    }

    func testWideAlternatesSides() {
        let l = TimelineLayout.make(sample(), now: "预算", width: 900, measure: measure)
        XCTAssertTrue(l.wide)
        noOverlap(l)
        for c in l.items where c.kind == .card {
            XCTAssertEqual(c.frame.midX > l.spineX, c.section % 2 == 0, c.text)
        }
        let pills = l.items.filter { $0.kind == .pill }
        XCTAssertEqual(pills.count, 6)
        XCTAssertEqual(pills.map(\.frame.minY), pills.map(\.frame.minY).sorted(), "话题按时间往下排")
        XCTAssertEqual(l.items.last?.kind, .now)
    }

    func testNarrowKeepsEverythingRight() {
        let l = TimelineLayout.make(sample(), now: "", width: 400, measure: measure)
        XCTAssertFalse(l.wide)
        noOverlap(l)
        for it in l.items { XCTAssertGreaterThan(it.frame.minX, l.spineX) }
        XCTAssertFalse(l.items.contains { $0.kind == .now })
    }

    func testCardsFoldThirdLevel() {
        XCTAssertEqual(TimelineLayout.cards(MindNode("x", [MindNode("招聘", [MindNode("前端", []), MindNode("后端", [])]), MindNode("另算", [])])),
                       ["招聘：前端；后端", "另算"])
    }
}
