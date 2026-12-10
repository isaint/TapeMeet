@testable import RecorderCore
import XCTest

/// 2.51：闲聊不录——暂停录入的几段。
final class PauseSpansTests: XCTestCase {
    func testToggleRecordsSpansAndTotal() {
        var p = PauseSpans()
        XCTAssertFalse(p.paused)
        XCTAssertTrue(p.toggle(at: 120))
        XCTAssertTrue(p.paused)
        XCTAssertEqual(p.total(now: 150), 30)
        XCTAssertFalse(p.toggle(at: 180))
        XCTAssertEqual(p.spans, [.init(start: 120, end: 180)])
        p.toggle(at: 600.04)
        p.close(at: 645.06)                       // 停录时还在暂停：算到停止那一刻
        XCTAssertFalse(p.paused)
        XCTAssertEqual(p.json, [[120, 180], [600, 645.1]])
        XCTAssertEqual(p.total(), 105.02, accuracy: 0.01)
    }

    func testZeroLengthToggleLeavesNoSpan() {
        var p = PauseSpans()
        p.toggle(at: 10); p.toggle(at: 10)
        XCTAssertTrue(p.spans.isEmpty)
        p.close(at: 20)                           // 没在暂停：什么都不做
        XCTAssertTrue(p.spans.isEmpty)
    }
}
