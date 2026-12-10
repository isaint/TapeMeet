import Foundation
/// Shared audio pipeline constants.
///
/// Note: `tools/audiotap/Sources/Helpers.swift` defines a matching
/// `speechSampleRate` constant for use within the AudioTapLib package.
enum AudioConstants {
    /// Target sample rate for speech recognition (WhisperKit).
    static let targetSampleRate = 16000
}

extension FileManager {
    func restrictToOwner(_ url: URL) throws {
        try setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
    }
}
