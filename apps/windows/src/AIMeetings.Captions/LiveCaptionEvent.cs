using System.Globalization;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace AIMeetings.Captions;

/// <summary>
/// One revision of one caption segment, in the shape <c>LiveCaptionEvent v1</c> defines.
///
/// The Windows client already had captions: <see cref="CaptionEvent"/> carried text, a
/// channel and an <c>IsFinal</c> flag straight to the overlay. What it did not carry was
/// identity. Without a <c>segment_id</c> a partial cannot be superseded by the next
/// partial — only appended after it — and without a <c>revision</c> two partials that
/// arrive out of order cannot be ordered. That is invisible while the overlay is the only
/// consumer, because a human reading a scrolling window forgives both. It stops being
/// invisible the moment the caption stream is written to a meeting journal that macOS
/// also writes to, which is the whole point of having a contract.
///
/// <c>authority</c> is pinned to <c>provisional</c> by the schema and therefore by this
/// type: realtime output is captions, never the transcript of record. The fast
/// transcription path produces the transcript, and its segments are a different contract.
/// </summary>
public sealed record LiveCaptionEvent(
    string MeetingId,
    string SegmentId,
    int Revision,
    bool IsFinal,
    string ProviderId,
    int MediaOffsetMs,
    int DurationMs,
    string Text,
    DateTimeOffset EmittedAt,
    string? ChannelId = null,
    string? SpeakerTag = null)
{
    public const string Authority = "provisional";
    public const string Source = "azure_speech_realtime";
    public const string DefaultProviderId = "azure_speech";

    /// <summary>The wire form, with property names exactly as the schema spells them.</summary>
    /// <remarks>
    /// Built by hand rather than by attribute-driven serialization because the schema sets
    /// <c>additionalProperties: false</c>: a field added to this record for the app's own
    /// convenience would be rejected by every consumer, and the failure would arrive at the
    /// runtime rather than here. Optional fields are omitted rather than sent as null for
    /// the same reason.
    /// </remarks>
    public JsonObject ToContract()
    {
        var payload = new JsonObject
        {
            ["version"] = 1,
            ["meeting_id"] = MeetingId,
            ["segment_id"] = SegmentId,
            ["revision"] = Revision,
            ["is_final"] = IsFinal,
            ["authority"] = Authority,
            ["source"] = Source,
            ["provider_id"] = ProviderId,
            ["media_offset_ms"] = MediaOffsetMs,
            ["duration_ms"] = DurationMs,
            ["text"] = Text,
            ["emitted_at"] = EmittedAt.ToUniversalTime()
                .ToString("yyyy-MM-dd'T'HH:mm:ss.fff'+00:00'", CultureInfo.InvariantCulture),
        };
        if (ChannelId is not null) payload["channel_id"] = ChannelId;
        if (SpeakerTag is not null) payload["speaker_tag"] = SpeakerTag;
        return payload;
    }

    public string ToJson() => ToContract().ToJsonString(new JsonSerializerOptions
    {
        Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
    });
}
