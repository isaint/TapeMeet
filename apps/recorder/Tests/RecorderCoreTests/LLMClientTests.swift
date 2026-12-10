import XCTest
@testable import RecorderCore

/// 2.34：流式快稿（say 先出）+ 主备对冲
final class LLMClientTests: XCTestCase {
    private func lane(_ parts: [String], delay: Double = 0, fail: Bool = false) -> LLMClient.Stream {
        { _, _, _, _ in
            AsyncThrowingStream { cont in
                let t = Task {
                    try? await Task.sleep(nanoseconds: UInt64(delay * 1_000_000_000))
                    if Task.isCancelled { cont.finish(); return }
                    if fail { cont.finish(throwing: CaptionError.connect("down")); return }
                    var acc = ""
                    for p in parts { acc += p; cont.yield(acc) }
                    cont.finish()
                }
                cont.onTermination = { _ in t.cancel() }
            }
        }
    }

    private func collect(_ s: LLMClient.Stream) async throws -> String {
        var last = ""
        for try await x in s("s", "u", 10, nil) { last = x }
        return last
    }

    func testPartialString() {
        XCTAssertNil(MeetingCompanion.partialString("say", in: #"{"worth":true,"say":"计划十二"#))
        XCTAssertEqual(MeetingCompanion.partialString("say", in: #"{"worth":true,"say":"计划\"十二月\"开始。","que"#), #"计划"十二月"开始。"#)
    }

    func testHedgeUsesPrimaryWhenFast() async throws {
        let s = LLMClient.hedged(lane(["a", "b"]), lane(["x"]), after: 0.5)
        let out = try await collect(s)
        XCTAssertEqual(out, "ab")
    }

    func testHedgeBackupWinsWhenPrimarySlow() async throws {
        let s = LLMClient.hedged(lane(["slow"], delay: 2), lane(["fast"]), after: 0.1)
        let t0 = Date()
        let out = try await collect(s)
        XCTAssertEqual(out, "fast")
        XCTAssertLessThan(Date().timeIntervalSince(t0), 1.5)
    }

    func testHedgeBackupStartsImmediatelyWhenPrimaryFails() async throws {
        let s = LLMClient.hedged(lane([], fail: true), lane(["ok"]), after: 5)
        let t0 = Date()
        let out = try await collect(s)
        XCTAssertEqual(out, "ok")
        XCTAssertLessThan(Date().timeIntervalSince(t0), 1)
    }

    func testHedgeFailsWhenBothFail() async {
        let s = LLMClient.hedged(lane([], fail: true), lane([], delay: 0.05, fail: true), after: 5)
        do { _ = try await collect(s); XCTFail("should throw") } catch {}
    }

    func testDeadline() async {
        let s = LLMClient.deadline(lane(["late"], delay: 2)("s", "u", 1, nil), 0.1)
        do { for try await _ in s {}; XCTFail("should time out") } catch {}
    }

    func testHedgedAskReturnsWinner() async throws {
        let ask = LLMClient.hedged({ _, _, _, _ in try await Task.sleep(nanoseconds: 2_000_000_000); return "主" },
                                   { _, _, _, _ in "备" }, after: 0.1)
        let out = try await ask("s", "u", 1, nil)
        XCTAssertEqual(out, "备")
    }
}

/// 2.35：字幕中间结果就提前起草
final class SpeculativeDraftTests: XCTestCase {
    actor Counter { var users: [String] = []; func add(_ u: String) { users.append(u) } }

    private func companion(_ n: Counter) -> MeetingCompanion {
        var s = CompanionSettings.load(UserDefaults(suiteName: "spec-\(UUID().uuidString)")!)
        s.mentions = true
        return MeetingCompanion(settings: s, names: ["林一舟"], title: "青禾科技 迁移评审", attendees: ["周明"], started: Date(),
            ask: { sys, user, _, _ in
                if sys.contains("worth") {
                    await n.add(user)
                    try await Task.sleep(nanoseconds: 300_000_000)
                    return #"{"worth":true,"say":"计划十二月开始。","web":false,"question":"迁移什么时候开始？"}"#
                }
                return #"{"say":"十二月开始，分三阶段。","points":["11-20 已确认"]}"#
            })
    }

    func testPartialQuestionReusedWhenFinalMatches() async throws {
        let n = Counter(), c = companion(n)
        await c.speculate(Caption(source: .remote, text: "迁移大概什么时候开始呢", isFinal: false, seconds: 1, speaker: "周明"))
        try await Task.sleep(nanoseconds: 100_000_000)
        guard case .question(let who, let text, let at)? = await c.add(Caption(source: .remote, text: "迁移大概什么时候开始呢？", isFinal: true, seconds: 2, speaker: "周明")) else {
            return XCTFail("expected question")
        }
        let a = await c.answerQuestion(who: who, text: text, at: at)
        XCTAssertEqual(a?.say, "十二月开始，分三阶段。")
        let users = await n.users
        XCTAssertEqual(users.count, 1, "draft started on the partial and reused")
        XCTAssertTrue(users[0].contains("迁移大概什么时候开始呢"))
    }

    func testPartialDroppedWhenFinalDiffers() async throws {
        let n = Counter(), c = companion(n)
        await c.speculate(Caption(source: .remote, text: "迁移大概什么时候开始呢", isFinal: false, seconds: 1, speaker: "周明"))
        guard case .question(let who, let text, let at)? = await c.add(Caption(source: .remote, text: "迁移大概什么时候开始呢？另外成本会不会比现在高很多呢？", isFinal: true, seconds: 3, speaker: "周明")) else {
            return XCTFail("expected question")
        }
        _ = await c.answerQuestion(who: who, text: text, at: at)
        let users = await n.users
        XCTAssertEqual(users.count, 2, "stale partial discarded, fresh draft for the full sentence")
        XCTAssertTrue(users[1].contains("成本"))
    }

    func testReplayGivesSoFarThenRest() async throws {
        let (s, cont) = AsyncThrowingStream<String, Error>.makeStream()
        let r = LLMClient.Replay(s)
        cont.yield("a"); cont.yield("ab")
        try await Task.sleep(nanoseconds: 50_000_000)
        var got: [String] = []
        let t = Task { for try await x in r.stream() { got.append(x) }; return got }
        try await Task.sleep(nanoseconds: 50_000_000)
        cont.yield("abc"); cont.finish()
        let out = try await t.value
        XCTAssertEqual(out, ["ab", "abc"])
    }
}
