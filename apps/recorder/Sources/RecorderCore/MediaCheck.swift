import CoreAudio
import Foundation

/// 2.29：录完判断「这像不像一场会」——外放的有声书 / 视频被麦克风录进来，不该当会议导入。
///
/// 11-18 Teams 那条和 11-20 两条现场录音都是小说旁白：会议检测没判错（Teams 真在通话 / 是手动开的），
/// 但内容不是会议。这里只记信号、给一个保守的判断，**不删、不拦录音**；导入看 meta 的 `media_check` 决定要不要出纪要。
///
/// 信号（录音时每秒采样，停止时汇总）：
/// - 别的 App 在出声（Core Audio 进程对象的 `kAudioProcessPropertyIsRunningOutput`，macOS 14+，不要权限）；
///   会议软件、远程桌面（Cloud PC 上开 Teams）、AIME 自己和系统进程不算；
/// - 「对方」那一路有声音的比例（Teams 那一路在真会议里也可能一直是静的，所以只做辅助）；
/// - 字幕里有没有来回说话（换人次数 / 每分钟换人数）。
public enum MediaCheck {
    /// 进程归类。meeting / remote 不算可疑；media / browser 算「别的 App 在出声」。
    public enum Kind: String, Sendable { case meeting, remote, browser, media, system }

    static let meetingPrefixes = ["com.microsoft.teams", "us.zoom", "com.cisco.webex", "com.webex", "com.tencent.meeting",
                                  "com.tencent.wemeet", "com.electron.lark", "com.bytedance.lark", "com.bytedance.feishu",
                                  "com.alibaba.DingTalk", "com.dingtalk", "com.tencent.xinWeChat", "com.slack",
                                  "com.hnc.Discord", "com.apple.FaceTime", "com.skype", "com.ringcentral", "com.gotomeeting"]
    static let remotePrefixes = ["com.microsoft.rdc", "com.microsoft.WindowsApp", "com.citrix", "com.vmware.horizon",
                                 "com.parallels", "com.omnissa.horizon", "com.netease.uuremote", "com.youqu.todesk",
                                 "com.oray.sunlogin", "com.philandro.anydesk", "com.teamviewer"]
    /// 会议软件里自带的播放器（微信里看视频）——按媒体算，要排在 meetingPrefixes 前面判
    static let mediaInMeetingApps = ["com.tencent.xinWeChat.xplayer"]
    static let browserPrefixes = ["com.google.Chrome", "com.apple.Safari", "com.microsoft.edgemac", "company.thebrowser",
                                  "org.mozilla.firefox", "com.brave.Browser", "com.operasoftware", "com.vivaldi"]
    /// Apple 自己的媒体 App（其余 com.apple.* 当系统进程忽略）
    static let appleMedia = ["com.apple.Music", "com.apple.podcasts", "com.apple.iBooksX", "com.apple.TV",
                             "com.apple.QuickTimePlayerX", "com.apple.Safari"]
    static let ownBundles = ["com.tapemeet.app", "com.tapemeet.app.dev", "com.aimeet.app", "com.aimeet.app.dev", "com.meetingtranscriber.app", "aime.aimeetings"]

    /// - bundle: bundle id；没有 bundle 的进程由 `AudioOutputProbe` 写成 `exe:<名字>`（命令行播放器，算媒体）
    ///   或 `sys:<名字>`（系统目录里的守护进程，忽略）。开头的 Team ID（`5ZSL2CJU2T.com.dingtalk.mac`）先去掉。
    public static func kind(_ bundle: String) -> Kind {
        if bundle.hasPrefix("sys:") { return .system }
        if bundle.hasPrefix("exe:") { return .media }
        let b = stripTeamID(bundle)
        if b.isEmpty || ownBundles.contains(where: { b.hasPrefix($0) }) { return .system }
        if mediaInMeetingApps.contains(where: { b.hasPrefix($0) }) { return .media }
        if meetingPrefixes.contains(where: { b.hasPrefix($0) }) { return .meeting }
        if remotePrefixes.contains(where: { b.hasPrefix($0) }) { return .remote }
        if browserPrefixes.contains(where: { b.hasPrefix($0) }) { return .browser }
        if b.hasPrefix("com.apple.") { return appleMedia.contains(where: { b.hasPrefix($0) }) ? .media : .system }
        return .media
    }

    static func stripTeamID(_ b: String) -> String {
        guard let dot = b.firstIndex(of: "."), b.distance(from: b.startIndex, to: dot) == 10,
              b[..<dot].allSatisfy({ $0.isASCII && ($0.isUppercase || $0.isNumber) }) else { return b }
        return String(b[b.index(after: dot)...])
    }

    /// 声音从哪儿出去：扬声器（麦克风能录到）/ 耳机（录不到）/ 说不准（USB 声卡等，当能录到）。
    public enum Route: String, Sendable { case speakers, headphones, unknown }

    /// 录音期间累计的音频信号。只在主线程读写（每秒一次 `sample`；进程列表和输出路由在后台查好、回主线程 `update`），
    /// 所以标成 @unchecked Sendable 只是为了能把引用带过后台闭包。
    public final class Activity: @unchecked Sendable {
        public private(set) var samples = 0
        public private(set) var remoteActive = 0
        public private(set) var micActive = 0
        /// 至少有一个 media / browser 进程在出声的采样数
        public private(set) var otherActive = 0
        /// 别的 App 在出声、走的不是耳机、麦克风也有声音——外放的声音真的进了录音
        public private(set) var otherHeard = 0
        public private(set) var headphones = 0
        /// bundle → 出声的采样数
        public private(set) var perBundle: [String: Int] = [:]
        public static let activeDBFS = -50.0

        /// 正在录的那个会议 App（浏览器里开 Meet / 网页版 Teams 时是浏览器）：它出声是会议本身，不算别的 App。
        public let meetingBundle: String?

        public init(meetingBundle: String? = nil) {
            self.meetingBundle = meetingBundle.map(MediaCheck.stripTeamID).flatMap { $0.isEmpty ? nil : $0 }
        }

        func kind(_ b: String) -> Kind {
            if let m = meetingBundle, MediaCheck.stripTeamID(b).hasPrefix(m) { return .meeting }
            return MediaCheck.kind(b)
        }

        /// 后台查好的进程列表 / 输出路由（之后每秒的 `sample` 都按它算，直到下一次 update）。
        public func update(outputs: [String], route: Route?) {
            last = outputs
            if let route { self.route = route }
        }

        /// - outputs: 这一刻在出声的进程（nil = 这一秒没查进程，按上一次的结果算）
        public func sample(appDBFS: Double, micDBFS: Double, outputs: [String]? = nil, route: Route? = nil) {
            if let outputs { update(outputs: outputs, route: route) } else if let route { self.route = route }
            samples += 1
            if appDBFS > Self.activeDBFS { remoteActive += 1 }
            let mic = micDBFS > Self.activeDBFS
            if mic { micActive += 1 }
            if self.route == .headphones { headphones += 1 }
            var any = false
            for b in Set(last) {
                let k = kind(b)
                guard k == .media || k == .browser else { continue }
                perBundle[b, default: 0] += 1
                any = true
            }
            if any { otherActive += 1 }
            if any, mic, self.route != .headphones { otherHeard += 1 }
        }
        private var last: [String] = []
        private var route: Route = .unknown

        public var summary: AudioSummary {
            let n = Double(max(samples, 1))
            let other = perBundle.sorted { $0.value > $1.value }.prefix(5).map {
                OtherAudio(bundle: $0.key, kind: kind($0.key).rawValue, share: Double($0.value) / n)
            }
            return AudioSummary(seconds: samples, remoteActive: Double(remoteActive) / n, micActive: Double(micActive) / n,
                                otherActive: Double(otherActive) / n, other: Array(other),
                                otherHeard: Double(otherHeard) / n, headphones: Double(headphones) / n)
        }
    }

    public struct OtherAudio: Sendable, Equatable {
        public var bundle: String
        public var kind: String
        public var share: Double
    }

    public struct AudioSummary: Sendable, Equatable {
        public var seconds: Int
        public var remoteActive: Double
        public var micActive: Double
        /// 有别的 App（媒体 / 浏览器）在出声的时间比例
        public var otherActive: Double
        public var other: [OtherAudio]
        /// 别的 App 出声、走扬声器、麦克风也有声音的时间比例（真正录进去了）
        public var otherHeard: Double = 0
        /// 声音走耳机的时间比例
        public var headphones: Double = 0
    }

    /// 字幕里的来回：换人次数、每分钟换人数、一个人连续说的最长时长（秒）。
    public struct Turns: Sendable, Equatable {
        public var lines: Int
        public var speakers: Int
        public var turns: Int
        public var perMinute: Double
        public var longestRun: Double
        /// 分得出人：有声纹标的名字，或者两路（我 / 对方）都有字幕。只录麦克风又没声纹时全是「我」，换人数没有意义。
        public var diarized: Bool

        /// 说话人：声纹给的名字；没有就按哪一路（我 / 对方）。
        public static func make(_ captions: [Caption]) -> Turns {
            let ls = captions.filter { $0.isFinal && SpeakerShare.weight($0.text) > 0 }.sorted { $0.seconds < $1.seconds }
            guard let first = ls.first, let lastLine = ls.last else {
                return Turns(lines: 0, speakers: 0, turns: 0, perMinute: 0, longestRun: 0, diarized: false)
            }
            func who(_ c: Caption) -> String { c.speaker ?? c.source.rawValue }
            var turns = 0, runStart = first.seconds, longest = 0.0
            for (a, b) in zip(ls, ls.dropFirst()) where who(a) != who(b) {
                turns += 1
                longest = max(longest, a.seconds - runStart)
                runStart = b.seconds
            }
            longest = max(longest, lastLine.seconds - runStart)
            let span = max(lastLine.seconds - first.seconds, 60)
            let diarized = ls.contains { $0.speaker != nil } || Set(ls.map(\.source)).count > 1
            return Turns(lines: ls.count, speakers: Set(ls.map(who)).count, turns: turns,
                         perMinute: (Double(turns) / span * 600).rounded() / 10, longestRun: longest.rounded(), diarized: diarized)
        }

        /// 像对话：至少换 4 次人，而且每分钟至少 1.5 次。
        public var conversational: Bool { turns >= 4 && perMinute >= 1.5 }
    }

    public struct Verdict: Sendable, Equatable {
        /// 强信号：录音期间别的 App 一直在出声，字幕里也没有来回说话
        public var likelyMedia: Bool
        /// 弱信号：没看到别的 App 出声（可能是手机外放），但字幕是一个人一直讲。交给导入再判，不提醒。
        public var monologue: Bool
        public var reasons: [String]
        /// audio = 只看了声音；audio+captions = 也看了字幕
        public var basis: String
    }

    /// 保守判断，录了不到 30 秒的不判。
    /// 「对方那一路没声音」不作依据：实测真 Teams 会议里那一路也常年是静的（11-16、11-18 都是 0%）。
    /// - likelyMedia：别的 App（媒体 / 浏览器）出声占一半以上时间，且字幕里没有来回说话。
    /// - monologue：字幕至少 5 句、换人不到 2 次、一个人连说超过 2 分钟。
    public static func evaluate(_ a: AudioSummary, turns: Turns?) -> Verdict {
        var reasons: [String] = []
        let basis = turns == nil ? "audio" : "audio+captions"
        guard a.seconds >= 30 else { return Verdict(likelyMedia: false, monologue: false, reasons: ["太短，不判"], basis: basis) }
        // 外放的声音要真进了录音才算：走耳机、或者麦克风一直没声音的，别的 App 再响也录不进来
        let playing = a.otherHeard >= 0.5
        if let top = a.other.first, a.otherActive > 0 {
            reasons.append("\(displayName(top.bundle)) 出声 \(Int((top.share * 100).rounded()))% 的时间")
            if a.otherActive >= 0.5, !playing {
                reasons.append(a.headphones >= 0.5 ? "但声音走的是耳机，录不进麦克风" : "但麦克风大多时候没声音，没录进去")
            }
        }
        var likely = playing
        var mono = false
        if let t = turns, t.lines > 0 {
            if !t.diarized {
                reasons.append("字幕分不出人（只有麦克风一路，没有声纹），来回说话没法看")
            } else if t.conversational {
                if likely { reasons.append("但字幕里有来回说话（\(t.turns) 次换人）") }
                likely = false
            } else {
                reasons.append("字幕里几乎没有换人（\(t.turns) 次，最长一人连说 \(Int(t.longestRun)) 秒）")
                mono = t.lines >= 5 && t.turns < 2 && t.longestRun >= 120
            }
        }
        return Verdict(likelyMedia: likely, monologue: mono && !likely, reasons: reasons, basis: basis)
    }

    /// 通知里给人看的名字：常见的换成中文名，其余用 bundle 最后一段。
    static let names = ["com.apple.iBooksX": "图书", "com.apple.Music": "音乐", "com.apple.podcasts": "播客",
                        "com.apple.TV": "视频", "com.apple.QuickTimePlayerX": "QuickTime", "com.apple.Safari": "Safari",
                        "com.google.Chrome": "Chrome", "com.microsoft.edgemac": "Edge", "com.tencent.xinWeChat.xplayer": "微信视频",
                        "com.tencent.flue": "微信小程序", "com.spotify.client": "Spotify", "com.netease.163music": "网易云音乐",
                        "com.tencent.QQMusicMac": "QQ 音乐", "com.ximalaya": "喜马拉雅", "com.colliderli.iina": "IINA"]
    public static func displayName(_ bundle: String) -> String {
        if bundle.hasPrefix("exe:") || bundle.hasPrefix("sys:") { return String(bundle.dropFirst(4)) }
        let b = stripTeamID(bundle)
        if let hit = names.first(where: { b.hasPrefix($0.key) }) { return hit.value }
        return b.split(separator: ".").last.map(String.init) ?? b
    }

    /// 写进 meta 的 `media_check`。
    public static func json(_ v: Verdict, audio: AudioSummary, turns: Turns?) -> [String: Any] {
        var j: [String: Any] = [
            "likely_media": v.likelyMedia, "monologue": v.monologue, "basis": v.basis, "reasons": v.reasons,
            "seconds": audio.seconds,
            "remote_active": r3(audio.remoteActive), "mic_active": r3(audio.micActive), "other_active": r3(audio.otherActive),
            "other_heard": r3(audio.otherHeard), "headphones": r3(audio.headphones),
            "other_audio": audio.other.map { ["bundle": $0.bundle, "kind": $0.kind, "share": r3($0.share)] },
        ]
        if let t = turns {
            j["turns"] = ["lines": t.lines, "speakers": t.speakers, "turns": t.turns, "per_minute": t.perMinute,
                          "longest_run": t.longestRun, "diarized": t.diarized]
        }
        return j
    }

    static func r3(_ x: Double) -> Double { (x * 1000).rounded() / 1000 }
}

/// 这一刻哪些进程在往扬声器出声（Core Audio 进程对象，macOS 14+，不要权限，不读任何音频）。
/// 一次约 15 ms（第一次约 80 ms），放后台线程调。
public enum AudioOutputProbe {
    /// 在出声的进程，按「谁负责」归到 App：
    /// - WebKit 的 GPU 进程（Safari / 内嵌网页播视频）和没有 bundle 的进程，算到负责它的 App 上；
    /// - 还是没有 bundle 的：`/usr/bin` 等用户命令写 `exe:<名字>`（afplay、ffplay 这类播放器），系统目录写 `sys:<名字>`。
    public static func playingBundles() -> [String] { running(kAudioProcessPropertyIsRunningOutput) }

    /// 2.31：正在用麦克风的进程（同样按 App 归属）。会议 App 在会里静音时多半会关掉自己的麦克风输入。
    public static func micUsers() -> [String] { running(kAudioProcessPropertyIsRunningInput) }

    static func running(_ sel: AudioObjectPropertySelector) -> [String] {
        var addr = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyProcessObjectList,
                                              mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
        let sys = AudioObjectID(kAudioObjectSystemObject)
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(sys, &addr, 0, nil, &size) == noErr, size > 0 else { return [] }
        var ids = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
        guard AudioObjectGetPropertyData(sys, &addr, 0, nil, &size, &ids) == noErr else { return [] }
        var out: [String] = []
        for id in ids where u32(id, sel) != 0 {
            let own = bundle(id) ?? ""
            var pid: pid_t = 0
            var pa = AudioObjectPropertyAddress(mSelector: kAudioProcessPropertyPID, mScope: kAudioObjectPropertyScopeGlobal,
                                                mElement: kAudioObjectPropertyElementMain)
            var psz = UInt32(MemoryLayout<pid_t>.size)
            _ = AudioObjectGetPropertyData(id, &pa, 0, nil, &psz, &pid)
            out.append(attribute(bundle: own, pid: pid))
        }
        return out
    }

    /// WebKit 的 GPU 进程 → 负责它的 App（Safari / 内嵌网页）。没有 bundle 的：用户命令（afplay）按自己的名字算，
    /// 不算到启动它的终端上；系统目录里的再试一次负责的 App（替某个 App 出声的助手进程），找不到就当系统进程。
    static func attribute(bundle own: String, pid: pid_t) -> String {
        if own.hasPrefix("com.apple.WebKit") {
            if pid > 0, let r = responsible(pid), r != pid, let app = appBundle(r), !app.isEmpty { return app }
            return own
        }
        guard own.isEmpty else { return own }
        guard pid > 0 else { return "sys:?" }
        let l = label(path: path(pid))
        if l.hasPrefix("sys:"), let r = responsible(pid), r != pid, let app = appBundle(r), !app.isEmpty { return app }
        return l
    }

    /// 没有 bundle 的进程：系统目录 → sys:，其余（/usr/bin、/opt/homebrew、自己编的）→ exe:
    static func label(path p: String) -> String {
        let name = (p as NSString).lastPathComponent
        let system = ["/usr/libexec/", "/usr/sbin/", "/System/", "/Library/Apple/", "/sbin/", "/private/var/"]
        return (system.contains { p.hasPrefix($0) } || p.isEmpty ? "sys:" : "exe:") + (name.isEmpty ? "?" : name)
    }

    /// 当前默认输出设备是扬声器还是耳机。蓝牙一律当耳机（AirPods 最常见）；外接显示器 / 内置扬声器当扬声器。
    public static func route() -> MediaCheck.Route {
        var dev: AudioObjectID = 0
        guard get(AudioObjectID(kAudioObjectSystemObject), kAudioHardwarePropertyDefaultOutputDevice, kAudioObjectPropertyScopeGlobal, &dev),
              dev != 0 else { return .unknown }
        var t: UInt32 = 0
        guard get(dev, kAudioDevicePropertyTransportType, kAudioObjectPropertyScopeGlobal, &t) else { return .unknown }
        return routeFor(transport: t, dataSource: { var ds: UInt32 = 0
            return get(dev, kAudioDevicePropertyDataSource, kAudioObjectPropertyScopeOutput, &ds) ? ds : nil })
    }

    static func routeFor(transport t: UInt32, dataSource: () -> UInt32?) -> MediaCheck.Route {
        switch t {
        case kAudioDeviceTransportTypeBuiltIn:
            switch dataSource() {
            case fourCC("hdpn"): return .headphones
            case fourCC("ispk"): return .speakers
            default: return .unknown
            }
        case kAudioDeviceTransportTypeBluetooth, kAudioDeviceTransportTypeBluetoothLE: return .headphones
        case kAudioDeviceTransportTypeHDMI, kAudioDeviceTransportTypeDisplayPort, kAudioDeviceTransportTypeAirPlay: return .speakers
        default: return .unknown
        }
    }

    static func fourCC(_ s: String) -> UInt32 { s.utf8.reduce(0) { $0 << 8 | UInt32($1) } }

    private static func get(_ id: AudioObjectID, _ sel: AudioObjectPropertySelector, _ scope: AudioObjectPropertyScope, _ v: inout UInt32) -> Bool {
        var a = AudioObjectPropertyAddress(mSelector: sel, mScope: scope, mElement: kAudioObjectPropertyElementMain)
        var sz = UInt32(MemoryLayout<UInt32>.size)
        return AudioObjectGetPropertyData(id, &a, 0, nil, &sz, &v) == noErr
    }

    private typealias RespFn = @convention(c) (pid_t) -> pid_t
    /// 私有但稳定的 libquarantine 接口；拿不到就不归属（退回进程自己的名字）
    private static let respFn: RespFn? = dlsym(UnsafeMutableRawPointer(bitPattern: -2), "responsibility_get_pid_responsible_for_pid")
        .map { unsafeBitCast($0, to: RespFn.self) }
    private static func responsible(_ pid: pid_t) -> pid_t? { respFn.map { $0(pid) }.flatMap { $0 > 0 ? $0 : nil } }

    private static func path(_ pid: pid_t) -> String {
        var buf = [CChar](repeating: 0, count: 4096)
        return proc_pidpath(pid, &buf, 4096) > 0 ? String(cString: buf) : ""
    }

    /// pid 所在的 .app 的 bundle id（顺着可执行文件路径往上找 .app）
    private static func appBundle(_ pid: pid_t) -> String? {
        var url = URL(fileURLWithPath: path(pid))
        while url.path != "/" {
            if url.pathExtension == "app" { return Bundle(url: url)?.bundleIdentifier }
            url.deleteLastPathComponent()
        }
        return nil
    }

    private static func u32(_ id: AudioObjectID, _ sel: AudioObjectPropertySelector) -> UInt32 {
        var a = AudioObjectPropertyAddress(mSelector: sel, mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
        var v: UInt32 = 0
        var sz = UInt32(MemoryLayout<UInt32>.size)
        return AudioObjectGetPropertyData(id, &a, 0, nil, &sz, &v) == noErr ? v : 0
    }

    private static func bundle(_ id: AudioObjectID) -> String? {
        var a = AudioObjectPropertyAddress(mSelector: kAudioProcessPropertyBundleID, mScope: kAudioObjectPropertyScopeGlobal,
                                           mElement: kAudioObjectPropertyElementMain)
        var s: Unmanaged<CFString>?
        var sz = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
        guard AudioObjectGetPropertyData(id, &a, 0, nil, &sz, &s) == noErr, let cf = s?.takeRetainedValue() else { return nil }
        return cf as String
    }
}

/// 2.31「只录线上会议里的我」：会议 App 自己没在用麦克风（会里静音了）时，麦克风这一路写静音、不出「我」的字幕。
/// 只在线上会议里起作用；会议 App 一次都没用过麦克风（网页会议、探测不到）就一直不拦，免得把人录丢。
public struct MicGate: Sendable {
    /// 同一家的不同 bundle 前缀（钉钉主程序 com.dingtalk.mac / 会议 tblive；飞书 lark/feishu）
    static let families: [[String]] = [["com.dingtalk", "com.alibaba.DingTalk"],
                                       ["com.electron.lark", "com.bytedance.lark", "com.bytedance.feishu"],
                                       ["com.tencent.meeting", "com.tencent.wemeet"],
                                       ["com.cisco.webex", "com.webex"]]

    /// 会议 App（meetingBundle）有没有进程在用麦克风
    public static func meetingMicOpen(inputs: [String], meetingBundle: String) -> Bool {
        let m = MediaCheck.stripTeamID(meetingBundle)
        guard !m.isEmpty else { return false }
        var prefixes = [m]
        if let p = MediaCheck.meetingPrefixes.first(where: { m.hasPrefix($0) }) {
            prefixes = families.first(where: { $0.contains(p) }) ?? [p]
        }
        return inputs.contains { i in
            let b = MediaCheck.stripTeamID(i)
            return prefixes.contains { b.hasPrefix($0) }
        }
    }

    public private(set) var armed = false          // 见过会议 App 开麦，才开始拦
    public private(set) var muted = false
    public private(set) var mutedSeconds: Double = 0
    private var closedCount = 0
    private var lastAt: Date?
    /// 连续几次看到「没开麦」才算静音（开麦是立刻放行）
    let closeAfter: Int

    public init(closeAfter: Int = 2) { self.closeAfter = closeAfter }

    /// 返回是否该拦麦克风
    public mutating func update(meetingMicOpen open: Bool, now: Date = Date()) -> Bool {
        if muted, let l = lastAt { mutedSeconds += now.timeIntervalSince(l) }
        lastAt = now
        if open { armed = true; closedCount = 0; muted = false; return false }
        guard armed else { return false }
        closedCount += 1
        if closedCount >= closeAfter { muted = true }
        return muted
    }
}
