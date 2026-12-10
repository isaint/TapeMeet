import AppKit
import RecorderCore

// 渲染 TapeMeet v3 菜单栏图标对照图（直接调用正式渲染器 TapeMeetMenuBarIcon.render，深色 + 浅色两列）。
func findMenuBarIcon() -> NSImage? {
    let fm = FileManager.default
    var dir = URL(fileURLWithPath: fm.currentDirectoryPath)
    for _ in 0 ..< 5 {
        let u = dir.appendingPathComponent("Resources/MenuBarIcon.png")
        if fm.fileExists(atPath: u.path), let img = NSImage(contentsOf: u) { return img }
        dir = dir.deletingLastPathComponent()
    }
    return nil
}

let brand = findMenuBarIcon()!
let states = RecorderIcon.allCases
let colW: CGFloat = 340
let rowH: CGFloat = 42
let headerH: CGFloat = 34
let w = colW * 2
let h = headerH + rowH * CGFloat(states.count) + 12

let img = NSImage(size: NSSize(width: w, height: h))
img.lockFocus()

NSColor(srgbRed: 0.11, green: 0.10, blue: 0.16, alpha: 1).setFill()
NSRect(x: 0, y: 0, width: colW, height: h).fill()
NSColor(srgbRed: 0.95, green: 0.94, blue: 0.98, alpha: 1).setFill()
NSRect(x: colW, y: 0, width: colW, height: h).fill()

("深色菜单栏 · TapeMeet v3" as NSString).draw(at: NSPoint(x: 16, y: h - 24),
    withAttributes: [.foregroundColor: NSColor(white: 0.80, alpha: 1), .font: NSFont.systemFont(ofSize: 11.5, weight: .semibold)])
("浅色菜单栏 · TapeMeet v3" as NSString).draw(at: NSPoint(x: colW + 16, y: h - 24),
    withAttributes: [.foregroundColor: NSColor(srgbRed: 0.357, green: 0.239, blue: 0.722, alpha: 1), .font: NSFont.systemFont(ofSize: 11.5, weight: .semibold)])

let lightInk = NSColor(srgbRed: 0.10, green: 0.08, blue: 0.17, alpha: 1)

for (i, s) in states.enumerated() {
    let y = h - headerH - rowH * CGFloat(i + 1)
    let darkIcon = TapeMeetMenuBarIcon.render(brand: brand, icon: s, isDev: false, glyphColor: .white)
    darkIcon.draw(in: NSRect(x: 16, y: y + 12, width: 20, height: 18))
    (s.label as NSString).draw(at: NSPoint(x: 48, y: y + 13),
        withAttributes: [.foregroundColor: NSColor.white, .font: NSFont.systemFont(ofSize: 12, weight: .medium)])

    let lightIcon = TapeMeetMenuBarIcon.render(brand: brand, icon: s, isDev: false, glyphColor: lightInk)
    lightIcon.draw(in: NSRect(x: colW + 16, y: y + 12, width: 20, height: 18))
    (s.label as NSString).draw(at: NSPoint(x: colW + 48, y: y + 13),
        withAttributes: [.foregroundColor: lightInk, .font: NSFont.systemFont(ofSize: 12, weight: .medium)])
}

img.unlockFocus()
let rep = NSBitmapImageRep(data: img.tiffRepresentation!)!
try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
