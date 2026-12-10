import Foundation

/// Wire format for Azure Speech's realtime endpoint (the "USP" protocol).
///
/// Split out from the session actor because this half is fully deterministic:
/// bytes in, bytes out, no socket. That makes the part most likely to be wrong —
/// header framing and response parsing — testable without a network, which is
/// the only part of realtime captions that can be verified offline.
///
/// Frames are either text (`<2-byte big-endian header length><ASCII headers><body>`)
/// or binary (same shape, body is raw PCM).
public enum AzureSpeechUSP {
    /// What the service told us, reduced to what captions care about.
    enum Message: Equatable {
        /// In-progress text for the current utterance; replaces the last partial.
        ///
        /// Deliberately carries no speaker: the service reports `Unknown` on
        /// every hypothesis, so there is nothing to carry. Encoding that in the
        /// type rather than leaving it to each caller to skip means a future
        /// consumer cannot accidentally render a speaker that flips the moment
        /// the phrase settles.
        case hypothesis(String)
        /// The utterance is settled and won't change. `speakerID` is the
        /// service's diarization label (`Guest-1`, `Guest-2`, …), or nil when
        /// diarization is off or the service reported `Unknown`.
        case phrase(String, speakerID: String? = nil)
        /// Speech stopped; the service is about to close the turn.
        case turnEnd
        /// Anything we don't act on (`turn.start`, `speech.startDetected`, …),
        /// kept as a case so callers can log rather than guess.
        case other(path: String)
    }

    /// 16 kHz mono PCM16 — the only format the realtime endpoint accepts here,
    /// and what the live capture path already produces after normalization.
    static let sampleRate = 16000

    /// Azure requires a dashless, lowercase UUID for `X-RequestId`; a standard
    /// `UUID().uuidString` is rejected during the handshake.
    static func requestID(_ uuid: UUID = UUID()) -> String {
        uuid.uuidString.replacingOccurrences(of: "-", with: "").lowercased()
    }

    /// Frame a text message. `headers` are emitted in the given order because
    /// the service reads `Path` first.
    static func textFrame(headers: [(String, String)], body: String) -> Data {
        let headerText = headers.map { "\($0.0):\($0.1)\r\n" }.joined()
        var data = Data()
        data.append(bigEndianLength(headerText.utf8.count))
        data.append(Data(headerText.utf8))
        data.append(Data(body.utf8))
        return data
    }

    /// Frame a chunk of audio. An empty `payload` is the end-of-stream marker
    /// that tells the service to finalize the current utterance.
    static func audioFrame(requestID: String, payload: Data) -> Data {
        let headerText = "Path:audio\r\nX-RequestId:\(requestID)\r\n"
            + "Content-Type:audio/x-wav\r\n"
        var data = Data()
        data.append(bigEndianLength(headerText.utf8.count))
        data.append(Data(headerText.utf8))
        data.append(payload)
        return data
    }

    /// The `speech.config` frame that must precede any audio.
    static func speechConfigFrame(requestID: String) -> Data {
        let body = #"{"context":{"system":{"name":"TapeMeet"}}}"#
        return textFrame(
            headers: [("Path", "speech.config"), ("X-RequestId", requestID),
                      ("Content-Type", "application/json")],
            body: body,
        )
    }

    /// The `speech.context` frame that turns on speaker diarization.
    ///
    /// Sent after `speech.config` and before any audio. Without it the service
    /// transcribes happily but reports no speaker at all, which is what made
    /// captions fall back to a per-channel label ("我" / "对方") regardless of
    /// who was talking.
    ///
    /// Two details are load-bearing, both established by probing the live
    /// service rather than from documentation:
    ///
    /// - `audioSessionId` is mandatory whenever diarization is on. Omitting it
    ///   does not degrade to no-diarization; the service closes the socket with
    ///   1007 and `With Speaker Diarization, AudioSessionId must be ...`.
    /// - `phraseOutput.format = Detailed` is what makes the service actually
    ///   separate voices. With it omitted only `Guest-1` ever came back on
    ///   two-speaker audio — one label for everyone is indistinguishable from
    ///   working, which is the worst way for this to fail.
    ///
    /// - Parameter audioSessionId: stable for the lifetime of one socket. The
    ///   service scopes its voice clustering to this id, so reusing one across
    ///   sessions would blend unrelated meetings.
    static func speechContextFrame(requestID: String, audioSessionId: String, phrases: [String] = []) -> Data {
        var ctx: [String: Any] = [
            "phraseDetection": ["speakerDiarization": ["mode": "Anonymous", "audioSessionId": audioSessionId]],
            "phraseOutput": ["format": "Detailed"],
        ]
        if !phrases.isEmpty {
            // Speech SDK 的 PhraseListGrammar 在线上就是 dgi.Groups[].Items[].Text（专有名词偏置）
            ctx["dgi"] = ["Groups": [["Type": "Generic", "Items": phrases.prefix(500).map { ["Text": $0] }]]]
        }
        let body = String(decoding: (try? JSONSerialization.data(withJSONObject: ctx)) ?? Data("{}".utf8), as: UTF8.self)
        return textFrame(
            headers: [("Path", "speech.context"), ("X-RequestId", requestID),
                      ("Content-Type", "application/json")],
            body: body,
        )
    }

    /// Convert normalized float samples to the little-endian PCM16 the service
    /// expects. Values outside [-1, 1] are clamped rather than allowed to wrap,
    /// which would turn a loud passage into noise.
    static func pcm16(_ samples: [Float]) -> Data {
        var data = Data(capacity: samples.count * 2)
        for sample in samples {
            let clamped = max(-1.0, min(1.0, sample))
            let value = Int16(clamped * 32767)
            data.append(UInt8(truncatingIfNeeded: value))
            data.append(UInt8(truncatingIfNeeded: value >> 8))
        }
        return data
    }

    /// Parse a text frame from the service. Returns nil when the frame is
    /// malformed (truncated header, unparseable length) rather than guessing.
    static func parse(_ text: String) -> Message? {
        guard let (path, body) = split(text) else { return nil }

        switch path {
        case "speech.hypothesis":
            return jsonText(body, key: "Text").map(Message.hypothesis)

        case "speech.phrase":
            // A no-match phrase carries an empty `DisplayText`; treat it as a
            // non-event so an utterance isn't finalized as blank.
            guard let display = jsonText(body, key: "DisplayText"),
                  !display.isEmpty else { return .other(path: path) }
            return .phrase(display, speakerID: speakerID(body))

        case "turn.end":
            return .turnEnd

        default:
            return .other(path: path)
        }
    }

    /// The diarization label on a settled phrase, or nil when there isn't a
    /// usable one.
    ///
    /// `Unknown` is the service saying it could not attribute the utterance —
    /// it is an absence, not a speaker. Mapping it to nil here stops it from
    /// reaching the UI as a literal name, and lets the caller fall through to
    /// whatever it would have used without diarization.
    private static func speakerID(_ body: String) -> String? {
        guard let raw = jsonText(body, key: "SpeakerId"),
              !raw.isEmpty,
              raw.caseInsensitiveCompare("Unknown") != .orderedSame
        else { return nil }
        return raw
    }

    /// The diarization label exactly as the service sent it, for logging.
    ///
    /// `speakerID(_:)` folds "the service could not attribute this" and "the
    /// field wasn't there" into the same nil, and `LiveCaptionSpeaker` folds
    /// `Guest-1` and nil into the same name. Both are deliberate, and both mean
    /// a caption reading "Me" cannot tell you which of the three happened — so
    /// diagnostics have to read the wire value rather than the parsed one.
    ///
    /// The distinction that matters is `<unknown>` versus the rest: whether a
    /// *final* phrase ever carries `Unknown` is what decides if anchoring
    /// `Guest-1` to the bare channel label is safe.
    static func speakerIDDiagnostic(_ text: String) -> String {
        guard let (_, body) = split(text) else { return "<unparsed>" }
        guard let raw = jsonText(body, key: "SpeakerId") else { return "<none>" }
        guard !raw.isEmpty else { return "<empty>" }
        return raw
    }

    /// Split a text frame into its `Path` header and JSON body.
    private static func split(_ text: String) -> (path: String, body: String)? {
        guard let separator = text.range(of: "\r\n\r\n") else { return nil }
        let headerText = String(text[text.startIndex ..< separator.lowerBound])
        let body = String(text[separator.upperBound...])
        var path = ""
        for line in headerText.components(separatedBy: "\r\n") {
            guard let colon = line.firstIndex(of: ":") else { continue }
            let name = line[line.startIndex ..< colon].lowercased()
            guard name == "path" else { continue }
            path = String(line[line.index(after: colon)...])
                .trimmingCharacters(in: .whitespaces)
        }
        guard !path.isEmpty else { return nil }
        return (path, body)
    }

    private static func jsonText(_ body: String, key: String) -> String? {
        guard let data = body.data(using: .utf8),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return nil }
        return object[key] as? String
    }

    private static func bigEndianLength(_ count: Int) -> Data {
        Data([UInt8(truncatingIfNeeded: count >> 8), UInt8(truncatingIfNeeded: count)])
    }

    /// 第一帧音频前必须先发一个 WAV 头（16 kHz 单声道 16 位），之后才是裸 PCM。
    static func wavHeader(sampleRate: Int = 16000) -> Data {
        var d = Data()
        func u32(_ v: UInt32) { var x = v.littleEndian; d.append(Data(bytes: &x, count: 4)) }
        func u16(_ v: UInt16) { var x = v.littleEndian; d.append(Data(bytes: &x, count: 2)) }
        d.append(Data("RIFF".utf8)); u32(0); d.append(Data("WAVEfmt ".utf8)); u32(16); u16(1); u16(1)
        u32(UInt32(sampleRate)); u32(UInt32(sampleRate * 2)); u16(2); u16(16); d.append(Data("data".utf8)); u32(0)
        return d
    }
}
