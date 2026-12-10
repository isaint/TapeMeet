import AVFoundation
import AudioTapLib
import Foundation
import os.log

public enum RecorderLog {
    public static let subsystem = "aime.recorder"
}

private let logger = Logger(subsystem: RecorderLog.subsystem, category: "Recorder")

/// 一次录音：会议 App 的声音（进程 tap）+ 麦克风，停止后混成 16 kHz 单声道，三轨压成 FLAC，
/// 写 `<stem>_meta.json`。目录格式与原 AIMeetings 相同，下游（VoiceKit、meeting.aimeetings-import、清理任务）不用改。
///
/// 稳定性：录音时只写原始 PCM / WAV（崩溃后可修复），停止后才混音和压缩；
/// 启动时 `recoverInterrupted()` 把上次崩溃留下的 `.recording` 目录补成完整录音。
public final class Recorder {
    public struct Result {
        public let stem: String
        public let mix: URL
        public let seconds: Double
        public let micOnly: Bool
    }

    public enum RecorderError: Error, LocalizedError {
        case alreadyRecording, notRecording, noAudio
        public var errorDescription: String? {
            switch self {
            case .alreadyRecording: "已经在录音"
            case .notRecording: "没有在录音"
            case .noAudio: "没有录到声音"
            }
        }
    }

    public let directory: URL
    private var session: AudioCaptureSession?
    private var stem: String?
    private var work: URL?
    private var startedAt: Date?
    private var meta: [String: Any] = [:]

    public var isRecording: Bool { session != nil }
    public var recordingStartedAt: Date? { startedAt }
    public var appLevelDBFS: Double { session?.appLevelDBFS ?? -120 }
    public var micLevelDBFS: Double { session?.micLevelDBFS ?? -120 }
    public var micOnly: Bool { session?.degradedToMicOnly ?? false }
    /// 2.31：会议里静音时不录「我」
    public var micGated: Bool {
        get { session?.micGated ?? false }
        set { session?.micGated = newValue }
    }
    /// 2.51：会议软件那一路写静音（暂停录入时和 micGated 一起开）
    public var appGated: Bool {
        get { session?.appGated ?? false }
        set { session?.appGated = newValue }
    }
    /// 2.9.3：对方一路接上了但一直静音时，重新枚举进程并重建 tap（主线程）。
    @discardableResult
    public func reattachAppTap() -> Bool { session?.reattachAppTap() ?? false }
    public var currentStem: String? { stem }

    /// 2.29：录音中给 meta 补一项（比如停止前算好的 `media_check`）。没在录音时什么都不做。
    public func annotate(_ key: String, _ value: Any) {
        guard session != nil else { return }
        meta[key] = value
    }

    /// 2.54：这场录音 meta 里的日历（开录时写的；会中 Graph 后到会 annotate 换掉）。
    public var calendarEvent: [String: Any]? { session == nil ? nil : meta["calendarEvent"] as? [String: Any] }

    public init(directory: URL) {
        self.directory = directory
    }

    /// - Parameters:
    ///   - appName: 会议 App 名（写进 meta 的 appName）；nil = 只录麦克风（现场会议）。
    ///   - bundleURL: 会议 App 的 .app 路径，用来找它的全部进程（Teams / 飞书这类多进程 App）。
    public func start(appName: String?, bundleURL: URL?, title: String,
                      appLiveSink: LiveAudioSink? = nil, micLiveSink: LiveAudioSink? = nil,
                      appLiveSinkProvider: LiveAudioSinkProvider? = nil, micLiveSinkProvider: LiveAudioSinkProvider? = nil) throws {
        guard session == nil else { throw RecorderError.alreadyRecording }
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])
        let now = Date()
        let slug = Recorder.slug(appName ?? "live")
        let stem = "\(Recorder.stamp(now))_\(slug)"
        let work = directory.appendingPathComponent(".\(stem).recording", isDirectory: true)
        try FileManager.default.createDirectory(at: work, withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])
        let pids: [pid_t] = bundleURL.map { ProcessTreeEnumerator.pidsRooted(in: $0) } ?? []
        let refresh: (() -> [pid_t])? = bundleURL.map { url in { ProcessTreeEnumerator.pidsRooted(in: url) } }
        let s = AudioCaptureSession(
            pids: pids,
            appOutputURL: work.appendingPathComponent("app.raw"),
            sampleRate: 48000,
            channels: 2,
            micOutputURL: work.appendingPathComponent("mic.wav"),
            appLiveSink: appLiveSink,
            micLiveSink: micLiveSink,
            appLiveSinkProvider: appLiveSinkProvider,
            micLiveSinkProvider: micLiveSinkProvider,
            pidRefresh: refresh,
        )
        meta = ["version": 3, "appName": appName ?? "现场", "title": title,
                "startedAt": ISO8601DateFormatter().string(from: now), "participants": [], "recorder": "aimeetings-lite/1"]
        if let cal = CalendarContext.current(now: now, appTitle: title) {
            meta["calendarEvent"] = cal
            meta["participants"] = CalendarContext.participantNames(cal)
        }
        try writeJSON(meta, to: work.appendingPathComponent("meta.partial.json"))
        try s.start()
        session = s
        self.stem = stem
        self.work = work
        startedAt = now
        logger.info("start \(stem, privacy: .public) pids=\(pids.count) micOnly=\(s.degradedToMicOnly)")
    }

    /// 停止采集后剩下的收尾工作（混音、压缩、写 meta）。可以放到后台线程执行；工作目录在完成前一直在，
    /// 所以收尾中途程序退出，下次启动 `recoverInterrupted()` 会补完。
    public struct PendingFinalize: @unchecked Sendable {
        public let stem: String
        let work: URL, directory: URL, appRate: Int, appChannels: Int, micDelay: TimeInterval
        let meta: [String: Any]
        public func run() throws -> Result {
            try Recorder.finalize(work: work, stem: stem, into: directory, appRate: appRate, appChannels: appChannels,
                                  micDelay: micDelay, meta: meta)
        }
    }

    /// 只停采集（很快，主线程调用）；返回的收尾工作交给后台执行。
    public func stopCapture() throws -> PendingFinalize {
        guard let s = session, let stem, let work else { throw RecorderError.notRecording }
        let capture = s.stop()
        session = nil
        self.stem = nil
        self.work = nil
        startedAt = nil
        meta["stoppedAt"] = ISO8601DateFormatter().string(from: Date())
        meta["micDelaySeconds"] = capture.micDelay
        meta["appSampleRate"] = capture.actualSampleRate
        meta["appChannels"] = capture.actualChannels
        try writeJSON(meta, to: work.appendingPathComponent("meta.partial.json"))
        return PendingFinalize(stem: stem, work: work, directory: directory, appRate: capture.actualSampleRate,
                               appChannels: capture.actualChannels, micDelay: capture.micDelay, meta: meta)
    }

    @discardableResult
    public func stop() throws -> Result { try stopCapture().run() }

    /// 把工作目录里的原始音轨变成正式录音：`<stem>_{app,mic,mix}.flac` + `<stem>_meta.json`。
    /// meta 最后写，所以下游看到 meta 时三轨一定已经完整（导入任务另外还会等 2 分钟）。
    static func finalize(work: URL, stem: String, into dir: URL, appRate: Int, appChannels: Int,
                         micDelay: TimeInterval, meta inMeta: [String: Any]) throws -> Result {
        let key = work.standardizedFileURL.path
        finalizingLock.lock(); finalizing.insert(key); finalizingLock.unlock()
        defer { finalizingLock.lock(); finalizing.remove(key); finalizingLock.unlock() }
        let target = AudioConstants.targetSampleRate
        let fm = FileManager.default
        // 2.8：分块流式处理（StreamingAudio），内存与会议长度无关。
        let appWav = work.appendingPathComponent("app.wav")
        let mixWav = work.appendingPathComponent("mix.wav")
        try? fm.removeItem(at: appWav); try? fm.removeItem(at: mixWav)
        let appFrames = try StreamingAudio.convertRawApp(raw: work.appendingPathComponent("app.raw"), rate: appRate,
                                                         channels: appChannels, to: appWav, target: target)
        let micURL = work.appendingPathComponent("mic.wav")
        if fm.fileExists(atPath: micURL.path) { _ = try? WavHeaderRepair.repairIfNeeded(at: micURL) }
        let micFrames = fm.fileExists(atPath: micURL.path) ? StreamingAudio.frames(micURL) : 0
        guard appFrames > 0 || micFrames > 0 else {
            try? fm.removeItem(at: work)
            throw RecorderError.noAudio
        }
        if appFrames > 0 && micFrames > 0 {
            try StreamingAudio.mix(app: appWav, mic: micURL, out: mixWav, micDelay: micDelay, sampleRate: target)
        }
        let mixSource = appFrames > 0 && micFrames > 0 ? mixWav : (appFrames > 0 ? appWav : micURL)
        var files: [String: String] = [:]
        for (role, src) in [("app", appWav), ("mic", micURL), ("mix", mixSource)]
            where fm.fileExists(atPath: src.path) && (role != "mic" || micFrames > 0) {
            let dest = dir.appendingPathComponent("\(stem)_\(role).flac")
            _ = try AudioArchive.encodeFLAC(source: src, destination: dest)
            try? fm.setAttributes([.posixPermissions: 0o600], ofItemAtPath: dest.path)
            files[role] = dest.lastPathComponent
        }
        var meta = inMeta
        meta["files"] = files
        let seconds = Double((try? AVAudioFile(forReading: dir.appendingPathComponent("\(stem)_mix.flac")).length) ?? 0)
            / Double(target)
        meta["durationSeconds"] = (seconds * 10).rounded() / 10
        meta["micOnly"] = appFrames == 0
        try writeJSONStatic(meta, to: dir.appendingPathComponent("\(stem)_meta.json"))
        try? fm.removeItem(at: work)
        logger.info("saved \(stem, privacy: .public) \(seconds, privacy: .public)s")
        return Result(stem: stem, mix: dir.appendingPathComponent("\(stem)_mix.flac"), seconds: seconds,
                      micOnly: appFrames == 0)
    }

    /// 上次异常退出留下的 `.<stem>.recording/`：按原样补完。app.raw 的采样率不可知时按 48 kHz 立体声（本程序固定请求值）。
    /// 只处理调用这一刻已经存在、且不是当前录音的目录；`startedBefore` 之后建的目录（启动后新开的录音）不碰。
    public func recoverInterrupted(startedBefore: Date = Date()) -> [String] {
        guard let items = try? FileManager.default.contentsOfDirectory(at: directory, includingPropertiesForKeys: [.creationDateKey],
                                                                       options: []) else { return [] }
        var done: [String] = []
        for w in items where w.lastPathComponent.hasPrefix(".") && w.lastPathComponent.hasSuffix(".recording") {
            if let created = (try? w.resourceValues(forKeys: [.creationDateKey]))?.creationDate, created >= startedBefore { continue }
            if let work, w.standardizedFileURL == work.standardizedFileURL { continue }
            Recorder.finalizingLock.lock()
            let busy = Recorder.finalizing.contains(w.standardizedFileURL.path)
            Recorder.finalizingLock.unlock()
            if busy { continue }
            let stem = String(w.lastPathComponent.dropFirst().dropLast(".recording".count))
            var meta = (try? JSONSerialization.jsonObject(with: Data(contentsOf: w.appendingPathComponent("meta.partial.json")))
                as? [String: Any]) ?? ["version": 3, "title": stem]
            meta["recovered"] = true
            if meta["stoppedAt"] == nil { meta["stoppedAt"] = ISO8601DateFormatter().string(from: Date()) }
            do {
                _ = try Recorder.finalize(work: w, stem: stem, into: directory,
                                          appRate: meta["appSampleRate"] as? Int ?? 48000, appChannels: meta["appChannels"] as? Int ?? 2,
                                          micDelay: meta["micDelaySeconds"] as? Double ?? 0, meta: meta)
                done.append(stem)
            } catch {
                logger.error("recover \(stem, privacy: .public) failed: \(error.localizedDescription, privacy: .public)")
                try? FileManager.default.moveItem(at: w, to: directory.appendingPathComponent("_failed-\(stem)"))
            }
        }
        return done
    }

    /// 正在后台收尾的工作目录（避免启动恢复和后台收尾同时处理同一个目录）。
    nonisolated(unsafe) static var finalizing = Set<String>()
    static let finalizingLock = NSLock()

    // MARK: helpers

    static func downmix(_ interleaved: [Float], channels: Int) -> [Float] {
        guard channels > 1 else { return interleaved }
        let frames = interleaved.count / channels
        var out = [Float](repeating: 0, count: frames)
        for i in 0..<frames {
            var sum: Float = 0
            for c in 0..<channels { sum += interleaved[i * channels + c] }
            out[i] = sum / Float(channels)
        }
        return out
    }

    static func stamp(_ d: Date) -> String {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyyMMdd_HHmmss"
        return f.string(from: d)
    }

    static func slug(_ s: String) -> String {
        let lowered = s.lowercased()
        let mapped = lowered.map { $0.isLetter || $0.isNumber ? $0 : "_" }
        let collapsed = String(mapped).replacingOccurrences(of: "_+", with: "_", options: .regularExpression)
        let trimmed = collapsed.trimmingCharacters(in: CharacterSet(charactersIn: "_"))
        return trimmed.isEmpty ? "meeting" : String(trimmed.prefix(40))
    }

    private func writeJSON(_ obj: [String: Any], to url: URL) throws { try Recorder.writeJSONStatic(obj, to: url) }

    static func writeJSONStatic(_ obj: [String: Any], to url: URL) throws {
        let data = try JSONSerialization.data(withJSONObject: obj, options: [.prettyPrinted, .sortedKeys])
        let tmp = url.appendingPathExtension("tmp")
        try data.write(to: tmp, options: .atomic)
        _ = try FileManager.default.replaceItemAt(url, withItemAt: tmp)
        try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
    }
}
