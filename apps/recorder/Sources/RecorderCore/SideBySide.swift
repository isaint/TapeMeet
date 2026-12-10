import CoreGraphics
import Foundation

/// 2.31：会议窗口和会中助手「一屏两栏」。
///
/// 开录后把会议软件的窗口放左边、会中助手贴在它右边，两个加起来铺满会议窗口所在的那块屏幕。
/// 规则（这里只算位置，不碰窗口，方便测试；坐标一律是屏幕左上角为原点，和 CGWindow / 辅助功能一致）：
/// 1. 2.35：会议窗口占 2/3、助手占 1/3（设置里可改成 2/5、1/2），夹在 500–1100 之间；屏幕太窄（< 1280）就不排，只把助手贴边。
/// 2. 有辅助功能权限：会议窗口改成左栏，助手占右栏。没有权限：不动会议窗口，助手贴在它右边；右边放不下就贴屏幕右边。
/// 3. 会议窗口是全屏的不动它（全屏窗口改不了大小），助手照常浮在上面。
/// 4. 之后用户拖动/缩放会议窗口，助手跟着贴过去；用户自己拖了助手，就不再跟（不跟人抢窗口）。
public enum SideBySide {
    public struct Plan: Equatable, Sendable {
        /// 会议窗口要改成的位置；nil = 不动它。
        public var meeting: CGRect?
        public var panel: CGRect
    }

    public static let minPanel: CGFloat = 500, maxPanel: CGFloat = 1100, minScreen: CGFloat = 1280, gap: CGFloat = 0
    /// 助手占屏幕宽度的比例（缺省 1/3：会议 2/3 + 助手 1/3）。
    public static let defaultShare: Double = 1.0 / 3
    public static let shares: [(label: String, value: Double)] = [("会议 2/3 · 助手 1/3", 1.0 / 3), ("会议 3/5 · 助手 2/5", 0.4), ("各占一半", 0.5)]

    public static func panelWidth(screen: CGRect, share: Double = defaultShare) -> CGFloat {
        min(maxPanel, max(minPanel, (screen.width * CGFloat(share)).rounded()))
    }

    /// screen：会议窗口所在屏幕的可用区域（去掉菜单栏和 Dock）。
    public static func plan(meeting m: CGRect, screen s: CGRect, canMoveMeeting: Bool, fullScreen: Bool = false,
                            share: Double = defaultShare) -> Plan {
        let w = panelWidth(screen: s, share: share)
        if canMoveMeeting, !fullScreen, s.width >= minScreen {
            let left = CGRect(x: s.minX, y: s.minY, width: s.width - w - gap, height: s.height)
            return Plan(meeting: left, panel: CGRect(x: left.maxX + gap, y: s.minY, width: w, height: s.height))
        }
        return Plan(meeting: nil, panel: follow(meeting: fullScreen ? s : m, screen: s, width: w))
    }

    /// 只挪助手：贴在会议窗口右边，和它一样高；右边放不下就贴屏幕右边。
    public static func follow(meeting m: CGRect, screen s: CGRect, width w: CGFloat) -> CGRect {
        let h = max(360, min(m.height, s.height))
        let y = min(max(m.minY, s.minY), s.maxY - h)
        let x = m.maxX + gap + w <= s.maxX ? m.maxX + gap : s.maxX - w
        return CGRect(x: x, y: y, width: w, height: h)
    }

    /// 2.36：两栏当一个窗口：会议窗口改了宽（左边还贴着屏幕边），助手补满右边剩下的；剩下太窄（< 360）返回 nil（改成贴边跟随）。
    public static func fill(meeting m: CGRect, screen s: CGRect) -> CGRect? {
        guard abs(m.minX - s.minX) <= 12 else { return nil }
        let w = s.maxX - m.maxX - gap
        guard w >= 360 else { return nil }
        return CGRect(x: m.maxX + gap, y: s.minY, width: w, height: s.height)
    }

    /// 2.36：用户拖了助手的左边（中间那条分隔线）：右边还贴着屏幕边 → 会议窗口跟着改宽（返回新位置），否则 nil（算拖开了）。
    public static func divider(panel p: CGRect, screen s: CGRect) -> CGRect? {
        guard abs(p.maxX - s.maxX) <= 12, p.minX - s.minX >= 480 else { return nil }
        return CGRect(x: s.minX, y: s.minY, width: p.minX - gap - s.minX, height: s.height)
    }

    /// 2.36：拖完分隔线记住比例（夹在 0.25–0.6）。
    public static func share(panelWidth w: CGFloat, screen s: CGRect) -> Double {
        min(0.6, max(0.25, Double(w / max(1, s.width))))
    }

    /// 会议窗口自己动了没有（几个像素的抖动不算）。
    public static func moved(_ a: CGRect, _ b: CGRect, tolerance: CGFloat = 4) -> Bool {
        abs(a.minX - b.minX) > tolerance || abs(a.minY - b.minY) > tolerance
            || abs(a.width - b.width) > tolerance || abs(a.height - b.height) > tolerance
    }

    /// 屏幕左上角原点 ↔ AppKit 左下角原点（主屏高度为基准）。
    public static func flip(_ r: CGRect, primaryHeight: CGFloat) -> CGRect {
        CGRect(x: r.minX, y: primaryHeight - r.maxY, width: r.width, height: r.height)
    }
}
