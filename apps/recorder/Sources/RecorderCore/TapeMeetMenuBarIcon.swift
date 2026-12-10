import AppKit
import Foundation

/// TapeMeet v3 菜单栏状态图标统一渲染器（正式菜单栏与 iconshot 预览共用同一套实现）。
/// 所有状态统一保持 18×18pt TapeMeet 磁带气泡单色轮廓，通过右下角带挖空描边的语义色点表达状态，
/// 不再在监听/录音等状态退回杂乱的耳朵或圆点系统符号。
public enum TapeMeetMenuBarIcon {
    /// 各状态对应的语义徽标色（idle 为 nil，纯单色模板轮廓）。
    public static func badgeColor(for icon: RecorderIcon) -> NSColor? {
        switch icon {
        case .idle:
            return nil
        case .watching:
            return NSColor(srgbRed: 0.176, green: 0.831, blue: 0.749, alpha: 1) // TapeMeet Teal #2DD4BF（已武装待命）
        case .recording:
            return NSColor(srgbRed: 0.937, green: 0.267, blue: 0.267, alpha: 1) // Coral Red #EF4444（正在录音）
        case .silent, .micOnly:
            return NSColor(srgbRed: 0.961, green: 0.620, blue: 0.043, alpha: 1) // Amber #F59E0B（静音/仅麦克风提醒）
        case .failed:
            return NSColor(srgbRed: 0.863, green: 0.149, blue: 0.149, alpha: 1) // Red #DC2626（出错）
        case .saving:
            return NSColor(srgbRed: 0.063, green: 0.725, blue: 0.506, alpha: 1) // Emerald #10B981（正在保存）
        }
    }

    /// 渲染菜单栏图标。
    /// - Parameters:
    ///   - brand: 单色 TapeMeet 磁带气泡模板图（`MenuBarIcon.png`）。
    ///   - icon: 当前录音/监听状态。
    ///   - isDev: 是否为开发版（右上角叠加皇家紫微点）。
    ///   - glyphColor: 覆盖轮廓前景色；`nil` 时按当前 AppKit 外观自动取 `NSColor.labelColor`（浅/深菜单栏自适应）。
    public static func render(brand: NSImage, icon: RecorderIcon, isDev: Bool = false, glyphColor: NSColor? = nil) -> NSImage {
        let badge = badgeColor(for: icon)
        if badge == nil && !isDev && glyphColor == nil {
            let pure = brand.copy() as! NSImage
            pure.size = NSSize(width: 18, height: 18)
            pure.isTemplate = true
            return pure
        }
        let canvas = NSSize(width: 20, height: 18)
        let out = NSImage(size: canvas, flipped: false) { r in
            let glyphRect = NSRect(x: 0, y: 0, width: 18, height: 18)
            let fg = glyphColor ?? NSColor.labelColor
            let tinted = NSImage(size: glyphRect.size, flipped: false) { gr in
                brand.draw(in: gr, from: .zero, operation: .sourceOver, fraction: icon == .idle ? 0.78 : 1.0)
                fg.set()
                gr.fill(using: .sourceAtop)
                return true
            }
            tinted.draw(in: glyphRect)

            if let badge {
                let d: CGFloat = icon == .recording ? 6.5 : 5.5
                let dotRect = NSRect(x: r.width - d - 0.5, y: 0.5, width: d, height: d)
                NSGraphicsContext.current?.compositingOperation = .clear
                NSBezierPath(ovalIn: dotRect.insetBy(dx: -1.4, dy: -1.4)).fill()
                NSGraphicsContext.current?.compositingOperation = .sourceOver
                badge.setFill()
                NSBezierPath(ovalIn: dotRect).fill()
            }

            if isDev {
                let devRect = NSRect(x: r.width - 4.5, y: r.height - 4.5, width: 4.5, height: 4.5)
                NSGraphicsContext.current?.compositingOperation = .clear
                NSBezierPath(ovalIn: devRect.insetBy(dx: -1.1, dy: -1.1)).fill()
                NSGraphicsContext.current?.compositingOperation = .sourceOver
                NSColor(srgbRed: 0.486, green: 0.361, blue: 1.000, alpha: 1).setFill() // Royal Violet #7C5CFF
                NSBezierPath(ovalIn: devRect).fill()
            }
            return true
        }
        out.isTemplate = false
        return out
    }
}
