import Foundation

/// 菜单栏图标状态（用户 2026-11-14：要能一眼看出有没有声音进来、在不在监听、录音是不是失败了）。
///
/// | 状态 | 图标 | 颜色 | 什么时候 |
/// |---|---|---|---|
/// | idle      | 麦克风（空心） | 默认（跟随菜单栏） | 没开自动录音，也没在录 |
/// | watching  | 耳朵 / 监听波形 | 蓝 | 开着「开会自动录音」，在等会议 |
/// | recording | 实心圆点 + 计时 | 红 | 在录，两路都有声音（最近 5 秒有信号） |
/// | silent    | 圆点 + 斜杠喇叭 | 橙 | 在录，但最近 20 秒两路都没声音（可能静音 / 设备不对） |
/// | micOnly   | 圆点 + 麦克风 | 黄 | 在录，只有麦克风（会议软件的声音没接上） |
/// | failed    | 感叹三角 | 红 | 最近一次录音没开始 / 保存失败 / 字幕全挂（10 分钟内显示，点开菜单看原因） |
/// | saving    | 下箭头圆 | 绿 | 刚停下，正在混音 / 压缩 FLAC（几秒） |
public enum RecorderIcon: String, Sendable, CaseIterable {
    case idle, watching, recording, silent, micOnly, failed, saving

    public var symbol: String {
        switch self {
        case .idle: "mic"
        case .watching: "ear.badge.waveform"
        case .recording: "record.circle.fill"
        case .silent: "speaker.slash.circle.fill"
        case .micOnly: "mic.circle.fill"
        case .failed: "exclamationmark.triangle.fill"
        case .saving: "arrow.down.circle.fill"
        }
    }

    /// 颜色名（菜单栏程序里映射成 NSColor；nil = 跟随系统）。
    public var colorName: String? {
        switch self {
        case .idle: nil
        case .watching: "blue"
        case .recording, .failed: "red"
        case .silent: "orange"
        case .micOnly: "yellow"
        case .saving: "green"
        }
    }

    public var label: String {
        switch self {
        case .idle: "未在监听"
        case .watching: "监听中：开会会自动录音"
        case .recording: "正在录音（有声音）"
        case .silent: "正在录音，但最近没有声音"
        case .micOnly: "正在录音：只有麦克风，会议软件的声音没接上"
        case .failed: "录音出错"
        case .saving: "正在保存录音"
        }
    }
}

/// 根据录音状态和电平算图标。纯函数，单元测试覆盖。
public struct RecorderStatus: Sendable, Equatable {
    public var recording = false
    public var saving = false
    public var autoWatch = false
    public var appTrackExpected = false     // 录的是会议软件（不是现场只录麦克风）
    public var appConnected = false         // 会议软件声音的 tap 已接上（不是 degradedToMicOnly）
    public var lastSignal: Date?            // 最近一次任一路电平高于阈值的时间
    public var lastAppSignal: Date?         // 2.9.3：最近一次「对方」一路电平高于静音线的时间
    public var lastMicSignal: Date?
    public var recordingStarted: Date?
    public var lastError: Date?

    public init() {}

    public static let signalThresholdDBFS = -50.0
    public static let silentAfter: TimeInterval = 20
    /// 2.9.3：「对方」一路低于这个值就算数字静音（真正没声音的 tap 是 -91 dB 以下；会议里没人说话一般 -60 左右）。
    public static let appDeadDBFS = -80.0
    /// 「对方」连续这么久是数字静音、同时麦克风有声音 → 判定对方没录上。
    public static let appDeadAfter: TimeInterval = 30

    /// 对方一路接上了但一直是数字静音（麦克风有声音）。
    public func appTrackDead(now: Date = Date()) -> Bool {
        guard recording, appTrackExpected, appConnected, let started = recordingStarted else { return false }
        let ref = lastAppSignal ?? started
        guard now.timeIntervalSince(ref) > Self.appDeadAfter else { return false }
        guard let mic = lastMicSignal else { return false }
        return now.timeIntervalSince(mic) <= Self.appDeadAfter
    }
    public static let errorVisibleFor: TimeInterval = 600

    public func icon(now: Date = Date()) -> RecorderIcon {
        if saving { return .saving }
        if recording {
            if appTrackExpected && !appConnected { return .micOnly }
            if appTrackDead(now: now) { return .micOnly }
            let ref = lastSignal ?? recordingStarted ?? now
            if now.timeIntervalSince(ref) > Self.silentAfter { return .silent }
            return .recording
        }
        if let e = lastError, now.timeIntervalSince(e) < Self.errorVisibleFor { return .failed }
        return autoWatch ? .watching : .idle
    }

    /// 录音时每次刷新调用：任一路电平高于阈值就记为「有声音」。
    public mutating func observe(appDBFS: Double, micDBFS: Double, now: Date = Date()) {
        if max(appDBFS, micDBFS) > Self.signalThresholdDBFS { lastSignal = now }
        if appDBFS > Self.appDeadDBFS { lastAppSignal = now }
        if micDBFS > Self.signalThresholdDBFS { lastMicSignal = now }
    }
}
