import AppKit
import RecorderCore

/// 字幕外观（沿用原 AIMeetings 的键名和范围，旧设置直接生效）：字号 12–48、文字颜色、文字透明度、背景透明度、位置锁定。
struct CaptionAppearance {
    static let fontSizeRange: ClosedRange<Double> = 12 ... 48
    static let swatches: [(String, String)] = [("白", "#FFFFFF"), ("黄", "#FFD60A"), ("绿", "#30D158"), ("蓝", "#64D2FF"), ("橙", "#FF9F0A")]
    private let d = UserDefaults.standard

    var fontSize: Double {
        get { min(48, max(12, d.object(forKey: "liveCaptionFontSize") as? Double ?? 22)) }
        set { d.set(min(48, max(12, newValue)), forKey: "liveCaptionFontSize") }
    }
    var textColorHex: String {
        get { d.string(forKey: "liveCaptionTextColorHex") ?? "#FFFFFF" }
        set { d.set(newValue, forKey: "liveCaptionTextColorHex") }
    }
    var textOpacity: Double {
        get { min(1, max(0.3, d.object(forKey: "liveCaptionTextOpacity") as? Double ?? 1)) }
        set { d.set(min(1, max(0.3, newValue)), forKey: "liveCaptionTextOpacity") }
    }
    var backgroundOpacity: Double {
        get { min(1, max(0, d.object(forKey: "liveCaptionBackgroundOpacity") as? Double ?? 0.55)) }
        set { d.set(min(1, max(0, newValue)), forKey: "liveCaptionBackgroundOpacity") }
    }
    var locked: Bool {
        get { d.object(forKey: "liveCaptionLocked") as? Bool ?? false }
        set { d.set(newValue, forKey: "liveCaptionLocked") }
    }
    var showMe: Bool {
        get { d.object(forKey: "liveCaptionShowMe") as? Bool ?? true }
        set { d.set(newValue, forKey: "liveCaptionShowMe") }
    }

    /// 2.15：滚动窗口——对方显示最近几句（缺省 3），我显示最近几句（缺省 2）。2.20：拖字幕窗高度也改这两个数，最多 8 句。
    static let maxRows = 8
    var remoteRows: Int {
        get { min(Self.maxRows, max(1, d.object(forKey: "liveCaptionRemoteRows") as? Int ?? 3)) }
        set { d.set(min(Self.maxRows, max(1, newValue)), forKey: "liveCaptionRemoteRows") }
    }
    var meRows: Int {
        get { min(Self.maxRows, max(1, d.object(forKey: "liveCaptionMeRows") as? Int ?? 2)) }
        set { d.set(min(Self.maxRows, max(1, newValue)), forKey: "liveCaptionMeRows") }
    }

    mutating func reset() {
        for k in ["liveCaptionFontSize", "liveCaptionTextColorHex", "liveCaptionTextOpacity", "liveCaptionBackgroundOpacity",
                  "liveCaptionLocked", "liveCaptionShowMe", "liveCaptionRemoteRows", "liveCaptionMeRows", "captionFrame"] { d.removeObject(forKey: k) }
    }

    var textColor: NSColor {
        var h = textColorHex.trimmingCharacters(in: .whitespaces).uppercased()
        if h.hasPrefix("#") { h.removeFirst() }
        guard h.count == 6, let v = UInt32(h, radix: 16) else { return .white }
        return NSColor(srgbRed: CGFloat((v >> 16) & 0xFF) / 255, green: CGFloat((v >> 8) & 0xFF) / 255,
                       blue: CGFloat(v & 0xFF) / 255, alpha: CGFloat(textOpacity))
    }
}

/// 2.30：字幕窗里各种文字的字号（以前译文只有原文的 0.74 / 0.6 倍，英文又长，读起来吃力）。
/// 对方：原文 = 字号（中粗），译文 = 0.9 倍（常规，至少 14）；我：原文 0.8 倍，译文 0.75 倍；名字 0.62 倍。
struct CaptionFonts: Equatable {
    let remote: CGFloat, remoteTr: CGFloat, me: CGFloat, meTr: CGFloat, label: CGFloat
    init(_ size: Double) {
        let s = CGFloat(size)
        remote = s
        remoteTr = max(14, (s * 0.9).rounded())
        me = max(13, (s * 0.8).rounded())
        meTr = max(12, (s * 0.75).rounded())
        label = max(12, (s * 0.62).rounded())
    }
    func text(_ src: Caption.Source) -> CGFloat { src == .me ? me : remote }
    func tr(_ src: Caption.Source) -> CGFloat { src == .me ? meTr : remoteTr }
}

/// 可拖动、可调大小的悬浮字幕窗：不抢焦点、所有桌面可见；右键（或菜单栏「字幕外观」）调颜色 / 字号 / 透明度 / 锁定。
///
/// 2.8 外观：毛玻璃底 + 半透明暗色叠层（背景透明度仍按原设置），顶部一行小字显示「● 会议标题 · 引擎」。鼠标移上去才显示移动提示和边框。
///
/// 2.15 滚动字幕（调研见 Vault「实时字幕翻译最佳实践调研 2026-11-18」）：
/// - 按时间顺序显示最近几句（对方 3 句、我 2 句，可调），每句一个序号；正在说的那句灰色排在最下面；
/// - 开了翻译：译文按序号放在**这一句**下面（先快译，精译回来原地替换）；还没回来先占一行「…」；
/// - 译文还没回来的句子不会被挤出去（最多临时多显示 1 句）；
/// - 文字从底部往上长，放不下时最上面一句淡出（滚动式字幕），窗口不跟着跳；换说话人不清空。
@MainActor
final class CaptionOverlay: NSObject, NSWindowDelegate {
    private let panel: NSPanel
    private let blur = NSVisualEffectView()
    private let tint = NSView()
    private let dot = NSView()
    private let header = NSTextField(labelWithString: "")
    private let lines = CaptionTextView()
    private var bilingual = false
    private var translationMode = "off"
    private var translationLabel = ""
    private var translationPaused = false
    private let hint = NSTextField(labelWithString: "拖动移动 · 拖右下角调大小（高度 = 显示几句）· 右键调外观")
    private let grip = ResizeGrip()
    /// 2.20：用户正在拖大小（拖边或右下角）。程序自己长高（growToFit）时不改句数。
    private var userResizing = false
    private var appearance = CaptionAppearance()
    private var titleText = "", statusText = ""
    private var tracking: NSTrackingArea?
    private var clearTimer: Timer?
    var onAppearanceChanged: (() -> Void)?

    static let defaultSize = NSSize(width: 860, height: 132)

    /// 默认位置：主屏可见区域底部居中，离 Dock 一点距离。
    static func defaultFrame() -> NSRect {
        let s = (NSScreen.main ?? NSScreen.screens.first)?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let w = min(defaultSize.width, s.width - 80)
        return NSRect(x: s.midX - w / 2, y: s.minY + 48, width: w, height: defaultSize.height)
    }

    /// 存下来的位置必须至少有一半落在某块屏幕上（外接屏拔掉后不会跑到看不见的地方）。
    static func usable(_ r: NSRect) -> Bool {
        NSScreen.screens.contains { scr in
            let i = scr.visibleFrame.intersection(r)
            return !i.isNull && i.width * i.height >= r.width * r.height / 2
        }
    }

    override init() {
        let saved = UserDefaults.standard.string(forKey: "captionFrame").map(NSRectFromString)
        let frame = saved.flatMap { CaptionOverlay.usable($0) && $0.width >= 320 ? $0 : nil } ?? CaptionOverlay.defaultFrame()
        panel = NSPanel(contentRect: frame, styleMask: [.nonactivatingPanel, .borderless, .resizable],
                        backing: .buffered, defer: true)
        super.init()
        panel.level = .floating
        panel.isFloatingPanel = true
        panel.hidesOnDeactivate = false
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        panel.backgroundColor = .clear
        panel.isOpaque = false
        panel.hasShadow = true
        panel.minSize = NSSize(width: 360, height: 84)
        panel.delegate = self
        panel.animationBehavior = .utilityWindow

        let root = NSView()
        root.wantsLayer = true
        root.layer?.cornerRadius = 14
        root.layer?.masksToBounds = true
        panel.contentView = root
        blur.material = .hudWindow
        blur.blendingMode = .behindWindow
        blur.state = .active
        for v in [blur, tint] {
            v.translatesAutoresizingMaskIntoConstraints = false
            root.addSubview(v)
            NSLayoutConstraint.activate([v.leadingAnchor.constraint(equalTo: root.leadingAnchor), v.trailingAnchor.constraint(equalTo: root.trailingAnchor),
                                         v.topAnchor.constraint(equalTo: root.topAnchor), v.bottomAnchor.constraint(equalTo: root.bottomAnchor)])
        }
        tint.wantsLayer = true
        tint.layer?.cornerRadius = 14
        tint.layer?.borderWidth = 1

        dot.wantsLayer = true
        dot.layer?.cornerRadius = 3.5
        dot.layer?.backgroundColor = NSColor(srgbRed: 0.937, green: 0.267, blue: 0.267, alpha: 1).cgColor
        header.font = .systemFont(ofSize: 11.5, weight: .medium)
        header.lineBreakMode = .byTruncatingTail
        hint.font = .systemFont(ofSize: 10.5, weight: .regular)
        hint.alphaValue = 0
        grip.alphaValue = 0
        grip.onDrag = { [weak self] dx, dy, phase in self?.gripDragged(dx: dx, dy: dy, phase: phase) }
        for v in [dot, header, hint, lines, grip] as [NSView] {
            v.translatesAutoresizingMaskIntoConstraints = false
            root.addSubview(v)
        }
        header.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        NSLayoutConstraint.activate([
            dot.widthAnchor.constraint(equalToConstant: 7), dot.heightAnchor.constraint(equalToConstant: 7),
            dot.leadingAnchor.constraint(equalTo: root.leadingAnchor, constant: 18),
            dot.centerYAnchor.constraint(equalTo: header.centerYAnchor),
            header.leadingAnchor.constraint(equalTo: dot.trailingAnchor, constant: 7),
            header.topAnchor.constraint(equalTo: root.topAnchor, constant: 10),
            hint.leadingAnchor.constraint(greaterThanOrEqualTo: header.trailingAnchor, constant: 12),
            hint.trailingAnchor.constraint(equalTo: root.trailingAnchor, constant: -16),
            hint.centerYAnchor.constraint(equalTo: header.centerYAnchor),
            lines.leadingAnchor.constraint(equalTo: root.leadingAnchor, constant: 18),
            lines.trailingAnchor.constraint(equalTo: root.trailingAnchor, constant: -18),
            lines.topAnchor.constraint(equalTo: header.bottomAnchor, constant: 6),
            lines.bottomAnchor.constraint(equalTo: root.bottomAnchor, constant: -10),
            grip.widthAnchor.constraint(equalToConstant: 18), grip.heightAnchor.constraint(equalToConstant: 18),
            grip.trailingAnchor.constraint(equalTo: root.trailingAnchor, constant: -3),
            grip.bottomAnchor.constraint(equalTo: root.bottomAnchor, constant: -3),
        ])
        root.menu = contextMenu()
        installTracking(root)
        apply()
    }

    private func installTracking(_ v: NSView) {
        let t = NSTrackingArea(rect: .zero, options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect], owner: self, userInfo: nil)
        v.addTrackingArea(t)
        tracking = t
    }

    @objc func mouseEntered(with _: NSEvent) {
        guard !appearance.locked else { return }
        NSAnimationContext.runAnimationGroup { $0.duration = 0.15; hint.animator().alphaValue = 0.78; grip.animator().alphaValue = 0.85 }
        tint.layer?.borderColor = NSColor(srgbRed: 0.655, green: 0.545, blue: 0.980, alpha: 0.52).cgColor
    }

    @objc func mouseExited(with _: NSEvent) {
        guard !userResizing else { return }
        NSAnimationContext.runAnimationGroup { $0.duration = 0.25; hint.animator().alphaValue = 0; grip.animator().alphaValue = 0 }
        tint.layer?.borderColor = NSColor(srgbRed: 0.655, green: 0.545, blue: 0.980, alpha: appearance.backgroundOpacity < 0.05 ? 0 : 0.22).cgColor
    }

    // MARK: 外观

    func apply() {
        appearance = CaptionAppearance()
        let bgA = appearance.backgroundOpacity
        // TapeMeet v3 深紫夜玻璃底（bgA < 0.05 时完全透明无毛玻璃），提高浅色桌面上的字幕对比度。
        blur.isHidden = bgA < 0.05
        let glassAlpha = bgA < 0.05 ? 0 : min(0.95, bgA * 0.92 + 0.24)
        tint.layer?.backgroundColor = NSColor(srgbRed: 0.075, green: 0.051, blue: 0.149, alpha: glassAlpha).cgColor
        tint.layer?.borderColor = NSColor(srgbRed: 0.655, green: 0.545, blue: 0.980, alpha: bgA < 0.05 ? 0 : 0.28).cgColor
        panel.hasShadow = bgA >= 0.05
        let shadow = NSShadow()
        shadow.shadowColor = NSColor.black.withAlphaComponent(bgA < 0.3 ? 0.9 : 0.45)
        shadow.shadowBlurRadius = bgA < 0.3 ? 3 : 1.5
        shadow.shadowOffset = NSSize(width: 0, height: -1)
        for f in [header, hint] as [NSView] { f.shadow = shadow }
        lines.shadow = shadow
        lines.onSpeakerClick = { [weak self] v, src, p in
            // 2.38：点名字直接出找人框（打字就找，回车关联），框贴在名字下面
            guard let self, let pick = self.speakerPick, let w = self.lines.window else { return }
            let r = w.convertToScreen(NSRect(origin: self.lines.convert(p, to: nil), size: .zero))
            pick(v, src, r.origin)
        }
        header.textColor = NSColor(srgbRed: 0.914, green: 0.890, blue: 0.996, alpha: 0.82)
        hint.textColor = NSColor(srgbRed: 0.914, green: 0.890, blue: 0.996, alpha: 0.85)
        panel.isMovableByWindowBackground = !appearance.locked
        panel.styleMask = appearance.locked ? [.nonactivatingPanel, .borderless] : [.nonactivatingPanel, .borderless, .resizable]
        grip.isHidden = appearance.locked
        panel.contentView?.menu = contextMenu()
        render()
    }

    /// 2.17：设置窗口改了显示几句：重读外观，窗口不够高就长高。
    /// 正在拖大小时（拖动本身改了句数，设置窗口跟着变）不回头改窗口高度。
    func appearanceChangedExternally() { apply(); if !userResizing { growToFit(exact: true) } }

    /// 菜单栏和右键共用的「字幕外观」菜单。
    func contextMenu() -> NSMenu {
        let m = NSMenu(title: "字幕外观")
        m.autoenablesItems = false
        let size = NSMenuItem(title: "字号  \(Int(appearance.fontSize))", action: nil, keyEquivalent: "")
        let sizeMenu = NSMenu()
        for v in [16.0, 20, 24, 28, 34, 40] {
            let i = item("\(Int(v))", #selector(pickSize(_:)))
            i.representedObject = v
            i.state = abs(appearance.fontSize - v) < 0.5 ? .on : .off
            sizeMenu.addItem(i)
        }
        sizeMenu.addItem(.separator())
        sizeMenu.addItem(item("放大  ⌘+", #selector(bigger)))
        sizeMenu.addItem(item("缩小  ⌘−", #selector(smaller)))
        size.submenu = sizeMenu
        m.addItem(size)
        let color = NSMenuItem(title: "文字颜色", action: nil, keyEquivalent: "")
        let colorMenu = NSMenu()
        for (name, hex) in CaptionAppearance.swatches {
            let i = item(name, #selector(pickColor(_:)))
            i.representedObject = hex
            i.state = appearance.textColorHex.uppercased() == hex ? .on : .off
            i.image = swatch(hex)
            colorMenu.addItem(i)
        }
        colorMenu.addItem(.separator())
        colorMenu.addItem(item("自定义…", #selector(customColor)))
        color.submenu = colorMenu
        m.addItem(color)
        let bgItem = NSMenuItem(title: "背景", action: nil, keyEquivalent: "")
        let bgMenu = NSMenu()
        for (label, v) in [("透明（只有文字）", 0.0), ("淡", 0.25), ("标准", 0.55), ("深", 0.75), ("很深", 0.9)] {
            let i = item(label, #selector(pickBackground(_:)))
            i.representedObject = v
            i.state = abs(appearance.backgroundOpacity - v) < 0.01 ? .on : .off
            bgMenu.addItem(i)
        }
        bgItem.submenu = bgMenu
        m.addItem(bgItem)
        let txItem = NSMenuItem(title: "文字透明度", action: nil, keyEquivalent: "")
        let txMenu = NSMenu()
        for v in [1.0, 0.8, 0.6, 0.4] {
            let i = item("\(Int(v * 100))%", #selector(pickTextOpacity(_:)))
            i.representedObject = v
            i.state = abs(appearance.textOpacity - v) < 0.01 ? .on : .off
            txMenu.addItem(i)
        }
        txItem.submenu = txMenu
        m.addItem(txItem)
        m.addItem(.separator())
        // 2.10：翻译（双语字幕）——菜单栏「字幕外观」和字幕窗右键共用。
        let trItem = NSMenuItem(title: "翻译", action: nil, keyEquivalent: "")
        let trMenu = NSMenu()
        let cur = UserDefaults.standard.string(forKey: "captionTranslate") ?? "off"
        let off = item("不翻译（只显示原文）", #selector(pickTranslate(_:)))
        off.representedObject = "off"
        off.state = cur == "off" ? .on : .off
        trMenu.addItem(off)
        trMenu.addItem(.separator())
        for (code, name) in TranslationSettings.languages {
            let i = item("原文 + " + name, #selector(pickTranslate(_:)))
            i.representedObject = code
            i.state = cur == code ? .on : .off
            trMenu.addItem(i)
        }
        trItem.submenu = trMenu
        m.addItem(trItem)
        let rowsItem = NSMenuItem(title: "显示几句", action: nil, keyEquivalent: "")
        let rowsMenu = NSMenu()
        for n in 1 ... 6 {
            let i = item("对方 \(n) 句", #selector(pickRemoteRows(_:)))
            i.representedObject = n
            i.state = appearance.remoteRows == n ? .on : .off
            rowsMenu.addItem(i)
        }
        rowsMenu.addItem(.separator())
        for n in 1 ... 4 {
            let i = item("我 \(n) 句", #selector(pickMeRows(_:)))
            i.representedObject = n
            i.state = appearance.meRows == n ? .on : .off
            rowsMenu.addItem(i)
        }
        rowsItem.submenu = rowsMenu
        m.addItem(rowsItem)
        let showMe = item("显示我说的话", #selector(toggleMe))
        showMe.state = appearance.showMe ? .on : .off
        m.addItem(showMe)
        let lock = item("锁定位置和大小", #selector(toggleLock))
        lock.state = appearance.locked ? .on : .off
        m.addItem(lock)
        m.addItem(.separator())
        m.addItem(item("放回屏幕下方", #selector(resetPosition)))
        m.addItem(item("恢复默认外观", #selector(resetAll)))
        return m
    }

    private func swatch(_ hex: String) -> NSImage {
        var a = CaptionAppearance(); let keep = a.textColorHex
        a.textColorHex = hex; let c = a.textColor.withAlphaComponent(1); a.textColorHex = keep
        return NSImage(size: NSSize(width: 12, height: 12), flipped: false) { r in
            c.setFill(); NSBezierPath(ovalIn: r.insetBy(dx: 1, dy: 1)).fill()
            NSColor.black.withAlphaComponent(0.25).setStroke(); NSBezierPath(ovalIn: r.insetBy(dx: 1, dy: 1)).stroke()
            return true
        }
    }

    private func item(_ t: String, _ a: Selector) -> NSMenuItem {
        let i = NSMenuItem(title: t, action: a, keyEquivalent: "")
        i.target = self
        return i
    }

    private func changed() { apply(); onAppearanceChanged?() }
    @objc private func bigger() { appearance.fontSize += 2; changed() }
    @objc private func smaller() { appearance.fontSize -= 2; changed() }
    @objc private func pickSize(_ s: NSMenuItem) { appearance.fontSize = s.representedObject as? Double ?? 22; changed() }
    @objc private func pickColor(_ s: NSMenuItem) { appearance.textColorHex = s.representedObject as? String ?? "#FFFFFF"; changed() }
    @objc private func pickBackground(_ s: NSMenuItem) { appearance.backgroundOpacity = s.representedObject as? Double ?? 0.55; changed() }
    @objc private func pickTextOpacity(_ s: NSMenuItem) { appearance.textOpacity = s.representedObject as? Double ?? 1; changed() }
    @objc private func toggleMe() { appearance.showMe.toggle(); changed() }
    @objc private func pickRemoteRows(_ s: NSMenuItem) { appearance.remoteRows = s.representedObject as? Int ?? 3; growToFit(exact: true); changed() }
    @objc private func pickMeRows(_ s: NSMenuItem) { appearance.meRows = s.representedObject as? Int ?? 2; growToFit(exact: true); changed() }
    /// 翻译语言改了：存起来，交给 App（App 重新接上翻译器、切双语显示）。
    var onTranslationChanged: (() -> Void)?
    @objc private func pickTranslate(_ s: NSMenuItem) {
        UserDefaults.standard.set(s.representedObject as? String ?? "off", forKey: "captionTranslate")
        apply()
        onTranslationChanged?()
        onAppearanceChanged?()
    }
    @objc private func toggleLock() { appearance.locked.toggle(); changed() }
    @objc private func resetAll() { appearance.reset(); resetPosition(); changed() }

    @objc private func resetPosition() {
        panel.setFrame(CaptionOverlay.defaultFrame(), display: true, animate: panel.isVisible)
        saveFrame()
    }

    @objc private func customColor() {
        let p = NSColorPanel.shared
        p.setTarget(self)
        p.setAction(#selector(colorPanelChanged(_:)))
        p.color = appearance.textColor
        NSApp.activate(ignoringOtherApps: true)
        p.orderFront(nil)
    }

    @objc private func colorPanelChanged(_ p: NSColorPanel) {
        guard let c = p.color.usingColorSpace(.sRGB) else { return }
        appearance.textColorHex = String(format: "#%02X%02X%02X", Int(c.redComponent * 255), Int(c.greenComponent * 255), Int(c.blueComponent * 255))
        changed()
    }

    func windowDidMove(_: Notification) { saveFrame() }
    func windowDidResize(_: Notification) {
        saveFrame()
        if userResizing || panel.inLiveResize { rowsFromHeight(notify: false) }
    }
    func windowWillStartLiveResize(_: Notification) { userResizing = true }
    func windowDidEndLiveResize(_: Notification) { userResizing = false; rowsFromHeight(notify: true) }

    /// 2.20：拖右下角：右下角跟着鼠标走，上边不动（字幕从底部往上长，看起来是拉长 / 拉宽）。
    private func gripDragged(dx: CGFloat, dy: CGFloat, phase: ResizeGrip.Phase) {
        switch phase {
        case .began: userResizing = true
        case .moved:
            var f = panel.frame
            let cap = (panel.screen ?? NSScreen.main)?.visibleFrame.height ?? 900
            let w = max(panel.minSize.width, f.width + dx)
            let h = min(cap * 0.8, max(panel.minSize.height, f.height - dy))
            f.origin.y += f.height - h
            f.size = NSSize(width: w, height: h)
            panel.setFrame(f, display: true)
        case .ended:
            userResizing = false
            rowsFromHeight(notify: true)
        }
    }

    /// 窗口高度 → 对方 / 我各显示几句（拖到多高就显示多少句）。notify：拖完了，告诉设置窗口同步。
    private func rowsFromHeight(notify: Bool) {
        let (r, m) = Self.rows(forHeight: panel.frame.height, fontSize: appearance.fontSize, showMe: appearance.showMe,
                               meRows: appearance.meRows, remoteRows: appearance.remoteRows, bilingual: bilingual)
        let moved = r != appearance.remoteRows || m != appearance.meRows
        if moved {
            appearance.remoteRows = r; appearance.meRows = m
            rows = Self.trim(rows, remote: r, me: m, now: Date())
            render()
            hint.stringValue = "对方 \(r) 句" + (appearance.showMe ? " · 我 \(m) 句" : "")
        }
        if notify {
            hint.stringValue = "拖动移动 · 拖右下角调大小（高度 = 显示几句）· 右键调外观"
            panel.contentView?.menu = contextMenu()
            onAppearanceChanged?()
        }
    }

    /// fittingHeight 反过来：这个高度最多放得下对方几句；「我」按原来的比例跟着变（至少 1 句）。
    static func rows(forHeight h: CGFloat, fontSize: Double, showMe: Bool, meRows: Int, remoteRows: Int,
                     bilingual: Bool) -> (remote: Int, me: Int) {
        let ratio = Double(meRows) / Double(max(1, remoteRows))
        func me(_ r: Int) -> Int { min(CaptionAppearance.maxRows, max(1, Int((Double(r) * ratio).rounded()))) }
        var best = 1
        for r in 1 ... CaptionAppearance.maxRows
        where fittingHeight(fontSize: fontSize, remote: r, me: showMe ? me(r) : 0, bilingual: bilingual) <= h + 2 { best = r }
        return (best, showMe ? me(best) : meRows)
    }
    private func saveFrame() { UserDefaults.standard.set(NSStringFromRect(panel.frame), forKey: "captionFrame") }

    // MARK: 显示

    var isVisible: Bool { panel.isVisible }
    /// 2.42：跟会议窗口换桌面用。
    var window: NSWindow { panel }

    /// 开发版自检用：把字幕窗画成 PNG（毛玻璃画不出来，暗色底照画）。
    func snapshot(to url: URL) {
        guard let v = panel.contentView, let rep = v.bitmapImageRepForCachingDisplay(in: v.bounds) else { return }
        v.cacheDisplay(in: v.bounds, to: rep)
        let out = NSImage(size: v.bounds.size)
        out.lockFocus()
        NSColor(white: 0.12, alpha: 1).setFill()
        NSBezierPath(roundedRect: NSRect(origin: .zero, size: v.bounds.size), xRadius: 14, yRadius: 14).fill()
        rep.draw(in: NSRect(origin: .zero, size: v.bounds.size))
        out.unlockFocus()
        if let tiff = out.tiffRepresentation, let png = NSBitmapImageRep(data: tiff)?.representation(using: .png, properties: [:]) {
            try? png.write(to: url)
        }
    }
    /// 2.10：hide() 的淡出动画结束时才 orderOut；中途又 show() 了就不能再关（录音结束 → 接着「只听」）。
    private var showGeneration = 0

    func show() {
        showGeneration += 1
        apply()
        if !CaptionOverlay.usable(panel.frame) { panel.setFrame(CaptionOverlay.defaultFrame(), display: false) }
        growToFit()
        if panel.isVisible { panel.animator().alphaValue = 1; return }
        panel.alphaValue = 0
        panel.orderFrontRegardless()
        NSAnimationContext.runAnimationGroup { $0.duration = 0.2; panel.animator().alphaValue = 1 }
    }

    func hide() {
        clearTimer?.invalidate()
        let gen = showGeneration
        NSAnimationContext.runAnimationGroup({ $0.duration = 0.2; panel.animator().alphaValue = 0 }) { [weak self, panel] in
            Task { @MainActor in
                guard let self, self.showGeneration == gen else { return }      // 期间又 show 了：不关
                panel.orderOut(nil); panel.alphaValue = 1
            }
        }
        titleText = ""; statusText = ""; screenText = ""; rows = []; partial = [:]; partialTr = [:]; translationPaused = false
        header.stringValue = ""
        lines.text = NSAttributedString()
    }

    func setTitle(_ t: String) { titleText = t; renderHeader() }
    func setStatus(_ s: String) { statusText = s; renderHeader() }
    /// 2.21：会中声纹的一句话（「声纹认出 3 人」）。
    private var speakersText = ""
    func setSpeakersNote(_ s: String) { guard s != speakersText else { return }; speakersText = s; renderHeader() }
    /// 2.30：屏幕上现在是哪页（标题栏一句：「屏幕 第 3 页 · 定价方案」），字幕和屏幕对上。
    private var screenText = ""
    func setScreenNote(_ s: String) { guard s != screenText else { return }; screenText = s; renderHeader() }

    /// 2.10：打开 / 关闭双语显示（原文在上，译文在下）。打开时窗口不够高就往上长一点，放得下两种语言。
    func setBilingual(_ on: Bool, label: String = "") {
        translationLabel = on ? label : ""
        translationMode = TranslationSettings.load().mode
        guard on != bilingual else { renderHeader(); return }
        bilingual = on
        if !on { for i in rows.indices { rows[i].tr = nil } }
        growToFit()
        apply()
        renderHeader()
    }

    /// 放得下「对方 n 句 + 我 m 句 + 一句正在说的」（双语时每句再加一行译文）要多高。按一句一行估算，长句换行时顶部渐隐。
    /// 2.30：英文译文通常比中文原文长，按对方的译文占 1.6 行估算（中文原文一行、英文常常折两行）。
    static func fittingHeight(fontSize size: Double, remote: Int, me: Int, bilingual: Bool) -> CGFloat {
        let f = CaptionFonts(size)
        let remoteLine = Double(f.remote) * 1.25, meLine = Double(f.me) * 1.25
        let remoteTr = bilingual ? Double(f.remoteTr) * 1.25 * 1.6 + 2 : 0
        let meTr = bilingual ? Double(f.meTr) * 1.25 + 2 : 0
        let body = Double(remote) * (remoteLine + remoteTr + 8) + Double(me) * (meLine + meTr + 8) + remoteLine + remoteTr   // 最后是正在说的那句和它先翻的半句
        return CGFloat((34 + body + 14).rounded())
    }

    /// 窗口比需要的矮就长高（不缩小用户自己拉大的窗口；最多半屏）。exact：改了显示几句，高度正好贴合（也会变矮）。
    private func growToFit(exact: Bool = false) {
        let need = Self.fittingHeight(fontSize: appearance.fontSize, remote: appearance.remoteRows,
                                      me: appearance.showMe ? appearance.meRows : 0, bilingual: bilingual)
        let cap = (panel.screen ?? NSScreen.main)?.visibleFrame.height ?? 900
        let h = min(need, cap * 0.5)
        guard exact ? abs(panel.frame.height - h) > 1 : panel.frame.height + 1 < h else { return }
        var f = panel.frame
        f.size.height = h   // 底边不动，往上长
        if panel.isVisible { panel.setFrame(f, display: true, animate: true) } else { panel.setFrame(f, display: false) }
        saveFrame()
    }

    private func renderHeader() {
        let tr = translationLabel.isEmpty ? [] : ["译 " + translationLabel + (translationPaused ? "（暂停，稍后重试）" : "")]
        header.stringValue = ([titleText, statusText, screenText, speakersFlash.isEmpty ? speakersText : speakersFlash] + tr)
            .filter { !$0.isEmpty }.joined(separator: "  ·  ")
        dot.isHidden = titleText.isEmpty
        let isPreviewOrListen = titleText.contains("预览") || titleText.contains("实时字幕")
        dot.layer?.backgroundColor = isPreviewOrListen
            ? NSColor(srgbRed: 0.655, green: 0.545, blue: 0.980, alpha: 1).cgColor   // Royal Violet #A78BFA
            : NSColor(srgbRed: 0.937, green: 0.267, blue: 0.267, alpha: 1).cgColor   // Coral Red #EF4444
    }

    /// 翻译连续失败、正在退避：标题栏提示一下（不再整场停掉）。
    func setTranslationPaused(_ on: Bool) {
        guard on != translationPaused else { return }
        translationPaused = on
        renderHeader()
    }

    struct Row {
        let seq: Int
        let source: Caption.Source
        let text: String
        var speaker: String?
        /// 2.22：会中声纹的声音编号（点名字改人用）
        var voice: Int? = nil
        let at: Date
        let needsTranslation: Bool
        var tr: String?
        var refined = false
        /// 2.16：tr 只是没说完时先翻的半句（后面跟「…」），等快译 / 精译换掉
        var provisional = false
    }

    private var seq = 0
    private var rows: [Row] = []
    private var partial: [Caption.Source: (text: String, speaker: String?)] = [:]
    /// 2.16 先翻半句：没说完的那句，已经确定的前半句和它的译文（末尾已藏掉几个词）
    private var partialTr: [Caption.Source: (stable: String, tr: String)] = [:]
    /// 译文多久没回来就不再占位、不再挡住滚动。
    static let translationWait: TimeInterval = 6

    /// 显示一条字幕。定稿的句子返回它的序号（翻译回来时用它对上这一句）。
    @discardableResult
    func update(_ c: Caption) -> Int? {
        // 2.21：麦克风那一路被声纹认成别人（用扬声器开会）时照样显示
        if c.source == .me, c.speaker == nil, !appearance.showMe { return nil }
        var newSeq: Int?
        if c.isFinal {
            seq += 1
            newSeq = seq
            let t = c.text.trimmingCharacters(in: .whitespacesAndNewlines)
            var row = Row(seq: seq, source: c.source, text: t, speaker: c.speaker, voice: c.voice, at: Date(),
                          needsTranslation: bilingual && TranslationSettings.target(for: t, mode: translationMode) != nil)
            // 先翻好的半句留在这一句下面，等整句译文回来再换，不退回「…」
            if row.needsTranslation, let pt = partialTr[c.source], t.hasPrefix(pt.stable) {
                row.tr = pt.tr; row.provisional = true
            }
            rows.append(row)
            partial[c.source] = nil
            partialTr[c.source] = nil
            rows = Self.trim(rows, remote: appearance.remoteRows, me: appearance.meRows, now: Date())
        } else {
            partial[c.source] = (c.text, c.speaker)
            // 换了一句（新的临时文字不再以先翻的前半句开头）：旧的半句译文作废
            if let pt = partialTr[c.source], !c.text.hasPrefix(pt.stable) { partialTr[c.source] = nil }
        }
        render()
        armClear()
        return newSeq
    }

    // MARK: 2.22 点说话人名字改人

    /// 开发版自检：在字幕区里按 4 px 网格扫一遍，返回点得到的（声音编号, 哪一路, 位置）。
    func probeSpeakerHits() -> [(Int, Caption.Source, NSPoint)] {
        var out: [(Int, Caption.Source, NSPoint)] = [], seen = Set<String>()
        let b = lines.bounds
        for y in stride(from: b.minY, to: b.maxY, by: 4) {
            for x in stride(from: b.minX, to: b.maxX, by: 4) {
                let p = NSPoint(x: x, y: y)
                if let (v, s) = lines.speaker(at: p), seen.insert("\(v)\(s.rawValue)\(Int(y) / 20)").inserted { out.append((v, s, p)) }
            }
        }
        return out
    }

    /// 点了某句前面的名字：在屏幕这一点弹找人框（nil = 声纹没开，名字不能点）。
    var speakerPick: ((Int, Caption.Source, NSPoint) -> Void)?

    /// 声纹结果变了（机器认出来了，或人刚改了）：已经显示的句子按声音编号换成新名字。
    /// name 返回 nil = 显示「我」（只对麦克风那一路），对方那一路保留原来的标签。
    func relabel(_ name: (Int, Caption.Source) -> String??) {
        var changed = false
        for i in rows.indices {
            guard let v = rows[i].voice, let n = name(v, rows[i].source) else { continue }
            let new = n ?? (rows[i].source == .me ? nil : rows[i].speaker)
            if new != rows[i].speaker { rows[i].speaker = new; changed = true }
        }
        if changed { render() }
    }

    /// 改名后在标题栏提示一会儿。
    private var flashTimer: Timer?
    func flash(_ s: String) {
        speakersFlash = s
        renderHeader()
        flashTimer?.invalidate()
        flashTimer = Timer.scheduledTimer(withTimeInterval: 6, repeats: false) { [weak self] _ in
            Task { @MainActor in self?.speakersFlash = ""; self?.renderHeader() }
        }
    }
    private var speakersFlash = ""

    /// 每路留最近 n 句；译文还没回来（6 秒内）的那一句不挤出去，最多多留 1 句。
    static func trim(_ rows: [Row], remote: Int, me: Int, now: Date) -> [Row] {
        var keep = Set<Int>()
        for (src, n) in [(Caption.Source.remote, remote), (.me, me)] {
            let mine = rows.filter { $0.source == src }
            let recent = mine.suffix(n)
            recent.forEach { keep.insert($0.seq) }
            if let extra = mine.dropLast(n).last, extra.needsTranslation, extra.tr == nil || extra.provisional,
               now.timeIntervalSince(extra.at) < translationWait { keep.insert(extra.seq) }
        }
        return rows.filter { keep.contains($0.seq) }
    }

    /// 2.16 先翻半句的译文到了：只在这句还没定稿、而且还是同一句时显示。
    func setPartialTranslation(_ tr: String, stable: String, source: Caption.Source) {
        guard bilingual, let p = partial[source], p.text.hasPrefix(stable) else { return }
        if let old = partialTr[source], old.stable.count > stable.count { return }   // 晚到的旧结果不盖新的
        partialTr[source] = (stable, tr)
        render()
    }

    /// 某一句的译文到了。refined = 精译（替换快译）；快译不会盖掉已经到了的精译。
    func setTranslation(_ text: String, seq: Int, source _: Caption.Source, refined: Bool = true) {
        guard bilingual, let i = rows.firstIndex(where: { $0.seq == seq }) else { return }
        if rows[i].refined, !refined { return }
        rows[i].tr = text
        rows[i].refined = refined
        rows[i].provisional = false
        rows = Self.trim(rows, remote: appearance.remoteRows, me: appearance.meRows, now: Date())
        render()
        armClear()
    }

    /// 30 秒没有新字幕就淡出旧文字，避免一句话一直挂在屏幕上。
    private func armClear() {
        clearTimer?.invalidate()
        clearTimer = Timer.scheduledTimer(withTimeInterval: 30, repeats: false) { [weak self] _ in
            Task { @MainActor in
                guard let self else { return }
                self.rows = []; self.partial = [:]; self.partialTr = [:]
                self.render()
            }
        }
        // 占位「…」到时间要消失：过一会儿再画一次
        if bilingual, rows.contains(where: { $0.needsTranslation && $0.tr == nil }) {
            Timer.scheduledTimer(withTimeInterval: Self.translationWait + 0.1, repeats: false) { [weak self] _ in
                Task { @MainActor in self?.render() }
            }
        }
    }

    private func render() {
        let color = appearance.textColor
        let fs = CaptionFonts(appearance.fontSize)
        let now = Date()
        // 译文颜色：在文字颜色里调一点青色、稍淡，一眼能分开原文和译文。
        let trColor = (color.usingColorSpace(.sRGB) ?? color).blended(withFraction: 0.45, of: .systemCyan)?
            .withAlphaComponent(color.alphaComponent * 0.92) ?? color
        let out = NSMutableAttributedString()
        func para(_ after: CGFloat) -> NSParagraphStyle {
            let p = NSMutableParagraphStyle()
            p.lineBreakMode = .byWordWrapping
            p.paragraphSpacing = after
            return p
        }
        func line(_ parts: [(String, [NSAttributedString.Key: Any])], after: CGFloat) {
            if out.length > 0 { out.append(NSAttributedString(string: "\n")) }
            let startAt = out.length
            for (t, a) in parts { out.append(NSAttributedString(string: t, attributes: a)) }
            out.addAttribute(.paragraphStyle, value: para(after), range: NSRange(location: startAt, length: out.length - startAt))
        }
        func label(_ src: Caption.Source, _ speaker: String?, show: Bool, alpha: CGFloat, voice: Int? = nil) -> [(String, [NSAttributedString.Key: Any])] {
            guard show else { return [] }
            // 2.22：能改的名字（有声音编号）带上编号，点它出改人菜单；「名字?」这种没把握的画虚下划线提示可以点
            var extra: [NSAttributedString.Key: Any] = [:]
            if let voice, speakerPick != nil {
                extra[.captionVoice] = voice
                extra[.captionSource] = src.rawValue
                if speaker?.hasSuffix("?") == true || speaker?.hasPrefix("对方") == true || speaker == PostTranscript.roomUnknown {
                    extra[.underlineStyle] = NSUnderlineStyle.single.rawValue | NSUnderlineStyle.patternDot.rawValue
                }
            }
            if src == .me, speaker == nil {
                return [("我", [.font: NSFont.systemFont(ofSize: fs.label, weight: .semibold),
                                .foregroundColor: NSColor.systemYellow.withAlphaComponent(color.alphaComponent * 0.85 * alpha)].merging(extra) { a, _ in a }),
                        ("  ", [.font: NSFont.systemFont(ofSize: fs.label)])]
            }
            guard let sp = speaker else { return [] }
            // 2.42：每个人一种颜色，和会中助手里一样
            return [("▍", [.font: NSFont.systemFont(ofSize: fs.label, weight: .heavy),
                           .foregroundColor: SpeakerColors.ns(sp).withAlphaComponent(color.alphaComponent * alpha)]),
                    (sp, [.font: NSFont.systemFont(ofSize: fs.label, weight: .semibold),
                          .foregroundColor: SpeakerColors.ns(sp).withAlphaComponent(color.alphaComponent * alpha)].merging(extra) { a, _ in a }),
                    ("  ", [.font: NSFont.systemFont(ofSize: fs.label)])]
        }
        func font(_ src: Caption.Source) -> NSFont {
            src == .me ? .systemFont(ofSize: fs.me) : .systemFont(ofSize: fs.remote, weight: .semibold)
        }
        func trFont(_ src: Caption.Source) -> NSFont { .systemFont(ofSize: fs.tr(src), weight: src == .me ? .regular : .medium) }
        var prevSource: Caption.Source?, prevSpeaker: String?
        let newest = rows.last?.seq
        for r in rows {
            // 最新一句最亮，前面的稍淡；「我」整体再淡一点
            let alpha: CGFloat = (r.seq == newest ? 1 : 0.78) * (r.source == .me ? 0.8 : 1)
            let showLabel = r.source != prevSource || r.speaker != prevSpeaker
            prevSource = r.source; prevSpeaker = r.speaker
            let hasTr = bilingual && r.needsTranslation
            line(label(r.source, r.speaker, show: showLabel, alpha: alpha, voice: r.voice) +
                 [(r.text, [.font: font(r.source), .foregroundColor: color.withAlphaComponent(color.alphaComponent * alpha)])],
                 after: hasTr ? 2 : 8)
            guard hasTr else { continue }
            let waiting = r.tr == nil && now.timeIntervalSince(r.at) < Self.translationWait
            if let t = r.provisional ? r.tr.map({ $0 + " …" }) : r.tr ?? (waiting ? "…" : nil) {
                line([(t, [.font: trFont(r.source), .foregroundColor: trColor.withAlphaComponent(trColor.alphaComponent * alpha)])], after: 8)
            }
        }
        // 正在说的：灰色，排在最下面（对方在前）
        for src in [Caption.Source.remote, .me] {
            guard let p = partial[src], !p.text.isEmpty else { continue }
            let showLabel = src != prevSource || p.speaker != prevSpeaker
            prevSource = src; prevSpeaker = p.speaker
            let pt = bilingual ? partialTr[src] : nil
            line(label(src, p.speaker, show: showLabel, alpha: 0.75) +
                 [(p.text, [.font: font(src), .foregroundColor: color.withAlphaComponent(color.alphaComponent * 0.62)])], after: pt == nil ? 8 : 2)
            if let pt {
                line([(pt.tr + " …", [.font: trFont(src), .foregroundColor: trColor.withAlphaComponent(trColor.alphaComponent * 0.75)])], after: 8)
            }
        }
        lines.text = out
    }
}

/// 2.20：字幕窗右下角的拖拽把手（无边框窗口的边不好抓）。鼠标移上去才显示。
final class ResizeGrip: NSView {
    enum Phase { case began, moved, ended }
    var onDrag: (CGFloat, CGFloat, Phase) -> Void = { _, _, _ in }
    private var last: NSPoint?

    override var mouseDownCanMoveWindow: Bool { false }
    override func resetCursorRects() { addCursorRect(bounds, cursor: Self.cursor) }
    static let cursor: NSCursor = {
        if #available(macOS 15.0, *) { return NSCursor.frameResize(position: .bottomRight, directions: .all) }
        return .crosshair
    }()

    override func draw(_: NSRect) {
        NSColor.white.withAlphaComponent(0.75).setStroke()
        let p = NSBezierPath(); p.lineWidth = 1.5; p.lineCapStyle = .round
        for k in [5.0, 10.0, 15.0] {
            p.move(to: NSPoint(x: bounds.maxX - 3, y: 3 + k - 3)); p.line(to: NSPoint(x: bounds.maxX - 3 - k + 3, y: 3))
        }
        p.stroke()
    }

    override func mouseDown(with e: NSEvent) { last = NSEvent.mouseLocation; onDrag(0, 0, .began) }
    override func mouseDragged(with e: NSEvent) {
        let now = NSEvent.mouseLocation
        guard let l = last else { return }
        last = now
        onDrag(now.x - l.x, now.y - l.y, .moved)
    }
    override func mouseUp(with e: NSEvent) { last = nil; onDrag(0, 0, .ended) }
}

/// 2.15：从底部往上排的字幕区——最新的在最下面，放不下时最上面的被裁掉、顶部渐隐（滚动式字幕），窗口高度不变。
final class CaptionTextView: NSView {
    var text = NSAttributedString() { didSet { needsDisplay = true } }
    private let fade = CAGradientLayer()
    /// 2.22：点了带声音编号的说话人名字（声音编号、哪一路、点的位置）。
    var onSpeakerClick: ((Int, Caption.Source, NSPoint) -> Void)?
    private var overSpeaker = false
    private var area: NSTrackingArea?

    /// 名字上不拖窗口（要点它）；别的地方照旧拖动整个字幕窗。
    override var mouseDownCanMoveWindow: Bool { !overSpeaker }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let area { removeTrackingArea(area) }
        let a = NSTrackingArea(rect: .zero, options: [.mouseMoved, .mouseEnteredAndExited, .activeAlways, .inVisibleRect],
                               owner: self, userInfo: nil)
        addTrackingArea(a); area = a
    }

    override func mouseMoved(with e: NSEvent) {
        let hit = speaker(at: convert(e.locationInWindow, from: nil)) != nil
        if hit != overSpeaker { overSpeaker = hit; window?.invalidateCursorRects(for: self) }
        (hit ? NSCursor.pointingHand : NSCursor.arrow).set()
    }

    override func mouseExited(with e: NSEvent) {
        if overSpeaker { overSpeaker = false; NSCursor.arrow.set() }
    }

    override func mouseDown(with e: NSEvent) {
        let p = convert(e.locationInWindow, from: nil)
        if let (v, src) = speaker(at: p), let cb = onSpeakerClick { cb(v, src, p); return }
        super.mouseDown(with: e)
    }

    /// 点的位置落在哪个字上；那个字带声音编号就返回。和 draw 一样从 y = h 往下排。
    func speaker(at p: NSPoint) -> (Int, Caption.Source)? {
        guard text.length > 0, bounds.width > 0 else { return nil }
        let h = ceil(text.boundingRect(with: NSSize(width: bounds.width, height: 10_000),
                                       options: [.usesLineFragmentOrigin, .usesFontLeading]).height)
        let storage = NSTextStorage(attributedString: text)
        let lm = NSLayoutManager(), tc = NSTextContainer(size: NSSize(width: bounds.width, height: 10_000))
        tc.lineFragmentPadding = 0
        lm.addTextContainer(tc); storage.addLayoutManager(lm)
        let q = NSPoint(x: p.x, y: h - p.y)
        guard q.y >= 0, q.y <= h else { return nil }
        var frac: CGFloat = 0
        let g = lm.glyphIndex(for: q, in: tc, fractionOfDistanceThroughGlyph: &frac)
        let r = lm.boundingRect(forGlyphRange: NSRange(location: g, length: 1), in: tc)
        guard r.insetBy(dx: -2, dy: -2).contains(q) else { return nil }
        let i = lm.characterIndexForGlyph(at: g)
        guard i < text.length, let v = text.attribute(.captionVoice, at: i, effectiveRange: nil) as? Int,
              let raw = text.attribute(.captionSource, at: i, effectiveRange: nil) as? String,
              let src = Caption.Source(rawValue: raw) else { return nil }
        return (v, src)
    }

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        fade.colors = [NSColor.clear.cgColor, NSColor.black.cgColor, NSColor.black.cgColor]
        fade.locations = [0, 0.18, 1]
        fade.startPoint = CGPoint(x: 0.5, y: 1)
        fade.endPoint = CGPoint(x: 0.5, y: 0)
        layer?.mask = fade
    }

    required init?(coder: NSCoder) { fatalError() }

    override func layout() {
        super.layout()
        fade.frame = bounds
    }

    override func draw(_: NSRect) {
        guard text.length > 0, bounds.width > 0 else { return }
        let h = ceil(text.boundingRect(with: NSSize(width: bounds.width, height: 10_000),
                                       options: [.usesLineFragmentOrigin, .usesFontLeading]).height)
        // 内容没超出时不渐隐
        fade.locations = h > bounds.height ? [0, 0.18, 1] : [0, 0, 1]
        text.draw(with: NSRect(x: 0, y: 0, width: bounds.width, height: h), options: [.usesLineFragmentOrigin, .usesFontLeading])
    }
}

extension NSAttributedString.Key {
    /// 2.22：说话人名字上挂的声音编号 / 哪一路（点名字改人用）。
    static let captionVoice = NSAttributedString.Key("aime.captionVoice")
    static let captionSource = NSAttributedString.Key("aime.captionSource")
}
