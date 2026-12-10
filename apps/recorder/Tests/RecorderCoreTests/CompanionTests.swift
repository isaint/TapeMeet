import XCTest
@testable import RecorderCore

/// 2.13 会中助手（虚构人名：林一舟 = 我，别名 一舟 / Yizhou / Joe Lin；对方 周明）。大模型用假的 ask 代替。
final class CompanionTests: XCTestCase {
    var names: [String] { Self.names }
    static let names = MyNames.clean(["林一舟", "Yizhou Lin", "Yizhou", "Joe Lin", "yizhoulin", "yizhou.lin.ms", "一舟总", "L"])

    func testNamesExpandAndDropAccountStyle() {
        XCTAssertTrue(names.contains("一舟"))           // 三字中文名 → 名
        XCTAssertTrue(names.contains("Yizhou"))
        XCTAssertTrue(names.contains("Joe Lin"))
        XCTAssertFalse(names.contains("yizhoulin"))     // 账号名
        XCTAssertFalse(names.contains("yizhou.lin.ms"))
        XCTAssertFalse(names.contains("L"))
        XCTAssertEqual(names.filter { $0.lowercased() == "yizhou" }.count, 1)
    }

    func testMatcherUsesWordBoundariesForLatin() {
        XCTAssertEqual(MentionMatcher.hit("一舟，你那边预算定了吗？", names: names), "一舟")
        XCTAssertNotNil(MentionMatcher.hit("yizhou can you confirm the date", names: names))
        XCTAssertNil(MentionMatcher.hit("Yizhoutown is a place", names: names))
        XCTAssertNil(MentionMatcher.hit("预算下周确认", names: names))
    }

    func testParseMentionTreatsParaphraseAsMention() {
        let p = MeetingCompanion.parseMention(#"{"to_me":true,"kind":"mention","who":"周明","ask":"x"}"#)
        XCTAssertEqual(p?.toMe, false)
        let q = MeetingCompanion.parseMention(#"好的 {"to_me":true,"kind":"question","who":"周明","ask":"预算定了没有"}"#)
        XCTAssertEqual(q, .init(toMe: true, kind: .question, who: "周明", ask: "预算定了没有"))
        XCTAssertNil(MeetingCompanion.parseMention("not json"))
    }

    func testPromptCarriesParaphraseRule() {
        let s = MeetingCompanion.mentionSystem(me: "林一舟", names: names)
        XCTAssertTrue(s.contains("的意思是"))
        XCTAssertTrue(s.contains("林一舟"))
    }

    private func companion(_ reply: @escaping @Sendable (String) -> String) -> MeetingCompanion {
        var s = CompanionSettings.load(UserDefaults(suiteName: "companion-\(UUID().uuidString)")!)
        s.mentions = true
        return MeetingCompanion(settings: s, names: names, title: "测试会", attendees: ["周明"], started: Date(),
                                ask: { sys, user, _, _ in reply(sys.contains("会议开到哪了") ? "RECAP" + user : user) })
    }

    func testQuestionMakesCardAndRepeatsMerge() async {
        let c = companion { _ in #"{"to_me":true,"kind":"question","who":"周明","ask":"预算定了没有"}"# }
        let e1 = await c.add(Caption(source: .remote, text: "一舟，预算定了吗？", isFinal: true, seconds: 0), at: 10)
        guard case .new(let m1)? = e1 else { return XCTFail("want new, got \(String(describing: e1))") }
        XCTAssertEqual(m1.who, "周明")
        let e2 = await c.add(Caption(source: .remote, text: "一舟，还有时间？", isFinal: true, seconds: 0), at: 40)
        guard case .merged(let m2)? = e2 else { return XCTFail("want merged") }
        XCTAssertEqual(m2.count, 2)
        let e3 = await c.add(Caption(source: .remote, text: "一舟，第三个问题", isFinal: true, seconds: 0), at: 200)
        guard case .new? = e3 else { return XCTFail("after 60 s it is a new card") }
        let shown = await c.mentions.filter(\.shown).count
        XCTAssertEqual(shown, 2)
    }

    func testMentionOnlyIsLoggedNotShown() async {
        let c = companion { _ in #"{"to_me":false,"kind":"mention","who":"","ask":""}"# }
        let e = await c.add(Caption(source: .remote, text: "我猜一舟的意思是先做 base", isFinal: true, seconds: 0, speaker: "对方1"), at: 5)
        guard case .logged(let m)? = e else { return XCTFail("want logged") }
        XCTAssertEqual(m.who, "对方1")
        XCTAssertFalse(m.shown)
    }

    func testNoNameNoCallAndMyReplyMarksAnswered() async {
        let calls = Counter()
        let c = companion { _ in calls.bump(); return #"{"to_me":true,"kind":"request","who":"","ask":"更新报价"}"# }
        _ = await c.add(Caption(source: .remote, text: "预算下周确认", isFinal: true, seconds: 0), at: 1)
        XCTAssertEqual(calls.n, 0)
        _ = await c.add(Caption(source: .remote, text: "一舟你去更新一下报价", isFinal: true, seconds: 0), at: 20)
        XCTAssertEqual(calls.n, 1)
        _ = await c.add(Caption(source: .me, text: "好的，我今天下班前发出来", isFinal: true, seconds: 0), at: 30)
        let m = await c.mentions.first
        XCTAssertEqual(m?.who, "对方")
        XCTAssertEqual(m?.answered, true)
        let md = await c.markdownSection()
        XCTAssertTrue(md.contains("✅ 对方 〔00:20〕请你做：更新报价"), md)
    }

    func testRecapIsIncremental() async {
        let seen = Box()
        let c = companion { user in
            seen.set(user)
            return #"{"topic":"预算","points":[{"at":"00:01","text":"预算下周确认"}],"decided":["先做 base"],"open":["时间"]}"#
        }
        for i in 0 ..< 3 { _ = await c.add(Caption(source: .remote, text: "第\(i)句", isFinal: true, seconds: 0), at: Double(i)) }
        let fresh = await c.stale()
        XCTAssertFalse(fresh)                       // 不到 12 句不自动更新
        let s = await c.refresh(force: true)
        XCTAssertEqual(s.topic, "预算")
        XCTAssertEqual(s.lines, 3)
        _ = await c.add(Caption(source: .me, text: "第3句我说的", isFinal: true, seconds: 0), at: 9)
        _ = await c.refresh(force: true)
        XCTAssertTrue(seen.v.contains("第3句我说的"))
        XCTAssertFalse(seen.v.contains("第0句"))    // 只送新句子，旧的在上一版状态里
        XCTAssertTrue(seen.v.contains("先做 base"))
    }

    func testParseStateAndExport() async {
        let s = MeetingCompanion.parseState(#"{"topic":"t","points":[{"at":"01:00","text":"p"}],"decided":[],"open":["o"]}"#)
        XCTAssertEqual(s?.points.first?.text, "p")
        let c = companion { _ in "{}" }
        let ex = await c.export()
        XCTAssertEqual(ex["schema"] as? String, "aimeetings-companion/1")
    }

    /// 真打 gpt-5.4-mini（要 az 登录）：COMPANION_LIVE=1 swift test --filter testLive
    func testLiveClassification() async throws {
        try XCTSkipUnless(ProcessInfo.processInfo.environment["COMPANION_LIVE"] == "1")
        let cases: [(String, Bool)] = [
            ("一舟，你那边预算下周能定下来吗？", true),
            ("Yizhou, can you confirm the go-live date by Friday?", true),
            ("一舟你回去把报价单更新一下发给我", true),
            ("我猜一舟的意思是先做 base 版本", false),
            ("这个跟一舟上周已经对过了", false),
        ]
        for (text, want) in cases {
            let c = MeetingCompanion(settings: .load(), names: names, title: "测试会", attendees: ["周明"])
            let t0 = Date()
            let e = await c.add(Caption(source: .remote, text: text, isFinal: true, seconds: 0), at: 5)
            let shown: Bool
            switch e { case .new?: shown = true; default: shown = false }
            print("LIVE \(String(format: "%.1f", Date().timeIntervalSince(t0)))s shown=\(shown) \(String(describing: e))")
            XCTAssertEqual(shown, want, text)
        }
    }

    func testCaptionLogAppendix() {
        let log = CaptionLog()
        log.add(Caption(source: .remote, text: "你好", isFinal: true, seconds: 1))
        log.setAppendix("\n## 问我的\n- ❓ 周明")
        let md = log.markdown(title: "t", app: "a", started: Date(), stem: "s")
        XCTAssertTrue(md.hasSuffix("- ❓ 周明\n"))
    }
}

final class Counter: @unchecked Sendable {
    private let l = NSLock(); private var _n = 0
    var n: Int { l.lock(); defer { l.unlock() }; return _n }
    func bump() { l.lock(); _n += 1; l.unlock() }
}

final class Box: @unchecked Sendable {
    private let l = NSLock(); private var _v = ""
    var v: String { l.lock(); defer { l.unlock() }; return _v }
    func set(_ s: String) { l.lock(); _v = s; l.unlock() }

}

extension CompanionTests {
    // MARK: 2.25 边开边总结 + 脑图

    func testParseChaptersAndMindMap() {
        let raw = #"{"topic":"预算","chapters":[{"at":"00:10","title":"开场","summary":"介绍议程"},{"at":"05:00","title":"预算","summary":"Q3 预算 120 万"}],"map":{"t":"季度会","c":[{"t":"预算","c":[{"t":"120 万"},{"t":"下周确认"}]},{"text":"人员(招聘)","children":[{"t":"2 人"}]}]}}"#
        let s = MeetingCompanion.parseState(raw)
        XCTAssertEqual(s?.chapters.count, 2)
        XCTAssertEqual(s?.chapters.last?.title, "预算")
        XCTAssertEqual(s?.map?.t, "季度会")
        XCTAssertEqual(s?.map?.c.count, 2)
        XCTAssertEqual(s?.map?.c[1].t, "人员(招聘)")
        let mm = s!.map!.mermaid()
        XCTAssertTrue(mm.hasPrefix("mindmap"), mm)
        XCTAssertTrue(mm.contains("root((季度会))"), mm)
        XCTAssertFalse(mm.contains("人员(招聘)"), mm)       // 半角括号会被 Mermaid 当节点形状
        XCTAssertTrue(mm.contains("120 万"), mm)
    }

    func testMindNodeLimits() {
        let kids = (0 ..< 20).map { ["t": "k\($0)"] }
        let n = MindNode.parse(["t": "r", "c": kids])
        XCTAssertEqual(n?.c.count, 8)
        var deep: [String: Any] = ["t": "d5"]
        for i in (0 ..< 5).reversed() { deep = ["t": "d\(i)", "c": [deep]] }
        var depth = 0; var cur = MindNode.parse(deep)
        while let x = cur { depth += 1; cur = x.c.first }
        XCTAssertLessThanOrEqual(depth, 4)
        XCTAssertNil(MindNode.parse("not a dict"))
    }

    func testSummarySectionHasChaptersAndMermaid() {
        var st = MeetingState()
        st.lines = 10; st.updatedAt = 125
        st.chapters = [.init(at: "00:10", title: "开场", summary: "介绍议程")]
        st.decided = ["先做 base"]; st.open = ["时间"]
        st.map = MindNode("季度会", [MindNode("预算", [MindNode("120 万")])])
        let md = MeetingCompanion.summarySection(st)
        XCTAssertTrue(md.contains("## 会中总结"), md)
        XCTAssertTrue(md.contains("02:05"), md)
        XCTAssertTrue(md.contains("开场"), md)
        XCTAssertTrue(md.contains("先做 base"), md)
        XCTAssertTrue(md.contains("```mermaid"), md)
        XCTAssertEqual(MeetingCompanion.summarySection(MeetingState()), "")
    }

    func testEagerRefreshWhilePanelOpen() async {
        var s = CompanionSettings.load(UserDefaults(suiteName: "companion-\(UUID().uuidString)")!)
        s.mentions = false
        let c = MeetingCompanion(settings: s, names: names, title: "测试会", attendees: [], started: Date().addingTimeInterval(-100),
                                 ask: { _, _, _, _ in #"{"topic":"t","chapters":[{"at":"00:01","title":"开场","summary":""}]}"# })
        for i in 0 ..< 4 { _ = await c.add(Caption(source: .remote, text: "第\(i)句话", isFinal: true, seconds: 0), at: Double(i)) }
        let lazy = await c.stale()
        XCTAssertFalse(lazy)                         // 面板关着：不到 12 句不更新
        let four = await c.stale(eager: true)
        XCTAssertFalse(four)                         // 2.31.1：面板开着要 5 句
        _ = await c.add(Caption(source: .remote, text: "第4句话", isFinal: true, seconds: 0), at: 4)
        let eager = await c.stale(eager: true)
        XCTAssertTrue(eager)
        let st = await c.refresh(eager: true)
        XCTAssertEqual(st.chapters.first?.title, "开场")
        for i in 5 ..< 11 { _ = await c.add(Caption(source: .remote, text: "第\(i)句话", isFinal: true, seconds: 0), at: Double(i)) }
        let again = await c.stale(eager: true)
        XCTAssertFalse(again)                        // 距上次不到 90 秒
    }
}

/// 2.31：会上别人提问 → 起草回答（会上内容 + 联网）
final class QuestionAnswerTests: XCTestCase {
    func testLocalQuestionPrefilter() {
        XCTAssertTrue(QuestionMatcher.looksLikeQuestion("这个方案的价格大概是多少"))
        XCTAssertTrue(QuestionMatcher.looksLikeQuestion("迁移到云上大概需要多久？"))
        XCTAssertTrue(QuestionMatcher.looksLikeQuestion("How does the pricing work for this tier"))
        XCTAssertFalse(QuestionMatcher.looksLikeQuestion("能听到吗？"), "small talk")
        XCTAssertFalse(QuestionMatcher.looksLikeQuestion("对吧？"))
        XCTAssertFalse(QuestionMatcher.looksLikeQuestion("我们下周再同步一下进展。"))
    }

    private func companion(reply: @escaping @Sendable (String, String) -> String,
                           search: @escaping @Sendable (String) -> (String, [WebSource])) -> MeetingCompanion {
        var s = CompanionSettings.load(UserDefaults(suiteName: "qa-\(UUID().uuidString)")!)
        s.mentions = true
        return MeetingCompanion(settings: s, names: ["林一舟"], title: "客户交流", attendees: ["周明"], started: Date(),
                                ask: { sys, user, _, _ in reply(sys, user) }, searchAsk: { _, user, _ in search(user) })
    }

    func testOthersQuestionRaisesEventAndDraftsAnswerWithSources() async {
        let c = companion(reply: { sys, _ in
            sys.contains("值得帮我准备答案") ? #"{"worth":true,"question":"数据能不能留在国内区域？","web":true}"# : "{}"
        }, search: { user in
            XCTAssertTrue(user.contains("周明 在会上问"))
            return (#"{"answer":"可以，选中国区部署即可 ([example.com](https://example.com/a))\n- 详见文档","refs":["00:10"]}"#,
                    [WebSource(title: "文档", url: "https://example.com/a")])
        })
        let ev = await c.add(Caption(source: .remote, text: "你们的数据能不能留在国内区域？", isFinal: true, seconds: 0, speaker: "周明"), at: 10)
        guard case .question(let who, let text, let at)? = ev else { return XCTFail("want question, got \(String(describing: ev))") }
        XCTAssertEqual(who, "周明")
        let a = await c.answerQuestion(who: who, text: text, at: at)
        XCTAssertEqual(a?.question, "数据能不能留在国内区域？")
        XCTAssertEqual(a?.answer, "可以，选中国区部署即可\n- 详见文档")
        XCTAssertEqual(a?.sources.first?.url, "https://example.com/a")
        XCTAssertEqual(a?.web, true)
        let again = await c.add(Caption(source: .remote, text: "那价格是多少呢？", isFinal: true, seconds: 0), at: 20)
        XCTAssertNil(again, "at most one auto question per 30 s")
        let sec = await c.qaSection()
        XCTAssertTrue(sec.contains("周明 问："))
    }

    func testSmallTalkQuestionIsSkipped() async {
        let c = companion(reply: { _, _ in #"{"worth":false}"# }, search: { _ in XCTFail("no search"); return ("", []) })
        let a = await c.answerQuestion(who: "周明", text: "大家能看到我的屏幕吗", at: 5)
        XCTAssertNil(a)
    }

    func testParseResponsesCollectsTextAndCitations() {
        let j: [String: Any] = ["output": [
            ["type": "web_search_call"],
            ["type": "message", "content": [["type": "output_text", "text": "答案",
                                             "annotations": [["type": "url_citation", "url": "https://a.example", "title": "A"],
                                                             ["type": "url_citation", "url": "https://a.example", "title": "A"]]]]]]]
        let (t, s) = MeetingCompanion.parseResponses(j)
        XCTAssertEqual(t, "答案")
        XCTAssertEqual(s, [WebSource(title: "A", url: "https://a.example")])
        XCTAssertEqual(MeetingCompanion.responsesURL(endpoint: "https://x.cognitiveservices.azure.com/openai/v1/")?.absoluteString,
                       "https://x.cognitiveservices.azure.com/openai/v1/responses")
        let b = MeetingCompanion.searchBody(model: "gpt-5.4-mini", system: "s", user: "u", maxTokens: 100)
        XCTAssertEqual((b["tools"] as? [[String: String]])?.first?["type"], "web_search")
    }
}
