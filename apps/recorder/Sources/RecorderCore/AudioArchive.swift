// `@preconcurrency`: AVFoundation types lack Sendable annotations — same gap
// as AudioMixer.swift.
@preconcurrency import AVFoundation
import Foundation
import os.log

private let logger = Logger(subsystem: RecorderLog.subsystem, category: "AudioArchive")

/// Lossless archival compression for finished recordings.
///
/// A 16 kHz mono 16-bit WAV costs 115 MB/hour per track, and a dual-source
/// recording keeps three of them (`_mix` + `_app` + `_mic`) — 345 MB/hour.
/// FLAC stores the *same* PCM samples at roughly a quarter of that on real
/// meeting audio, so transcription, diarization, and speaker embeddings see
/// byte-identical input: there is no quality-vs-size trade-off to tune.
///
/// Deliberately NOT used for the live capture write: the mic file is written
/// frame-by-frame while recording, and a crash mid-meeting must leave
/// something `WavHeaderRepair` can finalize. Capture stays WAV; compression
/// happens once at `stop()`, after the mix exists.
enum AudioArchive {
    /// Container extension for archived tracks.
    static let losslessExtension = "flac"

    enum ArchiveError: LocalizedError {
        case bufferAllocationFailed
        case frameCountMismatch(expected: AVAudioFramePosition, actual: AVAudioFramePosition)

        var errorDescription: String? {
            switch self {
            case .bufferAllocationFailed:
                "Could not allocate the transcode buffer"
            case let .frameCountMismatch(expected, actual):
                "FLAC verification failed: expected \(expected) frames, got \(actual)"
            }
        }
    }

    /// Transcode `source` to a sibling FLAC file and delete the source.
    ///
    /// Returns the FLAC URL on success, or `source` unchanged when anything
    /// goes wrong — audio is never traded for disk space, so a failed encode
    /// leaves the original WAV exactly where the caller expects it.
    ///
    /// Already-compressed input (anything that isn't a `.wav`) is returned
    /// untouched, which keeps the call idempotent across crash-recovery
    /// re-runs over a directory that is already half-converted.
    @discardableResult
    static func compressLossless(source: URL) -> URL {
        guard source.pathExtension.lowercased() == "wav" else { return source }
        guard FileManager.default.fileExists(atPath: source.path) else { return source }

        let destination = source.deletingPathExtension()
            .appendingPathExtension(losslessExtension)
        do {
            let start = Date()
            let frames = try encodeFLAC(source: source, destination: destination)
            try FileManager.default.removeItem(at: source)
            try? FileManager.default.restrictToOwner(destination)
            let bytes = (try? FileManager.default.attributesOfItem(atPath: destination.path)[.size] as? Int) ?? 0
            logger.info(
                "FLAC: \(destination.lastPathComponent, privacy: .private) \(frames) frames, \(bytes) bytes, \(String(format: "%.2f", Date().timeIntervalSince(start)))s",
            )
            return destination
        } catch {
            try? FileManager.default.removeItem(at: destination)
            logger.warning(
                "FLAC compression failed for \(source.lastPathComponent, privacy: .private), keeping WAV: \(error.localizedDescription, privacy: .public)",
            )
            return source
        }
    }

    /// Encode `source` into `destination` as FLAC and verify the result by
    /// reopening it. Returns the verified frame count.
    ///
    /// The whole path is `pcmFormatInt16`: reading a 16-bit WAV through a
    /// float32 buffer and back would round-trip through a different numeric
    /// domain, and "lossless" has to mean the decoded samples `cmp` clean
    /// against the original. Throws on any mismatch so the caller keeps the WAV.
    static func encodeFLAC(source: URL, destination: URL) throws -> AVAudioFramePosition {
        try? FileManager.default.removeItem(at: destination)

        let input = try AVAudioFile(forReading: source, commonFormat: .pcmFormatInt16, interleaved: true)
        let expectedFrames = input.length
        let settings: [String: Any] = [
            AVFormatIDKey: kAudioFormatFLAC,
            AVSampleRateKey: input.fileFormat.sampleRate,
            AVNumberOfChannelsKey: input.fileFormat.channelCount,
            AVLinearPCMBitDepthKey: 16,
        ]

        // Scoped so the writer is released — and the FLAC stream finalized —
        // before the verification read below reopens the file. `AVAudioFile`
        // only flushes the trailing frames on deinit, so reading inside this
        // scope would see a short file.
        do {
            let output = try AVAudioFile(
                forWriting: destination, settings: settings,
                commonFormat: .pcmFormatInt16, interleaved: true,
            )
            let chunk: AVAudioFrameCount = 65536
            guard let buffer = AVAudioPCMBuffer(
                pcmFormat: input.processingFormat, frameCapacity: chunk,
            ) else {
                throw ArchiveError.bufferAllocationFailed
            }
            while input.framePosition < input.length {
                let more: Bool = try autoreleasepool {
                let remaining = AVAudioFrameCount(
                    min(AVAudioFramePosition(chunk), input.length - input.framePosition),
                )
                try input.read(into: buffer, frameCount: remaining)
                guard buffer.frameLength > 0 else { return false }
                try output.write(from: buffer)
                return true
                }
                if !more { break }
            }
        }

        let verify = try AVAudioFile(forReading: destination)
        guard verify.length == expectedFrames else {
            throw ArchiveError.frameCountMismatch(expected: expectedFrames, actual: verify.length)
        }
        return verify.length
    }
}
