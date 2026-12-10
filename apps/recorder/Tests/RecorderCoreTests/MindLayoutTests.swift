import XCTest
@testable import RecorderCore

/// 2.25.1 脑图排版（飞书式：根在中间，话题分左右，子树垂直居中，互不重叠）。
final class MindLayoutTests: XCTestCase {
    private func measure(_ t: String, _ d: Int) -> CGSize { CGSize(width: CGFloat(t.count) * 14 + 20, height: d == 0 ? 40 : d == 1 ? 30 : 24) }

    private func map(_ topics: Int) -> MindNode {
        MindNode("季度会", (0 ..< topics).map { i in MindNode("话题\(i)", (0 ..< 3).map { MindNode("要点\(i)-\($0)") }) })
    }

    func testFewTopicsGrowRightOnly() {
        let l = MindLayout.make(map(3), measure: measure)
        let root = l.items[0]
        XCTAssertTrue(l.items.dropFirst().allSatisfy { $0.side == 1 && $0.frame.minX > root.frame.maxX })
    }

    func testManyTopicsSplitBothSidesAndDoNotOverlap() {
        let l = MindLayout.make(map(6), measure: measure)
        let root = l.items[0]
        let right = l.items.filter { $0.depth == 1 && $0.side == 1 }, left = l.items.filter { $0.depth == 1 && $0.side == -1 }
        XCTAssertEqual(right.count, 3); XCTAssertEqual(left.count, 3)
        XCTAssertTrue(left.allSatisfy { $0.frame.maxX < root.frame.minX })
        for (i, a) in l.items.enumerated() { for b in l.items[(i + 1)...] { XCTAssertFalse(a.frame.intersects(b.frame), "\(a.text) / \(b.text)") } }
        XCTAssertTrue(l.items.allSatisfy { $0.frame.minX >= 0 && $0.frame.maxX <= l.size.width && $0.frame.maxY <= l.size.height })
        // 子节点紧跟父节点，同一分支同色
        for it in l.items where it.depth == 2 {
            let p = l.items[it.parent!]
            XCTAssertEqual(it.branch, p.branch)
            XCTAssertEqual(it.side == 1 ? it.frame.minX - p.frame.maxX : p.frame.minX - it.frame.maxX, 40, accuracy: 0.01)
        }
    }

    func testRootCenteredOnItsSubtrees() {
        let l = MindLayout.make(map(2), measure: measure)
        let kids = l.items.filter { $0.depth == 1 }
        let mid = (kids.map(\.frame.minY).min()! + kids.map(\.frame.maxY).max()!) / 2
        XCTAssertEqual(l.items[0].frame.midY, mid, accuracy: 1)
    }

    /// 2.25.2 默认：飞书逻辑图（向右），话题再多也只往右长，互不重叠。
    func testLogicRightKeepsEverythingRight() {
        let l = MindLayout.make(map(6), bilateral: false, vGap1: 18, vGapN: 6, measure: measure)
        let root = l.items[0]
        XCTAssertTrue(l.items.dropFirst().allSatisfy { $0.side == 1 && $0.frame.minX > root.frame.maxX })
        for (i, a) in l.items.enumerated() { for b in l.items[(i + 1)...] { XCTAssertFalse(a.frame.intersects(b.frame), "\(a.text) / \(b.text)") } }
    }
}
