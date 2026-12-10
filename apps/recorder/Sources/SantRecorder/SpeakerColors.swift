import AppKit
import SwiftUI

/// 2.42：说话人颜色。字幕窗和会中助手用同一套：同一个人在两边是同一种颜色，换窗口、重开 App 也不变
/// （按名字算，不用 Swift 的 hashValue——它每次启动都不一样）。「名字?」和「名字」同色；「我」固定用强调色。
/// 色板避开字幕译文用的青色和「我」用的黄色。
enum SpeakerColors {
    static let palette: [NSColor] = [
        NSColor(srgbRed: 0.98, green: 0.55, blue: 0.24, alpha: 1),   // 橙
        NSColor(srgbRed: 0.36, green: 0.78, blue: 0.42, alpha: 1),   // 绿
        NSColor(srgbRed: 0.70, green: 0.52, blue: 0.98, alpha: 1),   // 紫
        NSColor(srgbRed: 0.98, green: 0.45, blue: 0.62, alpha: 1),   // 粉
        NSColor(srgbRed: 0.40, green: 0.62, blue: 1.00, alpha: 1),   // 蓝
        NSColor(srgbRed: 0.85, green: 0.66, blue: 0.40, alpha: 1),   // 驼
        NSColor(srgbRed: 0.96, green: 0.36, blue: 0.36, alpha: 1),   // 红
        NSColor(srgbRed: 0.62, green: 0.80, blue: 0.30, alpha: 1),   // 黄绿
    ]

    /// 名字 → 色板序号（去掉末尾的「?」，大小写不论；FNV-1a，跨启动稳定）。
    static func index(_ who: String) -> Int {
        var s = who.trimmingCharacters(in: .whitespaces)
        while s.hasSuffix("?") || s.hasSuffix("？") { s.removeLast() }
        var h: UInt32 = 2_166_136_261
        for b in s.lowercased().utf8 { h = (h ^ UInt32(b)) &* 16_777_619 }
        return Int(h % UInt32(palette.count))
    }

    static func ns(_ who: String) -> NSColor { palette[index(who)] }
    static func color(_ who: String) -> Color { Color(nsColor: ns(who)) }
}
