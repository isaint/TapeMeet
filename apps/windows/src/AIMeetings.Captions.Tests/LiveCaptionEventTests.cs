using System.Text.Json.Nodes;
using AIMeetings.Captions;

namespace AIMeetings.Captions.Tests;

/// <summary>
/// The Windows caption stream, in the shape every other client agrees on.
///
/// Until this existed, Windows captions had no segment identity: a partial could only be
/// appended after the partial before it, never replace it. Harmless behind an overlay,
/// wrong the moment the stream reaches a shared meeting journal.
/// </summary>
public sealed class LiveCaptionEventTests
{
    private const string Meeting = "4f1c8a52-6d31-4b0e-9c77-0e2a5b8d3f41";
    private static readonly DateTimeOffset Start =
        new(2026, 8, 24, 9, 0, 0, TimeSpan.Zero);

    private static LiveCaptionEventBuilder Builder(params string[] segmentIds)
    {
        var queue = new Queue<string>(segmentIds.Length > 0
            ? segmentIds
            : ["11111111-1111-4111-8111-111111111111"]);
        var last = "11111111-1111-4111-8111-111111111111";
        return new LiveCaptionEventBuilder(Meeting, Start, newSegmentId: () =>
            last = queue.Count > 0 ? queue.Dequeue() : last);
    }

    private static CaptionEvent Caption(
        string text, bool isFinal, int atMs,
        string channel = CaptionChannels.Microphone, string? speaker = null) =>
        new(channel, text, isFinal, speaker, Start.AddMilliseconds(atMs));

    [Fact]
    public void Partials_of_one_sentence_share_a_segment_and_advance_revisions()
    {
        var builder = Builder();

        var first = builder.Next(Caption("先过", false, 100))!;
        var second = builder.Next(Caption("先过一下", false, 400))!;

        Assert.Equal(first.SegmentId, second.SegmentId);
        Assert.Equal(0, first.Revision);
        Assert.Equal(1, second.Revision);
    }

    [Fact]
    public void The_final_closes_the_segment_it_belongs_to()
    {
        var builder = Builder();

        var partial = builder.Next(Caption("先过", false, 100))!;
        var final = builder.Next(Caption("先过一下路线图。", true, 900))!;

        Assert.Equal(partial.SegmentId, final.SegmentId);
        Assert.Equal(1, final.Revision);
        Assert.True(final.IsFinal);
    }

    [Fact]
    public void The_next_sentence_is_a_new_segment_not_a_new_revision()
    {
        var builder = Builder(
            "11111111-1111-4111-8111-111111111111",
            "22222222-2222-4222-8222-222222222222");

        var final = builder.Next(Caption("先过一下路线图。", true, 900))!;
        var next = builder.Next(Caption("好的", false, 1200))!;

        Assert.NotEqual(final.SegmentId, next.SegmentId);
        Assert.Equal(0, next.Revision);
    }

    [Fact]
    public void Two_people_talking_at_once_do_not_share_a_sentence()
    {
        // Microphone and meeting audio are two speakers. Interleaving them into one
        // segment would give half of each sentence to the other side of the call.
        var builder = Builder(
            "11111111-1111-4111-8111-111111111111",
            "22222222-2222-4222-8222-222222222222");

        var mine = builder.Next(Caption("先过", false, 100))!;
        var theirs = builder.Next(
            Caption("Sure", false, 120, CaptionChannels.MeetingAudio))!;
        var mineAgain = builder.Next(Caption("先过一下", false, 300))!;

        Assert.NotEqual(mine.SegmentId, theirs.SegmentId);
        Assert.Equal(mine.SegmentId, mineAgain.SegmentId);
        Assert.Equal(1, mineAgain.Revision);
        Assert.Equal(CaptionChannels.MeetingAudio, theirs.ChannelId);
    }

    [Fact]
    public void Offsets_are_measured_from_the_media_not_from_the_socket()
    {
        var builder = Builder();

        var partial = builder.Next(Caption("先过", false, 2_000))!;
        var final = builder.Next(Caption("先过一下路线图。", true, 3_500))!;

        Assert.Equal(2_000, partial.MediaOffsetMs);
        Assert.Equal(2_000, final.MediaOffsetMs);
        Assert.Equal(1_500, final.DurationMs);
    }

    [Fact]
    public void A_caption_stamped_before_the_media_start_is_at_the_beginning()
    {
        // Clock resolution, or a provider stamping on receipt. The schema floors the
        // offset at zero, so this is a caption at the start rather than an invalid one.
        var builder = Builder();

        var evt = builder.Next(Caption("喂", false, -50))!;

        Assert.Equal(0, evt.MediaOffsetMs);
        Assert.Equal(0, evt.DurationMs);
    }

    [Fact]
    public void Stopping_a_recording_does_not_leave_a_sentence_open()
    {
        var builder = Builder(
            "11111111-1111-4111-8111-111111111111",
            "22222222-2222-4222-8222-222222222222");

        var interrupted = builder.Next(Caption("先过", false, 100))!;
        builder.Reset();
        var nextMeeting = builder.Next(Caption("大家好", false, 100))!;

        Assert.NotEqual(interrupted.SegmentId, nextMeeting.SegmentId);
        Assert.Equal(0, nextMeeting.Revision);
    }

    [Fact]
    public void An_unknown_channel_produces_no_event_rather_than_an_invented_token()
    {
        Assert.Null(Builder().Next(Caption("hi", false, 0, channel: "Me")));
    }

    [Fact]
    public void A_meeting_id_that_is_not_a_journal_is_refused_at_construction()
    {
        foreach (var bad in new[] { "", "not-a-uuid", "6ba7b810-9dad-11d1-80b4-00c04fd430c8" })
        {
            Assert.Throws<ArgumentException>(
                () => new LiveCaptionEventBuilder(bad, Start));
        }
    }

    [Fact]
    public void A_diarization_label_travels_as_a_session_local_tag()
    {
        var evt = Builder().Next(Caption("先过一下", true, 900, speaker: "Speaker1"))!;
        Assert.Equal("Speaker1", evt.SpeakerTag);
    }

    [Fact]
    public void A_display_label_is_not_a_tag()
    {
        // "Speaker 1" with a space is what a UI renders, not what this field carries.
        // The macOS sanitizer and the runtime's control API have both rejected it since
        // before these contracts existed, so admitting it here would put three
        // enforcement points in disagreement about what a tag is — and a spaced English
        // label reaching the macOS panel renders untranslated in a Chinese UI.
        var evt = Builder().Next(Caption("先过一下", true, 900, speaker: "Speaker 1"))!;
        Assert.Null(evt.SpeakerTag);
    }

    [Fact]
    public void A_label_the_contract_cannot_express_is_dropped_not_reshaped()
    {
        // A mangled tag would silently merge two speakers, which is worse than an
        // unattributed caption.
        foreach (var bad in new[] { "_leading", " leading", "speaker/1", "說話人", new string('a', 65) })
        {
            var evt = Builder().Next(Caption("x", true, 10, speaker: bad))!;
            Assert.Null(evt.SpeakerTag);
        }
    }

    [Fact]
    public void A_person_id_is_not_allowed_to_pose_as_a_session_local_tag()
    {
        // The charset admits a UUID, so this has to be refused by shape. A person_id here
        // is a cross-meeting identity in a field consumers may treat as session-local.
        var evt = Builder().Next(Caption("x", true, 10, speaker: Meeting))!;
        Assert.Null(evt.SpeakerTag);
    }

    [Fact]
    public void The_wire_form_carries_exactly_the_fields_the_schema_allows()
    {
        var evt = Builder().Next(Caption("先过一下路线图。", true, 900, speaker: "Speaker1"))!;

        var json = JsonNode.Parse(evt.ToJson())!.AsObject();

        Assert.Equal(
            new[]
            {
                "authority", "channel_id", "duration_ms", "emitted_at", "is_final",
                "media_offset_ms", "meeting_id", "provider_id", "revision", "segment_id",
                "source", "speaker_tag", "text", "version",
            },
            json.Select(p => p.Key).OrderBy(k => k, StringComparer.Ordinal).ToArray());
        Assert.Equal(1, (int)json["version"]!);
        Assert.Equal("provisional", (string?)json["authority"]);
        Assert.Equal("azure_speech_realtime", (string?)json["source"]);
        Assert.Equal("azure_speech", (string?)json["provider_id"]);
        Assert.Equal("先过一下路线图。", (string?)json["text"]);
    }

    [Fact]
    public void An_absent_optional_field_is_omitted_rather_than_sent_as_null()
    {
        // The schema sets additionalProperties:false and does not allow null for these,
        // so a null would be rejected by the consumer rather than treated as absent.
        var evt = Builder().Next(Caption("先过", false, 100))!;

        var json = JsonNode.Parse(evt.ToJson())!.AsObject();

        Assert.False(json.ContainsKey("speaker_tag"));
        Assert.True(json.ContainsKey("channel_id"));
    }

    [Fact]
    public void Timestamps_carry_a_utc_offset_the_way_rfc3339_requires()
    {
        var evt = Builder().Next(Caption(
            "先过", false, 0))!;

        var emitted = (string)JsonNode.Parse(evt.ToJson())!["emitted_at"]!;

        Assert.EndsWith("+00:00", emitted, StringComparison.Ordinal);
        Assert.True(DateTimeOffset.TryParse(emitted, out _));
    }

    [Fact]
    public void Realtime_output_can_never_claim_to_be_the_transcript_of_record()
    {
        // The one property the whole two-path split rests on.
        Assert.Equal("provisional", LiveCaptionEvent.Authority);
    }
}
