import AudioTapLib
import AVFoundation
import Foundation
import os.log
import Speech

private let logger = Logger(subsystem: RecorderLog.subsystem, category: "Captions")

/// 一条字幕：哪一路（对方 = 会议软件的声音，我 = 麦克风）、文字、是否已定稿、距开始的秒数。
public struct Caption: Sendable, Equatable {
    public enum Source: String, Sendable { case remote = "对方", me = "我" }
    public let source: Source
    public let text: String
    public let isFinal: Bool
    public let seconds: Double
    public let speaker: String?          // Azure Speech 实时分离给的 Guest-1 等（只在「对方」一路）
    /// 2.16：没定稿的句子里已经确定、不会再改的前半句（MAI 的 delta 累积）。拿它先翻半句；其它引擎没有，nil。
    public let stable: String?
    /// 2.21：这句定稿时会中声纹那边的时钟（LiveSpeakers.now）。录完按最终的声纹结果重标说话人用。
    public let heard: Double?
    /// 2.22：这句是会中声纹的哪个声音（聚类号，已换成根编号）。字幕上点名字改人时用。
    public let voice: Int?

    public init(source: Source, text: String, isFinal: Bool, seconds: Double, speaker: String? = nil, stable: String? = nil,
                heard: Double? = nil, voice: Int? = nil) {
        self.source = source; self.text = text; self.isFinal = isFinal; self.seconds = seconds; self.speaker = speaker
        self.stable = stable; self.heard = heard; self.voice = voice
    }

    /// 2.21：换说话人（声纹认出来的）。speaker = nil 且是麦克风那一路 = 我自己。
    public func with(speaker: String?, heard: Double?, voice: Int? = nil) -> Caption {
        Caption(source: source, text: text, isFinal: isFinal, seconds: seconds, speaker: speaker, stable: stable, heard: heard,
                voice: voice ?? self.voice)
    }

    /// 是不是我自己说的：麦克风那一路、而且声纹没认成别人（用扬声器开会时别人的声音也会进麦克风）。
    public var isMe: Bool { source == .me && speaker == nil }
}

/// 实时字幕：本机 Apple SpeechAnalyzer（macOS 26+，不连网、不计费），中文缺省 zh-CN。
///
/// 稳定性设计：
/// - 音频回调线程只做一次数组拷贝并 `yield` 进有界缓冲（最多约 4 秒，满了丢最旧的），不等待、不加锁，
///   所以字幕再慢也不会拖住录音。
/// - 识别失败只停字幕，不影响录音；`start` 抛错时录音照常进行。
/// - 两路各一个识别器（对方 / 我），互不影响。
@available(macOS 26.0, *)
public final class LiveCaptioner: @unchecked Sendable {
    public typealias Handler = @Sendable (Caption) -> Void

    #if compiler(>=6.2)
    private final class Lane: @unchecked Sendable {
        let source: Caption.Source
        let continuation: AsyncStream<AnalyzerInput>.Continuation
        let stream: AsyncStream<AnalyzerInput>
        let analyzer: SpeechAnalyzer
        let transcriber: SpeechTranscriber
        let format: AVAudioFormat
        var tasks: [Task<Void, Never>] = []

        init(source: Caption.Source, locale: Locale, format: AVAudioFormat) {
            self.source = source
            self.format = format
            transcriber = SpeechTranscriber(locale: locale, preset: .progressiveTranscription)
            analyzer = SpeechAnalyzer(modules: [transcriber])
            // 16 kHz 下约 4 秒（回调块一般 10–100 ms）；满了丢最旧的，保证不阻塞
            (stream, continuation) = AsyncStream.makeStream(of: AnalyzerInput.self, bufferingPolicy: .bufferingNewest(200))
        }
    }

    private let locale: Locale
    private let started = Date()
    private var lanes: [Caption.Source: Lane] = [:]
    private let handler: Handler

    public init(locale: Locale = Locale(identifier: "zh-CN"), handler: @escaping Handler) {
        self.locale = locale
        self.handler = handler
    }

    /// 语言包没装时下载（只需一次）；返回 false 表示这台机器不支持该语言。
    public static func prepare(locale: Locale = Locale(identifier: "zh-CN")) async -> Bool {
        let supported = await SpeechTranscriber.supportedLocales.map { $0.identifier(.bcp47) }
        guard supported.contains(locale.identifier(.bcp47)) else { return false }
        let t = SpeechTranscriber(locale: locale, preset: .progressiveTranscription)
        do {
            if let req = try await AssetInventory.assetInstallationRequest(supporting: [t]) {
                try await req.downloadAndInstall()
            }
            return true
        } catch {
            logger.error("caption assets: \(error.localizedDescription, privacy: .public)")
            return false
        }
    }

    public func start() async throws {
        var effectiveLocale = locale
        var probe = SpeechTranscriber(locale: effectiveLocale, preset: .progressiveTranscription)
        var fmt = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [probe])
        if fmt == nil {
            // 语言包尚未就绪时先尝试按需准备一次；仍不可用且非英文则回退 en-US
            _ = await Self.prepare(locale: effectiveLocale)
            fmt = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [probe])
            if fmt == nil, effectiveLocale.identifier(.bcp47).lowercased() != "en-us" {
                let fallback = Locale(identifier: "en-US")
                let fbProbe = SpeechTranscriber(locale: fallback, preset: .progressiveTranscription)
                if let fbFmt = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [fbProbe]) {
                    effectiveLocale = fallback
                    probe = fbProbe
                    fmt = fbFmt
                    logger.notice("local speech fallback locale -> en-US")
                }
            }
        }
        guard let resolvedFmt = fmt else {
            throw CaptionError.connect("本机 Apple 离线语音语言包未就绪（\(effectiveLocale.identifier(.bcp47))）")
        }
        for source in [Caption.Source.remote, .me] {
            let lane = Lane(source: source, locale: effectiveLocale, format: resolvedFmt)
            let handler = handler
            let t0 = started
            lane.tasks.append(Task.detached(priority: .utility) {
                do {
                    for try await r in lane.transcriber.results {
                        let text = String(r.text.characters).trimmingCharacters(in: .whitespacesAndNewlines)
                        guard !text.isEmpty else { continue }
                        let sec = r.range.start.isValid ? r.range.start.seconds : Date().timeIntervalSince(t0)
                        handler(Caption(source: source, text: text, isFinal: r.isFinal, seconds: sec))
                    }
                } catch {
                    logger.error("caption \(source.rawValue, privacy: .public) results: \(error.localizedDescription, privacy: .public)")
                }
            })
            lane.tasks.append(Task.detached(priority: .utility) {
                do { try await lane.analyzer.start(inputSequence: lane.stream) } catch {
                    logger.error("caption \(source.rawValue, privacy: .public) analyzer: \(error.localizedDescription, privacy: .public)")
                }
            })
            lanes[source] = lane
        }
    }

    /// 给 AudioCaptureSession 的 live sink（在音频线程上调用）。
    public func sink(for source: Caption.Source) -> LiveAudioSink {
        { [weak self] buf in self?.feed(source, buf) }
    }

    func feed(_ source: Caption.Source, _ buf: LiveAudioBuffer) {
        guard let lane = lanes[source], buf.sampleRate > 0, !buf.samples.isEmpty else { return }
        let mono = Recorder.downmix(buf.samples, channels: max(1, buf.channelCount))
        let samples = buf.sampleRate == Int(lane.format.sampleRate)
            ? mono : AudioMixer.resample(mono, from: buf.sampleRate, to: Int(lane.format.sampleRate))
        guard let pcm = LiveCaptioner.pcm(samples, format: lane.format) else { return }
        lane.continuation.yield(AnalyzerInput(buffer: pcm))
    }

    public func stop() async {
        for lane in lanes.values {
            lane.continuation.finish()
            try? await lane.analyzer.finalizeAndFinishThroughEndOfInput()
        }
        // 给 results 消费者短暂窗口接收最后一句 isFinal 后再取消
        try? await Task.sleep(nanoseconds: 300_000_000)
        for lane in lanes.values { for t in lane.tasks { t.cancel() } }
        lanes.removeAll()
    }
    #else
    // Xcode 16 / macOS 15 SDK 兼容桩：保留公共 API 与 PCM 转换逻辑，避免在 macOS 15 CI 上因缺少 SpeechAnalyzer SDK 符号而编译失败。
    public init(locale _: Locale = Locale(identifier: "zh-CN"), handler _: @escaping Handler) {}
    public static func prepare(locale _: Locale = Locale(identifier: "zh-CN")) async -> Bool { false }
    public func start() async throws {
        throw CaptionError.connect("本机 Apple SpeechAnalyzer 字幕需要使用 Xcode 26 / macOS 26 SDK 编译")
    }
    public func sink(for _: Caption.Source) -> LiveAudioSink { { _ in } }
    public func stop() async {}
    #endif

    static func pcm(_ samples: [Float], format: AVAudioFormat) -> AVAudioPCMBuffer? {
        guard let b = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(samples.count)) else { return nil }
        b.frameLength = AVAudioFrameCount(samples.count)
        switch format.commonFormat {
        case .pcmFormatInt16:
            guard let d = b.int16ChannelData?[0] else { return nil }
            for i in 0..<samples.count { d[i] = Int16(max(-1, min(1, samples[i])) * 32767) }
        case .pcmFormatFloat32:
            guard let d = b.floatChannelData?[0] else { return nil }
            samples.withUnsafeBufferPointer { d.update(from: $0.baseAddress!, count: samples.count) }
        default:
            return nil
        }
        return b
    }
}
