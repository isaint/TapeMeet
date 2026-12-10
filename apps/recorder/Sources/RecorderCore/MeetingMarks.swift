import CoreAudio
import Foundation

/// 2.23：会上一键标记（重点 / 待办 / 决定 / 问题）。参考 Fathom、Otter、通义听悟的会中打点：
/// 按一下记下「录音第几秒 + 刚说完的那句」，录完写进实时字幕记录（按时间插在对应位置，末尾再列一遍）
/// 和本机 `<stem>_marks.json`，给会后纪要优先采用。
public struct MeetingMark: Sendable, Equatable {
    public enum Kind: String, Sendable, CaseIterable {
        case key = "重点", todo = "待办", decision = "决定", question = "问题"
        public var symbol: String {
            switch self { case .key: "★"; case .todo: "☐"; case .decision: "◆"; case .question: "?" }
        }
        public var json: String {
            switch self { case .key: "highlight"; case .todo: "action_item"; case .decision: "decision"; case .question: "question" }
        }
    }

    public let kind: Kind
    /// 录音开始后的秒数。
    public let at: Double
    /// 按下时刚定稿的那句字幕（可能没有）。
    public let context: String?
    /// 那句字幕自己的时间（字幕时钟，和录音时钟不一定同起点）；记录里标记插在这句后面。
    public let afterCaption: Double?

    public init(kind: Kind, at: Double, context: String?, afterCaption: Double? = nil) {
        self.kind = kind; self.at = at; self.context = context; self.afterCaption = afterCaption
    }

    public var stamp: String {
        let t = Int(at)
        return String(format: "%02d:%02d:%02d", t / 3600, t % 3600 / 60, t % 60)
    }
}

public final class MeetingMarks: @unchecked Sendable {
    private let lock = NSLock()
    private var items: [MeetingMark] = []

    public init() {}

    /// 同一类 3 秒内连按只算一次。返回 nil = 被去重了。
    @discardableResult
    public func add(_ m: MeetingMark) -> MeetingMark? {
        lock.lock(); defer { lock.unlock() }
        if let last = items.last(where: { $0.kind == m.kind }), abs(last.at - m.at) < 3 { return nil }
        items.append(m)
        return m
    }

    public var all: [MeetingMark] { lock.lock(); defer { lock.unlock() }; return items.sorted { $0.at < $1.at } }
    public var count: Int { lock.lock(); defer { lock.unlock() }; return items.count }

    public func json(stem: String) -> [String: Any] { MeetingMarks.json(stem: stem, all) }

    public static func json(stem: String, _ ms: [MeetingMark]) -> [String: Any] {
        ["schema": "aimeetings-marks/1", "recording": stem,
         "marks": ms.map { ["kind": $0.kind.json, "label": $0.kind.rawValue, "at": ($0.at * 10).rounded() / 10,
                             "stamp": $0.stamp, "context": $0.context ?? NSNull()] as [String: Any] }]
    }

    /// 字幕记录末尾的一节。
    public static func section(_ ms: [MeetingMark]) -> String {
        guard !ms.isEmpty else { return "" }
        var out = ["", "## 会上标记", ""]
        for k in MeetingMark.Kind.allCases {
            let mine = ms.filter { $0.kind == k }
            guard !mine.isEmpty else { continue }
            out.append("### \(k.rawValue)（\(mine.count)）")
            for m in mine { out.append("- `\(m.stamp)` " + (m.context.map { "「\($0)」" } ?? "（这一刻）")) }
            out.append("")
        }
        return out.joined(separator: "\n")
    }

    public static func inline(_ m: MeetingMark) -> String { "\n> [!note] \(m.kind.symbol) \(m.kind.rawValue) `\(m.stamp)`" }
}

/// 2.23：磁盘空间。录音时 app 一路是 48 kHz 立体声 float 原始数据，约 1.4 GB / 小时，加上麦克风约 1.6 GB / 小时。
public enum DiskSpace {
    public static let warnBelow: Int64 = 3 << 30        // 开录时少于 3 GB 提醒（约 2 小时）
    public static let stopBelow: Int64 = 400 << 20      // 录音中少于 400 MB 先停下保存，免得写坏

    public static func available(at url: URL) -> Int64? {
        var u = url
        while !FileManager.default.fileExists(atPath: u.path), u.pathComponents.count > 1 { u.deleteLastPathComponent() }
        let v = try? u.resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey, .volumeAvailableCapacityKey])
        if let n = v?.volumeAvailableCapacityForImportantUsage, n > 0 { return n }
        return v?.volumeAvailableCapacity.map(Int64.init)
    }

    /// 大约还能录多少分钟。
    public static func minutesLeft(_ bytes: Int64) -> Int { Int((Double(bytes) / (1.6 * Double(1 << 30)) * 60).rounded()) }

    public static func gb(_ bytes: Int64) -> String { String(format: "%.1f GB", Double(bytes) / Double(1 << 30)) }
}

/// 2.23：蓝牙耳机的麦克风一开，系统把耳机切到通话模式（HFP），声音变成 16 kHz 窄带，对方听你、录音里的你都会变差。
/// 参考 Granola 的提示：开会录音时建议用 Mac 自带麦克风。
public enum AudioInputCheck {
    public struct Input: Sendable { public let name: String; public let bluetooth: Bool }

    public static func defaultInput() -> Input? {
        var addr = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyDefaultInputDevice,
                                              mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
        var dev = AudioObjectID(kAudioObjectUnknown)
        var size = UInt32(MemoryLayout<AudioObjectID>.size)
        guard AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size, &dev) == noErr,
              dev != kAudioObjectUnknown else { return nil }
        addr.mSelector = kAudioDevicePropertyTransportType
        var transport: UInt32 = 0
        size = UInt32(MemoryLayout<UInt32>.size)
        _ = AudioObjectGetPropertyData(dev, &addr, 0, nil, &size, &transport)
        addr.mSelector = kAudioObjectPropertyName
        var name: Unmanaged<CFString>?
        size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
        let ok = AudioObjectGetPropertyData(dev, &addr, 0, nil, &size, &name) == noErr
        let n = ok ? (name?.takeRetainedValue() as String?) ?? "" : ""
        return Input(name: n, bluetooth: transport == kAudioDeviceTransportTypeBluetooth || transport == kAudioDeviceTransportTypeBluetoothLE)
    }
}
