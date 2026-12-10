import Foundation

/// Typed failures raised while bringing up the app-audio tap.
///
/// Bridges to `NSError` domain `"audiotap"` with the legacy codes so existing
/// callers that inspect `(error as NSError).domain/.code` keep working.
public enum AppAudioTapError: LocalizedError, CustomNSError {
    /// None of the target PIDs has a CoreAudio process object.
    ///
    /// The HAL only creates a process object once a process actually opens an
    /// audio client, so this is the *normal* state for an app that has not made
    /// a sound yet (a text editor, or a meeting app before the call is joined).
    /// It is recoverable: the tap can be attached later, once the app starts
    /// producing audio — see `AppAudioCapture+DeferredStart`.
    case noAudioProcessObjects(pidCount: Int)

    public static var errorDomain: String { "audiotap" }

    public var errorCode: Int {
        switch self {
        case .noAudioProcessObjects: -1
        }
    }

    public var errorUserInfo: [String: Any] {
        [NSLocalizedDescriptionKey: errorDescription ?? ""]
    }

    /// User-facing text. The app UI is Chinese and renders this verbatim
    /// (`WatchLoop` → `录音错误：<description>`), so the actionable part leads;
    /// the original English sentence is kept as a suffix so existing log
    /// searches and issue reports still match.
    public var errorDescription: String? {
        switch self {
        case let .noAudioProcessObjects(pidCount):
            "目标 App 尚未播放过音频，macOS 还没有为它的 \(pidCount) 个进程创建音频对象。"
                + "录制会继续，等它开始出声后自动接入。"
                + "（Failed to translate any of \(pidCount) PIDs to audio objects）"
        }
    }

    /// Whether `start()` may keep the session alive and attach the tap later
    /// instead of failing the recording outright.
    public var isDeferrable: Bool {
        switch self {
        case .noAudioProcessObjects: true
        }
    }
}
