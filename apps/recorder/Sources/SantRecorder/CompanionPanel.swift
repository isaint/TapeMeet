import AppKit
import Carbon.HIToolbox
import RecorderCore
import SwiftUI

/// 2.13：会上的「问我的」卡片和「到哪了」面板（会议转写模型与「谁问我」设计 2026-11-18 §2a）。
/// 卡片：屏幕右上角，不抢焦点、所有桌面（含全屏会议）可见；25 秒后自己收起，鼠标停在上面不收。
/// 面板：⌃⌥W 或菜单栏「到哪了」打开；打开时先显示已有的状态，同时增量更新一次。
@MainActor
final class CompanionModel: ObservableObject {
    @Published var cards: [Mention] = []
    @Published var mentions: [Mention] = []
    @Published var state = MeetingState() {
        didSet { markFresh(old: oldValue) }
    }
    @Published var updating = false
    /// 2.26.1：这次整理新出现的条目（Otter / Zoom 的「新」标记），90 秒后淡掉。
    @Published var fresh: Set<String> = []
    private var freshClear: DispatchWorkItem?
    /// 2.26.1：点章节 / 要点 / 待办的时间，左边字幕跳过去（飞书妙记、Teams 章节都能点时间跳转）。
    @Published var jump: (at: Double, token: Int)?
    private var jumpToken = 0
    func jumpTo(_ clock: String) {
        guard let t = MeetingCompanion.seconds(clock) else { return }
        jumpToken += 1; follow = false; jump = (t, jumpToken)
    }
    private func markFresh(old: MeetingState) {
        guard old.updatedAt > 0, state.updatedAt != old.updatedAt else { if state.updatedAt == 0 { fresh = [] }; return }
        var was = Set(old.chapters.map { "c" + $0.title } + old.points.map { "p" + $0.text } + old.decided.map { "d" + $0 } + old.open.map { "o" + $0 } + old.todos.map { "t" + $0.what })
        if old.topic != state.topic { was.remove("topic") } else { was.insert("topic") }
        let now = Set(state.chapters.map { "c" + $0.title } + state.points.map { "p" + $0.text } + state.decided.map { "d" + $0 } + state.open.map { "o" + $0 } + state.todos.map { "t" + $0.what } + ["topic"])
        fresh = now.subtracting(was)
        freshClear?.cancel()
        let w = DispatchWorkItem { [weak self] in withAnimation(.easeOut(duration: 0.6)) { self?.fresh = [] } }
        freshClear = w
        DispatchQueue.main.asyncAfter(deadline: .now() + 90, execute: w)
    }
    @Published var active = false
    @Published var title = ""
    @Published var elapsed = ""
    /// 2.31：这场到现在的 AI 成本（估算）
    @Published var cost = ""
    /// 2.27：这场开始的时间（一图流标题下写日期）。
    @Published var startedAt: Date?
    var onOverview: () -> Void = {}
    /// 2.28：谁说了多少（一图流里的「谁在说」；分不出人时是 nil）。
    @Published var share: SpeakerShare?
    var onAnswered: (Int, Bool) -> Void = { _, _ in }
    var onRefresh: () -> Void = {}
    var onBigMap: () -> Void = {}
    /// 2.19：看共享屏幕。
    @Published var screenPages: [ScreenPage] = []
    @Published var screenStatus = ""
    @Published var screenOn = false
    @Published var screenPermissionDenied = false
    var onScreen: () -> Void = {}
    var onOpenScreenPrivacy: () -> Void = {}
    /// 屏幕上的页（不含没共享内容的画面），最新的在后。
    var pagesShown: [ScreenPage] { screenPages.filter { !$0.isEmpty && !$0.brief } }

    /// 2.24：面板分页。2.25：左边一直是流式字幕，右边 总结 / 脑图 / 笔记 / 问 AI（飞书妙记式边开边总结）。
    enum Tab: String, CaseIterable { case recap = "总结", map = "AI 视图", notes = "笔记", ask = "问 AI" }

    /// 2.25：面板左边的流式字幕（定稿句 + 两路各一行正在说的）。
    /// 2.30：带声音编号（点名字改人）和译文（面板里也看双语）。
    struct LiveLine: Identifiable, Equatable {
        let id: Int; let at: Double; var who: String; let me: Bool; let text: String
        var voice: Int? = nil
        var source: Caption.Source = .remote
        var tr: String? = nil
    }
    @Published var live: [LiveLine] = []
    @Published var partial: [String: (who: String, text: String, tr: String?)] = [:] {
        didSet { partialVersion &+= 1 }
    }
    @Published var partialVersion = 0
    @Published var follow = true
    private var nextLive = 1
    /// 2.30：点说话人名字 / 说话人条上的名字弹改人菜单（声纹没开 / 没就绪时 nil）。
    /// 2.38：改成直接弹找人框（打字找人，回车关联）。
    var speakerPick: ((Int, Caption.Source, NSPoint) -> Void)? { didSet { canLabel = speakerPick != nil } }
    @Published private(set) var canLabel = false
    /// 2.30：刚改完名的一句提示（说话人条上显示几秒）。
    @Published var speakersFlash = "" {
        didSet {
            guard !speakersFlash.isEmpty else { return }
            let s = speakersFlash
            DispatchQueue.main.asyncAfter(deadline: .now() + 6) { [weak self] in if self?.speakersFlash == s { self?.speakersFlash = "" } }
        }
    }
    /// 2.30：面板里是否显示译文（翻译开着）。
    @Published var bilingual = false

    /// 返回定稿句在面板里的编号（译文回来时按它放回去）。
    @discardableResult
    func feed(_ c: Caption, at: Double, showPartial: Bool) -> Int? {
        let who = Self.who(c.isMe, c.speaker)
        let key = c.isMe ? "me" : "remote"
        if c.isFinal {
            let t = c.text.trimmingCharacters(in: .whitespacesAndNewlines)
            let keepTr = partial[key]?.tr
            partial[key] = nil
            guard !t.isEmpty else { return nil }
            live.append(LiveLine(id: nextLive, at: at, who: who, me: c.isMe, text: t, voice: c.voice, source: c.source,
                                 tr: keepTr.map { $0 + " …" }))
            nextLive += 1
            if live.count > 1500 { live.removeFirst(live.count - 1500) }
            return nextLive - 1
        } else if showPartial {
            let old = partial[key]
            partial[key] = (who, c.text, old?.tr)
        }
        return nil
    }

    static func who(_ me: Bool, _ speaker: String?) -> String { me && speaker == nil ? "我" : (speaker ?? "对方") }

    /// 将当前面板里的定稿字幕转回 `[Caption]`（供一键复制 Markdown 与导出 `.srt` / `.vtt` 字幕）。
    func liveCaptions() -> [Caption] {
        live.map {
            Caption(source: $0.source, text: $0.text, isFinal: true, seconds: $0.at,
                    speaker: $0.me ? nil : $0.who, voice: $0.voice)
        }
    }

    /// 一键生成可直接粘贴到 Notion / Obsidian / 飞书 / GitHub 的会议纪要 Markdown。
    func exportMarkdown() -> String {
        let captions = liveCaptions()
        let body = MeetingSummary.recapBody(state: state, mentions: mentions)
        guard !body.isEmpty || !captions.isEmpty else { return "" }
        return MeetingSummary.markdown(
            title: title.isEmpty ? "会议纪要" : title,
            app: "TapeMeet",
            started: startedAt ?? Date(),
            stem: title.isEmpty ? "meeting" : title,
            body: body,
            post: nil,
            live: captions,
            overview: false
        )
    }

    /// 2.30：某句的译文到了。
    func setTranslation(_ tr: String, line id: Int) {
        guard let i = live.lastIndex(where: { $0.id == id }) else { return }
        live[i].tr = tr
    }

    /// 2.30：没说完那句先翻的半句。
    func setPartialTranslation(_ tr: String, source: Caption.Source) {
        let key = source == .me ? "me" : "remote"
        guard let p = partial[key] else { return }
        partial[key] = (p.who, p.text, tr)
    }

    /// 2.30：声纹结果变了 / 人改了名：面板里已有的句子按声音编号换名字（合并了的声音换成同一个编号）。
    /// name 返回 nil = 不认识这个编号，保持原样。
    func relabel(_ name: (Int, Caption.Source) -> (root: Int, who: String)?) {
        var out = live, changed = false
        for i in out.indices {
            guard let v = out[i].voice, let n = name(v, out[i].source) else { continue }
            if n.root != v { out[i].voice = n.root; changed = true }
            if n.who != out[i].who { out[i].who = n.who; changed = true }
        }
        if changed { live = out }
    }

    /// 2.30：会上出现过的声音（按第一次说话的先后），给面板顶上的「说话人」条。
    struct Voice: Identifiable, Equatable { let id: Int; let who: String; let source: Caption.Source; let lines: Int }
    var voices: [Voice] { Self.voices(live) }
    static func voices(_ lines: [LiveLine]) -> [Voice] {
        var order: [Int] = [], seen: [Int: (String, Caption.Source, Int)] = [:]
        for l in lines {
            guard let v = l.voice else { continue }
            if let s = seen[v] { seen[v] = (l.who, s.1, s.2 + 1) } else { order.append(v); seen[v] = (l.who, l.source, 1) }
        }
        return order.compactMap { v in seen[v].map { Voice(id: v, who: $0.0, source: $0.1, lines: $0.2) } }
    }

    /// 2.30：字幕和屏幕的页按时间排在一起。
    enum Item: Identifiable {
        case line(LiveLine), page(ScreenPage)
        var id: String { switch self { case .line(let l): return "l\(l.id)"; case .page(let p): return "p\(p.id)" } }
    }
    var timeline: [Item] { Self.timeline(live, pages: pagesShown) }
    static func timeline(_ lines: [LiveLine], pages: [ScreenPage]) -> [Item] {
        var out: [Item] = [], ps = pages.sorted { $0.at < $1.at }[...]
        for l in lines {
            while let p = ps.first, p.at <= l.at { out.append(.page(p)); ps = ps.dropFirst() }
            out.append(.line(l))
        }
        out += ps.map { .page($0) }
        return out
    }

    func resetLive() { live = []; partial = [:]; nextLive = 1 }
    @Published var tab: Tab = .recap
    @Published var notes: [MeetingNote] = []
    @Published var recording = false
    @Published var qa: [MeetingQA] = []
    @Published var asking: String?
    @Published var focusToken = 0
    var onAddNote: (String) -> Void = { _ in }
    var onDeleteNote: (Int) -> Void = { _ in }
    var onAsk: (String) -> Void = { _ in }
    /// 2.31：联网问；点名卡片「帮我答」
    var onAskWeb: (String) -> Void = { _ in }
    /// 2.32：会中快速检索（本机，边打边出）
    var onSearch: (String) async -> [MeetingSearch.Hit] = { _ in [] }
    var onDraftAnswer: (Mention) -> Void = { _ in }
    var onDismissCard: (Int) -> Void = { _ in }
    /// 2.33：点字幕里的一句 / 检索结果：马上答（快稿 + 联网 + 会前背景同时跑）
    var onAnswerLine: (_ who: String, _ text: String, _ at: Double) -> Void = { _, _, _ in }
    /// 2.33：这场会关联的会前背景摘要，问 AI 顶上显示
    @Published var workInfo: String?
    /// 2.31：正在起草答案的那个问题（别人问的）
    @Published var drafting: String?
    /// 2.36：会议模式（会议窗口 + 助手当一个窗口两栏）：提问卡片放进助手顶上，不再浮在会议画面上。
    @Published var docked = false
    /// 2.38：会上别人随口问的（没点我名），答案悄悄放进「问 AI」，不弹卡片；这里数还没看的。
    @Published var newAnswers = 0
    var onOpenAsk: () -> Void = {}
    /// 2.51：暂停录入（闲聊不录）
    @Published var paused = false
    var onTogglePause: () -> Void = {}

    var shown: [Mention] { mentions.filter(\.shown) }
    var unanswered: Int { shown.filter { !$0.answered }.count }
}

private struct CardView: View {
    @ObservedObject var m: CompanionModel
    let mention: Mention
    var close: () -> Void
    var body: some View {
        if mention.id < 0, let x = m.qa.first(where: { $0.id == -mention.id }) { answerCard(x) } else { mentionCard }
    }

    /// 2.31：会上有人提问 → AI 起草的答案卡片。2.38：只留能直接说的一句 + 最多 2 个要点，细节在「问 AI」里。
    private func answerCard(_ x: MeetingQA) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 6) {
                Text("💡").font(.system(size: 12))
                Text((x.asker.map { $0 + " 问：" } ?? "") + x.question)
                    .font(.system(size: 12, weight: .semibold)).foregroundStyle(.white.opacity(0.85)).lineLimit(1)
                Spacer(minLength: 4)
                if x.pending == true { ProgressView().controlSize(.mini) }
                Button(action: close) { Image(systemName: "xmark").font(.system(size: 10, weight: .bold)) }
                    .buttonStyle(.plain).foregroundStyle(.white.opacity(0.6))
            }
            Text(x.say ?? x.answer).font(.system(size: 13, weight: .medium)).foregroundStyle(.white)
                .lineLimit(x.say == nil ? 4 : 3).fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
            ForEach(Array((x.points ?? []).prefix(2).enumerated()), id: \.offset) { _, p in
                Text("• " + p).font(.system(size: 11)).foregroundStyle(.white.opacity(0.75)).lineLimit(1)
            }
            HStack(spacing: 8) {
                Button("复制") { NSPasteboard.general.clearContents(); NSPasteboard.general.setString(x.say ?? x.answer, forType: .string) }
                    .controlSize(.small)
                Button("看全部") { m.onOpenAsk(); close() }.controlSize(.small)
                Spacer()
            }
        }
        .padding(11)
        .frame(maxWidth: m.docked ? .infinity : 328, alignment: .leading)
        .frame(width: m.docked ? nil : 328)
        .background(RoundedRectangle(cornerRadius: 11, style: .continuous).fill(BrandPalette.deep.opacity(0.92)))
        .overlay(RoundedRectangle(cornerRadius: 11, style: .continuous).stroke(BrandPalette.adaptiveAccent.opacity(0.60), lineWidth: 1.2))
    }

    private var mentionCard: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Text("🔔").font(.system(size: 13))
                Text("\(mention.who) · \(MeetingCompanion.clock(mention.at)) \(mention.verb)")
                    .font(.system(size: 12, weight: .semibold)).foregroundStyle(.white.opacity(0.88))
                if mention.count > 1 { Text("连问 \(mention.count) 次").font(.system(size: 11)).foregroundStyle(.orange) }
                Spacer()
                Button(action: close) { Image(systemName: "xmark").font(.system(size: 10, weight: .bold)) }
                    .buttonStyle(.plain).foregroundStyle(.white.opacity(0.6))
            }
            Text(mention.ask).font(.system(size: 14.5, weight: .semibold)).foregroundStyle(.white)
                .fixedSize(horizontal: false, vertical: true)
            Text("「\(mention.quote)」").font(.system(size: 11.5)).foregroundStyle(.white.opacity(0.65)).lineLimit(2)
            HStack {
                Button(mention.answered ? "已答 ✓" : "标为已答") { m.onAnswered(mention.id, !mention.answered); close() }
                    .controlSize(.small)
                if mention.kind == .question {
                    Button("帮我答") { m.onDraftAnswer(mention); close() }.controlSize(.small)
                        .help("按会上内容 + 联网起草一个回答")
                }
                Spacer()
            }
        }
        .padding(12)
        .frame(maxWidth: m.docked ? .infinity : 344, alignment: .leading)
        .frame(width: m.docked ? nil : 344)
        .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(BrandPalette.deep.opacity(0.92)))
        .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).stroke(Color(red: 0.961, green: 0.620, blue: 0.043).opacity(0.75), lineWidth: 1.5))
    }
}

/// 2.36：会议模式里「问你」的卡片缩成一行。
private struct CompactAsk: View {
    @ObservedObject var m: CompanionModel
    let mention: Mention
    var close: () -> Void
    var body: some View {
        HStack(spacing: 8) {
            Text("🔔").font(.system(size: 12))
            Text("\(mention.who) \(mention.verb)").font(.system(size: 11, weight: .semibold)).foregroundStyle(.orange)
            Text(mention.ask).font(.system(size: 13, weight: .medium)).foregroundStyle(.white).lineLimit(1)
            Spacer(minLength: 4)
            if mention.kind == .question {
                Button("帮我答") { m.onDraftAnswer(mention); close() }.controlSize(.small)
            }
            Button(action: { m.onAnswered(mention.id, true); close() }) { Image(systemName: "checkmark") }
                .controlSize(.small).help("标为已答")
            Button(action: close) { Image(systemName: "xmark").font(.system(size: 10, weight: .bold)) }
                .buttonStyle(.plain).foregroundStyle(.white.opacity(0.6))
        }
        .padding(.horizontal, 12).padding(.vertical, 8)
        .background(RoundedRectangle(cornerRadius: 10).fill(Color.black.opacity(0.78)))
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.orange.opacity(0.7), lineWidth: 1.2))
    }
}

private struct CardsView: View {
    @ObservedObject var m: CompanionModel
    var dismiss: (Int) -> Void
    var body: some View {
        VStack(alignment: .trailing, spacing: 8) {
            ForEach(m.cards.suffix(1)) { c in CardView(m: m, mention: c) { dismiss(c.id) } }
            Spacer(minLength: 0)
        }
        .padding(4)
    }
}

/// 2.24：外壳。2.25：左边流式字幕，右边切页（总结 / 脑图 / 笔记 / 问 AI）。
private struct AssistantView: View {
    @ObservedObject var m: CompanionModel
    var body: some View {
        GeometryReader { g in
            // 2.36：会议模式下助手只占 1/3 屏（约 560–640 宽），左右两栏太挤：改成上下——
            // 顶上是提问卡片（有人问就在这），中间实时字幕，下面切页；上下分隔线可拖。
            if g.size.width < 760 { narrow } else { wide }
        }
        .frame(minWidth: 420, idealWidth: 860, minHeight: 360, idealHeight: 600)
        .tint(BrandPalette.adaptiveAccent)
    }

    private var wide: some View {
        HSplitView {
            TranscriptView(m: m).frame(minWidth: 200, idealWidth: 380)
            VStack(spacing: 0) {
                cards
                actions
                tabs
                page
            }
            .frame(minWidth: 290, idealWidth: 440)
        }
    }

    private var narrow: some View {
        VStack(spacing: 0) {
            cards.padding(.bottom, m.docked && !m.cards.isEmpty ? 6 : 0)
            VSplitView {
                TranscriptView(m: m).frame(minHeight: 160, idealHeight: 380)
                VStack(spacing: 0) {
                    actions
                    tabs.padding(.bottom, 2)
                    page
                }
                .frame(minHeight: 220)
            }
        }
    }

    @AppStorage("companionBoardStyle") private var boardStyle = MapStyle.board.rawValue

    /// 2.46：助手一打开就能用的几件事（以前「一键总结」藏在问 AI 里、画板在 AI 视图里、一图流在总结页头上）。
    private var actions: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 6) {
                Button { m.tab = .ask; m.onAsk(MeetingQA.oneClickSummary) } label: { Label("一键总结", systemImage: "sparkles") }
                    .buttonStyle(.borderedProminent)
                    .disabled(!m.active || m.asking != nil)
                    .help("到现在谈了什么、定了什么、还有什么没定，再给 3 个值得问的好问题")
                Button { boardStyle = MapStyle.board.rawValue; m.tab = .map } label: { Label("画板", systemImage: "square.grid.2x2") }
                    .disabled(!m.state.hasBoard && !m.active)
                    .help("把会上的话题、结论、待办排成一张画板")
                Button { m.onOverview() } label: { Label("一图流", systemImage: "rectangle.3.group") }
                    .disabled(m.state.chapters.isEmpty)
                    .help("把整场画成一张图（可存 PNG、复制）")
                Button { boardStyle = MapStyle.board.rawValue; m.onBigMap() } label: { Label("大画板", systemImage: "arrow.up.left.and.arrow.down.right") }
                    .disabled(!m.state.hasBoard)
                    .help("画板单独开一个大窗口")
                Button { m.onRefresh() } label: {
                    if m.updating { ProgressView().controlSize(.mini) } else { Label("更新", systemImage: "arrow.clockwise") }
                }
                .disabled(m.updating || !m.active)
                .help("马上按最新字幕重新总结")
            }
            .controlSize(.small)
            .padding(.horizontal, 12).padding(.top, 8)
        }
    }

    private var tabs: some View {
        Picker("", selection: $m.tab) {
            ForEach(CompanionModel.Tab.allCases, id: \.self) { t in
                Text(t == .notes && !m.notes.isEmpty ? "笔记 \(m.notes.count)"
                     : t == .ask && m.newAnswers > 0 ? "问 AI ·\(m.newAnswers)" : t.rawValue).tag(t)
            }
        }
        .pickerStyle(.segmented).labelsHidden().padding(.horizontal, 12).padding(.top, 10)
        .onChange(of: m.tab) { _, t in if t == .ask { m.newAnswers = 0 } }
    }

    @ViewBuilder private var cards: some View {
        if m.docked && !m.cards.isEmpty {
            // 2.36：会议模式：提问卡片在助手栏里（不挡会议画面），最新的在上
            // 建议应答（💡）排最前、完整显示；「问你」的卡片缩成一行（点「帮我答」再展开成应答）
            // 2.38：同一时间只有一张
            VStack(spacing: 6) {
                ForEach(m.cards.suffix(1)) { c in
                    if c.id < 0 { CardView(m: m, mention: c) { m.onDismissCard(c.id) } }
                    else { CompactAsk(m: m, mention: c) { m.onDismissCard(c.id) } }
                }
            }
            .padding(.horizontal, 10).padding(.top, 8)
            .transition(.move(edge: .top).combined(with: .opacity))
        }
    }

    @ViewBuilder private var page: some View {
        switch m.tab {
        case .recap: RecapView(m: m)
        case .map: MindMapView(m: m)
        case .notes: NotesView(m: m)
        case .ask: AskView(m: m)
        }
    }
}

/// 2.25：流式字幕（和字幕窗是同一份识别，字幕窗关着也有）。往上翻时不自动跟随，点「回到最新」再跟。
private struct TranscriptView: View {
    @ObservedObject var m: CompanionModel
    @State private var flash: Int?
    /// 2.33：鼠标停在哪句上（显示「答」按钮）
    @State private var hoverID: Int?
    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                AppBrandIcon(size: 18)
                Circle()
                    .fill(m.active ? (m.paused ? Color.orange : Color(red: 0.937, green: 0.267, blue: 0.267)) : Color.secondary.opacity(0.4))
                    .frame(width: 7, height: 7)
                Text(m.active || m.live.isEmpty ? "实时字幕" : "上一场字幕")
                    .font(.system(size: 13.5, weight: .semibold))
                if !m.elapsed.isEmpty {
                    Text(m.elapsed)
                        .font(.system(size: 11.5, weight: .medium).monospacedDigit())
                        .foregroundStyle(BrandPalette.adaptiveAccent)
                        .padding(.horizontal, 7).padding(.vertical, 2)
                        .background(Capsule().fill(BrandPalette.adaptiveSoftFill))
                }
                if !m.cost.isEmpty {
                    Text("AI " + m.cost).font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                        .help("这场到现在的 AI 成本：真实用量 × 2026-11 公开价（估算，不是账单）")
                }
                Spacer()
                // 2.51：闲聊不录——暂停录入（⌃⌥P），声音写静音、字幕和 AI 都不听
                if m.recording {
                    Button { m.onTogglePause() } label: {
                        Label(m.paused ? "继续录入" : "闲聊·暂停", systemImage: m.paused ? "play.fill" : "pause.fill")
                    }
                    .controlSize(.small).tint(m.paused ? .orange : BrandPalette.adaptiveAccent)
                    .help(m.paused ? "继续录（⌃⌥P）" : "暂停录入（⌃⌥P）：这段闲聊写成静音，不出字幕、不进纪要，计时照走")
                }
                if m.follow { Toggle("跟随", isOn: $m.follow).toggleStyle(.checkbox).controlSize(.small) }
                else { Button("回到最新 ↓") { m.follow = true }.controlSize(.small) }
            }
            .padding(.horizontal, 14).padding(.vertical, 9)
            Divider()
            speakerStrip
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 8) {
                        if m.live.isEmpty && m.partial.isEmpty {
                            VStack(spacing: 8) {
                                Image(systemName: m.active ? "waveform.circle" : "mic.circle")
                                    .font(.system(size: 32, weight: .light))
                                    .foregroundStyle(.tertiary)
                                Text(m.active ? "正在等待语音输入…" : "尚未开始录音")
                                    .font(.callout.weight(.medium))
                                    .foregroundStyle(.secondary)
                                Text(m.active ? "检测到对话后，字幕与说话人标签会实时显示在这里。" : "按 ⌃⌥R 开始录音，或从菜单栏打开「实时字幕」。")
                                    .font(.caption)
                                    .foregroundStyle(.tertiary)
                                    .multilineTextAlignment(.center)
                            }
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 36)
                        }
                        // 2.30：屏幕上翻到的页按时间插在字幕里（这页讲了什么 + 会上围绕它说了什么）
                        ForEach(m.timeline) { item in
                            switch item {
                            case .line(let l):
                                line(l, final: true)
                                    .padding(.horizontal, 4).padding(.vertical, 2)
                                    .contentShape(Rectangle())
                                    .onHover { h in if h { hoverID = l.id } else if hoverID == l.id { hoverID = nil } }
                                    .contextMenu {
                                        Button("马上帮我答这句") { m.onAnswerLine(l.who, l.text, l.at) }
                                        Button("复制") { NSPasteboard.general.clearContents(); NSPasteboard.general.setString(l.text, forType: .string) }
                                    }
                                    .background(RoundedRectangle(cornerRadius: 6).fill(BrandPalette.adaptiveAccent.opacity(flash == l.id ? 0.16 : 0)))
                                    .id(l.id)
                            case .page(let p):
                                PageMarker(p: p)
                            }
                        }
                        ForEach(["remote", "me"], id: \.self) { k in
                            if let p = m.partial[k], !p.text.isEmpty {
                                line(LiveLine(id: -1, at: -1, who: p.who, me: k == "me", text: p.text, tr: p.tr.map { $0 + " …" }), final: false)
                            }
                        }
                        Color.clear.frame(height: 1).id("bottom")
                    }
                    .padding(12)
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .onChange(of: m.live.count) { _, _ in if m.follow { proxy.scrollTo("bottom", anchor: .bottom) } }
                .onChange(of: m.partialVersion) { _, _ in if m.follow { proxy.scrollTo("bottom", anchor: .bottom) } }
                .onChange(of: m.follow) { _, on in if on { proxy.scrollTo("bottom", anchor: .bottom) } }
                .onChange(of: m.jump?.token) { _, _ in
                    guard let t = m.jump?.at, let l = m.live.first(where: { $0.at >= t - 2 }) ?? m.live.last else { return }
                    withAnimation { proxy.scrollTo(l.id, anchor: .top) }
                    flash = l.id
                    DispatchQueue.main.asyncAfter(deadline: .now() + 2.5) { if flash == l.id { withAnimation { flash = nil } } }
                }
                .onAppear { proxy.scrollTo("bottom", anchor: .bottom) }
            }
        }
        .background(Color(nsColor: .textBackgroundColor).opacity(0.5))
    }

    private typealias LiveLine = CompanionModel.LiveLine

    /// 2.30：会上出现过的声音，一个一个列出来，点名字就能标是谁（不用等字幕窗上那句话还在）。
    @ViewBuilder private var speakerStrip: some View {
        let vs = m.voices
        if m.canLabel, !vs.isEmpty {
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 4) {
                    Image(systemName: "person.wave.2").font(.caption).foregroundStyle(.secondary)
                    Text("说话人 · 点名字，直接打字找人").font(.caption).foregroundStyle(.secondary)
                    if !m.speakersFlash.isEmpty { Text("· " + m.speakersFlash).font(.caption).foregroundStyle(.green).lineLimit(1) }
                }
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(vs) { v in
                            Button { popSpeaker(v.id, v.source) } label: {
                                HStack(spacing: 3) {
                                    Text(v.who).font(.callout.weight(.semibold))
                                    if Self.unsure(v.who) { Image(systemName: "pencil").font(.caption2) }
                                    Text("\(v.lines)").font(.caption2.monospacedDigit()).foregroundStyle(.secondary)
                                }
                                .padding(.horizontal, 8).padding(.vertical, 3)
                                .background(Capsule().fill((v.who == "我" ? BrandPalette.adaptiveAccent : Self.color(v.who)).opacity(Self.unsure(v.who) ? 0.22 : 0.12)))
                                .overlay(Capsule().stroke(Self.unsure(v.who) ? Color.orange.opacity(0.6) : .clear, style: StrokeStyle(lineWidth: 1, dash: [3, 2])))
                            }
                            .buttonStyle(.plain)
                            .foregroundStyle(v.who == "我" ? BrandPalette.adaptiveAccent : Self.color(v.who))
                            .help("说了 \(v.lines) 句 · 点一下标是谁")
                        }
                    }
                }
            }
            .padding(.horizontal, 12).padding(.vertical, 6)
            Divider()
        }
    }

    /// 还没认出 / 没把握的名字（「对方2」「名字?」）：提示可以点。
    static func unsure(_ who: String) -> Bool { who.hasPrefix("对方") || who.hasSuffix("?") || who == PostTranscript.roomUnknown }

    private func popSpeaker(_ voice: Int, _ src: Caption.Source) {
        guard let pick = m.speakerPick else { NSSound.beep(); return }
        pick(voice, src, NSEvent.mouseLocation)
    }

    private func line(_ l: LiveLine, final: Bool) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 6) {
                let color = l.me ? BrandPalette.adaptiveAccent : Self.color(l.who)
                if let v = l.voice, final, m.canLabel {
                    Button { popSpeaker(v, l.source) } label: {
                        Text(l.who).font(.caption.weight(.semibold)).foregroundStyle(color)
                            .underline(Self.unsure(l.who), pattern: .dot)
                    }
                    .buttonStyle(.plain).help("点名字标是谁")
                } else {
                    Text(l.who).font(.caption.weight(.semibold)).foregroundStyle(color)
                }
                if l.at >= 0 { Text(MeetingCompanion.clock(l.at)).font(.caption2.monospacedDigit()).foregroundStyle(.tertiary) }
                // 2.33：点「答」马上出应答方案（问句一直显示，其他句子鼠标停上去才显示）
                if final, l.id >= 0, m.active, hoverID == l.id || Self.looksLikeQuestion(l.text) {
                    Button { m.onAnswerLine(l.who, l.text, l.at) } label: {
                        Label("答", systemImage: "bolt.fill").font(.caption2.weight(.semibold))
                    }
                    .buttonStyle(.borderless).foregroundStyle(.orange)
                    .help("马上帮我答这句：几秒出快稿，联网与背景综合版随后替换")
                }
            }
            Text(l.text)
                .font(.system(size: 13))
                .lineSpacing(3)
                .foregroundStyle(final ? .primary : .secondary)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
            if m.bilingual, let tr = l.tr, !tr.isEmpty {
                Text(tr)
                    .font(.system(size: 12.5))
                    .lineSpacing(2.5)
                    .foregroundStyle(Color.teal.opacity(final ? 1 : 0.72))
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    /// 像问句：问号结尾，或带常见疑问词。
    static func looksLikeQuestion(_ t: String) -> Bool {
        let s = t.trimmingCharacters(in: .whitespacesAndNewlines)
        if s.hasSuffix("?") || s.hasSuffix("？") { return true }
        return ["吗", "呢", "多少", "多久", "怎么", "为什么", "能不能", "是不是", "有没有", "哪些", "什么时候"].contains { s.contains($0) }
    }

    /// 2.42：和字幕窗同一套颜色（按名字，跨启动稳定）。
    static func color(_ who: String) -> Color { SpeakerColors.color(who) }
}

/// 2.30：字幕里插的一页屏幕：翻到这页的时间、这页讲什么、要点，和会上围绕它说了什么（屏幕 + 讲话融合）。
private struct PageMarker: View {
    let p: ScreenPage
    @State private var open = false
    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack(spacing: 6) {
                Image(systemName: "rectangle.on.rectangle").font(.caption).foregroundStyle(BrandPalette.adaptiveAccent)
                Text("屏幕 · 第 \(p.no) 页\(p.revisit ? "（回到这页）" : "")").font(.caption.weight(.semibold)).foregroundStyle(BrandPalette.adaptiveAccent)
                Text(MeetingCompanion.clock(p.at)).font(.caption2.monospacedDigit()).foregroundStyle(.tertiary)
                Spacer(minLength: 0)
                if !p.points.isEmpty {
                    Button(open ? "收起" : "要点 \(p.points.count)") { open.toggle() }.buttonStyle(.link).font(.caption)
                }
            }
            Text(p.label).font(.callout.weight(.medium)).fixedSize(horizontal: false, vertical: true)
            if !p.summary.isEmpty {
                Text(p.summary).font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            } else if !p.understood {
                Text("正在看这页…").font(.caption).foregroundStyle(.secondary)
            }
            if open {
                ForEach(Array(p.points.enumerated()), id: \.offset) { _, x in
                    Text("· " + x).font(.callout).fixedSize(horizontal: false, vertical: true)
                }
            }
            if !p.said.isEmpty {
                HStack(alignment: .firstTextBaseline, spacing: 4) {
                    Image(systemName: "text.bubble").font(.caption2).foregroundStyle(.secondary)
                    Text("讲到这页：" + p.said).font(.callout).fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .padding(8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 8).fill(BrandPalette.adaptiveAccent.opacity(0.08)))
        .overlay(alignment: .leading) { Rectangle().fill(BrandPalette.adaptiveAccent.opacity(0.55)).frame(width: 3) }
        .clipShape(RoundedRectangle(cornerRadius: 8))
    }
}

/// 2.25：脑图。2.25.2 按飞书思维笔记默认主题（逻辑图向右、单一蓝色系、圆角折线）重画。
/// 2.26：默认改成飞书会议「AI 视图」式时间线（话题标签挂在竖线上，要点是浅色卡片），脑图留作第二种看法。
private struct MindMapView: View {
    @ObservedObject var m: CompanionModel
    @AppStorage("companionBoardStyle") private var style = MapStyle.board.rawValue
    @State private var fit = true
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Picker("", selection: $style) { ForEach(MapStyle.allCases, id: \.rawValue) { Text($0.label).tag($0.rawValue) } }
                    .pickerStyle(.segmented).labelsHidden().frame(width: 180).controlSize(.small)
                if m.updating { ProgressView().controlSize(.small) }
                Spacer()
                if m.state.map != nil {
                    if style == MapStyle.mind.rawValue {
                        Picker("", selection: $fit) { Text("适应").tag(true); Text("原大").tag(false) }
                            .pickerStyle(.segmented).labelsHidden().frame(width: 96).controlSize(.small)
                    }
                    Button { m.onBigMap() } label: { Image(systemName: "arrow.up.left.and.arrow.down.right") }
                        .help("大窗口看").controlSize(.small)
                    Button { copyMermaid(m.state.map) } label: { Image(systemName: "doc.on.doc") }
                        .help("复制 Mermaid（贴进 Obsidian 直接出图）").controlSize(.small)
                }
                Button("更新") { m.onRefresh() }.disabled(m.updating || !m.active).controlSize(.small)
            }
            if m.state.hasBoard {
                Group {
                    if style == MapStyle.board.rawValue { BoardView(content: BoardContent.make(m.state, now: m.active ? m.state.topic : "")) }
                    else if let map = m.state.map, style == MapStyle.mind.rawValue { MindBoard(map: map, fit: fit) }
                    else if let map = m.state.map { TimelineBoard(map: map, now: m.active ? m.state.topic : "") }
                    else { BoardView(content: BoardContent.make(m.state, now: m.active ? m.state.topic : "")) }
                }
                .clipShape(RoundedRectangle(cornerRadius: 10))
                .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.primary.opacity(0.08)))
                Text("整理到 \(MeetingCompanion.clock(m.state.updatedAt))，面板开着时约每分钟更新；录完写进字幕记录（Mermaid）。")
                    .font(.caption2).foregroundStyle(.tertiary)
            } else {
                Text(m.updating ? "正在整理…" : (m.active ? "会议开始一两分钟后出图，面板开着时会跟着更新。" : "录音开始后才有。"))
                    .foregroundStyle(.secondary)
                Spacer()
            }
        }
        .padding(16)
    }
}

/// 2.26：两种看法。时间线 = 飞书会议「AI 视图」/ 录音「实时总结」；脑图 = 飞书思维笔记逻辑图。
/// 2.39：加「画板」并设为缺省（飞书画板一图流式的方正分区：横幅、数字卡、话题网格、已定 / 待定 / 待办）。
enum MapStyle: String, CaseIterable {
    case board, timeline, mind
    var label: String { switch self { case .board: "画板"; case .timeline: "时间线"; case .mind: "脑图" } }
}

extension MeetingState {
    /// 有东西可画：脑图有话题，或者至少有章节。
    var hasBoard: Bool { (map.map { !$0.c.isEmpty } ?? false) || !chapters.isEmpty }
}

func copyMermaid(_ map: MindNode?) {
    guard let map else { return }
    NSPasteboard.general.clearContents()
    NSPasteboard.general.setString("```mermaid\n" + map.mermaid() + "\n```", forType: .string)
}

/// 画布：fit = 缩到能整张看见（最小 45%），否则原大可拖动滚动。
struct MindBoard: View {
    let map: MindNode
    var fit = true
    var body: some View {
        let layout = MindStyle.layout(map)
        GeometryReader { g in
            let k = fit ? max(0.45, min(1.25, min(g.size.width / layout.size.width, g.size.height / layout.size.height))) : 1
            ScrollView([.horizontal, .vertical]) {
                MindCanvas(layout: layout)
                    .scaleEffect(k, anchor: .topLeading)
                    .frame(width: layout.size.width * k, height: layout.size.height * k, alignment: .topLeading)
                    .frame(minWidth: g.size.width, minHeight: g.size.height)
            }
        }
        .background(MindStyle.paper)
    }
}

/// 2.25.2：按飞书思维笔记 / 妙记思维导图的默认主题重画：「逻辑图（向右）」，根在最左。
/// 只用一个蓝色系，不再彩虹：根是实心蓝块，一级话题浅蓝底深色字，下面的要点是纯文字；
/// 连线是浅灰蓝的圆角折线（从父节点右边伸出一根竖向主干，再圆角拐到每个子节点）。
enum MindStyle {
    static func rgb(_ v: Int, _ a: CGFloat = 1) -> NSColor { BrandTheme.rgb(v, a) }
    static func adaptive(_ light: NSColor, _ dark: NSColor) -> Color { BrandTheme.adaptive(light, dark) }
    static let rootFill = BrandTheme.Mind.rootFill
    static let topicFill = BrandTheme.Mind.topicFill
    static let topicStroke = BrandTheme.Mind.topicStroke
    static let topicText = BrandTheme.Mind.topicText
    static let leafText = BrandTheme.Mind.leafText
    static let line = BrandTheme.Mind.line
    static let paper = BrandTheme.Mind.paper

    static func font(_ depth: Int) -> NSFont {
        switch depth {
        case 0: .systemFont(ofSize: 16, weight: .semibold)
        case 1: .systemFont(ofSize: 14, weight: .medium)
        default: .systemFont(ofSize: 13, weight: .regular)
        }
    }
    static func maxWidth(_ depth: Int) -> CGFloat { depth == 0 ? 200 : depth == 1 ? 180 : 240 }
    static func pad(_ depth: Int) -> CGSize { depth == 0 ? CGSize(width: 16, height: 10) : depth == 1 ? CGSize(width: 12, height: 6) : CGSize(width: 6, height: 3) }

    static func measure(_ t: String, _ depth: Int) -> CGSize {
        let r = (t as NSString).boundingRect(with: CGSize(width: maxWidth(depth), height: 400), options: [.usesLineFragmentOrigin, .usesFontLeading],
                                             attributes: [.font: font(depth)])
        let p = pad(depth)
        return CGSize(width: ceil(r.width) + p.width * 2 + 1, height: ceil(r.height) + p.height * 2)
    }

    static func layout(_ map: MindNode) -> MindLayout {
        MindLayout.make(map, padding: 24, hGap: 40, bilateral: false, vGap1: 18, vGapN: 6) { measure($0, $1) }
    }
}

/// 大窗口：跟面板同一份状态，会上会跟着更新。
private struct BigMapView: View {
    @ObservedObject var m: CompanionModel
    @AppStorage("companionBoardStyle") private var style = MapStyle.board.rawValue
    @State private var fit = true
    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                Text(m.title.isEmpty ? "会议 AI 视图" : m.title).font(.headline).lineLimit(1)
                if !m.state.topic.isEmpty { Text("· 现在在谈：" + m.state.topic).foregroundStyle(.secondary).lineLimit(1) }
                Spacer()
                if m.updating { ProgressView().controlSize(.small) }
                Picker("", selection: $style) { ForEach(MapStyle.allCases, id: \.rawValue) { Text($0.label).tag($0.rawValue) } }
                    .pickerStyle(.segmented).labelsHidden().frame(width: 200)
                if style == MapStyle.mind.rawValue {
                    Picker("", selection: $fit) { Text("适应窗口").tag(true); Text("原大").tag(false) }
                        .pickerStyle(.segmented).labelsHidden().frame(width: 140)
                }
                Button("存成图片…") { savePNG() }.disabled(!m.state.hasBoard)
                Button("复制 Mermaid") { copyMermaid(m.state.map) }.disabled(m.state.map == nil)
            }
            .padding(.horizontal, 16).padding(.vertical, 10)
            Divider()
            if m.state.hasBoard {
                if style == MapStyle.board.rawValue || m.state.map == nil {
                    BoardView(content: BoardContent.make(m.state, title: m.title, now: m.active ? m.state.topic : ""), maxWidth: 1400)
                } else if let map = m.state.map, style == MapStyle.mind.rawValue { MindBoard(map: map, fit: fit) }
                else if let map = m.state.map { TimelineBoard(map: map, now: m.active ? m.state.topic : "", maxWidth: 980) }
            } else {
                Text("还没有图：会议开始一两分钟后出图。").foregroundStyle(.secondary).frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .frame(minWidth: 600, minHeight: 400)
    }

    @MainActor private func savePNG() {
        guard m.state.hasBoard else { return }
        let s = MapStyle(rawValue: style) ?? .board
        let now = m.active ? m.state.topic : ""
        let r: ImageRenderer<AnyView>
        if s == .board || m.state.map == nil {
            let c = BoardContent.make(m.state, title: m.title, now: now)
            r = ImageRenderer(content: AnyView(BoardCanvas(layout: BoardStyle.layout(c, width: 1100)).background(BoardStyle.paper).environment(\.colorScheme, .light)))
        } else {
            r = ImageRenderer(content: AnyView(MindRender.view(m.state.map!, style: s, now: now).environment(\.colorScheme, .light)))
        }
        r.scale = 2
        guard let img = r.nsImage, let tiff = img.tiffRepresentation, let rep = NSBitmapImageRep(data: tiff),
              let png = rep.representation(using: .png, properties: [:]) else { return }
        let panel = NSSavePanel()
        panel.allowedContentTypes = [.png]
        panel.nameFieldStringValue = (m.title.isEmpty ? "会议画板" : m.title + " 画板") + ".png"
        panel.directoryURL = FileManager.default.urls(for: .desktopDirectory, in: .userDomainMask).first
        if panel.runModal() == .OK, let u = panel.url { try? png.write(to: u) }
    }
}

enum MindRender {
    /// 开发用：把一份会议状态 JSON 画成总结页 PNG（离屏，不弹窗）。
    @MainActor static func recapPNG(_ data: Data, dark: Bool, width: CGFloat = 460) -> Data? {
        guard var st = try? JSONDecoder().decode(MeetingState.self, from: data) else { return nil }
        if st.updatedAt == 0 { st.updatedAt = 1500 }
        let m = CompanionModel()
        m.state = st; m.active = true; m.title = "Q3 预算与新品上线"; m.elapsed = "25:12"
        m.fresh = Set(st.todos.suffix(1).map { "t" + $0.what } + st.chapters.suffix(1).map { "c" + $0.title })
        let v = RecapView(m: m, scroll: false).frame(width: width).background(Color(nsColor: .windowBackgroundColor))
            .environment(\.colorScheme, dark ? .dark : .light)
        let r = ImageRenderer(content: v); r.scale = 2
        guard let cg = r.cgImage else { return nil }
        return NSBitmapImageRep(cgImage: cg).representation(using: .png, properties: [:])
    }

    /// 开发用：会议状态 JSON → 画板 PNG。
    @MainActor static func boardPNG(_ data: Data, title: String, now: String, dark: Bool, width: CGFloat) -> Data? {
        guard let st = try? JSONDecoder().decode(MeetingState.self, from: data) else { return nil }
        let c = BoardContent.make(st, title: title, now: now)
        let r = ImageRenderer(content: BoardCanvas(layout: BoardStyle.layout(c, width: width)).background(BoardStyle.paper)
            .environment(\.colorScheme, dark ? .dark : .light))
        r.scale = 2
        guard let cg = r.cgImage else { return nil }
        return NSBitmapImageRep(cgImage: cg).representation(using: .png, properties: [:])
    }

    @MainActor @ViewBuilder static func view(_ map: MindNode, style: MapStyle, now: String, width: CGFloat = 900) -> some View {
        if style == .board { BoardCanvas(layout: BoardStyle.layout(BoardContent.make({ var s = MeetingState(); s.map = map; return s }(), now: now), width: width)).background(BoardStyle.paper) }
        else if style == .mind { MindCanvas(layout: MindStyle.layout(map)).background(MindStyle.paper) }
        else { TimelineCanvas(layout: TimelineStyle.layout(map, now: now, width: width)).background(TimelineStyle.paper) }
    }

    @MainActor static func png(_ json: Any, dark: Bool = false, style: MapStyle = .mind, now: String = "", width: CGFloat = 900) -> Data? {
        guard let map = MeetingCompanion.mindNode(json) else { return nil }
        let r = ImageRenderer(content: view(map, style: style, now: now, width: width).environment(\.colorScheme, dark ? .dark : .light))
        r.scale = 2
        guard let img = r.nsImage, let tiff = img.tiffRepresentation, let rep = NSBitmapImageRep(data: tiff) else { return nil }
        return rep.representation(using: .png, properties: [:])
    }
}

/// 2.39：画板（飞书画板「一图流」式）：方正分区、直角矩形、纯色，没有曲线和竖线。
struct BoardView: View {
    let content: BoardContent
    var maxWidth: CGFloat = .infinity
    var body: some View {
        GeometryReader { g in
            let w = min(g.size.width, maxWidth)
            ScrollViewReader { proxy in
                ScrollView(.vertical) {
                    BoardCanvas(layout: BoardStyle.layout(content, width: w)).frame(maxWidth: .infinity)
                    Color.clear.frame(height: 1).id("end")
                }
                .onChange(of: content.sections.count) { _, _ in withAnimation { proxy.scrollTo("end", anchor: .bottom) } }
            }
        }
        .background(BoardStyle.paper)
    }
}

enum BoardStyle {
    static func c(_ light: Int, _ dark: Int) -> Color { MindStyle.adaptive(MindStyle.rgb(light), MindStyle.rgb(dark)) }
    static let paper = c(0xF5F6F7, 0x1A1B1E)
    static let card = c(0xFFFFFF, 0x26272B)
    static let line = c(0xDEE0E3, 0x3A3C42)
    static let text = c(0x1F2329, 0xE6E7EA)
    static let sub = c(0x646A73, 0xA3A6AD)
    /// 话题色（由 `BrandTheme.Board.topics` 统一提供）：(色头底, 深色字 / 圆点, 暗色色头底)
    static let sets: [(Int, Int, Int)] = BrandTheme.Board.topics.map { ($0.bg, $0.accent, $0.darkBg) }
    static func bar(_ tone: Int) -> Color {
        switch tone {
        case BoardLayout.header: return BrandTheme.Board.headerFill
        case BoardLayout.decided: return c(0xD9F5EE, 0x173F37)
        case BoardLayout.open: return BrandTheme.Board.openFill
        case BoardLayout.todo: return BrandTheme.Board.todoFill
        default: let s = sets[tone % sets.count]; return c(s.0, s.2)
        }
    }
    static func ink(_ tone: Int) -> Color {
        switch tone {
        case BoardLayout.header: return c(0xFFFFFF, 0xFFFFFF)
        case BoardLayout.decided: return c(0x0B7A61, 0x5FD1B4)
        case BoardLayout.open: return BrandTheme.Board.openAccent
        case BoardLayout.todo: return BrandTheme.Board.todoAccent
        default: let v = sets[tone % sets.count].1; return MindStyle.adaptive(MindStyle.rgb(v), MindStyle.rgb(v).blended(withFraction: 0.5, of: .white) ?? MindStyle.rgb(v))
        }
    }

    static func font(_ k: BoardLayout.TextKind) -> NSFont {
        switch k {
        case .title: .systemFont(ofSize: 18, weight: .semibold)
        case .brief: .systemFont(ofSize: 13, weight: .regular)
        case .now: .systemFont(ofSize: 12, weight: .regular)
        case .statValue: .systemFont(ofSize: 22, weight: .bold)
        case .statLabel: .systemFont(ofSize: 12, weight: .regular)
        case .number: .monospacedDigitSystemFont(ofSize: 13, weight: .bold)
        case .sectionTitle, .listTitle: .systemFont(ofSize: 14, weight: .semibold)
        case .time: .monospacedDigitSystemFont(ofSize: 11, weight: .regular)
        case .bullet: .systemFont(ofSize: 13, weight: .regular)
        }
    }
    static let lineGap: CGFloat = 3

    static func bold(_ k: BoardLayout.TextKind, _ t: String) -> String.Index? {
        guard k == .bullet, let r = t.range(of: "："), t.distance(from: t.startIndex, to: r.lowerBound) <= 14 else { return nil }
        return r.upperBound
    }
    static func prefix(_ k: BoardLayout.TextKind) -> String { k == .now ? "正在聊：" : "" }

    static func attributed(_ k: BoardLayout.TextKind, _ t: String) -> NSAttributedString {
        let para = NSMutableParagraphStyle(); para.lineSpacing = lineGap
        let s = NSMutableAttributedString(string: prefix(k) + t, attributes: [.font: font(k), .paragraphStyle: para])
        if let e = bold(k, t) { s.addAttribute(.font, value: NSFont.systemFont(ofSize: 13, weight: .semibold), range: NSRange(t.startIndex ..< e, in: t)) }
        if k == .now { s.addAttribute(.font, value: NSFont.systemFont(ofSize: 12, weight: .semibold), range: NSRange(location: 0, length: (prefix(k) as NSString).length)) }
        return s
    }

    static func measure(_ k: BoardLayout.TextKind, _ t: String, _ maxW: CGFloat) -> CGSize {
        let r = attributed(k, t).boundingRect(with: CGSize(width: max(20, maxW), height: 4000), options: [.usesLineFragmentOrigin, .usesFontLeading])
        return CGSize(width: min(maxW, ceil(r.width) + 1), height: ceil(r.height))
    }

    static func layout(_ c: BoardContent, width: CGFloat) -> BoardLayout {
        BoardLayout.make(c, width: width) { measure($0, $1, $2) }
    }

    static func text(_ k: BoardLayout.TextKind, _ t: String) -> Text {
        if let e = bold(k, t) { return Text(t[..<e]).fontWeight(.semibold) + Text(t[e...]) }
        if k == .now { return Text(prefix(k)).fontWeight(.semibold) + Text(t) }
        return Text(t)
    }
}

struct BoardCanvas: View {
    let layout: BoardLayout
    var body: some View {
        ZStack(alignment: .topLeading) {
            ForEach(layout.rects) { r in box(r).frame(width: r.frame.width, height: r.frame.height).position(x: r.frame.midX, y: r.frame.midY) }
            ForEach(layout.labels) { l in label(l).position(x: l.frame.midX, y: l.frame.midY) }
        }
        .frame(width: layout.size.width, height: layout.size.height, alignment: .topLeading)
    }

    @ViewBuilder private func box(_ r: BoardLayout.Rect) -> some View {
        switch r.kind {
        case .header: Rectangle().fill(BoardStyle.bar(r.tone))
        case .stat:
            Rectangle().fill(BoardStyle.card)
                .overlay(Rectangle().stroke(BoardStyle.line, lineWidth: 1))
                .overlay(alignment: .leading) { Rectangle().fill(BoardStyle.ink(r.tone)).frame(width: 4) }
        case .section, .list: Rectangle().fill(BoardStyle.card).overlay(Rectangle().stroke(BoardStyle.line, lineWidth: 1))
        case .bar: Rectangle().fill(BoardStyle.bar(r.tone))
        case .dot: Rectangle().fill(BoardStyle.ink(r.tone))
        }
    }

    @ViewBuilder private func label(_ l: BoardLayout.Label) -> some View {
        let color: Color = switch l.kind {
        case .title, .brief, .now: BoardStyle.ink(BoardLayout.header)
        case .statValue, .number, .sectionTitle, .listTitle: BoardStyle.ink(l.tone)
        case .statLabel, .time: BoardStyle.sub
        case .bullet: BoardStyle.text
        }
        BoardStyle.text(l.kind, l.text).font(Font(BoardStyle.font(l.kind))).lineSpacing(BoardStyle.lineGap)
            .foregroundStyle(color).opacity(l.kind == .now || l.kind == .brief ? 0.92 : 1)
            .fixedSize(horizontal: false, vertical: true)
            .frame(width: l.frame.width, height: l.frame.height, alignment: .topLeading)
    }
}

/// 2.26：AI 视图时间线（飞书会议 AI 视图 / 飞书录音「实时总结」）：点阵底、中间竖线往下走，
/// 每个话题一个浅色标签挂在线上，要点是同色系浅底卡片（「关键词：说明」关键词加粗），曲线连到标签；
/// 宽时左右交替，窄时都在右边；最后是箭头和「当前正在聊」。
struct TimelineBoard: View {
    let map: MindNode
    var now = ""
    var maxWidth: CGFloat = .infinity
    var body: some View {
        GeometryReader { g in
            let w = min(g.size.width, maxWidth)
            ScrollViewReader { proxy in
                ScrollView(.vertical) {
                    TimelineCanvas(layout: TimelineStyle.layout(map, now: now, width: w))
                        .frame(maxWidth: .infinity)
                    Color.clear.frame(height: 1).id("end")
                }
                .onChange(of: map) { _, _ in withAnimation { proxy.scrollTo("end", anchor: .bottom) } }
            }
        }
        .background(TimelineStyle.paper)
    }
}

enum TimelineStyle {
    /// 飞书 AI 视图的几组柔和色：(深色字 / 线, 标签底, 卡片底)。
    static let sets: [(Int, Int, Int)] = [
        (0x0E8A6E, 0xD9F5EE, 0xEEF8F5),   // 青绿
        (0x3D5AFE, 0xE3E8FF, 0xF2F4FF),   // 蓝紫
        (0xC25E00, 0xFDEBD8, 0xFEF6EE),   // 橙
        (0xC2185B, 0xFBE1EC, 0xFDF2F6),   // 粉
        (0x7B3FD8, 0xEDE3FC, 0xF7F2FE),   // 紫
        (0x1F7AC2, 0xDDEFFC, 0xF0F7FE),   // 蓝
    ]
    static func ink(_ i: Int) -> Color {
        let v = sets[i % sets.count].0
        return MindStyle.adaptive(MindStyle.rgb(v), MindStyle.rgb(v).blended(withFraction: 0.45, of: .white) ?? MindStyle.rgb(v))
    }
    static func pillFill(_ i: Int) -> Color { MindStyle.adaptive(MindStyle.rgb(sets[i % sets.count].1), MindStyle.rgb(sets[i % sets.count].0, 0.22)) }
    static func cardFill(_ i: Int) -> Color { MindStyle.adaptive(MindStyle.rgb(sets[i % sets.count].2), MindStyle.rgb(sets[i % sets.count].0, 0.10)) }
    static let paper = MindStyle.adaptive(MindStyle.rgb(0xFFFFFF), MindStyle.rgb(0x1E1F22))
    static let dots = MindStyle.adaptive(MindStyle.rgb(0x1F2329, 0.09), MindStyle.rgb(0xFFFFFF, 0.07))
    static let spine = MindStyle.adaptive(MindStyle.rgb(0xC9CDD4), MindStyle.rgb(0x4E5157))
    static let text = MindStyle.adaptive(MindStyle.rgb(0x1F2329), MindStyle.rgb(0xE6E7EA))

    static func font(_ k: TimelineLayout.Kind) -> NSFont {
        switch k {
        case .pill: .systemFont(ofSize: 12, weight: .semibold)
        case .card: .systemFont(ofSize: 13, weight: .regular)
        case .now: .systemFont(ofSize: 13, weight: .regular)
        }
    }
    static func pad(_ k: TimelineLayout.Kind) -> CGSize {
        switch k { case .pill: CGSize(width: 9, height: 5); case .card: CGSize(width: 14, height: 10); case .now: CGSize(width: 0, height: 0) }
    }
    static let lineGap: CGFloat = 4

    static func attributed(_ k: TimelineLayout.Kind, _ t: String) -> NSAttributedString {
        let para = NSMutableParagraphStyle(); para.lineSpacing = lineGap
        let s = NSMutableAttributedString(string: t, attributes: [.font: font(k), .paragraphStyle: para])
        if k == .card, let r = t.range(of: "："), t.distance(from: t.startIndex, to: r.lowerBound) <= 14 {
            s.addAttribute(.font, value: NSFont.systemFont(ofSize: 13, weight: .semibold), range: NSRange(t.startIndex ..< r.upperBound, in: t))
        }
        if k == .now { s.insert(NSAttributedString(string: "当前正在聊：", attributes: [.font: NSFont.systemFont(ofSize: 13, weight: .semibold)]), at: 0) }
        return s
    }

    static func measure(_ k: TimelineLayout.Kind, _ t: String, _ maxW: CGFloat) -> CGSize {
        let p = pad(k)
        let a = attributed(k, t)
        let r = a.boundingRect(with: CGSize(width: max(40, maxW - p.width * 2), height: 2000), options: [.usesLineFragmentOrigin, .usesFontLeading])
        // 卡片贴着字宽（飞书的卡片不撑满），太短的给个最小宽，看着齐整
        let w = min(maxW, max(k == .card ? 120 : 0, ceil(r.width) + p.width * 2 + 2))
        return CGSize(width: w, height: ceil(r.height) + p.height * 2)
    }

    static func layout(_ map: MindNode, now: String, width: CGFloat) -> TimelineLayout {
        TimelineLayout.make(map, now: now, width: width) { measure($0, $1, $2) }
    }

    static func text(_ k: TimelineLayout.Kind, _ t: String) -> Text {
        if k == .card, let r = t.range(of: "："), t.distance(from: t.startIndex, to: r.lowerBound) <= 14 {
            return Text(t[..<r.upperBound]).fontWeight(.semibold) + Text(t[r.upperBound...])
        }
        if k == .now { return Text("当前正在聊：").fontWeight(.semibold) + Text(t) }
        return Text(t)
    }
}

struct TimelineCanvas: View {
    let layout: TimelineLayout
    var body: some View {
        ZStack(alignment: .topLeading) {
            Canvas { ctx, size in
                // 点阵底
                var dots = Path()
                var y: CGFloat = 8
                while y < size.height { var x: CGFloat = 8; while x < size.width { dots.addEllipse(in: CGRect(x: x, y: y, width: 1.6, height: 1.6)); x += 16 }; y += 16 }
                ctx.fill(dots, with: .color(TimelineStyle.dots))
                // 竖线 + 箭头
                var sp = Path()
                sp.move(to: CGPoint(x: layout.spineX, y: layout.spineTop))
                sp.addLine(to: CGPoint(x: layout.spineX, y: layout.spineBottom))
                ctx.stroke(sp, with: .color(TimelineStyle.spine), style: StrokeStyle(lineWidth: 1.5, lineCap: .round))
                var ar = Path()
                let b = layout.spineBottom
                ar.move(to: CGPoint(x: layout.spineX - 6, y: b - 6)); ar.addLine(to: CGPoint(x: layout.spineX, y: b)); ar.addLine(to: CGPoint(x: layout.spineX + 6, y: b - 6))
                ctx.stroke(ar, with: .color(TimelineStyle.spine), style: StrokeStyle(lineWidth: 1.5, lineCap: .round, lineJoin: .round))
                // 话题到卡片的曲线
                for k in layout.links {
                    var p = Path()
                    p.move(to: k.from)
                    if layout.wide {
                        let dx = (k.to.x - k.from.x) * 0.55
                        p.addCurve(to: k.to, control1: CGPoint(x: k.from.x + dx, y: k.from.y), control2: CGPoint(x: k.to.x - dx, y: k.to.y))
                    } else if abs(k.to.y - k.from.y) < 1 {
                        p.addLine(to: k.to)
                    } else {
                        p.addCurve(to: k.to, control1: CGPoint(x: k.from.x, y: k.to.y), control2: CGPoint(x: k.from.x, y: k.to.y))
                    }
                    ctx.stroke(p, with: .color(TimelineStyle.ink(k.section).opacity(0.45)), style: StrokeStyle(lineWidth: 1.3, lineCap: .round))
                }
            }
            .frame(width: layout.size.width, height: layout.size.height)
            ForEach(layout.items) { it in item(it).position(x: it.frame.midX, y: it.frame.midY) }
        }
        .frame(width: layout.size.width, height: layout.size.height, alignment: .topLeading)
    }

    @ViewBuilder private func item(_ it: TimelineLayout.Item) -> some View {
        let p = TimelineStyle.pad(it.kind)
        let t = TimelineStyle.text(it.kind, it.text).font(Font(TimelineStyle.font(it.kind))).lineSpacing(TimelineStyle.lineGap)
            .fixedSize(horizontal: false, vertical: true)
            .frame(width: it.frame.width - p.width * 2, alignment: .leading)
            .padding(.horizontal, p.width).padding(.vertical, p.height)
            .frame(width: it.frame.width, height: it.frame.height, alignment: .leading)
        switch it.kind {
        case .pill:
            t.foregroundStyle(TimelineStyle.ink(it.section))
                .background(RoundedRectangle(cornerRadius: 5).fill(TimelineStyle.pillFill(it.section)))
                .background(RoundedRectangle(cornerRadius: 5).fill(TimelineStyle.paper))
        case .card:
            t.foregroundStyle(TimelineStyle.text)
                .background(RoundedRectangle(cornerRadius: 8).fill(TimelineStyle.cardFill(it.section)))
        case .now:
            t.foregroundStyle(TimelineStyle.text)
        }
    }
}

/// 连线在 Canvas 里画，节点用 SwiftUI 视图摆上去。
struct MindCanvas: View {
    let layout: MindLayout
    var body: some View {
        ZStack(alignment: .topLeading) {
            Canvas { ctx, _ in
                // 每个父节点一根竖向主干，子节点圆角拐出去（飞书逻辑图的连线）
                for it in layout.items {
                    guard let pid = it.parent else { continue }
                    let p = layout.items[pid]
                    let right = it.side >= 0
                    let a = CGPoint(x: right ? p.frame.maxX : p.frame.minX, y: p.frame.midY)
                    let b = CGPoint(x: right ? it.frame.minX : it.frame.maxX, y: it.frame.midY)
                    let trunk = a.x + (b.x - a.x) * 0.5
                    let dy = b.y - a.y
                    let r = min(8, abs(dy), abs(b.x - trunk))
                    var path = Path()
                    path.move(to: a)
                    if abs(dy) < 0.5 {
                        path.addLine(to: b)
                    } else {
                        let sy: CGFloat = dy > 0 ? 1 : -1, sx: CGFloat = b.x > trunk ? 1 : -1
                        path.addLine(to: CGPoint(x: trunk, y: a.y))
                        path.addLine(to: CGPoint(x: trunk, y: b.y - sy * r))
                        path.addQuadCurve(to: CGPoint(x: trunk + sx * r, y: b.y), control: CGPoint(x: trunk, y: b.y))
                        path.addLine(to: b)
                    }
                    ctx.stroke(path, with: .color(MindStyle.line),
                               style: StrokeStyle(lineWidth: it.depth == 1 ? 1.8 : 1.3, lineCap: .round, lineJoin: .round))
                }
            }
            .frame(width: layout.size.width, height: layout.size.height)
            ForEach(layout.items) { it in node(it).position(x: it.frame.midX, y: it.frame.midY) }
        }
        .frame(width: layout.size.width, height: layout.size.height, alignment: .topLeading)
    }

    @ViewBuilder private func node(_ it: MindLayout.Item) -> some View {
        let p = MindStyle.pad(it.depth)
        let trailing = it.side < 0 && it.depth >= 2
        let t = Text(it.text).font(Font(MindStyle.font(it.depth))).fixedSize(horizontal: false, vertical: true)
            .lineSpacing(2)
            .multilineTextAlignment(trailing ? .trailing : .leading)
            .frame(width: it.frame.width - p.width * 2, alignment: trailing ? .trailing : .leading)
            .padding(.horizontal, p.width).padding(.vertical, p.height)
            .frame(width: it.frame.width, height: it.frame.height)
        switch it.depth {
        case 0:
            t.foregroundStyle(.white)
                .background(RoundedRectangle(cornerRadius: 8).fill(MindStyle.rootFill))
        case 1:
            t.foregroundStyle(MindStyle.topicText)
                .background(RoundedRectangle(cornerRadius: 6).fill(MindStyle.topicFill))
                .overlay(RoundedRectangle(cornerRadius: 6).stroke(MindStyle.topicStroke, lineWidth: 1))
        default:
            t.foregroundStyle(MindStyle.leafText)
        }
    }
}

/// 2.24：会中笔记（Granola 式）：随手记几个词，回车记下时间；录完 AI 以笔记为骨架、用字幕补全。
private struct NotesView: View {
    @ObservedObject var m: CompanionModel
    @State private var draft = ""
    @FocusState private var focused: Bool
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                TextField(m.recording ? "记一笔，回车保存（⌃⌥N 随时回到这里）" : "录音时才能记", text: $draft, axis: .vertical)
                    .textFieldStyle(.roundedBorder).lineLimit(1 ... 4).focused($focused)
                    .onSubmit(save).disabled(!m.recording)
                Button("记下", action: save).disabled(!m.recording || draft.trimmingCharacters(in: .whitespaces).isEmpty)
            }
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(alignment: .leading, spacing: 6) {
                        if m.notes.isEmpty {
                            Text("会上随手记关键词、自己的想法、要跟进的事。录完 AI 会以你的笔记为主线，按时间对上字幕补全成会后笔记，写进字幕记录，并交给会后纪要优先采用。")
                                .font(.callout).foregroundStyle(.secondary)
                        }
                        ForEach(m.notes) { n in
                            HStack(alignment: .firstTextBaseline, spacing: 6) {
                                Text(MeetingNotes.clock(n.at)).font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                                    .frame(width: 44, alignment: .leading)
                                Text(n.text).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                                Spacer()
                                Button { m.onDeleteNote(n.id) } label: { Image(systemName: "xmark.circle") }
                                    .buttonStyle(.plain).foregroundStyle(.tertiary).help("删掉这条")
                            }
                            .id(n.id)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .onChange(of: m.notes.count) { _, _ in if let l = m.notes.last { proxy.scrollTo(l.id, anchor: .bottom) } }
            }
        }
        .padding(16)
        .onAppear { focused = m.recording }
        .onChange(of: m.focusToken) { _, _ in focused = m.recording }
    }
    private func save() {
        let t = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard m.recording, !t.isEmpty else { return }
        m.onAddNote(t); draft = ""; focused = true
    }
}

/// 2.24：会中问 AI：按到现在为止的字幕、会议状态、共享屏幕和我的笔记回答。
private struct AskView: View {
    @ObservedObject var m: CompanionModel
    @State private var draft = ""
    @FocusState private var focused: Bool
    /// 2.32：边打边检索
    @State private var hits: [MeetingSearch.Hit] = []
    @State private var searchTask: Task<Void, Never>?
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                TextField(m.active ? "搜会上内容 / 问 AI，回车发送（⌃⌥A）" : "录音开始后就能问（不用开字幕窗）", text: $draft)
                    .textFieldStyle(.roundedBorder).focused($focused).onSubmit { send(draft) }
                    .onChange(of: draft) { _, q in lookup(q) }
                    .disabled(!m.active || m.asking != nil)
                if m.asking != nil { ProgressView().controlSize(.small) }
                else {
                    Button("问") { send(draft) }.disabled(!m.active || draft.trimmingCharacters(in: .whitespaces).isEmpty)
                    Button { send(draft, web: true) } label: { Label("联网", systemImage: "globe") }
                        .help("会上内容 + 联网搜索一起答，带出处")
                        .disabled(!m.active || draft.trimmingCharacters(in: .whitespaces).isEmpty)
                }
            }
            if m.active {
                Button { send(MeetingQA.oneClickSummary) } label: { Label("一键总结并给我 3 个好问题", systemImage: "sparkles") }
                    .buttonStyle(.borderedProminent).controlSize(.small).disabled(m.asking != nil)
                if let w = m.workInfo {
                    Label(w, systemImage: "tray.full").font(.caption).foregroundStyle(.secondary).lineLimit(1)
                }
                if let d = m.drafting {
                    Label("正在帮你答会上的提问：" + d, systemImage: "ellipsis.bubble").font(.caption).foregroundStyle(.secondary).lineLimit(1)
                }
                HStack(spacing: 6) {
                    ForEach(MeetingQA.presets, id: \.self) { p in
                        Button(p) { send(p) }.controlSize(.small).disabled(m.asking != nil)
                    }
                }
                .lineLimit(1)
            }
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(alignment: .leading, spacing: 12) {
                        if !hits.isEmpty { hitList }
                        if let q = m.asking {
                            Text("问：" + q).font(.callout.weight(.semibold))
                            Text("正在看字幕…").font(.callout).foregroundStyle(.secondary)
                        }
                        ForEach(m.qa.reversed()) { x in
                            VStack(alignment: .leading, spacing: 4) {
                                if let who = x.asker {
                                    Label("\(who) 在会上问" + (x.quote.map { "：「\($0.prefix(60))」" } ?? ""), systemImage: "person.wave.2")
                                        .font(.caption).foregroundStyle(.orange)
                                }
                                Text("〔\(MeetingNotes.clock(x.at))〕" + x.question).font(.callout.weight(.semibold))
                                if let say = x.say {
                                    Text("🗣 " + say).font(.callout.weight(.medium)).foregroundStyle(.orange).textSelection(.enabled)
                                        .fixedSize(horizontal: false, vertical: true)
                                    ForEach(Array((x.points ?? []).enumerated()), id: \.offset) { _, p in
                                        Text("• " + p).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                                    }
                                    if let c = x.caution { Text("⚠️ " + c).font(.callout).foregroundStyle(.secondary) }
                                    if let b = x.askBack { Text("↩︎ 可以反问：" + b).font(.callout).foregroundStyle(.secondary) }
                                    if x.pending == true { Label(x.web ? "联网补充中…" : "完整版生成中…", systemImage: "hourglass").font(.caption).foregroundStyle(.secondary) }
                                } else {
                                    Text(x.answer).textSelection(.enabled).foregroundStyle(x.failed ? .red : .primary)
                                        .fixedSize(horizontal: false, vertical: true)
                                }
                                HStack(spacing: 8) {
                                    if x.web { Label("联网", systemImage: "globe").font(.caption2).foregroundStyle(.secondary) }
                                    ForEach(x.sources.prefix(4), id: \.url) { src in
                                        Link(src.title.isEmpty ? (URL(string: src.url)?.host ?? src.url) : String(src.title.prefix(24)),
                                             destination: URL(string: src.url) ?? URL(string: "about:blank")!).font(.caption2)
                                    }
                                    Spacer()
                                    if !x.failed {
                                        Button("复制") {
                                            NSPasteboard.general.clearContents()
                                            NSPasteboard.general.setString(x.answer, forType: .string)
                                        }.buttonStyle(.link).font(.caption)
                                    }
                                }
                            }
                            .id(x.id)
                        }
                        if m.qa.isEmpty && m.asking == nil {
                            Text("例如：「刚才说的预算是多少？」「客户对迁移时间有什么顾虑？」「问」只按会上的字幕、屏幕和你的笔记回答；「联网」会再查外部资料并给出处。会上别人提的问题会自动帮你起草答案，出现在这里。")
                                .font(.callout).foregroundStyle(.secondary)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
        }
        .padding(16)
        .onAppear { focused = m.active }
        .onChange(of: m.focusToken) { _, _ in focused = m.active }
    }
    private func send(_ q: String, web: Bool = false) {
        let t = q.trimmingCharacters(in: .whitespacesAndNewlines)
        guard m.active, m.asking == nil, !t.isEmpty else { return }
        if web { m.onAskWeb(t) } else { m.onAsk(t) }
        draft = ""; hits = []
    }

    private func lookup(_ q: String) {
        searchTask?.cancel()
        let t = q.trimmingCharacters(in: .whitespacesAndNewlines)
        guard m.active, t.count >= 2 else { hits = []; return }
        searchTask = Task { @MainActor in
            try? await Task.sleep(nanoseconds: 150_000_000)
            guard !Task.isCancelled else { return }
            let r = await m.onSearch(t)
            guard !Task.isCancelled else { return }
            hits = r
        }
    }

    /// 2.32：检索结果：字幕 / 屏幕 / 笔记 / 之前的答案，点时间左边字幕跳过去。
    private var hitList: some View {
        VStack(alignment: .leading, spacing: 6) {
            Label("会上找到 \(hits.count) 处（本机检索，回车再让 AI 答）", systemImage: "magnifyingglass")
                .font(.caption).foregroundStyle(.secondary)
            ForEach(hits) { h in
                HStack(alignment: .top, spacing: 6) {
                    if h.doc.kind == .work {
                        Text(h.doc.who).font(.caption).foregroundStyle(.secondary)
                    } else {
                        Button(MeetingCompanion.clock(h.doc.at)) { m.jumpTo(MeetingCompanion.clock(h.doc.at)) }
                            .buttonStyle(.link).font(.caption.monospacedDigit())
                    }
                    Text(Self.icon(h.doc.kind)).font(.caption)
                    Text((h.doc.who.isEmpty ? "" : h.doc.who + "：") + h.doc.text)
                        .font(.callout).lineLimit(3).textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 0)
                    if h.doc.kind == .caption {
                        Button { m.onAnswerLine(h.doc.who, h.doc.text, h.doc.at); draft = ""; hits = [] } label: {
                            Label("答", systemImage: "bolt.fill").font(.caption2.weight(.semibold))
                        }
                        .buttonStyle(.borderless).foregroundStyle(.orange).help("马上帮我答这句")
                    }
                }
            }
            Divider()
        }
    }

    static func icon(_ k: MeetingSearch.Kind) -> String {
        switch k { case .caption: "💬"; case .page: "🖥"; case .note: "📝"; case .answer: "💡"; case .work: "📨" }
    }
}

/// 2.26.1：总结页改成卡片（参考飞书实时总结 / 腾讯会议 AI 小助手 / Teams 智能回顾 / Otter 实时摘要）：
/// 顶上一行数字，「现在在谈」高亮条，章节是带时间的时间线（点时间左边字幕跳过去），
/// 已定 / 待办 / 未定分成三张浅色卡片；这次整理新出的条目带「新」标记。
private struct RecapView: View {
    @ObservedObject var m: CompanionModel
    /// 章节多时，前面的只露时间 + 标题（钉钉「隐藏章节详情」/ Teams「Expand all」）。
    @State private var expandAll = false
    @State private var expanded: Set<String> = []
    @State private var copiedMD = false
    var scroll = true
    var body: some View {
        if scroll { ScrollView { content }.animation(.easeOut(duration: 0.25), value: m.state) } else { content }
    }
    private var content: some View {
            VStack(alignment: .leading, spacing: 12) {
                header
                if !m.active && (m.state.lines > 0 || !m.live.isEmpty) {
                    Label("上一场已结束，内容保留到下次开录；完整总结已写进字幕记录。", systemImage: "clock.arrow.circlepath")
                        .font(.caption).foregroundStyle(.secondary)
                }
                if !m.active && m.state.points.isEmpty && m.state.chapters.isEmpty && m.mentions.isEmpty {
                    Text("录音开始后就有（字幕窗关着也在记）。会上随时按 ⌃⌥W 回到这里。").foregroundStyle(.secondary)
                } else if m.state.lines == 0 && m.mentions.isEmpty {
                    Text(m.updating ? "正在整理…" : "字幕还不多，过一会再看。").foregroundStyle(.secondary)
                }
                if !m.state.topic.isEmpty { nowBar }
                if m.state.lines > 0 { stats }
                outcomes
                reviewSection
                if !m.state.chapters.isEmpty {
                    section("章节", "list.bullet.indent", trailing: m.state.chapters.count > 3 ? AnyView(
                        Button(expandAll ? "收起" : "展开全部") { withAnimation { expandAll.toggle(); expanded = [] } }
                            .buttonStyle(.plain).font(.caption).foregroundStyle(Recap.blue)) : nil) { chapters }
                } else if !m.state.points.isEmpty {
                    section("最近的要点", "text.alignleft") { points }
                }
                mentionsCard
                screenSection
                if m.state.updatedAt > 0 {
                    Text("整理到 \(MeetingCompanion.clock(m.state.updatedAt))，面板开着时约每分钟自动更新；点时间可在左边字幕里跳过去（实时字幕，可能有听错的字）")
                        .font(.caption2).foregroundStyle(.tertiary)
                }
            }
            .padding(16)
    }

    private var header: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            VStack(alignment: .leading, spacing: 2) {
                Text(m.title.isEmpty ? "边开边总结" : m.title).font(.title3.bold()).lineLimit(1)
                HStack(spacing: 6) {
                    if m.active { Circle().fill(.red).frame(width: 6, height: 6) }
                    Text((m.active ? "进行中 · " : "已结束 · ") + m.elapsed).font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                }
            }
            Spacer()
            if !m.live.isEmpty || m.state.lines > 0 || !m.state.chapters.isEmpty {
                Button {
                    let md = m.exportMarkdown()
                    guard !md.isEmpty else { return }
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(md, forType: .string)
                    copiedMD = true
                    DispatchQueue.main.asyncAfter(deadline: .now() + 2) { copiedMD = false }
                } label: {
                    Label(copiedMD ? "已复制" : "复制 Markdown", systemImage: copiedMD ? "checkmark" : "doc.on.doc")
                }
                .controlSize(.small)
                .help("复制完整会议纪要 Markdown（可直接粘贴到 Obsidian / Notion / 飞书）")
            }
            // 2.46：一图流 / 更新挪到助手顶上的常用按钮条
        }
    }

    private var nowBar: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: "waveform").foregroundStyle(Recap.blue).font(.caption.weight(.bold))
            (Text("正在聊  ").font(.caption.weight(.semibold)).foregroundColor(Recap.blue) + Text(m.state.topic).font(.body.weight(.medium)))
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
            if m.fresh.contains("topic") { NewDot() }
        }
        .padding(.horizontal, 12).padding(.vertical, 9)
        .background(RoundedRectangle(cornerRadius: 8).fill(Recap.blueBg))
    }

    private var stats: some View {
        HStack(spacing: 8) {
            stat("\(m.state.chapters.count)", "章节", Recap.blue)
            stat("\(m.state.decided.count)", "已定", Recap.green)
            stat("\(m.state.todos.count)", "待办", Recap.violet)
            stat("\(m.state.open.count)", "未定", Recap.orange)
        }
    }
    private func stat(_ n: String, _ l: String, _ c: Color) -> some View {
        VStack(spacing: 1) {
            Text(n).font(.system(size: 18, weight: .semibold).monospacedDigit()).foregroundStyle(c)
            Text(l).font(.caption2).foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity).padding(.vertical, 6)
        .background(RoundedRectangle(cornerRadius: 8).fill(Color.primary.opacity(0.04)))
    }

    @ViewBuilder private var outcomes: some View {
        if !m.state.decided.isEmpty {
            card("已定", "checkmark.seal.fill", Recap.green, Recap.greenBg) {
                ForEach(m.state.decided, id: \.self) { d in row(d, fresh: m.fresh.contains("d" + d)) }
            }
        }
        if !m.state.todos.isEmpty {
            card("待办", "checklist", Recap.violet, Recap.violetBg) {
                ForEach(m.state.todos) { t in
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Image(systemName: "square").font(.caption).foregroundStyle(Recap.violet)
                        VStack(alignment: .leading, spacing: 3) {
                            Text(t.what).fixedSize(horizontal: false, vertical: true)
                            HStack(spacing: 6) {
                                if !t.who.isEmpty { chip("person", t.who) }
                                if !t.due.isEmpty { chip("calendar", t.due) }
                                if !t.at.isEmpty { timeButton(t.at) }
                            }
                        }
                        Spacer(minLength: 0)
                        if m.fresh.contains("t" + t.what) { NewDot() }
                    }
                }
            }
        }
        if !m.state.open.isEmpty {
            card("未定 / 待确认", "questionmark.diamond.fill", Recap.orange, Recap.orangeBg) {
                ForEach(m.state.open, id: \.self) { o in row(o, fresh: m.fresh.contains("o" + o)) }
            }
        }
    }

    /// 2.54.1：Review 会：每个人一张小卡（他的客户逐个），再一张 manager 总结。
    @ViewBuilder private var reviewSection: some View {
        if let r = m.state.review, !r.isEmpty {
            if !r.people.isEmpty {
                section("按人复盘（\(r.people.count) 人）", "person.2") {
                    ForEach(r.people) { p in
                        VStack(alignment: .leading, spacing: 4) {
                            HStack(alignment: .firstTextBaseline, spacing: 6) {
                                Text(p.who).font(.callout.weight(.semibold))
                                if !p.manager.isEmpty { chip("person.crop.square", p.manager) }
                            }
                            if !p.summary.isEmpty { Text(p.summary).font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true) }
                            ForEach(p.customers) { c in
                                VStack(alignment: .leading, spacing: 2) {
                                    (Text(c.name).font(.callout.weight(.medium)).foregroundColor(Recap.blue)
                                        + Text(c.update.isEmpty ? "" : "  " + c.update).font(.callout))
                                        .fixedSize(horizontal: false, vertical: true)
                                    if !c.risk.isEmpty { Label(c.risk, systemImage: "exclamationmark.triangle").font(.caption).foregroundStyle(Recap.orange) }
                                    if !c.next.isEmpty { Label(c.next, systemImage: "arrow.right.circle").font(.caption).foregroundStyle(.secondary) }
                                }
                                .padding(.leading, 8)
                            }
                            ForEach(p.asks, id: \.self) { a in Label(a, systemImage: "hand.raised").font(.caption).foregroundStyle(Recap.violet) }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(8)
                        .background(RoundedRectangle(cornerRadius: 8).fill(Color.primary.opacity(0.035)))
                    }
                }
            }
            if !r.managers.isEmpty {
                card("Manager 总结", "person.crop.square.filled.and.at.rectangle", Recap.violet, Recap.violetBg) {
                    ForEach(r.managers) { g in
                        VStack(alignment: .leading, spacing: 3) {
                            HStack(alignment: .firstTextBaseline, spacing: 6) {
                                Text(g.who).font(.callout.weight(.semibold))
                                if !g.team.isEmpty { Text(g.team.joined(separator: "、")).font(.caption).foregroundStyle(.secondary).lineLimit(1) }
                            }
                            if !g.summary.isEmpty { Text(g.summary).fixedSize(horizontal: false, vertical: true) }
                            ForEach(g.asks, id: \.self) { a in row(a, fresh: false) }
                        }
                    }
                }
            }
        }
    }

    private var chapters: some View {
        VStack(alignment: .leading, spacing: 0) {
            let cs = m.state.chapters
            ForEach(Array(cs.enumerated()), id: \.offset) { i, c in
                let last = i == cs.count - 1
                HStack(alignment: .top, spacing: 10) {
                    VStack(spacing: 0) {
                        Circle().fill(last && m.active ? Recap.blue : Color.secondary.opacity(0.45)).frame(width: 8, height: 8).padding(.top, 5)
                        if !last { Rectangle().fill(Color.secondary.opacity(0.2)).frame(width: 1.5).frame(maxHeight: .infinity) }
                    }
                    .frame(width: 10)
                    VStack(alignment: .leading, spacing: 3) {
                        HStack(spacing: 6) {
                            timeButton(c.at)
                            Text(c.title).font(.callout.weight(.semibold))
                            if last && m.active { Text("正在谈").font(.caption2.weight(.semibold)).foregroundStyle(Recap.blue)
                                .padding(.horizontal, 5).padding(.vertical, 1).background(Capsule().fill(Recap.blueBg)) }
                            if m.fresh.contains("c" + c.title) { NewDot() }
                        }
                        .contentShape(Rectangle())
                        .onTapGesture { if !open(i, c) || expanded.contains(c.id) { withAnimation { expanded.formSymmetricDifference([c.id]) } } }
                        if !c.summary.isEmpty && open(i, c) {
                            Text(c.summary).font(.callout).foregroundStyle(.primary.opacity(0.85)).fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    .padding(.bottom, last ? 0 : 12)
                }
            }
        }
    }

    /// 最近两章总展开；前面的按「展开全部」或点标题。
    private func open(_ i: Int, _ c: MeetingState.Chapter) -> Bool {
        expandAll || i >= m.state.chapters.count - 2 || m.state.chapters.count <= 3 || expanded.contains(c.id)
    }

    private var points: some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(Array(m.state.points.enumerated()), id: \.offset) { _, p in
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    timeButton(p.at)
                    Text(p.text).fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 0)
                    if m.fresh.contains("p" + p.text) { NewDot() }
                }
            }
        }
    }

    private var mentionsCard: some View {
        section("问我的（\(m.shown.count) 条，\(m.unanswered) 条未答）", "bell") {
            if m.shown.isEmpty { Text("还没有人点名问你").font(.callout).foregroundStyle(.secondary) }
            ForEach(m.shown) { x in
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Image(systemName: x.answered ? "checkmark.circle.fill" : "questionmark.circle.fill")
                        .foregroundStyle(x.answered ? Recap.green : Recap.orange).font(.caption)
                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 4) {
                            Text(x.who).font(.caption.weight(.semibold))
                            timeButton(MeetingCompanion.clock(x.at))
                            Text(x.verb).font(.caption).foregroundStyle(.secondary)
                        }
                        Text(x.ask).fixedSize(horizontal: false, vertical: true)
                    }
                    Spacer()
                    Button(x.answered ? "改为未答" : "标为已答") { m.onAnswered(x.id, !x.answered) }.controlSize(.small)
                }
            }
            let logged = m.mentions.filter { !$0.shown }
            if !logged.isEmpty {
                Text("只是提到你：" + logged.map { "\($0.who)〔\(MeetingCompanion.clock($0.at))〕" }.joined(separator: "、"))
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    private func timeButton(_ at: String) -> some View {
        Button { m.jumpTo(at) } label: {
            Text(at).font(.caption.monospacedDigit()).foregroundStyle(Recap.blue)
        }
        .buttonStyle(.plain).help("在左边字幕里跳到 \(at)").disabled(MeetingCompanion.seconds(at) == nil)
    }

    private func chip(_ sym: String, _ t: String) -> some View {
        Label(t, systemImage: sym).font(.caption).labelStyle(.titleAndIcon).foregroundStyle(.secondary)
            .padding(.horizontal, 6).padding(.vertical, 1)
            .background(Capsule().fill(Color.primary.opacity(0.06)))
    }

    private func row(_ t: String, fresh: Bool) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Text("•").foregroundStyle(.secondary)
            Text(t).fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
            if fresh { NewDot() }
        }
    }

    private func card<C: View>(_ t: String, _ sym: String, _ ink: Color, _ bg: Color, @ViewBuilder _ c: () -> C) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Label(t, systemImage: sym).font(.subheadline.weight(.semibold)).foregroundStyle(ink)
            c()
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(RoundedRectangle(cornerRadius: 10).fill(bg))
    }

    /// 2.19：屏幕上现在是哪页、我上次看之后翻过哪些页。
    @ViewBuilder private var screenSection: some View {
        let pages = m.pagesShown
        section("屏幕" + (pages.isEmpty ? "" : "（\(Set(pages.map(\.no)).count) 页）")) {
            HStack(spacing: 8) {
                Image(systemName: m.screenPermissionDenied ? "lock.shield.fill" : (m.screenOn ? "eye" : "eye.slash"))
                    .foregroundStyle(m.screenPermissionDenied ? .orange : (m.screenOn ? .green : .secondary))
                    .font(.caption)
                Text(m.screenStatus.isEmpty ? "没在看共享屏幕" : m.screenStatus)
                    .font(.caption)
                    .foregroundStyle(m.screenPermissionDenied ? .primary : .secondary)
                    .lineLimit(2)
                Spacer()
                if m.screenPermissionDenied {
                    Button("打开录屏权限") { m.onOpenScreenPrivacy() }
                        .controlSize(.small)
                        .buttonStyle(.borderedProminent)
                }
                Button(m.screenOn ? "停止" : (m.screenPermissionDenied ? "重试" : "看屏幕…")) { m.onScreen() }
                    .controlSize(.small)
                    .disabled(!m.active && !m.screenOn)
            }
            if !m.state.screen.isEmpty { Text(m.state.screen).fixedSize(horizontal: false, vertical: true) }
            if let cur = pages.last {
                VStack(alignment: .leading, spacing: 2) {
                    Text("现在〔\(MeetingCompanion.clock(cur.at))〕第 \(cur.no) 页\(cur.revisit ? "（回到这页）" : "") · \(cur.label)")
                        .font(.callout.weight(.medium))
                    if !cur.summary.isEmpty { Text(cur.summary).fixedSize(horizontal: false, vertical: true) }
                    else if !cur.understood { Text("正在看这页…").font(.caption).foregroundStyle(.secondary) }
                    ForEach(Array(cur.points.enumerated()), id: \.offset) { _, x in
                        Text("· " + x).font(.callout).fixedSize(horizontal: false, vertical: true)
                    }
                    if !cur.said.isEmpty {
                        Text("会上说：" + cur.said).font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            let earlier = pages.dropLast().filter { !$0.revisit }.suffix(6)
            if !earlier.isEmpty {
                Text("之前的页").font(.caption).foregroundStyle(.secondary)
                ForEach(Array(earlier)) { p in
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text(MeetingCompanion.clock(p.at)).font(.caption.monospacedDigit()).foregroundStyle(.secondary).frame(width: 44, alignment: .leading)
                        Text("第 \(p.no) 页 · \(p.label)" + (p.summary.isEmpty ? "" : "：\(p.summary)") + (p.said.isEmpty ? "" : "（会上说：\(p.said)）")).font(.callout)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
        }
    }

    @ViewBuilder private func section<C: View>(_ t: String, _ sym: String? = nil, trailing: AnyView? = nil, @ViewBuilder _ c: () -> C) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                if let sym { Label(t, systemImage: sym).font(.subheadline.weight(.semibold)).foregroundStyle(.secondary) }
                else { Text(t).font(.subheadline.weight(.semibold)).foregroundStyle(.secondary) }
                Spacer()
                if let trailing { trailing }
            }
            c()
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(RoundedRectangle(cornerRadius: 10).stroke(Color.primary.opacity(0.08)))
    }
}

/// 「新」标记：这次整理新出的条目。
private struct NewDot: View {
    var body: some View {
        Text("新").font(.system(size: 10, weight: .bold)).foregroundStyle(.white)
            .padding(.horizontal, 5).padding(.vertical, 1)
            .background(Capsule().fill(Recap.red))
            .transition(.opacity)
    }
}

/// 总结页配色（统一引用 `BrandTheme.Recap`）。
private enum Recap {
    static let blue = BrandTheme.Recap.blue
    static let green = BrandTheme.Recap.green
    static let orange = BrandTheme.Recap.orange
    static let violet = BrandTheme.Recap.violet
    static let red = MindStyle.adaptive(MindStyle.rgb(0xDC2626), MindStyle.rgb(0xF76964))
    static let blueBg = BrandTheme.Recap.blueBg
    static let greenBg = BrandTheme.Recap.greenBg
    static let orangeBg = BrandTheme.Recap.orangeBg
    static let violetBg = BrandTheme.Recap.violetBg
}

@MainActor
final class CompanionPanel: NSObject, NSWindowDelegate {
    let model = CompanionModel()
    private var cardPanel: NSPanel?
    private var recapPanel: NSPanel?
    private var timers: [Int: Timer] = [:]
    private var hovering = false

    // MARK: 卡片

    /// 2.31：AI 起草的答案也用右上角卡片（id 取负，和点名卡片分开）。
    /// 2.38：快稿 → 完整版是同一张卡：已经在了就原地更新、不重新计时；被关掉的不再弹回来。
    /// pop = false（别人随口问、不是问我）：不弹卡片，只在「问 AI」上记一个新答案。
    func showAnswerCard(_ x: MeetingQA, pop: Bool = true) {
        guard !x.failed else { return }
        let id = -x.id
        if model.cards.contains(where: { $0.id == id }) { model.cards = model.cards.map { $0.id == id ? card(x) : $0 }; return }
        guard !dismissed.contains(id) else { return }
        guard pop else {
            if counted.insert(id).inserted, model.tab != .ask || !recapVisible { model.newAnswers += 1 }
            return
        }
        showCard(card(x))
    }

    private func card(_ x: MeetingQA) -> Mention {
        Mention(id: -x.id, at: x.at, who: x.asker ?? "", kind: .question, ask: x.question, quote: "", answered: false)
    }

    /// 关掉过的卡片（快稿 / 完整版回来时不再弹）、已经记进「问 AI」角标的答案。
    private var dismissed = Set<Int>()
    private var counted = Set<Int>()
    /// 2.38：卡片停留时间（鼠标在上面时不收）。
    static let cardSeconds: TimeInterval = 15

    /// 2.36：会议模式开 / 关。关掉时还没收起的卡片回到右上角浮窗。
    var docked: Bool {
        get { model.docked }
        set {
            guard newValue != model.docked else { return }
            model.docked = newValue
            if newValue { cardPanel?.orderOut(nil) }
            else if !model.cards.isEmpty {
                let panel = cardPanel ?? makeCardPanel()
                cardPanel = panel
                layoutCards()
                panel.orderFrontRegardless()
            }
        }
    }

    func showCard(_ m: Mention) {
        // 2.38：同一时间只留一张（新的顶掉旧的；同一张原地更新）
        if let i = model.cards.firstIndex(where: { $0.id == m.id }) { model.cards[i] = m }
        else {
            for c in model.cards { timers[c.id]?.invalidate(); timers[c.id] = nil }
            model.cards = [m]
        }
        // 2.36：会议模式：卡片在助手栏里。2.53.1：助手被别的窗口盖住时不把它拽到前面，卡片用右上角浮窗。
        if docked, let p = recapPanel as? AssistantPanel, p.isFrontmost {
            cardPanel?.orderOut(nil)
        } else {
            let panel = cardPanel ?? makeCardPanel()
            cardPanel = panel
            layoutCards()
            panel.orderFrontRegardless()
        }
        timers[m.id]?.invalidate()
        timers[m.id] = Timer.scheduledTimer(withTimeInterval: Self.cardSeconds, repeats: false) { [weak self] _ in
            Task { @MainActor in self?.autoDismiss(m.id) }
        }
    }

    private func autoDismiss(_ id: Int) {
        if hovering {     // 鼠标在卡片上：晚一点再收
            timers[id] = Timer.scheduledTimer(withTimeInterval: 8, repeats: false) { [weak self] _ in Task { @MainActor in self?.autoDismiss(id) } }
            return
        }
        dismissCard(id)
    }

    func dismissCard(_ id: Int) {
        if id < 0 { dismissed.insert(id) }
        timers[id]?.invalidate(); timers[id] = nil
        model.cards.removeAll { $0.id == id }
        if model.cards.isEmpty || docked { cardPanel?.orderOut(nil) } else { layoutCards() }
    }

    func clearCards() {
        for t in timers.values { t.invalidate() }
        timers = [:]
        model.cards = []
        dismissed = []; counted = []
        model.newAnswers = 0
        cardPanel?.orderOut(nil)
    }

    private func makeCardPanel() -> NSPanel {
        let p = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 360, height: 160), styleMask: [.nonactivatingPanel, .borderless],
                        backing: .buffered, defer: true)
        p.level = .statusBar
        p.isFloatingPanel = true
        p.hidesOnDeactivate = false
        p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        p.backgroundColor = .clear
        p.isOpaque = false
        p.hasShadow = true
        let host = NSHostingView(rootView: CardsView(m: model) { [weak self] id in self?.dismissCard(id) })
        p.contentView = host
        let t = NSTrackingArea(rect: .zero, options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect], owner: self, userInfo: nil)
        host.addTrackingArea(t)
        return p
    }

    @objc func mouseEntered(with _: NSEvent) { hovering = true }
    @objc func mouseExited(with _: NSEvent) { hovering = false }

    /// 右上角，菜单栏下面；高度按卡片数。2.51：放在会中助手（开会那块屏幕）所在的屏幕上，不总在主屏。
    private func layoutCards() {
        guard let p = cardPanel else { return }
        let s = Self.workScreen(recapPanel)?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let h = model.cards.suffix(1).reduce(CGFloat(10)) { $0 + ($1.id < 0 ? 170 : 150) }
        p.setFrame(NSRect(x: s.maxX - 370, y: s.maxY - h - 8, width: 360, height: h), display: true)
    }

    // MARK: 到哪了

    var recapVisible: Bool { recapPanel?.isVisible ?? false }
    var visibleTab: CompanionModel.Tab? { recapVisible ? model.tab : nil }

    /// 2.46：会中助手开 / 关（开着时左边就是实时字幕，浮动字幕条收起来，关了再回来）。
    var onVisibleChange: (Bool) -> Void = { _ in }
    private var lastVisible = false
    private func visibilityChanged(_ v: Bool) {
        guard v != lastVisible else { return }
        lastVisible = v
        onVisibleChange(v)
    }

    /// 2.53.1：助手是普通窗口了——被别的窗口盖住时 ⌃⌥W 是叫到前面，已经在最前面才收起。
    func toggleRecap() {
        if recapVisible, (recapPanel as? AssistantPanel)?.isFrontmost ?? true { hideAssistant(); return }
        show(.recap)
    }

    func hideAssistant() {
        recapPanel?.orderOut(nil)
        visibilityChanged(false)
    }

    /// 点了标题栏的关闭（NSPanel.close 不经 hideAssistant）。
    func windowWillClose(_ n: Notification) {
        guard let w = n.object as? NSWindow, w === recapPanel else { return }
        visibilityChanged(false)
    }

    /// 2.24：打开到某一页（已经开着就切过去），输入框拿焦点。
    // MARK: 2.25.1 大窗口脑图

    private var mapWindow: NSWindow?
    private var overviewWindow: NSWindow?

    /// 2.27：一图流窗口。
    func showOverview() {
        let w = overviewWindow ?? {
            let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1140, height: 820),
                             styleMask: [.titled, .closable, .resizable, .miniaturizable], backing: .buffered, defer: true)
            w.title = BuildFlavor.current.displayName + " · 会议一图流"
            w.isReleasedWhenClosed = false
            w.contentView = NSHostingView(rootView: OverviewWindowView(m: model))
            w.setFrameAutosaveName("CompanionOverview")
            if w.frame.origin == .zero { w.center() }
            overviewWindow = w
            return w
        }()
        NSApp.activate(ignoringOtherApps: true)
        w.makeKeyAndOrderFront(nil)
    }

    func showBigMap() {
        let w = mapWindow ?? {
            let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1200, height: 780),
                             styleMask: [.titled, .closable, .resizable, .miniaturizable], backing: .buffered, defer: true)
            w.title = BuildFlavor.current.displayName + " · 会议画板"
            w.isReleasedWhenClosed = false
            w.contentView = NSHostingView(rootView: BigMapView(m: model))
            w.setFrameAutosaveName("CompanionBigMap")
            if w.frame.origin == .zero { w.center() }
            mapWindow = w
            return w
        }()
        NSApp.activate(ignoringOtherApps: true)
        w.makeKeyAndOrderFront(nil)
    }

    /// 2.36 开发版自检：把「会议模式」整屏画成 PNG（左边是会议窗口的占位，右边是真实的助手栏）。
    func snapshotMeetingMode(to url: URL, screen: CGSize, share: Double) {
        let pw = SideBySide.panelWidth(screen: CGRect(origin: .zero, size: screen), share: share)
        let root = HStack(spacing: 0) {
            ZStack {
                Color(white: 0.12)
                VStack(spacing: 10) {
                    Image(systemName: "video.fill").font(.system(size: 54)).foregroundStyle(.white.opacity(0.35))
                    Text("会议软件（Teams / 腾讯会议 / Zoom）").font(.title2).foregroundStyle(.white.opacity(0.55))
                    Text("占 \(Int((1 - share) * 100))%  ·  \(Int(screen.width - pw)) pt").font(.callout).foregroundStyle(.white.opacity(0.4))
                }
            }
            .frame(width: screen.width - pw)
            Rectangle().fill(BrandPalette.adaptiveAccent.opacity(0.65)).frame(width: 2)
            AssistantView(m: model).frame(width: pw - 2)
                .background(Color(nsColor: .windowBackgroundColor))
        }
        .frame(width: screen.width, height: screen.height)
        let host = NSHostingView(rootView: root)
        host.frame = NSRect(origin: .zero, size: screen)
        let w = NSWindow(contentRect: NSRect(x: -10000, y: -10000, width: screen.width, height: screen.height),
                         styleMask: [.borderless], backing: .buffered, defer: false)
        w.contentView = host
        w.orderFrontRegardless()
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) {
            host.layoutSubtreeIfNeeded()
            if let rep = host.bitmapImageRepForCachingDisplay(in: host.bounds) {
                host.cacheDisplay(in: host.bounds, to: rep)
                try? rep.representation(using: .png, properties: [:])?.write(to: url)
            }
            w.orderOut(nil)
        }
    }

    /// 开发版自检：把会中助手面板画成 PNG。
    func snapshot(to url: URL) {
        guard let v = recapPanel?.contentView, let rep = v.bitmapImageRepForCachingDisplay(in: v.bounds) else { return }
        v.cacheDisplay(in: v.bounds, to: rep)
        try? rep.representation(using: .png, properties: [:])?.write(to: url)
    }

    func show(_ tab: CompanionModel.Tab) {
        model.tab = tab
        let p = recapPanel ?? makeRecapPanel()
        recapPanel = p
        if !NSScreen.screens.contains(where: { $0.visibleFrame.intersects(p.frame) }) { place(p, on: Self.workScreen(nil)) }
        p.orderFrontRegardless()
        p.makeKey()
        model.focusToken += 1
        visibilityChanged(true)
    }

    /// 2.31：一屏两栏用。
    var assistantWindow: NSPanel? { recapPanel }
    /// 2.42：提问卡片浮窗（跟会议窗口换桌面用）。
    var cardWindow: NSPanel? { cardPanel }

    /// 2.31：贴在会议窗口旁边显示，不抢会议软件的焦点。
    func showDocked(frame: NSRect) {
        let p = recapPanel ?? makeRecapPanel()
        recapPanel = p
        // 2.36.2：不做动画（动画中途的位置会被当成「用户拖了分隔线」）；放到前面后再对一次（自动保存的旧位置可能盖回来）
        p.setFrame(frame, display: true, animate: false)
        p.orderFrontRegardless()
        if p.frame != frame { p.setFrame(frame, display: true, animate: false) }
        visibilityChanged(true)
    }

    /// 2.51：开会自动打开会中助手，但没有会议窗口可贴（现场录音 / 会议窗口还没认出来）：
    /// 放在人眼前那块屏幕（鼠标所在的屏幕），照这块屏幕上次摆的位置；已经开着就不动。
    func showRemembered() {
        if recapVisible { return }
        let p = recapPanel ?? makeRecapPanel()
        recapPanel = p
        place(p, on: Self.workScreen(nil))
        p.orderFrontRegardless()
        visibilityChanged(true)
    }

    private func place(_ p: NSPanel, on screen: NSScreen?) {
        guard let sc = screen else { p.center(); return }
        let ph = MeetingDock.primaryHeight
        let vis = SideBySide.flip(sc.visibleFrame, primaryHeight: ph)
        let saved = DockLayout.load()[DockLayout.key(screen: sc.frame)]?.panel
        let r = DockLayout.standalone(saved: saved, screen: vis, size: p.frame.size)
        p.setFrame(SideBySide.flip(r, primaryHeight: ph), display: true, animate: false)
    }

    /// 人在用的那块屏幕：给了窗口就用窗口所在的屏幕，否则鼠标所在的屏幕（不是总在主屏）。
    static func workScreen(_ w: NSWindow?) -> NSScreen? {
        if let w, w.isVisible, let s = w.screen { return s }
        let m = NSEvent.mouseLocation
        return NSScreen.screens.first { $0.frame.contains(m) } ?? NSScreen.main ?? NSScreen.screens.first
    }

    /// 2.51：人拖 / 改大小会中助手 → 停手 0.6 秒后按它所在的屏幕记住（下次开会照着放）。
    /// 程序自己挪的（贴会议窗口、换桌面）不记：只认 5 秒内在助手上按过鼠标的。
    func windowDidMove(_ n: Notification) { rememberSoon(n) }
    func windowDidEndLiveResize(_ n: Notification) { rememberSoon(n) }
    private var rememberWork: DispatchWorkItem?
    private func rememberSoon(_ n: Notification) {
        guard let w = n.object as? NSWindow, w === recapPanel else { return }
        rememberWork?.cancel()
        let work = DispatchWorkItem { [weak self, weak w] in
            guard let self, let w, w.isVisible, !w.inLiveResize, NSEvent.pressedMouseButtons & 1 == 0,
                  self.lastTouch.map({ Date().timeIntervalSince($0) < 5 }) == true, let sc = w.screen else { return }
            let r = SideBySide.flip(w.frame, primaryHeight: MeetingDock.primaryHeight)
            guard r.width >= 200, r.height >= 200 else { return }
            DockLayout.update(panel: r, for: DockLayout.key(screen: sc.frame))
        }
        rememberWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.6, execute: work)
    }

    /// 2.36.2：最近一次在助手窗口上按 / 拖鼠标的时间（只有用户真拖了才算动分隔线）。
    private(set) var lastTouch: Date?
    private var touchMonitor: Any?
    func watchTouches() {
        guard touchMonitor == nil else { return }
        touchMonitor = NSEvent.addLocalMonitorForEvents(matching: [.leftMouseDown, .leftMouseDragged, .leftMouseUp]) { [weak self] e in
            if let self, let w = self.recapPanel, e.window === w { self.lastTouch = Date() }
            return e
        }
    }
    var userIsTouching: Bool {
        NSEvent.pressedMouseButtons & 1 != 0 && lastTouch.map { Date().timeIntervalSince($0) < 30 } == true
            || lastTouch.map { Date().timeIntervalSince($0) < 2 } == true
    }

    private func makeRecapPanel() -> NSPanel {
        // 2.53.1：普通窗口（以前是浮动面板，永远压在所有窗口上面、每个桌面都有）：切到别的窗口它就退到后面，
        // 点它 / ⌃⌥W / 菜单再叫到前面；只属于一个桌面（打开时来到眼前这个桌面）。仍不抢会议软件的焦点（nonactivating）。
        let p = AssistantPanel(contentRect: NSRect(x: 0, y: 0, width: 860, height: 600),
                               styleMask: [.titled, .closable, .resizable, .miniaturizable, .nonactivatingPanel],
                               backing: .buffered, defer: true)
        p.title = BuildFlavor.current.displayName + " · 会中助手"
        p.isFloatingPanel = false
        p.level = .normal
        p.hidesOnDeactivate = false
        p.becomesKeyOnlyIfNeeded = true
        p.collectionBehavior = [.moveToActiveSpace, .fullScreenAuxiliary]
        p.isReleasedWhenClosed = false
        p.delegate = self
        p.contentView = FirstClickHostingView(rootView: AssistantView(m: model))
        p.setFrameAutosaveName("CompanionAssistant")      // 2.25 面板变宽，换个名字不沿用旧的窄尺寸
        if p.frame.origin == .zero { place(p, on: Self.workScreen(nil)) }
        watchTouches()
        return p
    }
}

/// 2.53.1：会中助手窗口。普通层级；AIME 是菜单栏程序、面板不激活 App，所以点它时自己排到最前面
/// （和点别的 App 的窗口一样），不靠浮动层级压在上面。
final class AssistantPanel: NSPanel {
    override func sendEvent(_ event: NSEvent) {
        if event.type == .leftMouseDown || event.type == .rightMouseDown { orderFrontRegardless() }
        super.sendEvent(event)
    }

    /// 在它所在的位置上，它是不是最上面那个普通窗口（被别的窗口盖住了就不是）。
    var isFrontmost: Bool {
        guard isVisible, isOnActiveSpace,
              let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]]
        else { return false }
        let mine = CGWindowID(windowNumber)
        let ph = NSScreen.screens.first?.frame.height ?? 0
        let me = CGRect(x: frame.minX, y: ph - frame.maxY, width: frame.width, height: frame.height)   // 左上角原点
        for w in list where (w[kCGWindowLayer as String] as? Int ?? 0) == 0 {
            guard let id = w[kCGWindowNumber as String] as? CGWindowID else { continue }
            if id == mine { return true }
            guard (w[kCGWindowAlpha as String] as? Double ?? 1) > 0,
                  let b = w[kCGWindowBounds as String] as? [String: Any],
                  let r = CGRect(dictionaryRepresentation: b as CFDictionary) else { continue }
            // 盖住一大块才算被盖住（小浮条、别的 App 的小弹窗不算）
            let cover = r.intersection(me)
            if !cover.isNull, cover.width * cover.height > me.width * me.height * 0.25 { return false }
        }
        return false
    }
}

/// 2.51：会议软件在前台时，第一下点会中助手 / 找人框里的按钮就生效（不用先点一下「激活」窗口再点一下）。
final class FirstClickHostingView<Content: View>: NSHostingView<Content> {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
}

/// 全局快捷键（Carbon 热键：不需要辅助功能权限）。⌃⌥W 到哪了；2.23 起 ⌃⌥1–4 会上标记。
final class GlobalHotKey {
    private static var actions: [UInt32: () -> Void] = [:]
    private static var handler: EventHandlerRef?
    private static var nextID: UInt32 = 1
    private var ref: EventHotKeyRef?
    private let id: UInt32

    init?(keyCode: UInt32 = UInt32(kVK_ANSI_W), modifiers: UInt32 = UInt32(controlKey | optionKey), action: @escaping () -> Void) {
        if GlobalHotKey.handler == nil {
            var spec = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
            let st = InstallEventHandler(GetApplicationEventTarget(), { _, event, _ in
                var hk = EventHotKeyID()
                GetEventParameter(event, EventParamName(kEventParamDirectObject), EventParamType(typeEventHotKeyID), nil,
                                  MemoryLayout<EventHotKeyID>.size, nil, &hk)
                let id = hk.id
                DispatchQueue.main.async { GlobalHotKey.actions[id]?() }
                return noErr
            }, 1, &spec, nil, &GlobalHotKey.handler)
            guard st == noErr else { return nil }
        }
        id = GlobalHotKey.nextID; GlobalHotKey.nextID += 1
        let hid = EventHotKeyID(signature: BrandTheme.Identity.hotKeySignature, id: id)
        guard RegisterEventHotKey(keyCode, modifiers, hid, GetApplicationEventTarget(), 0, &ref) == noErr else { return nil }
        GlobalHotKey.actions[id] = action
    }

    deinit {
        if let ref { UnregisterEventHotKey(ref) }
        GlobalHotKey.actions[id] = nil
    }
}
