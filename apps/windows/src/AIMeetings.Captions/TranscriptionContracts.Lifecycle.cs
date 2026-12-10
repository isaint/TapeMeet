using System.Text.Json;
using System.Text.Json.Serialization;

namespace AIMeetings.Captions.Contracts.V1;

public enum RealtimeLifecycleState
{
    [JsonStringEnumMemberName("idle")]
    Idle,
    [JsonStringEnumMemberName("connecting")]
    Connecting,
    [JsonStringEnumMemberName("streaming")]
    Streaming,
    [JsonStringEnumMemberName("refreshing_token")]
    RefreshingToken,
    [JsonStringEnumMemberName("reconnecting")]
    Reconnecting,
    [JsonStringEnumMemberName("failed")]
    Failed,
    [JsonStringEnumMemberName("completed")]
    Completed
}

public enum FastLifecycleState
{
    [JsonStringEnumMemberName("pending")]
    Pending,
    [JsonStringEnumMemberName("uploading")]
    Uploading,
    [JsonStringEnumMemberName("transcribing")]
    Transcribing,
    [JsonStringEnumMemberName("retry_wait")]
    RetryWait,
    [JsonStringEnumMemberName("failed")]
    Failed,
    [JsonStringEnumMemberName("completed")]
    Completed
}

public enum RetryCategory
{
    [JsonStringEnumMemberName("network")]
    Network,
    [JsonStringEnumMemberName("timeout")]
    Timeout,
    [JsonStringEnumMemberName("rate_limited")]
    RateLimited,
    [JsonStringEnumMemberName("upstream_5xx")]
    Upstream5xx
}

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record RetrySnapshot : IJsonOnDeserialized
{
    [JsonPropertyName("attempts")]
    public required int Attempts { get; init; }

    [JsonPropertyName("max_attempts")]
    public required int MaxAttempts { get; init; }

    [JsonPropertyName("next_delay_ms")]
    public required long? NextDelayMs { get; init; }

    [JsonPropertyName("retry_categories")]
    public required RetryCategory[] RetryCategories { get; init; }

    void IJsonOnDeserialized.OnDeserialized()
    {
        ContractValidation.NotNull(RetryCategories, "Retry categories");
        ContractValidation.Require(
            Attempts is >= 0 and <= 20 && MaxAttempts is >= 0 and <= 20 && Attempts <= MaxAttempts,
            "Retry attempts are invalid.");
        ContractValidation.Require(
            RetryCategories.Length == 2 && RetryCategories.Distinct().Count() == 2,
            "Retry categories are invalid.");
        if (NextDelayMs is not null)
            ContractValidation.Require(NextDelayMs is >= 0 and <= 3_600_000, "Retry delay is invalid.");
    }
}

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record RealtimeBackpressureSnapshot : IJsonOnDeserialized
{
    [JsonPropertyName("capacity_frames")]
    public required int CapacityFrames { get; init; }

    [JsonPropertyName("queued_frames")]
    public required int QueuedFrames { get; init; }

    void IJsonOnDeserialized.OnDeserialized()
    {
        ContractValidation.Require(CapacityFrames is >= 1 and <= 10_000, "Frame capacity is invalid.");
        ContractValidation.Require(QueuedFrames is >= 0 and <= 10_000 && QueuedFrames <= CapacityFrames, "Queued frames are invalid.");
    }
}

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record RealtimeMetricsSnapshot : IJsonOnDeserialized
{
    [JsonPropertyName("first_caption_latency_ms")]
    public required double? FirstCaptionLatencyMs { get; init; }

    [JsonPropertyName("final_caption_latency_ms")]
    public required double? FinalCaptionLatencyMs { get; init; }

    [JsonPropertyName("reconnect_attempts")]
    public required long ReconnectAttempts { get; init; }

    [JsonPropertyName("reconnect_successes")]
    public required long ReconnectSuccesses { get; init; }

    [JsonPropertyName("frames_accepted")]
    public required long FramesAccepted { get; init; }

    [JsonPropertyName("frames_dropped")]
    public required long FramesDropped { get; init; }

    [JsonPropertyName("token_refreshes")]
    public required long TokenRefreshes { get; init; }

    [JsonPropertyName("turn_rollovers")]
    public required long TurnRollovers { get; init; }

    void IJsonOnDeserialized.OnDeserialized()
    {
        ContractValidation.Latency(FirstCaptionLatencyMs, "First caption latency");
        ContractValidation.Latency(FinalCaptionLatencyMs, "Final caption latency");
        ContractValidation.Counter(ReconnectAttempts, "Reconnect attempts");
        ContractValidation.Counter(ReconnectSuccesses, "Reconnect successes");
        ContractValidation.Counter(FramesAccepted, "Frames accepted");
        ContractValidation.Counter(FramesDropped, "Frames dropped");
        ContractValidation.Counter(TokenRefreshes, "Token refreshes");
        ContractValidation.Counter(TurnRollovers, "Turn rollovers");
        ContractValidation.Require(ReconnectSuccesses <= ReconnectAttempts, "Reconnect successes exceed attempts.");
    }
}

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record FastLimitsSnapshot : IJsonOnDeserialized
{
    [JsonPropertyName("max_media_duration_ms")]
    public required long MaxMediaDurationMs { get; init; }

    [JsonPropertyName("max_media_bytes")]
    public required long MaxMediaBytes { get; init; }

    void IJsonOnDeserialized.OnDeserialized()
    {
        ContractValidation.Require(MaxMediaDurationMs is >= 1 and <= 7_200_000, "Fast duration limit is invalid.");
        ContractValidation.Require(MaxMediaBytes is >= 1 and <= 262_144_000, "Fast byte limit is invalid.");
    }
}

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record FastMetricsSnapshot : IJsonOnDeserialized
{
    [JsonPropertyName("duration_ms")]
    public required double? DurationMs { get; init; }

    [JsonPropertyName("successes")]
    public required long Successes { get; init; }

    [JsonPropertyName("failures")]
    public required long Failures { get; init; }

    [JsonPropertyName("retries_429")]
    public required long Retries429 { get; init; }

    [JsonPropertyName("retries_5xx")]
    public required long Retries5xx { get; init; }

    [JsonPropertyName("timestamp_completeness")]
    public required double? TimestampCompleteness { get; init; }

    void IJsonOnDeserialized.OnDeserialized()
    {
        ContractValidation.Latency(DurationMs, "Fast duration");
        ContractValidation.Counter(Successes, "Successes");
        ContractValidation.Counter(Failures, "Failures");
        ContractValidation.Counter(Retries429, "429 retries");
        ContractValidation.Counter(Retries5xx, "5xx retries");
        if (TimestampCompleteness is not null)
        {
            ContractValidation.Require(
                double.IsFinite(TimestampCompleteness.Value)
                && TimestampCompleteness is >= 0 and <= 1,
                "Timestamp completeness is invalid.");
        }
    }
}

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record RealtimeLifecycleSnapshot : IJsonOnDeserialized
{
    [JsonPropertyName("pipeline")]
    public required TranscriptionPipeline Pipeline { get; init; }

    [JsonPropertyName("session_id")]
    public required ContractUuid SessionId { get; init; }

    [JsonPropertyName("provider_id")]
    public required ContractProviderId ProviderId { get; init; }

    [JsonPropertyName("state")]
    public required RealtimeLifecycleState State { get; init; }

    [JsonPropertyName("retry")]
    public required RetrySnapshot Retry { get; init; }

    [JsonPropertyName("backpressure")]
    public required RealtimeBackpressureSnapshot Backpressure { get; init; }

    [JsonPropertyName("metrics")]
    public required RealtimeMetricsSnapshot Metrics { get; init; }

    [JsonPropertyName("last_error")]
    public required TranscriptionError? LastError { get; init; }

    void IJsonOnDeserialized.OnDeserialized()
    {
        ContractValidation.NotNull(Retry, "Realtime retry");
        ContractValidation.NotNull(Backpressure, "Realtime backpressure");
        ContractValidation.NotNull(Metrics, "Realtime metrics");
        ContractValidation.Require(
            Pipeline == TranscriptionPipeline.Realtime,
            "Realtime lifecycle provenance is invalid.");
        ContractValidation.ProviderLane(ProviderId, TranscriptionPipeline.Realtime);
        ContractValidation.Require(
            Retry.RetryCategories.SequenceEqual([RetryCategory.Network, RetryCategory.Timeout]),
            "Realtime retry categories are invalid.");
        if (Retry.NextDelayMs is not null)
            ContractValidation.Require(Retry.NextDelayMs <= 300_000, "Realtime retry delay is invalid.");
    }
}

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record FastLifecycleSnapshot : IJsonOnDeserialized
{
    [JsonPropertyName("pipeline")]
    public required TranscriptionPipeline Pipeline { get; init; }

    [JsonPropertyName("session_id")]
    public required ContractUuid SessionId { get; init; }

    [JsonPropertyName("provider_id")]
    public required ContractProviderId ProviderId { get; init; }

    [JsonPropertyName("state")]
    public required FastLifecycleState State { get; init; }

    [JsonPropertyName("retry")]
    public required RetrySnapshot Retry { get; init; }

    [JsonPropertyName("limits")]
    public required FastLimitsSnapshot Limits { get; init; }

    [JsonPropertyName("metrics")]
    public required FastMetricsSnapshot Metrics { get; init; }

    [JsonPropertyName("last_error")]
    public required TranscriptionError? LastError { get; init; }

    void IJsonOnDeserialized.OnDeserialized()
    {
        ContractValidation.NotNull(Retry, "Fast retry");
        ContractValidation.NotNull(Limits, "Fast limits");
        ContractValidation.NotNull(Metrics, "Fast metrics");
        ContractValidation.Require(
            Pipeline == TranscriptionPipeline.Fast,
            "Fast lifecycle provenance is invalid.");
        ContractValidation.ProviderLane(ProviderId, TranscriptionPipeline.Fast);
        ContractValidation.Require(
            Retry.RetryCategories.SequenceEqual([RetryCategory.RateLimited, RetryCategory.Upstream5xx]),
            "Fast retry categories are invalid.");
    }
}

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record TranscriptionLifecycle : IJsonOnDeserialized
{
    [JsonPropertyName("version")]
    public required int Version { get; init; }

    [JsonPropertyName("meeting_id")]
    public required ContractUuid MeetingId { get; init; }

    [JsonPropertyName("observed_at")]
    public required Rfc3339Timestamp ObservedAt { get; init; }

    [JsonPropertyName("realtime")]
    public required RealtimeLifecycleSnapshot Realtime { get; init; }

    [JsonPropertyName("fast")]
    public required FastLifecycleSnapshot Fast { get; init; }

    void IJsonOnDeserialized.OnDeserialized()
    {
        ContractValidation.NotNull(Realtime, "Realtime lifecycle");
        ContractValidation.NotNull(Fast, "Fast lifecycle");
        ContractValidation.Require(Version == 1, "Unsupported TranscriptionLifecycle version.");
        ContractValidation.Require(Realtime.ProviderId != Fast.ProviderId, "Lifecycle providers must remain independent.");
        ValidateError(Realtime.LastError, Realtime.SessionId, Realtime.ProviderId, TranscriptionPipeline.Realtime);
        ValidateError(Fast.LastError, Fast.SessionId, Fast.ProviderId, TranscriptionPipeline.Fast);
    }

    private void ValidateError(
        TranscriptionError? error,
        ContractUuid sessionId,
        ContractProviderId providerId,
        TranscriptionPipeline pipeline)
    {
        if (error is null) return;
        ContractValidation.Require(error.MeetingId == MeetingId, "Lifecycle error meeting mismatch.");
        ContractValidation.Require(error.SessionId == sessionId, "Lifecycle error session mismatch.");
        ContractValidation.Require(error.ProviderId == providerId, "Lifecycle error provider mismatch.");
        ContractValidation.Require(error.Pipeline == pipeline, "Lifecycle error pipeline mismatch.");
    }
}
