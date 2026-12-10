import Foundation
import os.log

private let logger = Logger(subsystem: "com.meetingtranscriber.audiotap", category: "LiveListenSession")

/// Captions without recording: the same two taps as a recording, but nothing is
/// written to disk. "对方" is a system-wide output tap (everything this Mac plays
/// except this app), "我" is the microphone. Buffers only go to the live sinks.
///
/// Kept separate from `AudioCaptureSession` on purpose: a recording session owns
/// files and timing alignment; this one owns neither, so starting or stopping
/// captions can never touch a recording.
@available(macOS 14.2, *)
public final class LiveListenSession {
    private let appSinkProvider: LiveAudioSinkProvider
    private let micSinkProvider: LiveAudioSinkProvider
    private let includeMic: Bool
    private var app: AppAudioCapture?
    private var mic: MicCaptureHandler?
    private var devNull: FileHandle?

    /// - Parameters:
    ///   - includeMic: also caption the microphone ("我"). Off = only what the Mac plays.
    public init(appSinkProvider: @escaping LiveAudioSinkProvider, micSinkProvider: @escaping LiveAudioSinkProvider,
                includeMic: Bool = true) {
        self.appSinkProvider = appSinkProvider
        self.micSinkProvider = micSinkProvider
        self.includeMic = includeMic
    }

    public var isRunning: Bool { app != nil || mic != nil }
    public var appLevelDBFS: Double { app?.currentLevelDBFS ?? -120 }
    public var micLevelDBFS: Double { mic?.currentLevelDBFS ?? -120 }

    /// Starts whatever can start. Throws only when neither source is available.
    public func start() throws {
        var failure: Error?
        if let null = FileHandle(forWritingAtPath: "/dev/null") {
            let a = AppAudioCapture(pids: [], outputFileDescriptor: null.fileDescriptor,
                                    liveSinkProvider: appSinkProvider, systemWide: true)
            do {
                try a.start()
                app = a
                devNull = null
            } catch {
                try? null.close()
                failure = error
                logger.warning("system output tap failed: \(error.localizedDescription, privacy: .public)")
            }
        }
        if includeMic {
            let m = MicCaptureHandler(outputURL: nil, liveSinkProvider: micSinkProvider)
            do {
                try m.start()
                mic = m
            } catch {
                failure = failure ?? error
                logger.warning("mic failed: \(error.localizedDescription, privacy: .public)")
            }
        }
        if app == nil, mic == nil { throw failure ?? NSError(domain: "audiotap", code: -1) }
        logger.info("live listen started (system output: \(self.app != nil), mic: \(self.mic != nil))")
    }

    public func stop() {
        app?.stop()
        mic?.stop()
        try? devNull?.close()
        app = nil
        mic = nil
        devNull = nil
        logger.info("live listen stopped")
    }
}
