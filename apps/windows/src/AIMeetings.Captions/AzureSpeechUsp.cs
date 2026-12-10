using System.Text;
using System.Text.Json;

namespace AIMeetings.Captions;

/// <summary>
/// What the realtime service told us, reduced to what captions care about.
/// </summary>
public abstract record SpeechMessage
{
    private SpeechMessage() { }

    /// <summary>
    /// In-progress text for the current utterance; replaces the last partial.
    ///
    /// Deliberately carries no speaker: the service reports <c>Unknown</c> on every
    /// hypothesis, so there is nothing to carry. Encoding that in the type rather than
    /// leaving each caller to skip it means a future consumer cannot accidentally render
    /// a speaker that flips the moment the phrase settles.
    /// </summary>
    public sealed record Hypothesis(string Text) : SpeechMessage;

    /// <summary>
    /// The utterance is settled and will not change. <paramref name="SpeakerId"/> is the
    /// service's diarization label (<c>Guest-1</c>, <c>Guest-2</c>, …), or null when
    /// diarization is off or the service reported <c>Unknown</c>.
    /// </summary>
    public sealed record Phrase(string Text, string? SpeakerId) : SpeechMessage;

    /// <summary>Speech stopped; the service is about to close the turn.</summary>
    public sealed record TurnEnd : SpeechMessage;

    /// <summary>
    /// Anything we do not act on (<c>turn.start</c>, <c>speech.startDetected</c>, …), kept
    /// as a case so callers can log rather than guess.
    /// </summary>
    public sealed record Other(string Path) : SpeechMessage;
}

/// <summary>
/// Wire format for Azure Speech's realtime endpoint (the "USP" protocol).
///
/// Split out from the session because this half is fully deterministic: bytes in, bytes
/// out, no socket. That makes the part most likely to be wrong — header framing and
/// response parsing — testable without a network, which is the only part of realtime
/// captions that can be verified offline.
///
/// Frames are either text (<c>&lt;2-byte big-endian header length&gt;&lt;ASCII
/// headers&gt;&lt;body&gt;</c>) or binary (same shape, body is raw PCM).
/// </summary>
public static class AzureSpeechUsp
{
    /// <summary>
    /// 16 kHz mono PCM16 — the only format the realtime endpoint accepts here, and what
    /// the capture path already produces after normalization.
    /// </summary>
    public const int SampleRate = 16_000;

    /// <summary>
    /// Azure requires a dashless, lowercase UUID for <c>X-RequestId</c>; a standard
    /// hyphenated GUID is rejected during the handshake.
    /// </summary>
    public static string RequestId() => RequestId(Guid.NewGuid());

    public static string RequestId(Guid value) => value.ToString("N");

    /// <summary>
    /// Frame a text message. Headers are emitted in the given order because the service
    /// reads <c>Path</c> first.
    /// </summary>
    public static byte[] TextFrame(IReadOnlyList<KeyValuePair<string, string>> headers, string body)
    {
        var builder = new StringBuilder();
        foreach (var header in headers) builder.Append(header.Key).Append(':').Append(header.Value).Append("\r\n");
        var headerBytes = Encoding.UTF8.GetBytes(builder.ToString());
        var bodyBytes = Encoding.UTF8.GetBytes(body);
        var frame = new byte[2 + headerBytes.Length + bodyBytes.Length];
        WriteBigEndianLength(frame, headerBytes.Length);
        headerBytes.CopyTo(frame, 2);
        bodyBytes.CopyTo(frame, 2 + headerBytes.Length);
        return frame;
    }

    /// <summary>
    /// Frame a chunk of audio. An empty <paramref name="payload"/> is the end-of-stream
    /// marker that tells the service to finalize the current utterance.
    /// </summary>
    public static byte[] AudioFrame(string requestId, ReadOnlySpan<byte> payload)
    {
        var headerBytes = Encoding.UTF8.GetBytes(
            $"Path:audio\r\nX-RequestId:{requestId}\r\nContent-Type:audio/x-wav\r\n");
        var frame = new byte[2 + headerBytes.Length + payload.Length];
        WriteBigEndianLength(frame, headerBytes.Length);
        headerBytes.CopyTo(frame, 2);
        payload.CopyTo(frame.AsSpan(2 + headerBytes.Length));
        return frame;
    }

    /// <summary>The <c>speech.config</c> frame that must precede any audio.</summary>
    public static byte[] SpeechConfigFrame(string requestId) => TextFrame(
        [
            new("Path", "speech.config"),
            new("X-RequestId", requestId),
            new("Content-Type", "application/json")
        ],
        """{"context":{"system":{"name":"AIMeetings"}}}""");

    /// <summary>
    /// The <c>speech.context</c> frame that turns on speaker diarization.
    ///
    /// Sent after <c>speech.config</c> and before any audio. Without it the service
    /// transcribes happily but reports no speaker at all, which is what makes captions
    /// fall back to a per-channel label regardless of who is talking.
    ///
    /// Two details are load-bearing, both established against the live service rather than
    /// from documentation:
    /// <list type="bullet">
    /// <item><c>audioSessionId</c> is mandatory whenever diarization is on. Omitting it
    /// does not degrade to no-diarization; the service closes the socket with 1007.</item>
    /// <item><c>phraseOutput.format = Detailed</c> is what makes the service actually
    /// separate voices. With it omitted only <c>Guest-1</c> ever comes back on
    /// two-speaker audio — one label for everyone is indistinguishable from working,
    /// which is the worst way for this to fail.</item>
    /// </list>
    /// </summary>
    /// <param name="audioSessionId">
    /// Stable for the lifetime of one socket. The service scopes its voice clustering to
    /// this id, so reusing one across sessions would blend unrelated meetings.
    /// </param>
    public static byte[] SpeechContextFrame(string requestId, string audioSessionId) => TextFrame(
        [
            new("Path", "speech.context"),
            new("X-RequestId", requestId),
            new("Content-Type", "application/json")
        ],
        "{\"phraseDetection\":{\"speakerDiarization\":{\"mode\":\"Anonymous\",\"audioSessionId\":\""
        + audioSessionId
        + "\"}},\"phraseOutput\":{\"format\":\"Detailed\"}}");

    /// <summary>
    /// Convert normalized float samples to the little-endian PCM16 the service expects.
    /// Values outside [-1, 1] are clamped rather than allowed to wrap, which would turn a
    /// loud passage into noise.
    /// </summary>
    public static byte[] Pcm16(ReadOnlySpan<float> samples)
    {
        var bytes = new byte[samples.Length * 2];
        for (var i = 0; i < samples.Length; i++)
        {
            var value = (short)(Math.Clamp(samples[i], -1f, 1f) * 32767);
            bytes[i * 2] = (byte)(value & 0xFF);
            bytes[(i * 2) + 1] = (byte)((value >> 8) & 0xFF);
        }
        return bytes;
    }

    /// <summary>
    /// Parse a text frame from the service. Returns null when the frame is malformed
    /// (no <c>Path</c> header, no header/body separator) rather than guessing.
    /// </summary>
    public static SpeechMessage? Parse(string text)
    {
        var (path, body) = Split(text);
        if (path is null) return null;
        switch (path)
        {
            case "speech.hypothesis":
                var partial = JsonText(body, "Text");
                return partial is null ? null : new SpeechMessage.Hypothesis(partial);

            case "speech.phrase":
                // A no-match phrase carries an empty DisplayText; treat it as a non-event
                // so an utterance is not finalized as blank.
                var display = JsonText(body, "DisplayText");
                if (string.IsNullOrEmpty(display)) return new SpeechMessage.Other(path);
                return new SpeechMessage.Phrase(display, SpeakerId(body));

            case "turn.end":
                return new SpeechMessage.TurnEnd();

            default:
                return new SpeechMessage.Other(path);
        }
    }

    /// <summary>
    /// The diarization label exactly as the service sent it, for logging.
    ///
    /// <see cref="Parse"/> folds "the service could not attribute this" and "the field was
    /// not there" into the same null, so diagnostics have to read the wire value rather
    /// than the parsed one: whether a final phrase ever carries <c>Unknown</c> is what
    /// decides whether anchoring <c>Guest-1</c> to a bare channel label is safe.
    /// </summary>
    public static string SpeakerIdDiagnostic(string text)
    {
        var (path, body) = Split(text);
        if (path is null) return "<unparsed>";
        var raw = JsonText(body, "SpeakerId");
        if (raw is null) return "<none>";
        return raw.Length == 0 ? "<empty>" : raw;
    }

    /// <summary>
    /// The diarization label on a settled phrase, or null when there is not a usable one.
    ///
    /// <c>Unknown</c> is the service saying it could not attribute the utterance — it is
    /// an absence, not a speaker. Mapping it to null here stops it from reaching the UI as
    /// a literal name, and lets the caller fall through to whatever it would have used
    /// without diarization.
    /// </summary>
    private static string? SpeakerId(string body)
    {
        var raw = JsonText(body, "SpeakerId");
        if (string.IsNullOrEmpty(raw)) return null;
        return raw.Equals("Unknown", StringComparison.OrdinalIgnoreCase) ? null : raw;
    }

    /// <summary>Split a text frame into its <c>Path</c> header and JSON body.</summary>
    private static (string? Path, string Body) Split(string text)
    {
        var separator = text.IndexOf("\r\n\r\n", StringComparison.Ordinal);
        if (separator < 0) return (null, string.Empty);
        var headerText = text[..separator];
        var body = text[(separator + 4)..];
        foreach (var line in headerText.Split("\r\n"))
        {
            var colon = line.IndexOf(':', StringComparison.Ordinal);
            if (colon < 0) continue;
            if (!line[..colon].Equals("path", StringComparison.OrdinalIgnoreCase)) continue;
            var path = line[(colon + 1)..].Trim();
            return (path.Length == 0 ? null : path, body);
        }
        return (null, body);
    }

    private static string? JsonText(string body, string key)
    {
        try
        {
            using var document = JsonDocument.Parse(body);
            if (document.RootElement.ValueKind != JsonValueKind.Object) return null;
            return document.RootElement.TryGetProperty(key, out var value) && value.ValueKind == JsonValueKind.String
                ? value.GetString()
                : null;
        }
        catch (JsonException)
        {
            return null;
        }
    }

    private static void WriteBigEndianLength(byte[] frame, int length)
    {
        frame[0] = (byte)((length >> 8) & 0xFF);
        frame[1] = (byte)(length & 0xFF);
    }
}
