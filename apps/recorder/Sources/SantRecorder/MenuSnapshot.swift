import AppKit

/// 开发版截图用：把 NSMenu 按系统菜单的样子画成图片（状态卡用真实视图，其它行按真实标题、图标、勾选、快捷键画）。
/// 只用于 `-menushot`，不参与正常运行。
@MainActor
enum MenuSnapshot {
    static func render(_ menu: NSMenu, header: NSView, to url: URL, dark: Bool) {
        let width = max(MenuHeaderView.width, 280)
        let rowH: CGFloat = 22, sepH: CGFloat = 11, pad: CGFloat = 5
        var h = pad * 2
        for i in menu.items { h += i.view != nil ? header.fittingSize.height : i.isSeparatorItem ? sepH : (i.attributedTitle != nil && !i.isEnabled ? 18 : rowH) }
        let appearance = NSAppearance(named: dark ? .darkAqua : .aqua)!
        let size = NSSize(width: width + 2 * pad, height: h)
        let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: Int(size.width * 2), pixelsHigh: Int(size.height * 2),
                                   bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                                   colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
        rep.size = size
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
        appearance.performAsCurrentDrawingAppearance {
            let bg = NSBezierPath(roundedRect: NSRect(origin: .zero, size: size).insetBy(dx: 0.5, dy: 0.5), xRadius: 10, yRadius: 10)
            (dark ? NSColor(white: 0.17, alpha: 1) : NSColor(white: 0.96, alpha: 1)).setFill(); bg.fill()
            NSColor.separatorColor.setStroke(); bg.stroke()
            var y = size.height - pad
            for item in menu.items {
                if item.view != nil {
                    let hh = header.fittingSize.height
                    y -= hh
                    headerImage(header, width: width, height: hh, appearance: appearance)?
                        .draw(in: NSRect(x: pad, y: y, width: width, height: hh))
                    continue
                }
                if item.isSeparatorItem {
                    y -= sepH
                    NSColor.separatorColor.setFill()
                    NSRect(x: pad + 10, y: y + sepH / 2, width: width - 20, height: 1).fill()
                    continue
                }
                if !item.isEnabled, let at = item.attributedTitle, item.image == nil {
                    y -= 18
                    at.draw(at: NSPoint(x: pad + 14, y: y + 3))
                    continue
                }
                y -= rowH
                let fg: NSColor = item.isEnabled ? .labelColor : .tertiaryLabelColor
                if item.state == .on {
                    ("✓" as NSString).draw(at: NSPoint(x: pad + 6, y: y + 3), withAttributes: [.font: NSFont.systemFont(ofSize: 12, weight: .semibold), .foregroundColor: fg])
                }
                if let img = item.image {
                    let t = img.copy() as! NSImage   // swiftlint:disable:this force_cast
                    let s = t.size, r = NSRect(x: pad + 22, y: y + (rowH - s.height) / 2, width: s.width, height: s.height)
                    if t.isTemplate {
                        let tinted = NSImage(size: s, flipped: false) { rr in t.draw(in: rr); fg.set(); rr.fill(using: .sourceAtop); return true }
                        tinted.draw(in: r)
                    } else { t.draw(in: r) }
                }
                (item.title as NSString).draw(at: NSPoint(x: pad + 44, y: y + 3), withAttributes: [.font: NSFont.menuFont(ofSize: 13), .foregroundColor: fg])
                var right = ""
                if item.submenu != nil { right = "›" }
                else if !item.keyEquivalent.isEmpty { right = "⌘" + item.keyEquivalent.uppercased() }
                if !right.isEmpty {
                    let a: [NSAttributedString.Key: Any] = [.font: NSFont.menuFont(ofSize: 13), .foregroundColor: NSColor.secondaryLabelColor]
                    let w = (right as NSString).size(withAttributes: a).width
                    (right as NSString).draw(at: NSPoint(x: pad + width - 12 - w, y: y + 3), withAttributes: a)
                }
            }
        }
        NSGraphicsContext.restoreGraphicsState()
        try? rep.representation(using: .png, properties: [:])?.write(to: url)
    }

    /// 视图要放进窗口里，文字标签才会画出来；用一个看不见的透明窗口托住它再截取。
    private static func headerImage(_ v: NSView, width: CGFloat, height: CGFloat, appearance: NSAppearance) -> NSImage? {
        let w = NSWindow(contentRect: NSRect(x: -10000, y: -10000, width: width, height: height),
                         styleMask: .borderless, backing: .buffered, defer: false)
        w.isOpaque = false
        w.backgroundColor = .clear
        w.appearance = appearance
        let host = NSView(frame: NSRect(x: 0, y: 0, width: width, height: height))
        w.contentView = host
        v.removeFromSuperview()
        v.frame = host.bounds
        host.addSubview(v)
        host.layoutSubtreeIfNeeded()
        host.display()
        guard let r = host.bitmapImageRepForCachingDisplay(in: host.bounds) else { return nil }
        host.cacheDisplay(in: host.bounds, to: r)
        v.removeFromSuperview()
        let img = NSImage(size: host.bounds.size)
        img.addRepresentation(r)
        return img
    }
}
