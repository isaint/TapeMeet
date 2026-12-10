import AppKit
import RecorderCore
// 把 7 种图标渲染成一张对照图（和菜单栏同样的 SF Symbol + 颜色）。
let states = RecorderIcon.allCases
let w = 260, h = 40 * states.count + 10
let img = NSImage(size: NSSize(width: w, height: h))
img.lockFocus()
NSColor(white: 0.12, alpha: 1).setFill(); NSRect(x: 0, y: 0, width: w, height: h).fill()
for (i, s) in states.enumerated() {
    let y = CGFloat(h - 40 * (i + 1))
    let color: NSColor = ["red": .systemRed, "blue": .systemBlue, "orange": .systemOrange, "yellow": .systemYellow, "green": .systemGreen][s.colorName ?? ""] ?? .white
    let cfg = NSImage.SymbolConfiguration(pointSize: 20, weight: .regular).applying(.init(hierarchicalColor: color))
    NSImage(systemSymbolName: s.symbol, accessibilityDescription: nil)?.withSymbolConfiguration(cfg)?.draw(in: NSRect(x: 12, y: y + 8, width: 24, height: 24))
    (s.label as NSString).draw(at: NSPoint(x: 46, y: y + 12), withAttributes: [.foregroundColor: NSColor.white, .font: NSFont.systemFont(ofSize: 12)])
}
img.unlockFocus()
let rep = NSBitmapImageRep(data: img.tiffRepresentation!)!
try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
