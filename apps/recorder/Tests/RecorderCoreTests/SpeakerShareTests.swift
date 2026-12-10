import Foundation
import XCTest
@testable import RecorderCore

/// 2.28 谁在说：按定稿字幕字数算占比，可能 / 认不出 / 我分开标。
final class SpeakerShareTests: XCTestCase {
    private func cap(_ src: Caption.Source, _ t: String, _ s: Double, _ who: String? = nil, final: Bool = true) -> Caption {
        Caption(source: src, text: t, isFinal: final, seconds: s, speaker: who)
    }

    func testWeightCountsHanziAndWords() {
        XCTAssertEqual(SpeakerShare.weight("预算定了"), 4)
        XCTAssertEqual(SpeakerShare.weight("we ship V5 next week"), 5)
        XCTAssertEqual(SpeakerShare.weight("Kafka 故障"), 3)
        XCTAssertEqual(SpeakerShare.weight("  ，。 "), 0)
    }

    func testShareTiersAndOrder() {
        let cs = [
            cap(.remote, "我们下周把报价发过去", 5, "林夏"),          // 10
            cap(.remote, "价格还要再看", 12, "周远?"),                // 6
            cap(.me, "好的我来跟进", 20),                             // 6 → 我
            cap(.remote, "补充一点", 30, "对方2"),                    // 4
            cap(.remote, "报价单含税吗", 40, "林夏"),                 // 6
            cap(.remote, "没定稿的不算", 41, "林夏", final: false),
        ]
        let s = SpeakerShare.make(cs, me: "李明")
        XCTAssertEqual(s.chars, 32)
        XCTAssertEqual(s.entries.map(\.name), ["林夏", "周远", "李明", "对方2"], "同样多时先开口的在前")
        XCTAssertEqual(s.entries.map(\.tier), ["confirmed", "probable", "me", "unknown"])
        XCTAssertEqual(s.entries[0].lines, 2)
        XCTAssertEqual(s.entries[0].share, 0.5, accuracy: 0.001)
        XCTAssertEqual(s.entries.map(\.share).reduce(0, +), 1, accuracy: 0.0001)
        XCTAssertEqual(s.entries[1].first, 12)
        XCTAssertGreaterThan(s.seconds, 0)
    }

    func testProbableAndConfirmedSamePersonMerge() {
        let s = SpeakerShare.make([cap(.remote, "第一句话", 1, "周远?"), cap(.remote, "第二句话", 2, "周远")], me: "")
        XCTAssertEqual(s.entries.count, 1)
        XCTAssertEqual(s.entries[0].tier, "confirmed", "同一人以更可信的为准")
    }

    func testFrontmatterInCaptionLog() {
        let log = CaptionLog()
        log.setMe("李明")
        log.add(cap(.remote, "我们下周把报价发过去", 5, "林夏"))
        log.add(cap(.me, "好的我来跟进", 9))
        let md = log.markdown(title: "测试会", app: "Teams", started: Date(timeIntervalSince1970: 0), stem: "x")
        XCTAssertTrue(md.contains("speaker_share:\n  - name: \"林夏\"\n    tier: confirmed\n    share: 0.625"), md)
        XCTAssertTrue(md.contains("  - name: \"李明\"\n    tier: me"))
        XCTAssertTrue(md.contains("speaker_share_basis:"))
    }

    func testSingleSpeakerWritesNoShare() {
        let log = CaptionLog()
        log.add(cap(.me, "只有我在说", 1))
        let md = log.markdown(title: "独白", app: "", started: Date(timeIntervalSince1970: 0), stem: "x")
        XCTAssertFalse(md.contains("speaker_share"))
    }

    func testJSONShape() throws {
        let s = SpeakerShare.make([cap(.remote, "报价单含税吗", 61.7, "林夏"), cap(.me, "含税", 70)], me: "李明")
        let j = s.json()
        XCTAssertEqual(j.first?["name"] as? String, "林夏")
        XCTAssertEqual(j.first?["first"] as? Int, 61)
        XCTAssertNotNil(try? JSONSerialization.data(withJSONObject: ["speakers": j]))
        let round = try JSONDecoder().decode(SpeakerShare.self, from: JSONEncoder().encode(s))
        XCTAssertEqual(round, s)
    }
}
