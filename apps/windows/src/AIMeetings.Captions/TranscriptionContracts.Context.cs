using System.Text.Json;
using System.Text.Json.Serialization;
using System.Text.RegularExpressions;

namespace AIMeetings.Captions.Contracts.V1;

public enum MeetingContextEventType
{
    [JsonStringEnumMemberName("marker")]
    Marker,
    [JsonStringEnumMemberName("participant_changed")]
    ParticipantChanged,
    [JsonStringEnumMemberName("quick_note")]
    QuickNote,
    [JsonStringEnumMemberName("relation_changed")]
    RelationChanged,
    [JsonStringEnumMemberName("screenshot")]
    Screenshot,
    [JsonStringEnumMemberName("speaker_mapping_confirmed")]
    SpeakerMappingConfirmed,
    [JsonStringEnumMemberName("voiceprint_enrollment_requested")]
    VoiceprintEnrollmentRequested
}

public enum MeetingContextSource
{
    [JsonStringEnumMemberName("ai")]
    Ai,
    [JsonStringEnumMemberName("system")]
    System,
    [JsonStringEnumMemberName("user")]
    User
}

public enum MeetingContextAuthority
{
    [JsonStringEnumMemberName("confirmed")]
    Confirmed,
    [JsonStringEnumMemberName("manual")]
    Manual,
    [JsonStringEnumMemberName("suggested")]
    Suggested,
    [JsonStringEnumMemberName("system")]
    System
}

[JsonConverter(typeof(MeetingContextPayloadJsonConverter))]
public abstract record MeetingContextPayload;

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record QuickNotePayload : MeetingContextPayload, IJsonOnDeserialized
{
    [JsonPropertyName("text")]
    public required string Text { get; init; }

    void IJsonOnDeserialized.OnDeserialized() =>
        ContractValidation.ScalarLength(ContractValidation.NotNull(Text, "Quick note"), 1, 4096, "Quick note");
}

public enum MarkerKind
{
    [JsonStringEnumMemberName("action")]
    Action,
    [JsonStringEnumMemberName("decision")]
    Decision,
    [JsonStringEnumMemberName("highlight")]
    Highlight,
    [JsonStringEnumMemberName("question")]
    Question
}

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record MarkerPayload : MeetingContextPayload, IJsonOnDeserialized
{
    [JsonPropertyName("kind")]
    public required MarkerKind Kind { get; init; }

    [JsonPropertyName("note")]
    public required string? Note { get; init; }

    void IJsonOnDeserialized.OnDeserialized()
    {
        if (Note is not null) ContractValidation.ScalarLength(Note, 1, 1024, "Marker note");
    }
}

public enum ParticipantChange
{
    [JsonStringEnumMemberName("joined")]
    Joined,
    [JsonStringEnumMemberName("left")]
    Left,
    [JsonStringEnumMemberName("updated")]
    Updated
}

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record ParticipantChangedPayload : MeetingContextPayload, IJsonOnDeserialized
{
    [JsonPropertyName("participant_id")]
    public required ContractUuid ParticipantId { get; init; }

    [JsonPropertyName("change")]
    public required ParticipantChange Change { get; init; }

    [JsonPropertyName("display_label")]
    public required string? DisplayLabel { get; init; }

    void IJsonOnDeserialized.OnDeserialized()
    {
        if (DisplayLabel is not null) ContractValidation.ScalarLength(DisplayLabel, 1, 128, "Participant label");
    }
}

public enum MeetingRelation
{
    [JsonStringEnumMemberName("follows")]
    Follows,
    [JsonStringEnumMemberName("related_to")]
    RelatedTo,
    [JsonStringEnumMemberName("supersedes")]
    Supersedes
}

public enum RelationOperation
{
    [JsonStringEnumMemberName("added")]
    Added,
    [JsonStringEnumMemberName("removed")]
    Removed
}

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record RelationChangedPayload : MeetingContextPayload
{
    [JsonPropertyName("target_meeting_id")]
    public required ContractUuid TargetMeetingId { get; init; }

    [JsonPropertyName("relation")]
    public required MeetingRelation Relation { get; init; }

    [JsonPropertyName("operation")]
    public required RelationOperation Operation { get; init; }
}

public enum SpeakerMappingScope
{
    [JsonStringEnumMemberName("meeting")]
    Meeting
}

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record SpeakerMappingConfirmedPayload : MeetingContextPayload, IJsonOnDeserialized
{
    [JsonPropertyName("speaker_id")]
    public required ContractUuid SpeakerId { get; init; }

    [JsonPropertyName("diarization_label")]
    public required string DiarizationLabel { get; init; }

    [JsonPropertyName("mapping_scope")]
    public required SpeakerMappingScope MappingScope { get; init; }

    void IJsonOnDeserialized.OnDeserialized() =>
        ContractValidation.ScalarLength(
            ContractValidation.NotNull(DiarizationLabel, "Diarization label"),
            1,
            128,
            "Diarization label");
}

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record VoiceprintEnrollmentRequestedPayload : MeetingContextPayload, IJsonOnDeserialized
{
    [JsonPropertyName("speaker_id")]
    public required ContractUuid SpeakerId { get; init; }

    [JsonPropertyName("requested_by_user")]
    public required bool RequestedByUser { get; init; }

    [JsonPropertyName("consent_confirmed")]
    public required bool ConsentConfirmed { get; init; }

    void IJsonOnDeserialized.OnDeserialized() =>
        ContractValidation.Require(RequestedByUser && ConsentConfirmed, "Voiceprint enrollment requires explicit consent.");
}

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record ScreenshotPayload : MeetingContextPayload, IJsonOnDeserialized
{
    [JsonPropertyName("asset_relative_path")]
    public required string AssetRelativePath { get; init; }

    [JsonPropertyName("sha256")]
    public required string Sha256 { get; init; }

    [JsonPropertyName("width_px")]
    public required int WidthPx { get; init; }

    [JsonPropertyName("height_px")]
    public required int HeightPx { get; init; }

    [JsonPropertyName("media_offset_ms")]
    public required long MediaOffsetMs { get; init; }

    [JsonPropertyName("user_triggered")]
    public required bool UserTriggered { get; init; }

    [JsonPropertyName("confirmed")]
    public required bool Confirmed { get; init; }

    [JsonPropertyName("default_ai_share")]
    public required bool DefaultAiShare { get; init; }

    void IJsonOnDeserialized.OnDeserialized()
    {
        ContractValidation.NotNull(AssetRelativePath, "Screenshot path");
        ContractValidation.NotNull(Sha256, "Screenshot digest");
        ContractValidation.ScalarLength(AssetRelativePath, 1, 512, "Screenshot path");
        ContractValidation.Require(
            Regex.IsMatch(
                AssetRelativePath,
                "^(?!/)(?!.*(?:^|/)\\.\\.(?:/|$))(?!.*\\\\)[A-Za-z0-9._ -]+(?:/[A-Za-z0-9._ -]+)*$",
                RegexOptions.CultureInvariant),
            "Screenshot path must be confined and relative.");
        ContractValidation.Require(Regex.IsMatch(Sha256, "^[0-9a-f]{64}$", RegexOptions.CultureInvariant), "Screenshot digest is invalid.");
        ContractValidation.Require(WidthPx is >= 1 and <= 16_384 && HeightPx is >= 1 and <= 16_384, "Screenshot dimensions are invalid.");
        ContractValidation.Require(MediaOffsetMs is >= 0 and <= 86_400_000, "Screenshot offset is invalid.");
        ContractValidation.Require(UserTriggered && !DefaultAiShare, "Screenshot privacy flags are invalid.");
    }
}

internal sealed class MeetingContextPayloadJsonConverter : JsonConverter<MeetingContextPayload>
{
    public override MeetingContextPayload Read(ref Utf8JsonReader reader, Type typeToConvert, JsonSerializerOptions options)
    {
        using var document = JsonDocument.ParseValue(ref reader);
        var root = document.RootElement;
        ContractValidation.Require(root.ValueKind == JsonValueKind.Object, "Meeting context payload must be an object.");
        Type payloadType =
            root.TryGetProperty("text", out _) ? typeof(QuickNotePayload)
            : root.TryGetProperty("kind", out _) ? typeof(MarkerPayload)
            : root.TryGetProperty("participant_id", out _) ? typeof(ParticipantChangedPayload)
            : root.TryGetProperty("target_meeting_id", out _) ? typeof(RelationChangedPayload)
            : root.TryGetProperty("diarization_label", out _) ? typeof(SpeakerMappingConfirmedPayload)
            : root.TryGetProperty("requested_by_user", out _) ? typeof(VoiceprintEnrollmentRequestedPayload)
            : root.TryGetProperty("asset_relative_path", out _) ? typeof(ScreenshotPayload)
            : throw new JsonException("Unknown meeting context payload.");
        return (MeetingContextPayload)(JsonSerializer.Deserialize(root.GetRawText(), payloadType, options)
            ?? throw new JsonException("Meeting context payload cannot be null."));
    }

    public override void Write(Utf8JsonWriter writer, MeetingContextPayload value, JsonSerializerOptions options) =>
        JsonSerializer.Serialize(writer, value, value.GetType(), options);
}

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
public sealed record MeetingContextEvent : IJsonOnDeserialized
{
    [JsonPropertyName("version")]
    public required int Version { get; init; }

    [JsonPropertyName("meeting_id")]
    public required ContractUuid MeetingId { get; init; }

    [JsonPropertyName("event_id")]
    public required ContractUuid EventId { get; init; }

    [JsonPropertyName("idempotency_key")]
    public required ContractUuid IdempotencyKey { get; init; }

    [JsonPropertyName("media_offset_ms")]
    public required long MediaOffsetMs { get; init; }

    [JsonPropertyName("event_type")]
    public required MeetingContextEventType EventType { get; init; }

    [JsonPropertyName("source")]
    public required MeetingContextSource Source { get; init; }

    [JsonPropertyName("authority")]
    public required MeetingContextAuthority Authority { get; init; }

    [JsonPropertyName("payload")]
    public required MeetingContextPayload Payload { get; init; }

    void IJsonOnDeserialized.OnDeserialized()
    {
        ContractValidation.NotNull(Payload, "Meeting context payload");
        ContractValidation.Require(Version == 1, "Unsupported MeetingContextEvent version.");
        ContractValidation.Require(MediaOffsetMs is >= 0 and <= 86_400_000, "Meeting context offset is invalid.");
        ContractValidation.Require(EventType == EventTypeFor(Payload), "Meeting context event and payload types differ.");
        switch (Source)
        {
            case MeetingContextSource.Ai:
                ContractValidation.Require(Authority == MeetingContextAuthority.Suggested, "AI context can only be suggested.");
                break;
            case MeetingContextSource.System:
                ContractValidation.Require(Authority == MeetingContextAuthority.System, "System context requires system authority.");
                break;
            case MeetingContextSource.User:
                ContractValidation.Require(
                    Authority is MeetingContextAuthority.Manual or MeetingContextAuthority.Confirmed,
                    "User context requires manual or confirmed authority.");
                break;
        }
        if (EventType is MeetingContextEventType.SpeakerMappingConfirmed or MeetingContextEventType.VoiceprintEnrollmentRequested)
        {
            ContractValidation.Require(
                Source == MeetingContextSource.User && Authority == MeetingContextAuthority.Confirmed,
                "Sensitive context requires user confirmation.");
        }
        if (Payload is ScreenshotPayload screenshot)
        {
            ContractValidation.Require(Source == MeetingContextSource.User, "Screenshot must be user sourced.");
            ContractValidation.Require(screenshot.MediaOffsetMs == MediaOffsetMs, "Screenshot offset does not match event.");
        }
    }

    private static MeetingContextEventType EventTypeFor(MeetingContextPayload payload) =>
        payload switch
        {
            QuickNotePayload => MeetingContextEventType.QuickNote,
            MarkerPayload => MeetingContextEventType.Marker,
            ParticipantChangedPayload => MeetingContextEventType.ParticipantChanged,
            RelationChangedPayload => MeetingContextEventType.RelationChanged,
            SpeakerMappingConfirmedPayload => MeetingContextEventType.SpeakerMappingConfirmed,
            VoiceprintEnrollmentRequestedPayload => MeetingContextEventType.VoiceprintEnrollmentRequested,
            ScreenshotPayload => MeetingContextEventType.Screenshot,
            _ => throw new JsonException("Unknown meeting context payload.")
        };
}
