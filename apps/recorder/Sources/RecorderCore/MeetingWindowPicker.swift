import Foundation

/// 2.20：录音时自动找到会议软件里正在开会的那个窗口来看共享屏幕（不用每场会点系统选择窗）。
///
/// 只认正在录的那个 App（按进程号、Bundle ID 或窗口所有者名）；它的窗口里：
/// 1. 标题像会议窗口的（Teams「… | Microsoft Teams」、Zoom「Zoom Meeting」…）优先；
/// 2. 日历、聊天这类空闲页签的标题排到最后；
/// 3. 同一档里在屏幕上的、面积大的优先（共享内容一般在最大的那个窗口里）。
/// 太小的窗口（悬浮小窗、通知、工具条）不要。截屏部分在 ScreenWatch，这里不碰屏幕，方便测试。
public enum MeetingWindowPicker {
    public struct Candidate: Sendable, Equatable {
        public let id: UInt32
        public let pid: Int32
        public let bundleID: String
        public let owner: String
        public let title: String
        public let width: Double
        public let height: Double
        public let onScreen: Bool
        public let layer: Int

        public init(id: UInt32, pid: Int32, bundleID: String, owner: String, title: String,
                    width: Double, height: Double, onScreen: Bool, layer: Int = 0) {
            self.id = id; self.pid = pid; self.bundleID = bundleID; self.owner = owner; self.title = title
            self.width = width; self.height = height; self.onScreen = onScreen; self.layer = layer
        }
    }

    /// 要找哪个 App 的窗口。appName 用来查会议标题规则（和自动检测同一张表）。
    public struct Target: Sendable, Equatable {
        public let appName: String
        public let pid: Int32
        public let bundleID: String

        public init(appName: String, pid: Int32 = 0, bundleID: String = "") {
            self.appName = appName; self.pid = pid; self.bundleID = bundleID
        }
    }

    /// 选出最像会议窗口的那个；一个都不像（App 没开窗口、窗口都太小）返回 nil。
    public static func pick(_ windows: [Candidate], for target: Target) -> Candidate? {
        let pattern = pattern(for: target)
        let matcher = pattern.map(MeetingTitleMatcher.init(pattern:))
        let minW = Double(pattern?.minWindowWidth ?? 200), minH = Double(pattern?.minWindowHeight ?? 200)
        let mine = windows.filter { w in
            w.layer == 0 && w.width >= minW && w.height >= minH && belongs(w, to: target, pattern: pattern)
        }
        return mine.max { score($0, matcher) < score($1, matcher) }
    }

    /// 2.42：这个窗口标题像正在开的会（不是空闲页签）。
    public static func isMeetingWindow(_ w: Candidate, for target: Target) -> Bool {
        guard let p = pattern(for: target) else { return false }
        let t = w.title.trimmingCharacters(in: .whitespaces)
        let m = MeetingTitleMatcher(pattern: p)
        return !t.isEmpty && !m.isIdleTitle(t) && m.isMeetingTitle(t)
    }

    /// 档位（共享屏幕专窗 > 会议标题 > 普通 > 空闲页签）× 在不在屏幕上 × 面积。
    static func score(_ w: Candidate, _ m: MeetingTitleMatcher?) -> Double {
        let t = w.title.trimmingCharacters(in: .whitespaces)
        var tier = 1.0
        if isScreenShareTitle(t) {
            tier = 3
        } else if let m {
            if !t.isEmpty, m.isIdleTitle(t) { tier = 0 }
            else if !t.isEmpty, m.isMeetingTitle(t) { tier = 2 }
        }
        let area = min(w.width * w.height, 99_000_000) / 100_000_000      // < 1
        return tier * 10 + (w.onScreen ? 5 : 0) + area
    }

    /// 识别会议软件独立弹出的共享屏幕/演示窗口（优先级高于普通会议主窗）。
    static func isScreenShareTitle(_ title: String) -> Bool {
        guard !title.isEmpty else { return false }
        let low = title.lowercased()
        let hints = ["screen sharing", "screen share", "sharing screen", "content sharing",
                     "共享屏幕", "屏幕共享", "正在共享", "共享内容", "投屏", "演示"]
        return hints.contains { low.contains($0) }
    }

    static func belongs(_ w: Candidate, to t: Target, pattern: AppMeetingPattern?) -> Bool {
        if t.pid > 0, w.pid == t.pid { return true }
        if !t.bundleID.isEmpty, !w.bundleID.isEmpty,
           w.bundleID == t.bundleID || w.bundleID.hasPrefix(t.bundleID + ".") { return true }      // 辅助进程开的窗口
        if let p = pattern, p.ownerNames.contains(w.owner) { return true }
        return !t.appName.isEmpty && w.owner == t.appName
    }

    /// 会议标题规则：先按名字查，再看是不是哪个规则的窗口所有者名（手动开录时 App 名是本地化名）。
    static func pattern(for t: Target) -> AppMeetingPattern? {
        if let p = AppMeetingPattern.forAppName(t.appName) { return p }
        if let p = AppMeetingPattern.all.first(where: { $0.ownerNames.contains(t.appName) }) { return p }
        let b = t.bundleID.lowercased()
        let byBundle: [(String, String)] = [("com.microsoft.teams", "Microsoft Teams"), ("us.zoom", "Zoom"), ("com.cisco.webex", "Webex"),
                                            ("com.electron.lark", "Feishu"), ("com.bytedance", "Feishu"), ("com.larksuite.larkapp", "Feishu"),
                                            ("com.alibaba.dingtalk", "DingTalk"), ("com.tencent.xinwechat", "WeChat"), ("com.tencent.meeting", "TencentMeeting")]
        return byBundle.first { b.hasPrefix($0.0) }.flatMap { AppMeetingPattern.forAppName($0.1) }
    }

    /// 已经在看的窗口还在、还算会议窗口时不换（避免两个差不多的窗口来回跳）；
    /// 它不见了，或者出现了明显更像会议的窗口（高一档），才换。
    public static func shouldSwitch(from current: Candidate?, to best: Candidate?, all: [Candidate], target: Target) -> Bool {
        guard let best else { return false }
        guard let current, let now = all.first(where: { $0.id == current.id }) else { return true }
        guard best.id != now.id else { return false }
        let m = pattern(for: target).map(MeetingTitleMatcher.init(pattern:))
        return floor(score(best, m) / 10) > floor(score(now, m) / 10)
    }
}
