import AppKit

/// 2.9.2 菜单顶部的状态卡（替换原来用「禁用菜单项」拼的标题——禁用项会被系统画成发灰的粉色和浅灰色）。
///
/// 布局（宽度固定 280pt，长标题截断）：
///   ● 正在录音                    23:40      ← 全对比度标题，右侧等宽计时
///   Microsoft Teams · FY27 CAIP Bi-week…     ← 一行，尾部截断
///   对方 ▕██████░░░░▏   我 ▕████░░░░░░▏      ← 两根真正的电平条（不是 ▮▯ 字符）
///   ⚠︎ 会议软件的声音还没接上…               ← 只有异常时才出现
@MainActor
final class MenuHeaderView: NSView {
    static let width: CGFloat = 280

    private let dot = NSView()
    private let title = NSTextField(labelWithString: "")
    private let clock = NSTextField(labelWithString: "")
    private let detail = NSTextField(labelWithString: "")
    private let note = NSTextField(labelWithString: "")
    private let remoteBar = LevelBar()
    private let meBar = LevelBar()
    private let remoteLabel = NSTextField(labelWithString: "对方")
    private let meLabel = NSTextField(labelWithString: "我")
    private let dev = NSTextField(labelWithString: "DEV")
    private var dotColor: NSColor = .secondaryLabelColor
    private var levelsRow: NSStackView!
    private var noteRow: NSStackView!

    struct Model {
        var title: String
        var color: NSColor
        var clock: String?
        var detail: String?
        var levels: (remote: Double, me: Double)?      // dBFS
        var note: String?
        var noteIsWarning = false
        var noteIsError = false
        var isDev = false
    }

    init() {
        super.init(frame: NSRect(x: 0, y: 0, width: Self.width, height: 60))
        dot.wantsLayer = true
        dot.layer?.cornerRadius = 4
        title.font = .systemFont(ofSize: 13.5, weight: .semibold)
        title.textColor = .labelColor
        title.lineBreakMode = .byTruncatingTail
        clock.font = .monospacedDigitSystemFont(ofSize: 13, weight: .semibold)
        clock.textColor = .labelColor
        clock.alignment = .right
        detail.font = .systemFont(ofSize: 11.5)
        detail.textColor = .secondaryLabelColor
        detail.lineBreakMode = .byTruncatingTail
        note.font = .systemFont(ofSize: 11.5)
        note.lineBreakMode = .byTruncatingTail
        note.maximumNumberOfLines = 2
        note.cell?.wraps = true
        for l in [remoteLabel, meLabel] { l.font = .systemFont(ofSize: 10.5, weight: .medium); l.textColor = .secondaryLabelColor }
        dev.font = .systemFont(ofSize: 9, weight: .bold)
        dev.textColor = .white
        dev.drawsBackground = false
        dev.wantsLayer = true
        dev.layer?.backgroundColor = NSColor(srgbRed: 0.357, green: 0.239, blue: 0.722, alpha: 1).cgColor
        dev.layer?.cornerRadius = 4
        dev.alignment = .center

        let top = NSStackView(views: [dot, title, dev, NSView(), clock])
        top.orientation = .horizontal
        top.alignment = .centerY
        top.spacing = 7
        title.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        clock.setContentHuggingPriority(.required, for: .horizontal)
        clock.setContentCompressionResistancePriority(.required, for: .horizontal)
        let r = NSStackView(views: [remoteLabel, remoteBar]); r.spacing = 5
        let m = NSStackView(views: [meLabel, meBar]); m.spacing = 5
        levelsRow = NSStackView(views: [r, m])
        levelsRow.orientation = .horizontal
        levelsRow.distribution = .fillEqually
        levelsRow.spacing = 14
        noteRow = NSStackView(views: [note])
        let col = NSStackView(views: [top, detail, levelsRow, noteRow])
        col.orientation = .vertical
        col.alignment = .leading
        col.spacing = 5
        col.edgeInsets = NSEdgeInsets(top: 8, left: 14, bottom: 8, right: 14)
        col.translatesAutoresizingMaskIntoConstraints = false
        addSubview(col)
        NSLayoutConstraint.activate([
            col.leadingAnchor.constraint(equalTo: leadingAnchor), col.trailingAnchor.constraint(equalTo: trailingAnchor),
            col.topAnchor.constraint(equalTo: topAnchor), col.bottomAnchor.constraint(equalTo: bottomAnchor),
            widthAnchor.constraint(equalToConstant: Self.width),
            top.widthAnchor.constraint(equalTo: col.widthAnchor, constant: -28),
            detail.widthAnchor.constraint(equalTo: col.widthAnchor, constant: -28),
            levelsRow.widthAnchor.constraint(equalTo: col.widthAnchor, constant: -28),
            noteRow.widthAnchor.constraint(equalTo: col.widthAnchor, constant: -28),
            note.widthAnchor.constraint(equalTo: noteRow.widthAnchor),
            dot.widthAnchor.constraint(equalToConstant: 8), dot.heightAnchor.constraint(equalToConstant: 8),
            dev.widthAnchor.constraint(equalToConstant: 28), dev.heightAnchor.constraint(equalToConstant: 14),
            remoteBar.heightAnchor.constraint(equalToConstant: 6), meBar.heightAnchor.constraint(equalToConstant: 6),
        ])
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }

    private func updateDotColor() {
        effectiveAppearance.performAsCurrentDrawingAppearance {
            dot.layer?.backgroundColor = dotColor.cgColor
        }
    }

    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        updateDotColor()
    }

    func apply(_ m: Model) {
        title.stringValue = m.title
        dotColor = m.color
        updateDotColor()
        clock.stringValue = m.clock ?? ""
        clock.isHidden = m.clock == nil
        detail.stringValue = m.detail ?? ""
        detail.isHidden = (m.detail ?? "").isEmpty
        levelsRow.isHidden = m.levels == nil
        if let l = m.levels { remoteBar.level = Self.fraction(l.remote); meBar.level = Self.fraction(l.me) }
        note.stringValue = m.note ?? ""
        note.textColor = m.noteIsError ? .systemRed : m.noteIsWarning ? .systemOrange : .secondaryLabelColor
        noteRow.isHidden = (m.note ?? "").isEmpty
        dev.isHidden = !m.isDev
        layoutSubtreeIfNeeded()
        setFrameSize(NSSize(width: Self.width, height: fittingSize.height))
    }

    /// -60…0 dBFS → 0…1。
    static func fraction(_ db: Double) -> CGFloat { CGFloat(max(0, min(1, (db + 60) / 60))) }
}

/// TapeMeet 品牌电平条：浅槽 + 蓝绿→皇家紫渐变填充（削顶 > 0.85 时转为暖琥珀提醒）。
@MainActor
final class LevelBar: NSView {
    var level: CGFloat = 0 { didSet { needsDisplay = true } }
    override var intrinsicContentSize: NSSize { NSSize(width: NSView.noIntrinsicMetric, height: 6.5) }
    override func draw(_: NSRect) {
        let r = bounds.insetBy(dx: 0, dy: max(0, (bounds.height - 6.5) / 2))
        NSColor.quaternaryLabelColor.setFill()
        NSBezierPath(roundedRect: r, xRadius: 3.25, yRadius: 3.25).fill()
        guard level > 0.01 else { return }
        var f = r; f.size.width = max(6.5, r.width * level)
        let path = NSBezierPath(roundedRect: f, xRadius: 3.25, yRadius: 3.25)
        if level > 0.85 {
            NSColor(srgbRed: 0.961, green: 0.620, blue: 0.043, alpha: 1).setFill() // #F59E0B
            path.fill()
        } else if let grad = NSGradient(
            starting: NSColor(srgbRed: 0.176, green: 0.831, blue: 0.749, alpha: 1), // #2DD4BF
            ending: NSColor(srgbRed: 0.486, green: 0.361, blue: 1.000, alpha: 1)    // #7C5CFF
        ) {
            grad.draw(in: path, angle: 0)
        } else {
            NSColor(srgbRed: 0.176, green: 0.831, blue: 0.749, alpha: 1).setFill()
            path.fill()
        }
    }
}
