using System.Text.Json;
using System.Text.Json.Serialization;

namespace AIMeetings.Captions.Contracts.V1;

public enum TranscriptionOutputKind
{
    [JsonStringEnumMemberName("live_caption")]
    LiveCaption,
    [JsonStringEnumMemberName("final_transcript")]
    FinalTranscript
}

public enum TranscriptionMetric
{
    [JsonStringEnumMemberName("duration_ms")]
    DurationMs,
    [JsonStringEnumMemberName("failures")]
    Failures,
    [JsonStringEnumMemberName("final_caption_latency_ms")]
    FinalCaptionLatencyMs,
    [JsonStringEnumMemberName("first_caption_latency_ms")]
    FirstCaptionLatencyMs,
    [JsonStringEnumMemberName("frames_accepted")]
    FramesAccepted,
    [JsonStringEnumMemberName("frames_dropped")]
    FramesDropped,
    [JsonStringEnumMemberName("reconnect_attempts")]
    ReconnectAttempts,
    [JsonStringEnumMemberName("reconnect_successes")]
    ReconnectSuccesses,
    [JsonStringEnumMemberName("retries_429")]
    Retries429,
    [JsonStringEnumMemberName("retries_5xx")]
    Retries5xx,
    [JsonStringEnumMemberName("successes")]
    Successes,
    [JsonStringEnumMemberName("timestamp_completeness")]
    TimestampCompleteness,
    [JsonStringEnumMemberName("token_refreshes")]
    TokenRefreshes,
    [JsonStringEnumMemberName("turn_rollovers")]
    TurnRollovers
}

public enum LiveDiarizationMode
{
    [JsonStringEnumMemberName("conversation_transcriber")]
    ConversationTranscriber
}

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record ProviderOutput : IJsonOnDeserialized
{
    [JsonPropertyName("kind")]
    public required TranscriptionOutputKind Kind { get; init; }

    [JsonPropertyName("authority")]
    public required TranscriptionAuthority Authority { get; init; }

    void IJsonOnDeserialized.OnDeserialized() { }
}

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record ProviderFeatures : IJsonOnDeserialized
{
    [JsonPropertyName("bounded_backpressure")]
    public required bool BoundedBackpressure { get; init; }

    [JsonPropertyName("continuous_recognition")]
    public required bool ContinuousRecognition { get; init; }

    [JsonPropertyName("disconnect_rebuild")]
    public required bool DisconnectRebuild { get; init; }

    [JsonPropertyName("live_diarization_modes")]
    public required LiveDiarizationMode[] LiveDiarizationModes { get; init; }

    [JsonPropertyName("media_timestamps")]
    public required bool MediaTimestamps { get; init; }

    [JsonPropertyName("token_refresh")]
    public required bool TokenRefresh { get; init; }

    [JsonPropertyName("turn_rollover")]
    public required bool TurnRollover { get; init; }

    void IJsonOnDeserialized.OnDeserialized()
    {
        ContractValidation.NotNull(LiveDiarizationModes, "Live diarization modes");
        ContractValidation.Require(LiveDiarizationModes.Length <= 4, "Too many live diarization modes.");
        ContractValidation.Require(LiveDiarizationModes.Distinct().Count() == LiveDiarizationModes.Length, "Duplicate live diarization mode.");
        ContractValidation.Require(MediaTimestamps, "Media timestamps are required.");
    }
}

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record ProviderLimits : IJsonOnDeserialized
{
    [JsonPropertyName("max_media_duration_ms")]
    public required long? MaxMediaDurationMs { get; init; }

    [JsonPropertyName("max_media_bytes")]
    public required long? MaxMediaBytes { get; init; }

    void IJsonOnDeserialized.OnDeserialized()
    {
        if (MaxMediaDurationMs is not null)
            ContractValidation.Require(MaxMediaDurationMs is >= 1 and <= 7_200_000, "Media duration limit is invalid.");
        if (MaxMediaBytes is not null)
            ContractValidation.Require(MaxMediaBytes is >= 1 and <= 262_144_000, "Media byte limit is invalid.");
    }
}

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record ProviderCapabilities : IJsonOnDeserialized
{
    private static readonly HashSet<TranscriptionMetric> RealtimeMetrics =
    [
        TranscriptionMetric.FirstCaptionLatencyMs, TranscriptionMetric.FinalCaptionLatencyMs,
        TranscriptionMetric.ReconnectAttempts, TranscriptionMetric.ReconnectSuccesses,
        TranscriptionMetric.FramesAccepted, TranscriptionMetric.FramesDropped,
        TranscriptionMetric.TokenRefreshes, TranscriptionMetric.TurnRollovers
    ];

    private static readonly HashSet<TranscriptionMetric> FastMetrics =
    [
        TranscriptionMetric.DurationMs, TranscriptionMetric.Successes, TranscriptionMetric.Failures,
        TranscriptionMetric.Retries429, TranscriptionMetric.Retries5xx,
        TranscriptionMetric.TimestampCompleteness
    ];

    [JsonPropertyName("version")]
    public required int Version { get; init; }

    [JsonPropertyName("provider_id")]
    public required ContractProviderId ProviderId { get; init; }

    [JsonPropertyName("mode")]
    public required TranscriptionMode Mode { get; init; }

    [JsonPropertyName("output")]
    public required ProviderOutput Output { get; init; }

    [JsonPropertyName("features")]
    public required ProviderFeatures Features { get; init; }

    [JsonPropertyName("limits")]
    public required ProviderLimits Limits { get; init; }

    [JsonPropertyName("metrics")]
    public required TranscriptionMetric[] Metrics { get; init; }

    void IJsonOnDeserialized.OnDeserialized()
    {
        ContractValidation.NotNull(Output, "Output");
        ContractValidation.NotNull(Features, "Features");
        ContractValidation.NotNull(Limits, "Limits");
        ContractValidation.NotNull(Metrics, "Metrics");
        ContractValidation.Require(Version == 1, "Unsupported ProviderCapabilities version.");
        ContractValidation.ProviderLane(
            ProviderId,
            Mode == TranscriptionMode.Realtime ? TranscriptionPipeline.Realtime : TranscriptionPipeline.Fast);
        ContractValidation.Require(Metrics.Distinct().Count() == Metrics.Length, "Metrics must be unique.");
        if (Mode == TranscriptionMode.Realtime)
        {
            ContractValidation.Require(
                Output is { Kind: TranscriptionOutputKind.LiveCaption, Authority: TranscriptionAuthority.Provisional },
                "Realtime output must be provisional captions.");
            ContractValidation.Require(Limits is { MaxMediaDurationMs: null, MaxMediaBytes: null }, "Realtime limits must be null.");
            ContractValidation.Require(Metrics.ToHashSet().SetEquals(RealtimeMetrics), "Realtime metrics are invalid.");
        }
        else
        {
            ContractValidation.Require(
                Output is { Kind: TranscriptionOutputKind.FinalTranscript, Authority: TranscriptionAuthority.Authoritative },
                "Fast output must be authoritative transcript.");
            ContractValidation.Require(Limits.MaxMediaDurationMs is not null && Limits.MaxMediaBytes is not null, "Fast limits are required.");
            ContractValidation.Require(Features.LiveDiarizationModes.Length == 0, "Fast cannot declare live diarization.");
            ContractValidation.Require(Metrics.ToHashSet().SetEquals(FastMetrics), "Fast metrics are invalid.");
        }
    }
}

public enum LiveCaptionChannel
{
    [JsonStringEnumMemberName("meeting_audio")]
    MeetingAudio,
    [JsonStringEnumMemberName("microphone")]
    Microphone
}

public enum LiveCaptionStatus
{
    [JsonStringEnumMemberName("partial")]
    Partial,
    [JsonStringEnumMemberName("final")]
    Final
}

public enum LiveCaptionSpeakerScope
{
    [JsonStringEnumMemberName("session_diarization")]
    SessionDiarization
}

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record LiveCaptionSpeaker : IJsonOnDeserialized
{
    [JsonPropertyName("label")]
    public required string Label { get; init; }

    [JsonPropertyName("scope")]
    public required LiveCaptionSpeakerScope Scope { get; init; }

    void IJsonOnDeserialized.OnDeserialized() =>
        ContractValidation.ScalarLength(ContractValidation.NotNull(Label, "Speaker label"), 1, 128, "Speaker label");
}

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record LiveCaptionEvent : IJsonOnDeserialized
{
    [JsonPropertyName("version")]
    public required int Version { get; init; }

    [JsonPropertyName("event_id")]
    public required ContractUuid EventId { get; init; }

    [JsonPropertyName("meeting_id")]
    public required ContractUuid MeetingId { get; init; }

    [JsonPropertyName("session_id")]
    public required ContractUuid SessionId { get; init; }

    [JsonPropertyName("segment_id")]
    public required ContractUuid SegmentId { get; init; }

    [JsonPropertyName("provider_id")]
    public required ContractProviderId ProviderId { get; init; }

    [JsonPropertyName("channel")]
    public required LiveCaptionChannel Channel { get; init; }

    [JsonPropertyName("revision")]
    public required int Revision { get; init; }

    [JsonPropertyName("status")]
    public required LiveCaptionStatus Status { get; init; }

    [JsonPropertyName("text")]
    public required string Text { get; init; }

    [JsonPropertyName("speaker")]
    public required LiveCaptionSpeaker? Speaker { get; init; }

    [JsonPropertyName("media_start_ms")]
    public required long MediaStartMs { get; init; }

    [JsonPropertyName("media_end_ms")]
    public required long MediaEndMs { get; init; }

    [JsonPropertyName("emitted_at")]
    public required Rfc3339Timestamp EmittedAt { get; init; }

    [JsonPropertyName("authority")]
    public required TranscriptionAuthority Authority { get; init; }

    void IJsonOnDeserialized.OnDeserialized()
    {
        ContractValidation.NotNull(Text, "Caption text");
        ContractValidation.Require(Version == 1, "Unsupported LiveCaptionEvent version.");
        ContractValidation.ProviderLane(ProviderId, TranscriptionPipeline.Realtime);
        ContractValidation.Require(Revision is >= 0 and <= 1_000_000, "Caption revision is invalid.");
        ContractValidation.ScalarLength(Text, 1, 8192, "Caption text");
        ContractValidation.Counter(MediaStartMs, "Caption start");
        ContractValidation.Counter(MediaEndMs, "Caption end");
        ContractValidation.Require(MediaEndMs >= MediaStartMs, "Caption end precedes start.");
        ContractValidation.Require(Authority == TranscriptionAuthority.Provisional, "Live captions must remain provisional.");
    }

    public CaptionEvent ToCaptionEvent(string microphoneChannel, string meetingAudioChannel) =>
        new(
            Channel == LiveCaptionChannel.Microphone ? microphoneChannel : meetingAudioChannel,
            Text,
            Status == LiveCaptionStatus.Final,
            Status == LiveCaptionStatus.Final ? Speaker?.Label : null,
            EmittedAt.ToDateTimeOffset());
}

public sealed class LiveCaptionSequence
{
    private readonly List<LiveCaptionEvent> _events = [];
    public IReadOnlyList<LiveCaptionEvent> Events => _events;

    public LiveCaptionSequence(IEnumerable<LiveCaptionEvent> events)
    {
        ContractValidation.NotNull(events, "Live caption events");
        foreach (var value in events) Append(value);
        ContractValidation.Require(_events.Count >= 1, "Live caption sequence cannot be empty.");
    }

    public void Append(LiveCaptionEvent value)
    {
        ContractValidation.NotNull(value, "Live caption event");
        ContractValidation.Require(_events.Count < 1000, "Live caption sequence exceeds 1000 events.");
        if (_events.Count > 0)
        {
            var previous = _events[^1];
            ContractValidation.Require(
                previous.MeetingId == value.MeetingId
                && previous.SessionId == value.SessionId
                && previous.SegmentId == value.SegmentId
                && previous.ProviderId == value.ProviderId
                && previous.Channel == value.Channel,
                "Live caption identity changed.");
            ContractValidation.Require(value.Revision > previous.Revision, "Live caption revisions must increase.");
            ContractValidation.Require(previous.Status != LiveCaptionStatus.Final, "Caption revision follows final.");
        }
        _events.Add(value);
    }
}

public enum SpeakerEvidenceKind
{
    [JsonStringEnumMemberName("channel_assignment")]
    ChannelAssignment,
    [JsonStringEnumMemberName("session_diarization")]
    SessionDiarization,
    [JsonStringEnumMemberName("user_confirmed")]
    UserConfirmed,
    [JsonStringEnumMemberName("voiceprint_match")]
    VoiceprintMatch
}

public enum SpeakerEvidenceScope
{
    [JsonStringEnumMemberName("session")]
    Session,
    [JsonStringEnumMemberName("cross_meeting")]
    CrossMeeting
}

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record SpeakerIdentityEvidence : IJsonOnDeserialized
{
    [JsonPropertyName("version")]
    public required int Version { get; init; }

    [JsonPropertyName("evidence_id")]
    public required ContractUuid EvidenceId { get; init; }

    [JsonPropertyName("kind")]
    public required SpeakerEvidenceKind Kind { get; init; }

    [JsonPropertyName("label")]
    public required string Label { get; init; }

    [JsonPropertyName("scope")]
    public required SpeakerEvidenceScope Scope { get; init; }

    [JsonPropertyName("confidence")]
    public required double? Confidence { get; init; }

    [JsonPropertyName("source_provider_id")]
    public required ContractProviderId SourceProviderId { get; init; }

    [JsonPropertyName("source_session_id")]
    public required ContractUuid SourceSessionId { get; init; }

    void IJsonOnDeserialized.OnDeserialized()
    {
        ContractValidation.NotNull(Label, "Evidence label");
        ContractValidation.Require(Version == 1, "Unsupported SpeakerIdentityEvidence version.");
        ContractValidation.ScalarLength(Label, 1, 128, "Evidence label");
        if (Confidence is not null)
            ContractValidation.Require(double.IsFinite(Confidence.Value) && Confidence is >= 0 and <= 1, "Confidence is invalid.");
        if (Kind is SpeakerEvidenceKind.ChannelAssignment or SpeakerEvidenceKind.SessionDiarization)
            ContractValidation.Require(Scope == SpeakerEvidenceScope.Session, "Diarization evidence must remain session-scoped.");
    }
}

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record FinalTranscriptSegment : IJsonOnDeserialized
{
    [JsonPropertyName("version")]
    public required int Version { get; init; }

    [JsonPropertyName("meeting_id")]
    public required ContractUuid MeetingId { get; init; }

    [JsonPropertyName("session_id")]
    public required ContractUuid SessionId { get; init; }

    [JsonPropertyName("transcript_id")]
    public required ContractUuid TranscriptId { get; init; }

    [JsonPropertyName("segment_id")]
    public required ContractUuid SegmentId { get; init; }

    [JsonPropertyName("segment_index")]
    public required int SegmentIndex { get; init; }

    [JsonPropertyName("provider_id")]
    public required ContractProviderId ProviderId { get; init; }

    [JsonPropertyName("text")]
    public required string Text { get; init; }

    [JsonPropertyName("media_start_ms")]
    public required long MediaStartMs { get; init; }

    [JsonPropertyName("media_end_ms")]
    public required long MediaEndMs { get; init; }

    [JsonPropertyName("speaker_evidence")]
    public required SpeakerIdentityEvidence[] SpeakerEvidence { get; init; }

    [JsonPropertyName("generated_at")]
    public required Rfc3339Timestamp GeneratedAt { get; init; }

    [JsonPropertyName("authority")]
    public required TranscriptionAuthority Authority { get; init; }

    void IJsonOnDeserialized.OnDeserialized()
    {
        ContractValidation.NotNull(Text, "Transcript text");
        ContractValidation.NotNull(SpeakerEvidence, "Speaker evidence");
        ContractValidation.Require(Version == 1, "Unsupported FinalTranscriptSegment version.");
        ContractValidation.ProviderLane(ProviderId, TranscriptionPipeline.Fast);
        ContractValidation.Require(SegmentIndex is >= 0 and <= 1_000_000, "Segment index is invalid.");
        ContractValidation.ScalarLength(Text, 1, 65_536, "Transcript text");
        ContractValidation.Counter(MediaStartMs, "Segment start");
        ContractValidation.Counter(MediaEndMs, "Segment end");
        ContractValidation.Require(MediaEndMs >= MediaStartMs, "Segment end precedes start.");
        ContractValidation.Require(SpeakerEvidence.Length <= 16, "Too much speaker evidence.");
        ContractValidation.Require(SpeakerEvidence.All(value => value is not null), "Speaker evidence cannot contain null.");
        ContractValidation.Require(Authority == TranscriptionAuthority.Authoritative, "Final transcript must be authoritative.");
    }
}

public enum TranscriptionErrorCategory
{
    [JsonStringEnumMemberName("authentication")]
    Authentication,
    [JsonStringEnumMemberName("backpressure")]
    Backpressure,
    [JsonStringEnumMemberName("cancelled")]
    Cancelled,
    [JsonStringEnumMemberName("internal")]
    Internal,
    [JsonStringEnumMemberName("media")]
    Media,
    [JsonStringEnumMemberName("network")]
    Network,
    [JsonStringEnumMemberName("protocol")]
    Protocol,
    [JsonStringEnumMemberName("quota")]
    Quota,
    [JsonStringEnumMemberName("rate_limited")]
    RateLimited,
    [JsonStringEnumMemberName("timeout")]
    Timeout,
    [JsonStringEnumMemberName("upstream_5xx")]
    Upstream5xx
}

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record TranscriptionError : IJsonOnDeserialized
{
    [JsonPropertyName("version")]
    public required int Version { get; init; }

    [JsonPropertyName("error_id")]
    public required ContractUuid ErrorId { get; init; }

    [JsonPropertyName("meeting_id")]
    public required ContractUuid MeetingId { get; init; }

    [JsonPropertyName("session_id")]
    public required ContractUuid SessionId { get; init; }

    [JsonPropertyName("pipeline")]
    public required TranscriptionPipeline Pipeline { get; init; }

    [JsonPropertyName("provider_id")]
    public required ContractProviderId ProviderId { get; init; }

    [JsonPropertyName("code")]
    public required string Code { get; init; }

    [JsonPropertyName("category")]
    public required TranscriptionErrorCategory Category { get; init; }

    [JsonPropertyName("retryable")]
    public required bool Retryable { get; init; }

    [JsonPropertyName("retry_after_ms")]
    public required long? RetryAfterMs { get; init; }

    [JsonPropertyName("public_message")]
    public required string PublicMessage { get; init; }

    [JsonPropertyName("occurred_at")]
    public required Rfc3339Timestamp OccurredAt { get; init; }

    void IJsonOnDeserialized.OnDeserialized()
    {
        ContractValidation.NotNull(Code, "Error code");
        ContractValidation.NotNull(PublicMessage, "Public message");
        ContractValidation.Require(Version == 1, "Unsupported TranscriptionError version.");
        ContractValidation.ProviderLane(ProviderId, Pipeline);
        ContractValidation.Identifier(Code, "Error code");
        if (RetryAfterMs is not null)
            ContractValidation.Require(Retryable && RetryAfterMs is >= 0 and <= 3_600_000, "Retry delay is invalid.");
        ContractValidation.Require(Retryable || RetryAfterMs is null, "Non-retryable error cannot have a delay.");
        ContractValidation.ScalarLength(PublicMessage, 1, 256, "Public message");
    }
}
