import CoreAudio
import Foundation

/// Translates PIDs to CoreAudio process `AudioObjectID`s for `CATapDescription`.
@available(macOS 14.2, *)
extension AppAudioCapture {
    /// Translate every stored PID and return (pid, audioObjectID) pairs.
    /// PIDs that fail translation (helper has no audio-object entry, process
    /// exited between enumeration and tap creation) are dropped — that's
    /// expected for Electron helper trees where only the audio-emitting
    /// renderer owns an audio object. Throws `AppAudioTapError` when no PID at
    /// all could be translated, since the resulting tap would have nothing to
    /// listen to; that error is deferrable, so the caller waits for the app to
    /// make a sound rather than failing the recording.
    ///
    /// Returns pairs (not parallel arrays) so callers can log per-PID
    /// without re-zipping against `pids` — `compactMap` would otherwise
    /// silently mis-align the two sequences.
    func translatePIDs() throws -> [(pid: pid_t, audioObjectID: AudioObjectID)] {
        let translated: [(pid: pid_t, audioObjectID: AudioObjectID)] = pids.compactMap { pid in
            guard let objectID = Self.translatePID(pid) else { return nil }
            return (pid: pid, audioObjectID: objectID)
        }
        guard !translated.isEmpty else {
            throw AppAudioTapError.noAudioProcessObjects(pidCount: pids.count)
        }
        return translated
    }

    static func translatePID(_ pid: pid_t) -> AudioObjectID? {
        var address = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyTranslatePIDToProcessObject,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain,
        )
        var objectID = AudioObjectID(kAudioObjectUnknown)
        var size = UInt32(MemoryLayout<AudioObjectID>.size)
        var mutablePid = pid
        let status = AudioObjectGetPropertyData(
            AudioObjectID(kAudioObjectSystemObject), &address,
            UInt32(MemoryLayout<pid_t>.size), &mutablePid, &size, &objectID,
        )
        guard status == noErr, objectID != kAudioObjectUnknown else { return nil }
        return objectID
    }
}
