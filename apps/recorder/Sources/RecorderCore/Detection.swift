import AppKit
import Foundation

/// 公开给菜单栏程序的会议检测（内部仍用原 AIMeetings 的窗口标题 + 电源断言两种检测）。
public struct Meeting: Equatable {
    public let appName: String
    public let title: String
    public let pid: pid_t
    public let bundleURL: URL?
}

public final class MeetingWatcher {
    private let detector: any MeetingDetecting
    private var current: DetectedMeeting?
    /// 用户手动停掉的那场会议：会议还在就不再自动开录，会议结束后自动恢复（2.8；以前手动停止 8 秒后又会自动录上）。
    private var dismissed: DetectedMeeting?

    /// - Parameter apps: 要自动检测的会议 App（AppMeetingPattern.appName），缺省 Teams / 腾讯会议 / 飞书 / Zoom / Webex / 钉钉。
    ///   微信默认不自动录（通话太频繁），可在设置里打开。
    public init(apps: [String] = MeetingWatcher.defaultApps) {
        let patterns = AppMeetingPattern.all.filter { apps.contains($0.appName) }
        detector = CompositeDetector([
            PowerAssertionDetector(patterns: PowerAssertionDetector.patterns(watching: apps)),
            MeetingDetector(patterns: patterns),
        ])
    }

    init(detector: any MeetingDetecting) { self.detector = detector }

    public static let defaultApps = ["Microsoft Teams", "TencentMeeting", "Feishu", "Zoom", "Webex", "DingTalk"]
    public static let allApps = AppMeetingPattern.all.map(\.appName).filter { $0 != "MeetingSimulator" && $0 != "Obsidian" }

    /// 一次轮询：返回新开始的会议（连续两次命中才算）。
    public func poll() -> Meeting? {
        guard current == nil else { return nil }
        if let d = dismissed {
            if detector.isMeetingActive(d) { return nil }
            dismissed = nil
        }
        guard let m = detector.checkOnce() else { return nil }
        current = m
        return Meeting(appName: m.pattern.appName, title: m.windowTitle, pid: m.windowPID,
                       bundleURL: NSRunningApplication(processIdentifier: m.windowPID)?.bundleURL)
    }

    /// 当前会议是否还在。
    public func stillActive() -> Bool {
        guard let m = current else { return false }
        return detector.isMeetingActive(m)
    }

    public func ended() {
        detector.reset(appName: current?.pattern.appName)
        current = nil
    }

    /// 手动停止自动录的会议：这场会议结束前不再自动录。
    public func dismiss() {
        dismissed = current
        detector.reset(appName: current?.pattern.appName)
        current = nil
    }

    /// 被跳过的会议软件名（菜单里显示「本场不自动录」）；nil = 没有。
    public var skippedApp: String? { dismissed?.pattern.appName }

    /// 2.45：一键录音（⌃⌥R）用：现在就看有没有会议窗口，不等下一轮轮询的两次确认。
    /// 被跳过的那场还在就取消跳过交回去；都没有返回 nil（调用方改录现场）。
    public func detectNow() -> Meeting? {
        if let m = undoDismiss() { return m }
        if let c = current { return Self.meeting(c) }
        for _ in 0..<3 {
            if let m = detector.checkOnce() { current = m; return Self.meeting(m) }
        }
        return nil
    }

    private static func meeting(_ d: DetectedMeeting) -> Meeting {
        Meeting(appName: d.pattern.appName, title: d.windowTitle, pid: d.windowPID,
                bundleURL: NSRunningApplication(processIdentifier: d.windowPID)?.bundleURL)
    }

    /// 用户在菜单里点「现在录这场」：取消跳过，并把这场会议直接交回去开录（不用再等检测确认）。
    public func undoDismiss() -> Meeting? {
        guard let d = dismissed else { return nil }
        dismissed = nil
        guard detector.isMeetingActive(d) else { return nil }
        current = d
        return Meeting(appName: d.pattern.appName, title: d.windowTitle, pid: d.windowPID,
                       bundleURL: NSRunningApplication(processIdentifier: d.windowPID)?.bundleURL)
    }
}

/// 同 AIMeetings 的 CompositeMeetingDetector：任一子检测命中即算。
final class CompositeDetector: MeetingDetecting {
    private let children: [any MeetingDetecting]
    init(_ children: [any MeetingDetecting]) { self.children = children }
    func checkOnce() -> DetectedMeeting? {
        for c in children { if let m = c.checkOnce() { return m } }
        return nil
    }
    func isMeetingActive(_ meeting: DetectedMeeting) -> Bool { children.contains { $0.isMeetingActive(meeting) } }
    func reset(appName: String?) { children.forEach { $0.reset(appName: appName) } }
}

/// 正在运行的桌面 App 候选（纯数据，便于单测排序与智能选目标）。
public struct RunningAppCandidate: Equatable, Sendable {
    public let pid: pid_t
    public let name: String
    public let bundleID: String
    public let bundleURL: URL?

    public init(pid: pid_t, name: String, bundleID: String, bundleURL: URL? = nil) {
        self.pid = pid
        self.name = name
        self.bundleID = bundleID
        self.bundleURL = bundleURL
    }
}

/// 会议目标 App 智能排序与兜底识别：
/// 1) 菜单栏「录某个 App 的声音」中把活跃/运行中的会议软件（Zoom / Teams / 飞书 / 腾讯会议 / Webex / 钉钉）置顶；
/// 2) 一键录音（⌃⌥R）在录屏权限未授导致窗口标题不可见时，仍能根据日历会议标题与运行中的会议 App 优先锁住会议双轨，
///    避免退化为仅麦克风或误选 Mail / Finder 等无声前台应用。
public enum MeetingAppRanking {
    private static let meetingBundlePrefixes: [String] = [
        "us.zoom.xos",
        "com.microsoft.teams",
        "com.tencent.meeting",
        "com.electron.lark",
        "com.bytedance.feishu",
        "com.larksuite.larkapp",
        "cisco-systems.spark",
        "com.cisco.webex",
        "com.alibaba.dingtalkmac",
        "com.apple.facetime",
    ]

    private static let meetingNameKeywords: [String] = [
        "zoom", "teams", "tencentmeeting", "腾讯会议", "feishu", "飞书", "lark", "webex", "dingtalk", "钉钉", "facetime",
    ]

    private static let silentBundleIDs: Set<String> = [
        "com.apple.mail",
        "com.apple.finder",
        "com.apple.notes",
        "com.apple.ical",
        "com.apple.preview",
        "com.apple.textedit",
        "com.apple.systempreferences",
        "com.apple.addressbook",
        "com.apple.reminders",
        "com.microsoft.outlook",
    ]

    public static func isKnownMeetingApp(_ app: RunningAppCandidate) -> Bool {
        let bid = app.bundleID.lowercased()
        if meetingBundlePrefixes.contains(where: { bid.hasPrefix($0) }) { return true }
        let lowName = app.name.lowercased()
        return meetingNameKeywords.contains { lowName.contains($0) }
    }

    public static func isLikelySilentApp(_ app: RunningAppCandidate) -> Bool {
        silentBundleIDs.contains(app.bundleID.lowercased())
    }

    /// 菜单列表排序：检测到的活跃会议 > 已知会议软件 > 普通应用 > 典型无声应用（Mail/Finder/备忘录等）。
    public static func sortForPicker(_ apps: [RunningAppCandidate], activeMeetingPID: pid_t? = nil) -> [RunningAppCandidate] {
        func tier(_ app: RunningAppCandidate) -> Int {
            if let pid = activeMeetingPID, app.pid == pid { return 0 }
            if isKnownMeetingApp(app) { return 1 }
            if isLikelySilentApp(app) { return 3 }
            return 2
        }
        return apps.sorted { a, b in
            let ta = tier(a), tb = tier(b)
            if ta != tb { return ta < tb }
            return a.name.localizedStandardCompare(b.name) == .orderedAscending
        }
    }

    /// 当窗口检测未能直接命中（如未授录屏权限导致窗口标题不可见）时，按「日历标题线索 → 运行中的会议软件」推断目标 App。
    public static func preferredMeetingApp(
        from apps: [RunningAppCandidate],
        detected: Meeting? = nil,
        calendarTitle: String? = nil
    ) -> RunningAppCandidate? {
        if let d = detected, let hit = apps.first(where: { $0.pid == d.pid }) {
            return hit
        }
        let meetingApps = apps.filter(isKnownMeetingApp)
        guard !meetingApps.isEmpty else { return nil }
        if let cal = calendarTitle?.lowercased(), !cal.isEmpty {
            let platformHints: [(keywords: [String], appMatch: [String])] = [
                (["zoom"], ["zoom"]),
                (["teams", "microsoft teams"], ["teams"]),
                (["腾讯会议", "wemeet", "tencent"], ["tencent", "腾讯会议"]),
                (["飞书", "feishu", "lark"], ["feishu", "lark", "飞书"]),
                (["webex"], ["webex"]),
                (["钉钉", "dingtalk"], ["dingtalk", "钉钉"]),
            ]
            for hint in platformHints where hint.keywords.contains(where: { cal.contains($0) }) {
                if let matched = meetingApps.first(where: { app in
                    let combined = "\(app.name) \(app.bundleID)".lowercased()
                    return hint.appMatch.contains { combined.contains($0) }
                }) {
                    return matched
                }
            }
        }
        // 若只有一个会议软件在运行，直接选它；多个时优先 Zoom / Teams / 腾讯会议 / 飞书
        if meetingApps.count == 1 { return meetingApps[0] }
        let priorityOrder = ["zoom", "teams", "tencent", "feishu", "lark", "webex", "dingtalk"]
        for key in priorityOrder {
            if let hit = meetingApps.first(where: { "\($0.name) \($0.bundleID)".lowercased().contains(key) }) {
                return hit
            }
        }
        return meetingApps.first
    }
}
