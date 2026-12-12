import AppKit
import RecorderCore
import SwiftUI

/// 2.27：会后「一图流」（参考飞书智能纪要「全览图」、钉钉「内容全览图」、腾讯会议纪要的统计卡）：
/// 一张图看完整场：标题 + 一句话概括（关键词标色）+ 数字卡；议题是三列浅色卡片（带图标、时间、关键词高亮）；
/// 底下一排「已定 / 待办 / 未定」；右下角水印。可存 PNG、复制，录完自动存一张在录音旁边。
struct OverviewView: View {
    let state: MeetingState
    let title: String
    let date: String
    let duration: String
    /// 2.28：谁说了多少（分不出人时 nil，不画这一条）。只是参考，不决定结构。
    var share: SpeakerShare? = nil

    private static let tints = BrandTheme.Overview.tints
    private static func c(_ v: Int, _ a: CGFloat = 1) -> NSColor { MindStyle.rgb(v, a) }
    private static func ink(_ i: Int) -> Color { let t = tints[i % tints.count]; return MindStyle.adaptive(c(t.ink), c(t.ink).blended(withFraction: 0.35, of: .white) ?? c(t.ink)) }
    private static func bg(_ i: Int) -> Color { let t = tints[i % tints.count]; return MindStyle.adaptive(c(t.bg), c(t.ink, 0.12)) }
    private static func line(_ i: Int) -> Color { let t = tints[i % tints.count]; return MindStyle.adaptive(c(t.line), c(t.ink, 0.35)) }
    static let paper = MindStyle.adaptive(MindStyle.rgb(0xFFFFFF), MindStyle.rgb(0x1E1F22))
    private static let text = MindStyle.adaptive(MindStyle.rgb(0x1F2329), MindStyle.rgb(0xE6E7EA))
    private static let sub = MindStyle.adaptive(MindStyle.rgb(0x646A73), MindStyle.rgb(0xA6A9AF))
    private static let rule = MindStyle.adaptive(MindStyle.rgb(0xE5E6EB), MindStyle.rgb(0x3A3B3F))

    var body: some View {
        VStack(alignment: .leading, spacing: 26) {
            header
            stats
            if let share, share.entries.count > 1 { speakers(share) }
            if !state.chapters.isEmpty {
                block("议题脉络") { chapterGrid }
            }
            if !state.decided.isEmpty || !state.todos.isEmpty || !state.open.isEmpty {
                block("结论与行动") { outcomes }
            }
            HStack {
                Spacer()
                Text("\(BuildFlavor.current.displayName) 会中助手 · AI 生成，待核对").font(.system(size: 13, weight: .medium)).foregroundStyle(Self.sub.opacity(0.7))
            }
        }
        .padding(36)
        .frame(width: 1080, alignment: .topLeading)
        .background(Self.paper)
    }

    // MARK: 顶部

    private var header: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .firstTextBaseline, spacing: 12) {
                Text(title.isEmpty ? (state.map?.t ?? "会议") : title).font(.system(size: 26, weight: .bold)).foregroundStyle(Self.text)
                Spacer()
                Text([date, duration.isEmpty ? "" : "时长 " + duration].filter { !$0.isEmpty }.joined(separator: "  ·  "))
                    .font(.system(size: 13).monospacedDigit()).foregroundStyle(Self.sub)
            }
            let summary = state.brief.isEmpty ? state.chapters.map(\.title).joined(separator: "、") : state.brief
            if !summary.isEmpty {
                Text(highlight(summary, ink: Self.ink(0), size: 15))
                    .lineSpacing(5).fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 16).padding(.vertical, 12)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(RoundedRectangle(cornerRadius: 10).fill(Self.bg(0)))
                    .overlay(alignment: .leading) { Rectangle().fill(Self.ink(0)).frame(width: 3).clipShape(RoundedRectangle(cornerRadius: 2)).padding(.vertical, 10) }
            }
            if !state.keywords.isEmpty {
                HStack(spacing: 8) {
                    ForEach(Array(state.keywords.prefix(8).enumerated()), id: \.offset) { i, k in
                        Text("# " + k).font(.system(size: 12, weight: .medium)).foregroundStyle(Self.ink(i))
                            .padding(.horizontal, 9).padding(.vertical, 4)
                            .background(Capsule().fill(Self.bg(i)))
                    }
                }
            }
        }
    }

    private var stats: some View {
        HStack(spacing: 12) {
            stat("议题", "\(state.chapters.count)", "list.bullet.rectangle", 0)
            stat("已定", "\(state.decided.count)", "checkmark.seal.fill", 2)
            stat("待办", "\(state.todos.count)", "checklist", 3)
            stat("未定", "\(state.open.count)", "questionmark.diamond.fill", 1)
        }
    }
    private func stat(_ l: String, _ n: String, _ sym: String, _ i: Int) -> some View {
        HStack(spacing: 12) {
            Image(systemName: sym).font(.system(size: 18, weight: .semibold)).foregroundStyle(Self.ink(i))
                .frame(width: 38, height: 38).background(Circle().fill(Self.ink(i).opacity(0.12)))
            VStack(alignment: .leading, spacing: 0) {
                Text(n).font(.system(size: 24, weight: .bold).monospacedDigit()).foregroundStyle(Self.text)
                Text(l).font(.system(size: 12)).foregroundStyle(Self.sub)
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 16).padding(.vertical, 12)
        .frame(maxWidth: .infinity)
        .background(RoundedRectangle(cornerRadius: 12).fill(Self.bg(i)))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Self.line(i).opacity(0.6)))
    }

    // MARK: 谁在说

    /// 颜色：认出来的人按顺序轮色，我用品牌青，认不出的灰；「可能」的用斜纹。
    private func speakerColor(_ e: SpeakerShare.Entry, _ i: Int) -> Color {
        if e.tier == "unknown" { return Self.sub.opacity(0.55) }
        if e.tier == "me" { return Self.ink(5) }
        return Self.ink([4, 0, 2, 3, 1][i % 5])
    }

    private func speakers(_ s: SpeakerShare) -> some View {
        let es = Array(s.entries.prefix(8).enumerated())
        return VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 10) {
                Text("谁在说").font(.system(size: 14, weight: .semibold)).foregroundStyle(Self.text)
                Text("按字幕字数 · 斜纹 = 声纹「可能」· 灰 = 没认出").font(.system(size: 11)).foregroundStyle(Self.sub.opacity(0.8))
            }
            GeometryReader { g in
                HStack(spacing: 2) {
                    ForEach(es, id: \.offset) { i, e in
                        let w = max(3, (g.size.width - CGFloat(es.count - 1) * 2) * e.share)
                        ZStack {
                            Rectangle().fill(speakerColor(e, i))
                            if e.tier == "probable" { Stripes().stroke(Color.white.opacity(0.55), lineWidth: 1.5).clipped() }
                        }
                        .frame(width: w)
                    }
                    Spacer(minLength: 0)
                }
            }
            .frame(height: 12)
            .clipShape(RoundedRectangle(cornerRadius: 6))
            HStack(spacing: 18) {
                ForEach(es, id: \.offset) { i, e in
                    HStack(spacing: 5) {
                        Circle().fill(speakerColor(e, i)).frame(width: 8, height: 8)
                        Text(e.name + (e.tier == "probable" ? "?" : "")).font(.system(size: 12.5))
                            .foregroundStyle(e.tier == "unknown" ? Self.sub : Self.text)
                        Text("\(Int((e.share * 100).rounded()))%").font(.system(size: 12.5, weight: .bold).monospacedDigit()).foregroundStyle(Self.text)
                    }
                }
                Spacer(minLength: 0)
            }
        }
        .padding(.horizontal, 16).padding(.vertical, 12)
        .background(RoundedRectangle(cornerRadius: 12).fill(Self.rule.opacity(0.35)))
    }

    // MARK: 议题

    private var chapterGrid: some View {
        let cs = Array(state.chapters.enumerated())
        let rows = stride(from: 0, to: cs.count, by: 3).map { Array(cs[$0 ..< min($0 + 3, cs.count)]) }
        return VStack(spacing: 14) {
            ForEach(Array(rows.enumerated()), id: \.offset) { _, row in
                HStack(alignment: .top, spacing: 14) {
                    ForEach(row, id: \.offset) { i, c in chapterCard(i, c) }
                    ForEach(0 ..< (3 - row.count), id: \.self) { _ in Color.clear.frame(maxWidth: .infinity) }
                }
                .fixedSize(horizontal: false, vertical: true)
            }
        }
    }
    private func chapterCard(_ i: Int, _ c: MeetingState.Chapter) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Image(systemName: Self.tints[i % Self.tints.count].icon).font(.system(size: 13, weight: .semibold)).foregroundStyle(Self.ink(i))
                Text(c.title).font(.system(size: 15, weight: .semibold)).foregroundStyle(Self.ink(i)).lineLimit(1)
                Spacer(minLength: 4)
                if !c.at.isEmpty {
                    Text(c.at).font(.system(size: 11, weight: .medium).monospacedDigit()).foregroundStyle(Self.ink(i))
                        .padding(.horizontal, 7).padding(.vertical, 2)
                        .background(RoundedRectangle(cornerRadius: 5).fill(Self.ink(i).opacity(0.12)))
                }
            }
            if !c.summary.isEmpty {
                Text(highlight(c.summary, ink: Self.ink(i), size: 13))
                    .lineSpacing(4).fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(RoundedRectangle(cornerRadius: 12).fill(Self.bg(i)))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Self.line(i)))
    }

    // MARK: 结论与行动

    private var outcomes: some View {
        HStack(alignment: .top, spacing: 14) {
            if !state.decided.isEmpty {
                column("已定", "checkmark.seal.fill", 2) {
                    ForEach(Array(state.decided.enumerated()), id: \.offset) { _, d in bullet(d, 2) }
                }
            }
            if !state.todos.isEmpty {
                column("待办", "checklist", 3) {
                    ForEach(state.todos) { t in
                        VStack(alignment: .leading, spacing: 5) {
                            HStack(alignment: .firstTextBaseline, spacing: 7) {
                                Image(systemName: "square").font(.system(size: 11, weight: .semibold)).foregroundStyle(Self.ink(3))
                                Text(highlight(t.what, ink: Self.ink(3), size: 13)).fixedSize(horizontal: false, vertical: true)
                            }
                            HStack(spacing: 6) {
                                if !t.who.isEmpty { tag("person.fill", t.who, 3) }
                                if !t.due.isEmpty { tag("calendar", t.due, 3) }
                            }
                            .padding(.leading, 18)
                        }
                    }
                }
            }
            if !state.open.isEmpty {
                column("未定 / 待确认", "questionmark.diamond.fill", 1) {
                    ForEach(Array(state.open.enumerated()), id: \.offset) { _, o in bullet(o, 1) }
                }
            }
        }
        .fixedSize(horizontal: false, vertical: true)
    }
    private func column<C: View>(_ t: String, _ sym: String, _ i: Int, @ViewBuilder _ c: () -> C) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Label(t, systemImage: sym).font(.system(size: 15, weight: .semibold)).foregroundStyle(Self.ink(i))
            c()
        }
        .padding(16)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(RoundedRectangle(cornerRadius: 12).fill(Self.bg(i)))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Self.line(i)))
    }
    private func bullet(_ t: String, _ i: Int) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 7) {
            Circle().fill(Self.ink(i)).frame(width: 5, height: 5).alignmentGuide(.firstTextBaseline) { $0[.bottom] + 1 }
            Text(highlight(t, ink: Self.ink(i), size: 13)).fixedSize(horizontal: false, vertical: true)
        }
    }
    private func tag(_ sym: String, _ t: String, _ i: Int) -> some View {
        Label(t, systemImage: sym).font(.system(size: 11, weight: .medium)).foregroundStyle(Self.ink(i))
            .padding(.horizontal, 7).padding(.vertical, 2)
            .background(Capsule().fill(Self.ink(i).opacity(0.12)))
    }

    private func block<C: View>(_ t: String, @ViewBuilder _ c: () -> C) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 10) {
                Text(t).font(.system(size: 18, weight: .bold)).foregroundStyle(Self.text)
                Rectangle().fill(Self.rule).frame(height: 1)
            }
            c()
        }
    }

    /// 关键词和数字标色加粗（飞书全览图里的彩色关键词）。
    private func highlight(_ s: String, ink: Color, size: CGFloat) -> AttributedString {
        var a = AttributedString(s)
        a.font = .system(size: size)
        a.foregroundColor = Self.text
        for r in Self.highlightRanges(s, keywords: state.keywords) {
            guard let lo = AttributedString.Index(r.lowerBound, within: a), let hi = AttributedString.Index(r.upperBound, within: a) else { continue }
            a[lo ..< hi].foregroundColor = ink
            a[lo ..< hi].font = .system(size: size, weight: .semibold)
        }
        return a
    }

    /// 关键词出现的位置 + 带单位的数字（120 万、12 月 15 日、两周…），不重叠。
    static func highlightRanges(_ s: String, keywords: [String]) -> [Range<String.Index>] {
        var out: [Range<String.Index>] = []
        func add(_ r: Range<String.Index>) { if !out.contains(where: { $0.overlaps(r) }) { out.append(r) } }
        for k in keywords.sorted(by: { $0.count > $1.count }) where k.count >= 2 {
            var from = s.startIndex
            while let r = s.range(of: k, range: from ..< s.endIndex) { add(r); from = r.upperBound }
        }
        if let re = try? NSRegularExpression(pattern: "\\d+(?:\\.\\d+)?\\s*(?:万|亿|%|％|个|名|人|天|周|月|日|号|年|小时|分钟|元|块|次|倍|页|k|K|w|W)(?:\\s*\\d+\\s*(?:日|号))?") {
            for m in re.matches(in: s, range: NSRange(s.startIndex..., in: s)) { if let r = Range(m.range, in: s) { add(r) } }
        }
        return out.sorted { $0.lowerBound < $1.lowerBound }
    }

    @MainActor static func png(_ state: MeetingState, title: String, date: String, duration: String, dark: Bool = false,
                               share: SpeakerShare? = nil) -> Data? {
        let v = OverviewView(state: state, title: title, date: date, duration: duration, share: share).environment(\.colorScheme, dark ? .dark : .light)
        let r = ImageRenderer(content: v); r.scale = 2
        guard let cg = r.cgImage else { return nil }
        return NSBitmapImageRep(cgImage: cg).representation(using: .png, properties: [:])
    }

    static func dateText(_ d: Date) -> String {
        let f = DateFormatter(); f.locale = Locale(identifier: "zh_CN"); f.dateFormat = "yyyy年M月d日 EEE HH:mm"
        return f.string(from: d)
    }
}

/// 一图流窗口：可滚动看，存 PNG / 复制图片 / 复制 Markdown / 导出字幕。
struct OverviewWindowView: View {
    @ObservedObject var m: CompanionModel
    @State private var copied = false
    @State private var copiedMD = false
    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                Text("一图流").font(.headline)
                Text(m.title).foregroundStyle(.secondary).lineLimit(1)
                Spacer()
                if m.updating { ProgressView().controlSize(.small) }
                Button(copiedMD ? "已复制 Markdown" : "复制 Markdown") { copyMarkdown() }
                    .disabled(m.state.chapters.isEmpty && m.live.isEmpty)
                Menu("导出字幕…") {
                    Button("导出 SRT 字幕 (.srt)") { exportSubtitles(ext: "srt") }
                    Button("导出 WebVTT 字幕 (.vtt)") { exportSubtitles(ext: "vtt") }
                }
                .menuStyle(.borderlessButton)
                .fixedSize()
                .disabled(m.live.isEmpty)
                Button(copied ? "已复制" : "复制图片") { copy() }.disabled(m.state.chapters.isEmpty)
                Button("存为图片…") { save() }.disabled(m.state.chapters.isEmpty)
            }
            .padding(.horizontal, 16).padding(.vertical, 10)
            Divider()
            if m.state.chapters.isEmpty {
                Text(m.active ? "会议开一会儿、有了章节就能出图。" : "录音后才有。").foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollView([.vertical, .horizontal]) { view }
                    .background(OverviewView.paper)
            }
        }
        .frame(minWidth: 760, minHeight: 520)
    }
    private var view: OverviewView {
        OverviewView(state: m.state, title: m.title, date: m.startedAt.map(OverviewView.dateText) ?? "", duration: m.elapsed, share: m.share)
    }
    private func data() -> Data? {
        OverviewView.png(m.state, title: m.title, date: m.startedAt.map(OverviewView.dateText) ?? "", duration: m.elapsed, share: m.share)
    }
    private func copy() {
        guard let d = data(), let img = NSImage(data: d) else { return }
        NSPasteboard.general.clearContents(); NSPasteboard.general.writeObjects([img])
        copied = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) { copied = false }
    }
    private func copyMarkdown() {
        let md = m.exportMarkdown()
        guard !md.isEmpty else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(md, forType: .string)
        copiedMD = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) { copiedMD = false }
    }
    private func exportSubtitles(ext: String) {
        let captions = m.liveCaptions()
        let content = ext == "vtt"
            ? MeetingSummary.vtt(post: nil, live: captions)
            : MeetingSummary.srt(post: nil, live: captions)
        guard !content.isEmpty else { return }
        let p = NSSavePanel()
        p.nameFieldStringValue = (m.title.isEmpty ? "会议" : m.title) + ".\(ext)"
        if p.runModal() == .OK, let u = p.url {
            try? content.write(to: u, atomically: true, encoding: .utf8)
        }
    }
    private func save() {
        guard let d = data() else { return }
        let p = NSSavePanel()
        p.allowedContentTypes = [.png]
        p.nameFieldStringValue = (m.title.isEmpty ? "会议" : m.title) + " 一图流.png"
        if p.runModal() == .OK, let u = p.url { try? d.write(to: u) }
    }
}

/// 斜纹（「可能」的那一段）。
private struct Stripes: Shape {
    func path(in r: CGRect) -> Path {
        var p = Path()
        var x = r.minX - r.height
        while x < r.maxX { p.move(to: CGPoint(x: x, y: r.maxY)); p.addLine(to: CGPoint(x: x + r.height, y: r.minY)); x += 5 }
        return p
    }
}
