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
