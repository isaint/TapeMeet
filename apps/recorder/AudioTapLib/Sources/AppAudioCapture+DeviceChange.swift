import CoreAudio
import Foundation
import os

private let logger = Logger(
    subsystem: "com.meetingtranscriber.audiotap", category: "AppAudioCaptureDeviceChange",
)

// MARK: - Output device change handling

@available(macOS 14.2, *)
extension AppAudioCapture {
    func installOutputDeviceChangeListener() {
        guard !outputListenerInstalled else { return }
        let listener: AudioObjectPropertyListenerBlock = { [weak self] _, _ in
            self?.handleOutputDeviceChanged()
        }
        let status = AudioObjectAddPropertyListenerBlock(
            AudioObjectID(kAudioObjectSystemObject),
            &defaultOutputAddress,
            DispatchQueue.main,
            listener,
        )
        if status == noErr {
            outputDeviceChangeListener = listener
            outputListenerInstalled = true
            logger.info("App audio: listening for default output device changes")
        }
    }

    func handleOutputDeviceChanged() {
        guard isRunning else { return }
        let action = deviceChangeCoordinator.handle(.deviceChanged)
        guard action != .ignore else { return }

        logger.info("App audio: default output device changed, recreating tap...")
        if debugLogging {
            let newName = getDefaultOutputDeviceName() ?? "?"
            let newUID = getDefaultOutputDeviceUID() ?? "?"
            logger.info(
                "[debug] Output device change → name=\(newName, privacy: .public) uid=\(newUID, privacy: .public)",
            )
        }
        applyAction(action)
    }

    /// 2.9.3 (AIMeetings Lite): the tap is running but has delivered digital silence for a while
    /// (seen 2026-11-16: Teams' call audio came from processes the tap was not built over).
    /// Re-enumerate the bundle's process tree and rebuild the tap and aggregate device in place.
    /// The output file descriptor stays open, so the app track continues in the same file.
    /// Main thread only. Returns false when not running or the rebuild failed (the old tap is gone
    /// either way; a failed rebuild falls back to waiting for the process-object list to change).
    @discardableResult
    public func reattachForSilence() -> Bool {
        guard isRunning else { return false }
        let before = pids
        refreshPIDs()
        logger.info("App audio: silent tap, rebuilding (PIDs \(before, privacy: .public) → \(self.pids, privacy: .public))")
        stopCapture()
        do {
            try startCapture()
            return true
        } catch {
            logger.error("App audio: rebuild after silence failed: \(error.localizedDescription, privacy: .public)")
            beginWaitingForAudioProcessObjects()
            return false
        }
    }

    /// Try a startCapture() and feed the result into the coordinator, dispatching
    /// any follow-up restart/retry/give-up action it asks for.
    private func completeRestart() {
        let event: OutputDeviceChangeCoordinator.Event
        do {
            try startCapture()
            event = .startSucceeded(rate: actualSampleRate)
        } catch {
            logger.error("Failed to restart app audio capture: \(error.localizedDescription, privacy: .public)")
            event = .startFailed
        }
        applyAction(deviceChangeCoordinator.handle(event))
    }

    private func applyAction(_ action: OutputDeviceChangeCoordinator.Action) {
        switch action {
        case .ignore:
            break

        case let .stopAndRetry(delay):
            stopCapture()
            scheduleRetry(after: delay)

        case let .restart(delay):
            scheduleRetry(after: delay)

        case .complete:
            logger.info("App audio: tap restarted (rate: \(self.actualSampleRate) Hz)")

        case .giveUp:
            logger.error("App audio: retry failed; giving up")
        }
    }

    private func scheduleRetry(after delay: TimeInterval) {
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in
            self?.completeRestart()
        }
    }
}
