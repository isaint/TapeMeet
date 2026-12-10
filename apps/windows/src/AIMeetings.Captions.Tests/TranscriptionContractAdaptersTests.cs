using System.Text.Json;
using System.Text.Json.Nodes;
using AIMeetings.Captions.Contracts.V1;
using ReferenceLiveCaptionEvent = AIMeetings.Captions.Contracts.V1.LiveCaptionEvent;

namespace AIMeetings.Captions.Tests;

public sealed class TranscriptionContractAdaptersTests
{
    [Fact]
    public void Canonical_fixtures_decode_and_round_trip()
    {
        foreach (var name in new[]
        {
            "provider-capabilities-v1-azure-speech-realtime",
            "provider-capabilities-v1-azure-speech-fast",
            "provider-capabilities-v1-azure-openai-audio-transcription",
            "provider-capabilities-v1-azure-openai-realtime"
        })
        {
            RoundTrip<ProviderCapabilities>(name);
        }

        RoundTrip<FinalTranscriptSegment>("final-transcript-segment-v1-valid");
        RoundTrip<SpeakerIdentityEvidence>("speaker-identity-evidence-v1-valid");
        RoundTrip<TranscriptionError>("transcription-error-v1-valid");
        RoundTrip<TranscriptionLifecycle>("transcription-lifecycle-v1-valid");
        RoundTrip<MeetingContextEvent>("meeting-context-event-v1-valid");

        var events = TranscriptionContractJson.Deserialize<ReferenceLiveCaptionEvent[]>(Fixture("live-caption-events-v1-valid"));
        Assert.Equal(events, TranscriptionContractJson.Deserialize<ReferenceLiveCaptionEvent[]>(
            TranscriptionContractJson.Serialize(events)));
        _ = new LiveCaptionSequence(events);
    }

    [Fact]
    public void Unknown_nested_properties_are_rejected()
    {
        var node = FixtureNode("transcription-lifecycle-v1-valid");
        node["realtime"]!["metrics"]!["raw_exception"] = "must not cross the boundary";
        Assert.Throws<JsonException>(() => TranscriptionContractJson.Deserialize<TranscriptionLifecycle>(node.ToJsonString()));
    }

    [Fact]
    public void Missing_nullable_and_null_required_properties_are_rejected()
    {
        var missing = FixtureNode("transcription-error-v1-valid");
        missing.Remove("retry_after_ms");
        Assert.Throws<JsonException>(() => TranscriptionContractJson.Deserialize<TranscriptionError>(missing.ToJsonString()));

        var nullString = FixtureNode("transcription-error-v1-valid");
        nullString["public_message"] = null;
        Assert.Throws<JsonException>(() => TranscriptionContractJson.Deserialize<TranscriptionError>(nullString.ToJsonString()));
    }

    [Theory]
    [InlineData("future_provider")]
    public void Extensible_provider_id_is_preserved(string provider)
    {
        var node = FixtureNode("provider-capabilities-v1-azure-speech-realtime");
        node["provider_id"] = provider;
        Assert.Equal(
            provider,
            TranscriptionContractJson.Deserialize<ProviderCapabilities>(node.ToJsonString()).ProviderId.Value);
    }

    [Theory]
    [InlineData("provider-capabilities-v1-azure-speech-realtime", "azure_speech_fast")]
    [InlineData("provider-capabilities-v1-azure-speech-realtime", "azure_openai_audio_transcription")]
    [InlineData("provider-capabilities-v1-azure-speech-fast", "azure_speech_realtime")]
    [InlineData("provider-capabilities-v1-azure-speech-fast", "azure_openai_realtime")]
    public void Reserved_provider_ids_cannot_cross_lanes(string fixture, string provider)
    {
        var node = FixtureNode(fixture);
        node["provider_id"] = provider;
        Assert.Throws<JsonException>(() =>
            TranscriptionContractJson.Deserialize<ProviderCapabilities>(node.ToJsonString()));
    }

    [Fact]
    public void Reserved_provider_ids_match_event_lane()
    {
        var live = JsonNode.Parse(Fixture("live-caption-events-v1-valid"))!.AsArray()[0]!.AsObject();
        live["provider_id"] = "azure_speech_fast";
        Assert.Throws<JsonException>(() =>
            TranscriptionContractJson.Deserialize<ReferenceLiveCaptionEvent>(live.ToJsonString()));

        var final = FixtureNode("final-transcript-segment-v1-valid");
        final["provider_id"] = "azure_openai_realtime";
        Assert.Throws<JsonException>(() =>
            TranscriptionContractJson.Deserialize<FinalTranscriptSegment>(final.ToJsonString()));

        var error = FixtureNode("transcription-error-v1-valid");
        error["provider_id"] = "azure_speech_fast";
        Assert.Throws<JsonException>(() =>
            TranscriptionContractJson.Deserialize<TranscriptionError>(error.ToJsonString()));

        foreach (var (lane, provider) in new[]
        {
            ("realtime", "azure_speech_fast"),
            ("fast", "azure_openai_realtime")
        })
        {
            var lifecycle = FixtureNode("transcription-lifecycle-v1-valid");
            lifecycle[lane]!["provider_id"] = provider;
            Assert.Throws<JsonException>(() =>
                TranscriptionContractJson.Deserialize<TranscriptionLifecycle>(lifecycle.ToJsonString()));
        }
    }

    [Fact]
    public void Final_segment_carries_fast_session_provenance()
    {
        var final = FixtureNode("final-transcript-segment-v1-valid");
        var lifecycle = FixtureNode("transcription-lifecycle-v1-valid");
        Assert.Equal(
            lifecycle["fast"]!["session_id"]!.GetValue<string>(),
            final["session_id"]!.GetValue<string>());
        final.Remove("session_id");
        Assert.Throws<JsonException>(() =>
            TranscriptionContractJson.Deserialize<FinalTranscriptSegment>(final.ToJsonString()));
    }

    [Theory]
    [InlineData("Azure_speech")]
    [InlineData("_provider")]
    [InlineData("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")]
    public void Invalid_provider_pattern_is_rejected(string provider)
    {
        var node = FixtureNode("provider-capabilities-v1-azure-speech-realtime");
        node["provider_id"] = provider;
        Assert.Throws<JsonException>(() => TranscriptionContractJson.Deserialize<ProviderCapabilities>(node.ToJsonString()));
    }

    [Fact]
    public void Future_provider_is_preserved_on_live_events()
    {
        var node = JsonNode.Parse(Fixture("live-caption-events-v1-valid"))!.AsArray()[0]!.AsObject();
        node["provider_id"] = "future_provider";
        Assert.Equal(
            "future_provider",
            TranscriptionContractJson.Deserialize<ReferenceLiveCaptionEvent>(node.ToJsonString()).ProviderId.Value);
    }

    [Theory]
    [InlineData("66666666-6666-1666-8666-666666666666")]
    [InlineData("66666666-6666-4666-7666-666666666666")]
    [InlineData("66666666-6666-4666-8666-66666666666A")]
    public void Invalid_uuid_v4_is_rejected(string value)
    {
        var node = FixtureNode("transcription-error-v1-valid");
        node["error_id"] = value;
        Assert.Throws<JsonException>(() => TranscriptionContractJson.Deserialize<TranscriptionError>(node.ToJsonString()));
    }

    [Theory]
    [InlineData("2026-W17-1T10:00:05Z")]
    [InlineData("20260420T100005Z")]
    [InlineData("2026-02-30T10:00:05Z")]
    [InlineData("2026-04-20T10:00:60Z")]
    public void Non_RFC3339_timestamp_is_rejected(string value)
    {
        var node = FixtureNode("transcription-error-v1-valid");
        node["occurred_at"] = value;
        Assert.Throws<JsonException>(() => TranscriptionContractJson.Deserialize<TranscriptionError>(node.ToJsonString()));
    }

    [Theory]
    [InlineData("Realtime")]
    [InlineData(" realtime")]
    [InlineData("realtime ")]
    [InlineData("unknown")]
    public void Enum_strings_require_exact_ordinal_wire_value(string value)
    {
        var node = FixtureNode("provider-capabilities-v1-azure-speech-realtime");
        node["mode"] = value;
        Assert.Throws<JsonException>(() => TranscriptionContractJson.Deserialize<ProviderCapabilities>(node.ToJsonString()));
    }

    [Fact]
    public void Numeric_and_missing_enum_values_are_rejected()
    {
        var numeric = FixtureNode("provider-capabilities-v1-azure-speech-realtime");
        numeric["mode"] = 0;
        Assert.Throws<JsonException>(() => TranscriptionContractJson.Deserialize<ProviderCapabilities>(numeric.ToJsonString()));

        var missing = FixtureNode("provider-capabilities-v1-azure-speech-realtime");
        missing.Remove("mode");
        Assert.Throws<JsonException>(() => TranscriptionContractJson.Deserialize<ProviderCapabilities>(missing.ToJsonString()));
    }

    [Theory]
    [InlineData("realtime", 0)]
    [InlineData("realtime", 300000)]
    [InlineData("fast", 0)]
    [InlineData("fast", 3600000)]
    public void Retry_delay_accepts_lane_boundaries(string lane, long value)
    {
        var node = LifecycleWithRetryDelay(lane, value);
        _ = TranscriptionContractJson.Deserialize<TranscriptionLifecycle>(node.ToJsonString());
    }

    [Theory]
    [InlineData("realtime", -1)]
    [InlineData("realtime", 300001)]
    [InlineData("fast", -1)]
    [InlineData("fast", 3600001)]
    public void Retry_delay_rejects_outside_lane_bounds(string lane, long value)
    {
        var node = LifecycleWithRetryDelay(lane, value);
        Assert.Throws<JsonException>(() => TranscriptionContractJson.Deserialize<TranscriptionLifecycle>(node.ToJsonString()));
    }

    [Fact]
    public void Reversed_timestamp_is_rejected_and_final_provider_remains_extensible()
    {
        var reversed = FixtureNode("final-transcript-segment-v1-valid");
        reversed["media_end_ms"] = 1249;
        Assert.Throws<JsonException>(() => TranscriptionContractJson.Deserialize<FinalTranscriptSegment>(reversed.ToJsonString()));

        var future = FixtureNode("final-transcript-segment-v1-valid");
        future["provider_id"] = "future_provider";
        Assert.Equal(
            "future_provider",
            TranscriptionContractJson.Deserialize<FinalTranscriptSegment>(future.ToJsonString()).ProviderId.Value);
    }

    [Fact]
    public void Sequence_locks_channel_identity_revision_and_final_state()
    {
        var source = JsonNode.Parse(Fixture("live-caption-events-v1-valid"))!.AsArray();
        foreach (var mutate in new Action<JsonArray>[]
        {
            values => values[1]!["channel"] = "microphone",
            values => values[1]!["revision"] = 0,
            values => values[1]!["meeting_id"] = "99999999-9999-4999-8999-999999999999",
            values =>
            {
                var second = values[1]!.DeepClone();
                values[1] = values[2]!.DeepClone();
                values[2] = second;
            }
        })
        {
            var changed = source.DeepClone().AsArray();
            mutate(changed);
            var events = TranscriptionContractJson.Deserialize<ReferenceLiveCaptionEvent[]>(changed.ToJsonString());
            Assert.Throws<JsonException>(() => new LiveCaptionSequence(events));
        }
    }

    [Theory]
    [InlineData("/private/capture.png", 1250)]
    [InlineData("../capture.png", 1250)]
    [InlineData("data:image/png;base64,AAAA", 1250)]
    [InlineData("screens/capture.png", 1251)]
    public void Screenshot_privacy_boundaries_are_enforced(string path, long payloadOffset)
    {
        var node = FixtureNode("meeting-context-event-v1-valid");
        node["event_type"] = "screenshot";
        node["payload"] = new JsonObject
        {
            ["asset_relative_path"] = path,
            ["sha256"] = new string('a', 64),
            ["width_px"] = 1280,
            ["height_px"] = 720,
            ["media_offset_ms"] = payloadOffset,
            ["user_triggered"] = true,
            ["confirmed"] = true,
            ["default_ai_share"] = false
        };
        Assert.Throws<JsonException>(() => TranscriptionContractJson.Deserialize<MeetingContextEvent>(node.ToJsonString()));
    }

    [Fact]
    public void Valid_screenshot_decodes_but_base64_property_is_rejected()
    {
        var node = ScreenshotNode("screens/capture.png", 1250);
        _ = TranscriptionContractJson.Deserialize<MeetingContextEvent>(node.ToJsonString());
        node["payload"]!["base64"] = "AAAA";
        Assert.Throws<JsonException>(() => TranscriptionContractJson.Deserialize<MeetingContextEvent>(node.ToJsonString()));
    }

    [Theory]
    [InlineData("NaN")]
    [InlineData("Infinity")]
    [InlineData("1e999")]
    public void Non_finite_numbers_are_rejected(string value)
    {
        var json = Fixture("speaker-identity-evidence-v1-valid")
            .Replace("\"confidence\": null", $"\"confidence\": {value}", StringComparison.Ordinal);
        Assert.Throws<JsonException>(() => TranscriptionContractJson.Deserialize<SpeakerIdentityEvidence>(json));
    }

    [Fact]
    public void Counters_preserve_64_bit_values_and_reject_beyond_JSON_safe_range()
    {
        var maximum = FixtureNode("transcription-lifecycle-v1-valid");
        maximum["realtime"]!["metrics"]!["frames_accepted"] = 9_007_199_254_740_991L;
        Assert.Equal(
            9_007_199_254_740_991L,
            TranscriptionContractJson.Deserialize<TranscriptionLifecycle>(maximum.ToJsonString())
                .Realtime.Metrics.FramesAccepted);

        maximum["realtime"]!["metrics"]!["frames_accepted"] = 9_007_199_254_740_992L;
        Assert.Throws<JsonException>(() => TranscriptionContractJson.Deserialize<TranscriptionLifecycle>(maximum.ToJsonString()));
    }

    [Fact]
    public void Conversion_reuses_existing_caption_event()
    {
        var events = TranscriptionContractJson.Deserialize<ReferenceLiveCaptionEvent[]>(Fixture("live-caption-events-v1-valid"));
        var caption = events[2].ToCaptionEvent("Me", "Meeting");
        Assert.Equal("Meeting", caption.Channel);
        Assert.Equal("Good morning.", caption.Text);
        Assert.True(caption.IsFinal);
        Assert.Equal("Guest-1", caption.SpeakerId);
    }

    [Fact]
    public void Partial_conversion_never_exposes_speaker()
    {
        var node = JsonNode.Parse(Fixture("live-caption-events-v1-valid"))!.AsArray()[0]!.AsObject();
        node["speaker"] = new JsonObject
        {
            ["label"] = "Guest-1",
            ["scope"] = "session_diarization"
        };
        var value = TranscriptionContractJson.Deserialize<ReferenceLiveCaptionEvent>(node.ToJsonString());
        Assert.Null(value.ToCaptionEvent("Me", "Meeting").SpeakerId);
    }

    [Theory]
    [InlineData("2026-04-20T00:00:00Z")]
    [InlineData("2026-04-20T00:00:00+00:00")]
    [InlineData("2026-04-20T01:00:00+01:00")]
    [InlineData("2026-04-20T23:59:00+23:59")]
    [InlineData("2026-04-19T00:01:00-23:59")]
    public void Caption_timestamp_normalizes_equivalent_offsets_to_UTC(string timestamp)
    {
        var node = JsonNode.Parse(Fixture("live-caption-events-v1-valid"))!.AsArray()[0]!.AsObject();
        node["emitted_at"] = timestamp;
        var caption = TranscriptionContractJson.Deserialize<ReferenceLiveCaptionEvent>(node.ToJsonString())
            .ToCaptionEvent("Me", "Meeting");
        Assert.Equal(new DateTimeOffset(2026, 4, 20, 0, 0, 0, TimeSpan.Zero), caption.At);
    }

    [Fact]
    public void Caption_timestamp_rejects_UTC_normalization_overflow()
    {
        var node = JsonNode.Parse(Fixture("live-caption-events-v1-valid"))!.AsArray()[0]!.AsObject();
        node["emitted_at"] = "0001-01-01T00:00:00+23:59";
        var value = TranscriptionContractJson.Deserialize<ReferenceLiveCaptionEvent>(node.ToJsonString());
        Assert.Throws<JsonException>(() => value.ToCaptionEvent("Me", "Meeting"));
    }

    [Fact]
    public void Caption_timestamp_normalizes_fraction_to_DateTimeOffset_tick_precision()
    {
        var node = JsonNode.Parse(Fixture("live-caption-events-v1-valid"))!.AsArray()[0]!.AsObject();
        node["emitted_at"] = "2026-04-20T00:00:00.123456789Z";
        var caption = TranscriptionContractJson.Deserialize<ReferenceLiveCaptionEvent>(node.ToJsonString())
            .ToCaptionEvent("Me", "Meeting");
        var expected = new DateTimeOffset(2026, 4, 20, 0, 0, 0, TimeSpan.Zero).AddTicks(1_234_567);
        Assert.Equal(expected, caption.At);
    }

    private static void RoundTrip<T>(string fixture) where T : notnull
    {
        var decoded = TranscriptionContractJson.Deserialize<T>(Fixture(fixture));
        var encoded = TranscriptionContractJson.Serialize(decoded);
        _ = TranscriptionContractJson.Deserialize<T>(encoded);
        Assert.True(JsonNode.DeepEquals(JsonNode.Parse(Fixture(fixture)), JsonNode.Parse(encoded)));
    }

    private static JsonObject FixtureNode(string name) =>
        JsonNode.Parse(Fixture(name))!.AsObject();

    private static JsonObject ScreenshotNode(string path, long payloadOffset)
    {
        var node = FixtureNode("meeting-context-event-v1-valid");
        node["event_type"] = "screenshot";
        node["payload"] = new JsonObject
        {
            ["asset_relative_path"] = path,
            ["sha256"] = new string('a', 64),
            ["width_px"] = 1280,
            ["height_px"] = 720,
            ["media_offset_ms"] = payloadOffset,
            ["user_triggered"] = true,
            ["confirmed"] = true,
            ["default_ai_share"] = false
        };
        return node;
    }

    private static JsonObject LifecycleWithRetryDelay(string lane, long value)
    {
        var node = FixtureNode("transcription-lifecycle-v1-valid");
        node[lane]!["retry"]!["next_delay_ms"] = value;
        return node;
    }

    private static string Fixture(string name) =>
        File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "ContractFixtures", name + ".json"));
}
