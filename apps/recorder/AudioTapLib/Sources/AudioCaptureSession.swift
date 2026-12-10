import Foundation
import os.log

private let logger = Logger(subsystem: "com.meetingtranscriber.audiotap", category: "AudioCaptureSession")

/// Orchestrates app audio capture + optional mic recording.
/// Replaces the CLI entry point — call `start()` and `stop()` directly from the host app.
@available(macOS 14.2, *)
public class AudioCaptureSession {
    private let pids: [pid_t]
    private let sampleRate: Int
    private let channels: Int
    private let appOutputURL: URL
    private let micOutputURL: URL?
    private let micDeviceUID: String?
    private let debugLogging: Bool
    private let appLiveSinkProvider: LiveAudioSinkProvider
    private let micLiveSinkProvider: LiveAudioSinkProvider
    // Inert in production (nil); an e2e build injects one to verify the mic
    // installTap NSException recovery (issue #379). Forwarded to MicCaptureHandler.
    private let micDebugFault: DebugTapFault?
    /// Re-enumerates the target app's PID set for deferred tap attach.
    private let pidRefresh: (() -> [pid_t])?

    private var appCapture: AppAudioCapture?
    private var micCapture: MicCaptureHandler?

    /// True when app PIDs were requested but none of them was audible, so the
    /// session fell back to the microphone alone. Lets the UI say "recording
    /// the room, not the call" instead of implying both sides were captured.
    public private(set) var degradedToMicOnly = false
    private var appFileHandle: FileHandle?

    /// Non-nil when app audio could not be captured at all and the session fell
    /// back to mic-only. Callers can surface it without the recording having died.
    public private(set) var appStartError: Error?

    /// True while the app tap has not attached yet because the target app has
    /// not produced audio; it will attach automatically once it does.
    public var isWaitingForAppAudio: Bool { appCapture?.isWaitingForAppAudio ?? false }

    /// - Parameter pids: PIDs to capture audio from. For Electron/WebView2
    ///   apps (Teams 2.x, Slack, Discord) this should include the root PID
    ///   plus helper/renderer children; for native Cocoa apps a
    ///   single-element array is fine.
    /// - Parameter appLiveSink: Optional real-time buffer callback for the app
    ///   audio track (CATap output, interleaved Float32 at the tap's native
    ///   rate, typically 48 kHz). Called from the IOProc thread — non-blocking.
    /// - Parameter micLiveSink: Optional real-time buffer callback for the mic
    ///   track (mono Float32 at file rate, typically 16 kHz post-resample).
    ///   Called from the AVAudioEngine tap thread — non-blocking.
    /// - Parameter appLiveSinkProvider: Dynamic resolver used when app captions
    ///   can attach after capture starts. Returning nil avoids the sample copy.
    /// - Parameter micLiveSinkProvider: Mic equivalent of
    ///   `appLiveSinkProvider`.
    /// - Parameter pidRefresh: Optional re-enumeration of the app's PID set,
    ///   used when the tap has to attach late (target app silent at start).
    public init(
        pids: [pid_t],
        appOutputURL: URL,
        sampleRate: Int = 48000,
        channels: Int = 2,
        micOutputURL: URL? = nil,
        micDeviceUID: String? = nil,
        debugLogging: Bool = false,
        appLiveSink: LiveAudioSink? = nil,
        micLiveSink: LiveAudioSink? = nil,
        appLiveSinkProvider: LiveAudioSinkProvider? = nil,
        micLiveSinkProvider: LiveAudioSinkProvider? = nil,
        micDebugFault: DebugTapFault? = nil,
        pidRefresh: (() -> [pid_t])? = nil,
    ) {
        self.pids = pids
        self.sampleRate = sampleRate
        self.channels = channels
        self.appOutputURL = appOutputURL
        self.micOutputURL = micOutputURL
        self.micDeviceUID = micDeviceUID
        self.debugLogging = debugLogging
        self.appLiveSinkProvider = appLiveSinkProvider ?? { appLiveSink }
        self.micLiveSinkProvider = micLiveSinkProvider ?? { micLiveSink }
        self.micDebugFault = micDebugFault
        self.pidRefresh = pidRefresh
    }

    /// Start capturing app audio (and optionally mic audio).
    ///
    /// An empty `pids` array means **mic-only capture** (in-person meetings,
    /// where there is no app playing remote audio). The CATap is skipped
    /// entirely rather than built against zero processes — a tap with no
    /// process objects delivers nothing but still holds an IOProc, which shows
    /// up downstream as a silent app track and trips the asymmetric-silence
    /// warning. `stop()` then reports no app track, and the recorder's
    /// mix step falls back to the mic track alone.
    public func start() throws {
        var appFailure: Error?

        if !pids.isEmpty {
            // Create app output file and get its file descriptor
            // Restrict permissions to owner-only (0600) — audio may contain sensitive meeting content
            FileManager.default.createFile(
                atPath: appOutputURL.path,
                contents: nil,
                attributes: [.posixPermissions: 0o600],
            )
            let handle = try FileHandle(forWritingTo: appOutputURL)

            let capture = AppAudioCapture(
                pids: pids,
                outputFileDescriptor: handle.fileDescriptor,
                sampleRate: sampleRate,
                channels: channels,
                debugLogging: debugLogging,
                liveSinkProvider: appLiveSinkProvider,
                pidRefresh: pidRefresh,
            )
            do {
                // A target app that has simply not made a sound yet does not
                // throw here — `AppAudioCapture` keeps the session alive and
                // attaches the tap once the app becomes audible. Only genuine
                // setup failures (permission denied, tap refused) land below.
                try capture.start()
                appFileHandle = handle
                appCapture = capture
            } catch {
                try? handle.close()
                // Nothing was ever written, so drop the empty temp rather than
                // leaving a 0-byte file that downstream reads as "the tap ran
                // and heard silence".
                try? FileManager.default.removeItem(at: appOutputURL)
                // A mic track alone is still a usable recording — losing app
                // audio must not throw away the user's meeting. The mic hears
                // everyone physically present. With no mic there is nothing
                // left to record, so the error is re-thrown further down.
                appFailure = error
                logger.warning(
                    "\(error.localizedDescription, privacy: .public) — recording microphone only",
                )
            }
        } else {
            logger.info("Mic-only capture session (no app PIDs) — skipping CATap")
        }

        // Start mic capture if requested
        if let micURL = micOutputURL {
            let mic = MicCaptureHandler(
                outputURL: micURL,
                debugLogging: debugLogging,
                liveSinkProvider: micLiveSinkProvider,
                debugFault: micDebugFault,
            )
            do {
                try mic.start(deviceUID: micDeviceUID)
                micCapture = mic
            } catch {
                logger.error("Failed to start mic capture: \(error.localizedDescription, privacy: .public).")
            }
        }

        // Degrading to mic-only is only a degrade if the mic is actually
        // recording. With no app tap AND no mic there is nothing to capture,
        // so surface the original reason rather than starting a session that
        // silently produces an empty file.
        if let appFailure, micCapture == nil {
            throw appFailure
        }
        appStartError = appFailure
        degradedToMicOnly = appFailure != nil

        logger.info("Capture session started (PIDs \(self.pids), rate: \(self.sampleRate), channels: \(self.channels))")
    }

    /// Instantaneous app-audio level in dBFS, decayed to -120 when no buffer has
    /// arrived in the last 0.5 s. Drives the menu-bar asymmetric-silence indicator.
    /// 2.9.3: rebuild the app tap over a freshly enumerated process set (main thread).
    /// Use when the tap is connected but has only delivered digital silence.
    @discardableResult
    public func reattachAppTap() -> Bool { appCapture?.reattachForSilence() ?? false }

    /// The process ids the app tap is currently built over (diagnostics).
    public var appTapPIDs: [pid_t] { appCapture?.currentPIDs ?? [] }

    public var appLevelDBFS: Double {
        appCapture?.currentLevelDBFS ?? -120
    }

    /// Instantaneous mic level in dBFS, decayed to -120 when no buffer has arrived
    /// in the last 0.5 s. Drives the menu-bar asymmetric-silence indicator.
    public var micLevelDBFS: Double {
        micCapture?.currentLevelDBFS ?? -120
    }

    /// 2.31：会议里静音 → 麦克风写静音、不出字幕
    public var micGated: Bool {
        get { micCapture?.gated ?? false }
        set { micCapture?.gated = newValue }
    }

    /// 2.51：暂停录入（闲聊）→ 会议软件那一路也写静音、不出字幕（时间轴照走）
    public var appGated: Bool {
        get { appCapture?.gated ?? false }
        set { appCapture?.gated = newValue }
    }

    /// Stop all capture and return the result.
    public func stop() -> AudioCaptureResult {
        appCapture?.stop()
        micCapture?.stop()

        // Gather the raw per-track readings and hand the delay/rate/channel
        // arithmetic to a pure, unit-tested builder. The app file is what
        // `AppAudioCapture` actually WROTE — 16 kHz mono after the in-IOProc
        // resample, not the device's raw capture format.
        let result = AudioCaptureResult.make(
            appOutputURL: appOutputURL,
            micOutputURL: micOutputURL,
            configured: (sampleRate: sampleRate, channels: channels),
            app: .init(
                firstFrameTicks: appCapture?.appFirstFrameTime ?? 0,
                sampleRate: appCapture?.outputSampleRate ?? 0,
                channels: appCapture?.outputChannels ?? 0,
            ),
            mic: .init(
                recorded: micCapture != nil,
                firstFrameTicks: micCapture?.firstFrameTime ?? 0,
            ),
        )

        try? appFileHandle?.close()
        appFileHandle = nil
        appCapture = nil
        micCapture = nil

        // The tap may never have attached — the target app stayed silent for
        // the whole meeting and the deferred-attach listener was still waiting.
        // Downstream reads a 0-byte app track as "the tap ran and heard
        // silence", which is a different diagnosis from "there was no tap", so
        // drop the empty file and let the mix fall back to the mic alone.
        if (try? appOutputURL.resourceValues(forKeys: [.fileSizeKey]).fileSize) == 0 {
            try? FileManager.default.removeItem(at: appOutputURL)
        }

        logger.info("Capture session stopped (rate: \(result.actualSampleRate), channels: \(result.actualChannels), micDelay: \(result.micDelay))")
        return result
    }
}
