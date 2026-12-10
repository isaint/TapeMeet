import CoreAudio
import Foundation
import os

private let logger = Logger(
    subsystem: "com.meetingtranscriber.audiotap", category: "AppAudioCaptureDeferred",
)

/// Deferred tap attach for apps that have not produced audio yet.
///
/// `kAudioHardwarePropertyTranslatePIDToProcessObject` only answers for
/// processes the HAL has already seen open an audio client. A meeting app that
/// is running but not yet in a call — or that the user selected before joining —
/// therefore has *no* process object, and a one-shot translate at record time
/// fails permanently even though audio starts seconds later.
///
/// So instead of failing the recording, `start()` arms a listener on
/// `kAudioHardwarePropertyProcessObjectList` (which fires whenever any process
/// gains or loses an audio object) and retries the attach until it succeeds.
@available(macOS 14.2, *)
extension AppAudioCapture {
    /// Arm the process-object listener. Idempotent.
    func beginWaitingForAudioProcessObjects() {
        guard processObjectListListener == nil else { return }

        let listener: AudioObjectPropertyListenerBlock = { [weak self] _, _ in
            self?.handleProcessObjectListChanged()
        }
        let status = AudioObjectAddPropertyListenerBlock(
            AudioObjectID(kAudioObjectSystemObject),
            &processObjectListAddress,
            DispatchQueue.main,
            listener,
        )
        guard status == noErr else {
            // Without the listener the tap can never attach, so say so loudly —
            // the recording continues as mic-only rather than silently pretending.
            logger.error(
                "App audio: cannot observe process-object list (status: \(status)) — app audio will not attach",
            )
            return
        }
        processObjectListListener = listener
        setWaitingForAppAudio(true)
        logger.info(
            "App audio: target app has no audio object yet — waiting for it to make a sound (PIDs \(self.pids, privacy: .public))",
        )
    }

    /// Disarm the listener. Idempotent; safe to call from `stop()` even when
    /// the tap attached normally and no listener was ever installed.
    func removeProcessObjectListListener() {
        guard let listener = processObjectListListener else { return }
        AudioObjectRemovePropertyListenerBlock(
            AudioObjectID(kAudioObjectSystemObject),
            &processObjectListAddress,
            DispatchQueue.main,
            listener,
        )
        processObjectListListener = nil
        setWaitingForAppAudio(false)
    }

    /// A process somewhere on the machine gained or lost an audio object — see
    /// whether it was ours. Runs on the main thread (the queue the listener was
    /// registered with), same as every other start/stop path.
    ///
    /// Fires often and for unrelated processes, so the cheap `translatePIDs()`
    /// probe gates the expensive tap/aggregate-device construction: a failed
    /// probe just means "still not ours, keep waiting".
    func handleProcessObjectListChanged() {
        guard processObjectListListener != nil, !isRunning else { return }

        // Electron apps create the renderer that owns the call audio only when
        // the user joins, so the PID snapshot taken at record time can be stale.
        refreshPIDs()
        guard (try? translatePIDs()) != nil else { return }

        do {
            try startCapture()
        } catch {
            // Keep the listener armed: a transient failure here (device busy,
            // helper exiting mid-attach) should not end the wait.
            logger.error(
                "App audio: deferred tap attach failed, still waiting: \(error.localizedDescription, privacy: .public)",
            )
            return
        }
        removeProcessObjectListListener()
        logger.info(
            "App audio: target app started producing audio — tap attached (PIDs \(self.pids, privacy: .public))",
        )
    }
}
