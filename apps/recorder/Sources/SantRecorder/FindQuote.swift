import AppKit
import Foundation
import RecorderCore

/// 2.44：菜单「找原话…」。在本机所有录音的原话摘录 / 会后转录 / 会中字幕里按关键词找原文。
/// 只读录音目录，不联网、不写 Vault；「切音频」把第一条那段两路混音存到 ~/Documents/AIMeetings/clips/ 回听核对。
enum FindQuote {
    @MainActor
    static func run(recordings: URL) {
        NSApp.activate(ignoringOtherApps: true)
        let a = NSAlert()
        a.messageText = "找原话"
        a.informativeText = "输入关键词（空格分开，都要出现在同一段附近），例如：合规 20K 卡"
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 360, height: 24))
        field.placeholderString = "关键词"
        a.accessoryView = field
        a.addButton(withTitle: "找")
        a.addButton(withTitle: "取消")
        a.window.initialFirstResponder = field
        guard a.runModal() == .alertFirstButtonReturn else { return }
        let q = field.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else { return }
        Task.detached {
            let hits = MeetingQuotes.search(q, recordings: recordings)
            await MainActor.run { show(q, hits, recordings: recordings) }
        }
    }

    @MainActor
    static func show(_ q: String, _ hits: [MeetingQuotes.Hit], recordings: URL) {
        let a = NSAlert()
        a.messageText = hits.isEmpty ? "没找到「\(q)」" : "「\(q)」找到 \(hits.count) 段"
        let text = hits.map(MeetingQuotes.render).joined(separator: "\n\n")
        if hits.isEmpty {
            a.informativeText = "换个说法试试（语音识别可能有同音字），或少写几个词。"
            a.addButton(withTitle: "好"); a.runModal(); return
        }
        a.informativeText = "原文照录（语音识别，对外引用前请回听核对）"
        let scroll = NSScrollView(frame: NSRect(x: 0, y: 0, width: 620, height: 380))
        scroll.hasVerticalScroller = true
        let tv = NSTextView(frame: scroll.bounds)
        tv.isEditable = false
        tv.font = .systemFont(ofSize: 12)
        tv.string = text
        tv.autoresizingMask = [.width]
        scroll.documentView = tv
        a.accessoryView = scroll
        a.addButton(withTitle: "复制全部")
        a.addButton(withTitle: "切第一段音频")
        a.addButton(withTitle: "关闭")
        switch a.runModal() {
        case .alertFirstButtonReturn:
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(text, forType: .string)
        case .alertSecondButtonReturn:
            let h = hits[0]
            do {
                let url = try MeetingQuotes.clip(stem: h.stem, recordings: recordings, from: h.at, to: h.end)
                NSWorkspace.shared.activateFileViewerSelecting([url])
            } catch {
                let e = NSAlert(); e.messageText = "切音频失败"; e.informativeText = "\(error)"; e.runModal()
            }
        default: break
        }
    }
}
