import Foundation
import XCTest
@testable import RecorderCore

/// 2.23 会上标记、磁盘空间换算、改名后的字幕记录来源。
final class MeetingMarksTests: XCTestCase {
    func testDedupWithinThreeSecondsPerKind() {
        let m = MeetingMarks()
        XCTAssertNotNil(m.add(MeetingMark(kind: .key, at: 10, context: "a")))
        XCTAssertNil(m.add(MeetingMark(kind: .key, at: 12, context: "a")), "同一类 3 秒内只算一次")
        XCTAssertNotNil(m.add(MeetingMark(kind: .todo, at: 11, context: "a")), "别的类不受影响")
        XCTAssertNotNil(m.add(MeetingMark(kind: .key, at: 14, context: "b")))
        XCTAssertEqual(m.count, 3)
        XCTAssertEqual(m.all.map(\.at), [10, 11, 14])
    }

    func testJSONAndSection() throws {
        let ms = [MeetingMark(kind: .todo, at: 3725.4, context: "下周三前把报价发过去"), MeetingMark(kind: .decision, at: 60, context: nil)]
        let j = MeetingMarks.json(stem: "20990101_000000_teams", ms)
        XCTAssertEqual(j["schema"] as? String, "aimeetings-marks/1")
        let first = try XCTUnwrap((j["marks"] as? [[String: Any]])?.first)
        XCTAssertEqual(first["kind"] as? String, "action_item")
        XCTAssertEqual(first["stamp"] as? String, "01:02:05")
        XCTAssertEqual(first["at"] as? Double, 3725.4)
        let sec = MeetingMarks.section(ms)
        XCTAssertTrue(sec.contains("## 会上标记"))
        XCTAssertTrue(sec.contains("### 待办（1）"))
        XCTAssertTrue(sec.contains("「下周三前把报价发过去」"))
        XCTAssertTrue(sec.contains("（这一刻）"))
        XCTAssertLessThan(sec.range(of: "待办")!.lowerBound, sec.range(of: "决定")!.lowerBound, "按 重点/待办/决定/问题 排")
        XCTAssertEqual(MeetingMarks.section([]), "")
    }

    func testCaptionLogPlacesMarksAfterTheirCaption() {
        let log = CaptionLog()
        log.add(Caption(source: .remote, text: "我们先看预算", isFinal: true, seconds: 5, speaker: "Ada Vance"))
        log.add(Caption(source: .remote, text: "报价下周三前发", isFinal: true, seconds: 20, speaker: "Ada Vance"))
        log.add(Caption(source: .me, text: "好的", isFinal: true, seconds: 40))
        XCTAssertEqual(log.lastFinal?.text, "好的")
        log.setMarks([MeetingMark(kind: .todo, at: 23, context: "报价下周三前发", afterCaption: 20),
                      MeetingMark(kind: .key, at: 99, context: nil)])
        let md = log.markdown(title: "Demo", app: "Teams", started: Date(timeIntervalSince1970: 0), stem: "s")
        XCTAssertTrue(md.contains("source: TapeMeet\n"))
        XCTAssertTrue(md.contains("marks: 2"))
        let todo = md.range(of: "[!note] ☐ 待办")!.lowerBound
        XCTAssertGreaterThan(todo, md.range(of: "报价下周三前发")!.lowerBound)
        XCTAssertLessThan(todo, md.range(of: "好的")!.lowerBound, "插在标记那句之后、下一句之前")
        XCTAssertTrue(md.contains("[!note] ★ 重点"), "没有对应字幕的标记放在最后")
        XCTAssertTrue(md.contains("## 会上标记"))
    }

    func testDiskSpace() {
        XCTAssertEqual(DiskSpace.minutesLeft(Int64(1.6 * Double(1 << 30))), 60)
        XCTAssertNotNil(DiskSpace.available(at: FileManager.default.temporaryDirectory.appendingPathComponent("not/yet/created")))
        XCTAssertEqual(DiskSpace.gb(3 << 30), "3.0 GB")
    }

}
