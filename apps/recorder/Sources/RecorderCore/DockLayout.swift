import CoreGraphics
import Foundation

/// 2.51：「我自己摆」——会议窗口和会中助手怎么分屏由人定，AIME 只记住、下次照着摆。
///
/// 以前（2.36 会议模式）开录就把会议窗口排到左边 2/3、助手贴右边 1/3，人一拖助手就「退出会议模式」，
/// 不拖又会被拉回去；会议窗口在别的桌面时助手还每 0.5 秒被叫一次，切桌面时跟着人跑。现在缺省：
/// - 开会自动打开会中助手，放在会议窗口所在的那块屏幕上：上次在这块屏幕上摆在哪就放哪；第一次贴在会议窗口右边（不动会议窗口）。
/// - 之后人怎么拖、怎么改大小都行，AIME 不抢；人摆好的位置（助手 + 会议窗口）按屏幕记住，下次开会照着摆。
/// - 会议窗口在哪个桌面，助手就在哪个桌面：只在「切到会议那个桌面」那一下叫一次，不来回拉。
///
/// 这里只算位置、读写记录（坐标一律是屏幕左上角原点，和 CGWindow / 辅助功能一致），不碰窗口，方便测试。
public enum DockLayout {
    public struct Saved: Equatable, Sendable {
        public var panel: CGRect
        /// 会议窗口当时的位置（全屏 / 没看到会议窗口时 nil：下次不动会议窗口）。
        public var meeting: CGRect?
        public init(panel: CGRect, meeting: CGRect?) { self.panel = panel; self.meeting = meeting }
    }

    public static let defaultsKey = "dockLayouts"

    /// 按屏幕记：同一块屏幕（分辨率 + 在桌面里的位置）用同一份；外接显示器 / 笔记本屏各记各的。
    public static func key(screen frame: CGRect) -> String {
        "\(Int(frame.minX)),\(Int(frame.minY)) \(Int(frame.width))x\(Int(frame.height))"
    }

    /// 开会时助手放哪：记过的就照着放（挪回屏幕里、不比最小尺寸小）；没记过贴在会议窗口右边（放不下贴屏幕右边）。
    public static func panel(saved: CGRect?, meeting m: CGRect, screen s: CGRect, share: Double = SideBySide.defaultShare) -> CGRect {
        if let r = saved, r.width >= 200, r.height >= 200 { return clamp(r, into: s) }
        return SideBySide.follow(meeting: m, screen: s, width: SideBySide.panelWidth(screen: s, share: share))
    }

    /// 记过的会议窗口位置：还在这块屏幕里才用（挪回屏幕里）。
    public static func meeting(saved: CGRect?, screen s: CGRect) -> CGRect? {
        guard let r = saved, r.width >= 300, r.height >= 200, r.intersects(s) else { return nil }
        return clamp(r, into: s)
    }

    /// 放进可用区域里：比屏幕大就缩，出界就挪回来。
    public static func clamp(_ r: CGRect, into s: CGRect) -> CGRect {
        let w = min(r.width, s.width), h = min(r.height, s.height)
        let x = min(max(r.minX, s.minX), s.maxX - w), y = min(max(r.minY, s.minY), s.maxY - h)
        return CGRect(x: x, y: y, width: w, height: h)
    }

    // MARK: 读写（UserDefaults：屏幕 key → [助手 x,y,w,h, 会议 x,y,w,h]）

    public static func load(_ d: UserDefaults = .standard) -> [String: Saved] {
        var out: [String: Saved] = [:]
        for (k, v) in d.dictionary(forKey: defaultsKey) ?? [:] {
            guard let a = v as? [Double], a.count >= 4 else { continue }
            let p = CGRect(x: a[0], y: a[1], width: a[2], height: a[3])
            let m = a.count >= 8 ? CGRect(x: a[4], y: a[5], width: a[6], height: a[7]) : nil
            out[k] = Saved(panel: p, meeting: m)
        }
        return out
    }

    public static func save(_ s: Saved, for key: String, _ d: UserDefaults = .standard) {
        var all = d.dictionary(forKey: defaultsKey) ?? [:]
        var a = [s.panel.minX, s.panel.minY, s.panel.width, s.panel.height].map(Double.init)
        if let m = s.meeting { a += [m.minX, m.minY, m.width, m.height].map(Double.init) }
        all[key] = a
        d.set(all, forKey: defaultsKey)
    }

    /// 只改助手的位置（人拖了助手），会议窗口那一半保留。
    public static func update(panel: CGRect, for key: String, _ d: UserDefaults = .standard) {
        let old = load(d)[key]
        save(Saved(panel: panel, meeting: old?.meeting), for: key, d)
    }

    /// 没有会议窗口可贴时（现场录音、会议窗口还没出来）助手放哪：记过就照着放，没记过放在屏幕右上（不挡左边）。
    public static func standalone(saved: CGRect?, screen s: CGRect, size: CGSize = CGSize(width: 860, height: 600)) -> CGRect {
        if let r = saved, r.width >= 200, r.height >= 200 { return clamp(r, into: s) }
        return clamp(CGRect(x: s.maxX - size.width - 20, y: s.minY + 20, width: size.width, height: size.height), into: s)
    }

    public static func forget(_ d: UserDefaults = .standard) { d.removeObject(forKey: defaultsKey) }
}

/// 2.51：会议在别的桌面（Space）时，浮窗只在「人切到会议那个桌面」那一下跟过去一次，不来回拉。
///
/// 2.42 的做法是每 0.5 秒看一次「会议窗口在眼前、浮窗不在这个桌面」就把浮窗叫过来；Teams 会议窗口和主窗口
/// 在两个桌面、切桌面时屏幕上的窗口一会儿有一会儿没有，结果助手一场会被拉了 100 多次，切到哪个桌面都在。
public struct SpaceFollow: Sendable {
    private var lastOnScreen = false
    private var lastMove: Date?
    private var recent: [Date] = []
    /// 两次跟随至少隔这么久；一分钟内跟了这么多次就先停（多半是两个窗口在抢），等一分钟。
    public var cooldown: TimeInterval = 4
    public var burst = 4

    public init() {}

    /// onScreen：会议窗口现在在不在眼前的桌面上。返回 true = 这一下该把浮窗叫过来。
    public mutating func shouldFollow(onScreen: Bool, now: Date = Date()) -> Bool {
        defer { lastOnScreen = onScreen }
        guard onScreen, !lastOnScreen else { return false }          // 只在「刚切过来」那一下
        if let t = lastMove, now.timeIntervalSince(t) < cooldown { return false }
        recent = recent.filter { now.timeIntervalSince($0) < 60 }
        guard recent.count < burst else { return false }
        recent.append(now)
        lastMove = now
        return true
    }
}
