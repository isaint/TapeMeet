import Foundation

/// 2.51：「闲聊不录」——录音中暂停录入的几段（秒，从开录算）。
///
/// 暂停时两路声音都写静音（时间轴照走，录完的时间戳和会议对得上），实时字幕、会中助手都听不到；
/// 停止时把这几段记进 meta（`paused_spans`），纪要里知道「这里有一段没录」。
public struct PauseSpans: Sendable, Equatable {
    public struct Span: Sendable, Equatable {
        public var start: Double
        public var end: Double
    }

    public private(set) var spans: [Span] = []
    /// 正在暂停：从哪一秒开始的。
    public private(set) var openSince: Double?

    public init() {}

    public var paused: Bool { openSince != nil }

    /// 切换暂停 / 继续，返回切换后是不是在暂停。
    @discardableResult
    public mutating func toggle(at t: Double) -> Bool {
        if let s = openSince {
            if t > s { spans.append(Span(start: s, end: t)) }
            openSince = nil
            return false
        }
        openSince = max(0, t)
        return true
    }

    /// 停止录音时收尾（还在暂停就算到停止那一刻）。
    public mutating func close(at t: Double) {
        if paused { toggle(at: t) }
    }

    public func total(now t: Double? = nil) -> Double {
        let done = spans.reduce(0) { $0 + ($1.end - $1.start) }
        guard let s = openSince, let t else { return done }
        return done + max(0, t - s)
    }

    /// 写进 meta：[[开始, 结束], …]（秒，取整到 0.1）。
    public var json: [[Double]] {
        spans.map { [($0.start * 10).rounded() / 10, ($0.end * 10).rounded() / 10] }
    }
}
