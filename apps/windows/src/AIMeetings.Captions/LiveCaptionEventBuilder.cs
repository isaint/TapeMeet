namespace AIMeetings.Captions;

/// <summary>
/// Gives the caption stream the identity the contract requires.
///
/// Azure's realtime protocol reports a growing hypothesis and then a phrase, and says
/// nothing about which hypotheses belong to which phrase. The overlay never needed to
/// know: it replaced whatever was on screen. A journal does, because a partial that
/// cannot be superseded is appended instead, and a meeting then ends with every
/// half-formed guess preserved beside the sentence that replaced it.
///
/// So this tracker holds one open segment per channel. Every hypothesis on that channel
/// reuses its <c>segment_id</c> and takes the next <c>revision</c>; the phrase closes it
/// with <c>is_final</c>; the hypothesis after that opens a new one. Channels are tracked
/// separately because microphone and meeting audio are two people talking at once, and
/// interleaving them into one segment would attribute half of each sentence to the other
/// side of the call.
/// </summary>
public sealed class LiveCaptionEventBuilder
{
    private sealed class OpenSegment
    {
        public string SegmentId = "";
        public int NextRevision;
        public int StartOffsetMs;
    }

    private readonly string _meetingId;
    private readonly string _providerId;
    private readonly DateTimeOffset _mediaStart;
    private readonly Func<string> _newSegmentId;
    private readonly Dictionary<string, OpenSegment> _open = new(StringComparer.Ordinal);

    /// <param name="meetingId">
    /// The journal these captions belong to. Required, and required to be a UUIDv4: an
    /// event with no meeting is not a caption anybody can read later, and the contract has
    /// no way to express one.
    /// </param>
    /// <param name="mediaStart">
    /// When the recording's media began. <c>media_offset_ms</c> is measured from here, not
    /// from when the caption session connected — the socket opens after audio starts, and
    /// offsets measured from it would drift every caption later by the handshake time and
    /// make citations land on the wrong words.
    /// </param>
    public LiveCaptionEventBuilder(
        string meetingId,
        DateTimeOffset mediaStart,
        string providerId = LiveCaptionEvent.DefaultProviderId,
        Func<string>? newSegmentId = null)
    {
        _meetingId = RequireUuid4(meetingId, nameof(meetingId));
        _mediaStart = mediaStart;
        _providerId = providerId;
        _newSegmentId = newSegmentId ?? (() => Guid.NewGuid().ToString("D"));
    }

    /// <summary>The contract event for one caption from the session, or null if it has none.</summary>
    /// <remarks>
    /// A null return is not an error and not a dropped caption: it means this input cannot
    /// be expressed as a <c>LiveCaptionEvent</c> — an unknown channel — and the alternative
    /// is inventing a channel token that a consumer would then treat as real.
    /// </remarks>
    public LiveCaptionEvent? Next(CaptionEvent caption)
    {
        if (!CaptionChannels.IsKnown(caption.Channel)) return null;

        var offsetMs = OffsetMs(caption.At);
        if (!_open.TryGetValue(caption.Channel, out var segment))
        {
            segment = new OpenSegment
            {
                SegmentId = _newSegmentId(),
                NextRevision = 0,
                StartOffsetMs = offsetMs,
            };
            _open[caption.Channel] = segment;
        }

        var evt = new LiveCaptionEvent(
            MeetingId: _meetingId,
            SegmentId: segment.SegmentId,
            Revision: segment.NextRevision,
            IsFinal: caption.IsFinal,
            ProviderId: _providerId,
            MediaOffsetMs: segment.StartOffsetMs,
            // Measured from the segment's own start, so a consumer can highlight the span
            // this revision covers without needing the revision before it.
            DurationMs: Math.Max(0, offsetMs - segment.StartOffsetMs),
            Text: caption.Text,
            EmittedAt: caption.At,
            ChannelId: caption.Channel,
            SpeakerTag: SpeakerTag(caption.SpeakerId));

        if (caption.IsFinal) _open.Remove(caption.Channel);
        else segment.NextRevision++;

        return evt;
    }

    /// <summary>
    /// Abandon every open segment, because the recording stopped mid-sentence.
    ///
    /// Without this the next recording's first hypothesis would continue a segment from
    /// the previous one — same id, next revision — and a consumer would treat the two
    /// meetings' words as revisions of one sentence.
    /// </summary>
    public void Reset() => _open.Clear();

    private int OffsetMs(DateTimeOffset at)
    {
        var elapsed = (at - _mediaStart).TotalMilliseconds;
        // The schema floors this at zero, and a caption timestamped a few milliseconds
        // before the media start — clock resolution, or a provider stamping on receipt —
        // is a caption at the very beginning, not an invalid event.
        return elapsed <= 0 ? 0 : (int)Math.Min(elapsed, int.MaxValue);
    }

    /// <summary>
    /// Azure's diarization label, if it fits the contract's token shape.
    ///
    /// It is session-local and stays that way: it is never a person, never reused across
    /// meetings, and mapping it to somebody requires SpeakerIdentityEvidence. A label that
    /// does not match the pattern is dropped rather than reshaped, because a mangled tag
    /// would silently merge two speakers.
    ///
    /// A UUID is refused even though the charset admits one. That is the shape of a
    /// person_id, and a person_id here would be a cross-meeting identity smuggled into a
    /// field every consumer is entitled to treat as session-local.
    ///
    /// A spaced "Speaker 1" is a display label, not this field. It is dropped here as it
    /// already is by the macOS sanitizer and by the runtime's control API, so that the
    /// three enforcement points cannot disagree about what a tag is.
    /// </summary>
    private static string? SpeakerTag(string? speakerId)
    {
        if (string.IsNullOrEmpty(speakerId) || speakerId.Length > 64) return null;
        if (!char.IsAsciiLetterOrDigit(speakerId[0])) return null;
        foreach (var c in speakerId)
        {
            if (!char.IsAsciiLetterOrDigit(c) && c != '_' && c != '-') return null;
        }
        return Guid.TryParseExact(speakerId, "D", out _) ? null : speakerId;
    }

    private static string RequireUuid4(string value, string parameter)
    {
        if (!Guid.TryParseExact(value, "D", out var parsed) || parsed.Version != 4)
        {
            throw new ArgumentException(
                $"'{parameter}' must be a UUIDv4 naming an existing meeting journal.",
                parameter);
        }
        return value;
    }
}
