import AppKit
import SwiftUI

/// TapeMeet 统一视觉皮肤 Token 层（单文件真源，与 Windows `BrandTheme.cs` 与设计规范对齐）。
///
/// 主品牌体系：**Royal Violet 皇家紫 (`#5B3DB8` / `#7C5CFF` / `#A78BFA`) + Teal 青绿 (`#14B8A6` / `#2DD4BF`)**。
/// `MenuHeaderView`、`CaptionOverlay`、`OverviewView`、`CompanionPanel`、`SettingsWindow`
/// 统一引用本文件中的语义 Token，不散落硬编码色值。
enum BrandTheme {
    // MARK: - 颜色构造工具

    static func rgb(_ v: Int, _ a: CGFloat = 1) -> NSColor {
        NSColor(
            srgbRed: CGFloat((v >> 16) & 0xFF) / 255,
            green: CGFloat((v >> 8) & 0xFF) / 255,
            blue: CGFloat(v & 0xFF) / 255,
            alpha: a
        )
    }

    static func adaptive(_ light: NSColor, _ dark: NSColor) -> Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua ? dark : light
        })
    }

    // MARK: - 核心品牌色板（TapeMeet Royal Violet）

    /// 主品牌色：皇家紫 `#5B3DB8`（同步 Windows & Android）。
    static let primary = Color(red: 0.357, green: 0.239, blue: 0.722)
    /// 深底色：深紫夜 `#1E1145`。
    static let deep = Color(red: 0.118, green: 0.067, blue: 0.271)
    /// 自适应青绿强调色：浅色 `#14B8A6`（保证浅底对比度），深色 `#2DD4BF`。
    static let secondary = adaptive(rgb(0x14B8A6), rgb(0x2DD4BF))
    /// 自适应主强调色：浅色 `#5B3DB8`，深色 `#A78BFA`（保障 WCAG AA 对比度）。
    static let adaptiveAccent = adaptive(rgb(0x5B3DB8), rgb(0xA78BFA))
    /// 选中态 / 柔底填充色：浅色 `#EEE9FC`，深色 `#7C5CFF` @ 20%。
    static let adaptiveSoftFill = adaptive(rgb(0xEEE9FC), rgb(0x7C5CFF, 0.20))
    /// 选中态柔边线色。
    static let adaptiveSoftBorder = adaptive(rgb(0x5B3DB8, 0.24), rgb(0xA78BFA, 0.32))
    /// 品牌斜向渐变。
    static let gradient = LinearGradient(
        colors: [primary, deep],
        startPoint: .topLeading,
        endPoint: .bottomTrailing
    )

    /// 定位应用资源文件：优先读取 `.app` Bundle；开发裸跑（`.build/debug/SantRecorder`）时向上查找 `Resources/` 目录。
    static func resourceURL(name: String, ext: String) -> URL? {
        if let u = Bundle.main.url(forResource: name, withExtension: ext) { return u }
        let fm = FileManager.default
        if let exec = Bundle.main.executableURL?.resolvingSymlinksInPath() {
            var dir = exec.deletingLastPathComponent()
            for _ in 0 ..< 6 {
                let candidate = dir.appendingPathComponent("Resources/\(name).\(ext)")
                if fm.fileExists(atPath: candidate.path) { return candidate }
                let parent = dir.deletingLastPathComponent()
                if parent.path == dir.path { break }
                dir = parent
            }
        }
        return nil
    }

    // MARK: - 身份与快捷键标识

    enum Identity {
        /// 全局热键 Carbon 签名（'TPMT'）。
        static let hotKeySignature: OSType = 0x5450_4D54
        /// 非 Dev 构建在关于页显示的发行版徽章。
        static let editionBadge = "Public Release"
    }

    // MARK: - 菜单栏状态卡（MenuHeaderView）

    enum MenuHeader {
        static let devBadgeNS = rgb(0x5B3DB8)
        static let levelBarStartNS = rgb(0x2DD4BF)
        static let levelBarEndNS = rgb(0x7C5CFF)
        static let levelBarClipNS = rgb(0xF59E0B)
    }

    // MARK: - 悬浮字幕条与设置页预览（CaptionOverlay / CaptionsTab）

    enum Caption {
        static func glassNS(alpha: CGFloat) -> NSColor { rgb(0x130D26, alpha) }
        static func rimNS(alpha: CGFloat) -> NSColor { rgb(0xA78BFA, alpha) }
        static let previewDotNS = rgb(0xA78BFA)
        static let recordingDotNS = rgb(0xEF4444)
        static let headerTextNS = rgb(0xE9E3FE, 0.82)
        static let hintTextNS = rgb(0xE9E3FE, 0.85)
        static let rimHoverAlpha: CGFloat = 0.52
        static let rimIdleAlpha: CGFloat = 0.22
        static let rimActiveAlpha: CGFloat = 0.28

        static func previewGlassColor(alpha: Double) -> Color {
            Color(red: 0.075, green: 0.051, blue: 0.149).opacity(alpha)
        }
        static let previewRimColor = Color(red: 0.655, green: 0.545, blue: 0.980)
        static let previewHeaderColor = Color(red: 0.914, green: 0.890, blue: 0.996).opacity(0.82)
    }

    // MARK: - 思维导图（CompanionPanel.MindStyle）

    enum Mind {
        static let rootFill = adaptive(rgb(0x5B3DB8), rgb(0x7C5CFF))
        static let topicFill = adaptive(rgb(0xEEE9FC), rgb(0x5B3DB8, 0.24))
        static let topicStroke = adaptive(rgb(0xC7BDDF), rgb(0xA78BFA, 0.45))
        static let topicText = adaptive(rgb(0x19142B), rgb(0xEFEBF9))
        static let leafText = adaptive(rgb(0x19142B), rgb(0xDDD8EB))
        static let line = adaptive(rgb(0xB4A4E3), rgb(0x6D5E99))
        static let paper = adaptive(rgb(0xFFFFFF), rgb(0x1B1826))
    }

    // MARK: - 会中白板（CompanionPanel.BoardStyle）

    enum Board {
        /// 话题色（TapeMeet 皇家紫领衔的和谐画板色）：(浅色底, 深色字 / 圆点, 暗色底)
        static let topics: [(bg: Int, accent: Int, darkBg: Int)] = [
            (0xEEE9FC, 0x5B3DB8, 0x2F2258), (0xD9F5EE, 0x0B7A61, 0x173F37), (0xFEEAD2, 0xB35A00, 0x4A3220),
            (0xE1EAFF, 0x245BDB, 0x22315A), (0xFBE1EC, 0xB3215D, 0x4A2233), (0xFFF5C2, 0x8F6A00, 0x473F1C),
        ]
        static let headerFill = adaptive(rgb(0x5B3DB8), rgb(0x432B8C))
        static let openFill = adaptive(rgb(0xFEEAD2), rgb(0x4A3220))
        static let todoFill = adaptive(rgb(0xEEE9FC), rgb(0x2F2258))
        static let openAccent = adaptive(rgb(0xB35A00), rgb(0xF2A65A))
        static let todoAccent = adaptive(rgb(0x5B3DB8), rgb(0xA78BFA))
    }

    // MARK: - 会后纪要与速览（CompanionPanel.Recap / OverviewView）

    enum Recap {
        static let blue = adaptive(rgb(0x5B3DB8), rgb(0xA78BFA))
        static let green = adaptive(rgb(0x10B981), rgb(0x34D399))
        static let orange = adaptive(rgb(0xD97706), rgb(0xF5A04B))
        static let violet = adaptive(rgb(0x7C5CFF), rgb(0xA98BF8))
        static let blueBg = adaptive(rgb(0xEEE9FC), rgb(0x7C5CFF, 0.20))
        static let greenBg = adaptive(rgb(0xE6F9F1), rgb(0x10B981, 0.16))
        static let orangeBg = adaptive(rgb(0xFEF3C7), rgb(0xD97706, 0.16))
        static let violetBg = adaptive(rgb(0xEFE6FE), rgb(0x7C5CFF, 0.20))
    }

    enum Overview {
        static let tints: [(ink: Int, bg: Int, line: Int, icon: String)] = [
            (0x5B3DB8, 0xEEE9FC, 0xC7BDDF, "lightbulb.fill"),
            (0xD18B00, 0xFFF9E6, 0xF5DFA0, "chart.bar.fill"),
            (0x0D9488, 0xE6FAF7, 0xA8E6DD, "person.2.fill"),
            (0x7C5CFF, 0xF4F0FF, 0xD4C5FC, "flag.fill"),
            (0xE0592A, 0xFFF3EE, 0xF8CDBD, "bolt.fill"),
            (0x2563EB, 0xEFF6FF, 0xBFDBFE, "bubble.left.and.bubble.right.fill"),
        ]
    }
}

/// 兼容别名：保留 `BrandPalette` 名称，所有现有调用点自动走统一 `BrandTheme`。
typealias BrandPalette = BrandTheme
