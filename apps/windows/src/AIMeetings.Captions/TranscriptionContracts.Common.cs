using System.Globalization;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using System.Text.RegularExpressions;
using System.Reflection;

namespace AIMeetings.Captions.Contracts.V1;

public static class TranscriptionContractJson
{
    public static JsonSerializerOptions Options { get; } = CreateOptions();

    public static T Deserialize<T>(string json) where T : notnull =>
        JsonSerializer.Deserialize<T>(json, Options)
        ?? throw new JsonException("Contract JSON cannot be null.");

    public static string Serialize<T>(T value) =>
        JsonSerializer.Serialize(value, Options);

    private static JsonSerializerOptions CreateOptions()
    {
        var options = new JsonSerializerOptions
        {
            PropertyNamingPolicy = null,
            NumberHandling = JsonNumberHandling.Strict
        };
        options.Converters.Add(new ExactStringEnumConverterFactory());
        return options;
    }
}

internal static class ContractValidation
{
    internal const long MaximumJsonInteger = 9_007_199_254_740_991;

    internal static void Require(bool condition, string message)
    {
        if (!condition) throw new JsonException(message);
    }

    internal static void ScalarLength(string value, int minimum, int maximum, string field)
    {
        var count = value.EnumerateRunes().Count();
        Require(count >= minimum && count <= maximum, $"{field} length is invalid.");
    }

    internal static void Counter(long value, string field) =>
        Require(value is >= 0 and <= MaximumJsonInteger, $"{field} is invalid.");

    internal static void Latency(double? value, string field)
    {
        if (value is not null)
        {
            Require(double.IsFinite(value.Value) && value.Value is >= 0 and <= 86_400_000, $"{field} is invalid.");
        }
    }

    internal static void Identifier(string value, string field) =>
        Require(Regex.IsMatch(value, "^[a-z][a-z0-9_]{0,63}$", RegexOptions.CultureInvariant), $"{field} is invalid.");

    internal static void ProviderLane(ContractProviderId providerId, TranscriptionPipeline expected)
    {
        var reservedLane = providerId.Value switch
        {
            "azure_speech_realtime" or "azure_openai_realtime" => TranscriptionPipeline.Realtime,
            "azure_speech_fast" or "azure_openai_audio_transcription" => TranscriptionPipeline.Fast,
            _ => (TranscriptionPipeline?)null
        };
        Require(reservedLane is null || reservedLane == expected, "Reserved provider ID does not match transcription lane.");
    }

    internal static T NotNull<T>(T? value, string field) where T : class =>
        value ?? throw new JsonException($"{field} cannot be null.");
}

[JsonConverter(typeof(ContractUuidJsonConverter))]
public readonly record struct ContractUuid
{
    public Guid Value { get; }

    public ContractUuid(string value)
    {
        ContractValidation.Require(
            Regex.IsMatch(
                value,
                "^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
                RegexOptions.CultureInvariant),
            "UUID must be canonical lowercase UUIDv4.");
        ContractValidation.Require(Guid.TryParseExact(value, "D", out var parsed), "UUID is invalid.");
        Value = parsed;
    }

    public override string ToString() => Value.ToString("D", CultureInfo.InvariantCulture).ToLowerInvariant();
}

internal sealed class ContractUuidJsonConverter : JsonConverter<ContractUuid>
{
    public override ContractUuid Read(ref Utf8JsonReader reader, Type typeToConvert, JsonSerializerOptions options) =>
        new(reader.GetString() ?? throw new JsonException("UUID must be a string."));

    public override void Write(Utf8JsonWriter writer, ContractUuid value, JsonSerializerOptions options) =>
        writer.WriteStringValue(value.ToString());
}

[JsonConverter(typeof(Rfc3339TimestampJsonConverter))]
public readonly record struct Rfc3339Timestamp
{
    private const string Pattern =
        "^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](\\.[0-9]{1,9})?(Z|[+-]([01][0-9]|2[0-3]):[0-5][0-9])$";

    public string Value { get; }

    public Rfc3339Timestamp(string value)
    {
        ContractValidation.ScalarLength(value, 20, 35, "timestamp");
        ContractValidation.Require(Regex.IsMatch(value, Pattern, RegexOptions.CultureInvariant), "Timestamp must be strict RFC3339.");
        ContractValidation.Require(
            DateOnly.TryParseExact(value[..10], "yyyy-MM-dd", CultureInfo.InvariantCulture, DateTimeStyles.None, out _),
            "Timestamp date is invalid.");
        Value = value;
    }

    public DateTimeOffset ToDateTimeOffset()
    {
        try
        {
            var date = DateOnly.ParseExact(Value.AsSpan(0, 10), "yyyy-MM-dd", CultureInfo.InvariantCulture);
            var hour = int.Parse(Value.AsSpan(11, 2), NumberStyles.None, CultureInfo.InvariantCulture);
            var minute = int.Parse(Value.AsSpan(14, 2), NumberStyles.None, CultureInfo.InvariantCulture);
            var second = int.Parse(Value.AsSpan(17, 2), NumberStyles.None, CultureInfo.InvariantCulture);
            var zoneStart = Value[^1] == 'Z' ? Value.Length - 1 : Value.Length - 6;
            long fractionalTicks = 0;
            if (Value[19] == '.')
            {
                var digits = Value.AsSpan(20, zoneStart - 20);
                var nanoseconds = long.Parse(digits, NumberStyles.None, CultureInfo.InvariantCulture);
                for (var index = digits.Length; index < 9; index++) nanoseconds = checked(nanoseconds * 10);
                // DateTimeOffset stores 100 ns ticks, so retain every representable
                // digit and truncate only the sub-tick remainder.
                fractionalTicks = nanoseconds / 100;
            }

            var localTicks = checked(
                (long)date.DayNumber * TimeSpan.TicksPerDay
                + hour * TimeSpan.TicksPerHour
                + minute * TimeSpan.TicksPerMinute
                + second * TimeSpan.TicksPerSecond
                + fractionalTicks);
            long offsetMinutes = 0;
            if (Value[^1] != 'Z')
            {
                var offsetHour = int.Parse(Value.AsSpan(zoneStart + 1, 2), NumberStyles.None, CultureInfo.InvariantCulture);
                var offsetMinute = int.Parse(Value.AsSpan(zoneStart + 4, 2), NumberStyles.None, CultureInfo.InvariantCulture);
                offsetMinutes = checked(offsetHour * 60L + offsetMinute);
                if (Value[zoneStart] == '-') offsetMinutes = -offsetMinutes;
            }
            var utcTicks = checked(localTicks - offsetMinutes * TimeSpan.TicksPerMinute);
            ContractValidation.Require(
                utcTicks >= 0 && utcTicks <= DateTime.MaxValue.Ticks,
                "Timestamp UTC normalization overflowed.");
            return new DateTimeOffset(utcTicks, TimeSpan.Zero);
        }
        catch (Exception exception) when (exception is OverflowException or ArgumentOutOfRangeException or FormatException)
        {
            throw new JsonException("Timestamp cannot be normalized to UTC.", exception);
        }
    }

    public override string ToString() => Value;
}

internal sealed class Rfc3339TimestampJsonConverter : JsonConverter<Rfc3339Timestamp>
{
    public override Rfc3339Timestamp Read(ref Utf8JsonReader reader, Type typeToConvert, JsonSerializerOptions options) =>
        new(reader.GetString() ?? throw new JsonException("Timestamp must be a string."));

    public override void Write(Utf8JsonWriter writer, Rfc3339Timestamp value, JsonSerializerOptions options) =>
        writer.WriteStringValue(value.Value);
}

[JsonConverter(typeof(ContractProviderIdJsonConverter))]
public readonly record struct ContractProviderId
{
    public string Value { get; }

    public ContractProviderId(string value)
    {
        ContractValidation.Identifier(value, "Provider ID");
        Value = value;
    }

    public override string ToString() => Value;
}

public enum TranscriptionMode
{
    [JsonStringEnumMemberName("realtime")]
    Realtime,
    [JsonStringEnumMemberName("fast")]
    Fast
}

public enum TranscriptionPipeline
{
    [JsonStringEnumMemberName("realtime")]
    Realtime,
    [JsonStringEnumMemberName("fast")]
    Fast
}

public enum TranscriptionAuthority
{
    [JsonStringEnumMemberName("provisional")]
    Provisional,
    [JsonStringEnumMemberName("authoritative")]
    Authoritative
}

internal sealed class ContractProviderIdJsonConverter : JsonConverter<ContractProviderId>
{
    public override ContractProviderId Read(ref Utf8JsonReader reader, Type typeToConvert, JsonSerializerOptions options) =>
        new(reader.GetString() ?? throw new JsonException("Provider ID must be a string."));

    public override void Write(Utf8JsonWriter writer, ContractProviderId value, JsonSerializerOptions options) =>
        writer.WriteStringValue(value.Value);
}

internal sealed class ExactStringEnumConverterFactory : JsonConverterFactory
{
    public override bool CanConvert(Type typeToConvert) => typeToConvert.IsEnum;

    public override JsonConverter CreateConverter(Type typeToConvert, JsonSerializerOptions options) =>
        (JsonConverter)(Activator.CreateInstance(
            typeof(ExactStringEnumConverter<>).MakeGenericType(typeToConvert),
            BindingFlags.Instance | BindingFlags.Public,
            binder: null,
            args: null,
            culture: null) ?? throw new JsonException("Could not create enum converter."));
}

internal sealed class ExactStringEnumConverter<TEnum> : JsonConverter<TEnum> where TEnum : struct, Enum
{
    private static readonly IReadOnlyDictionary<string, TEnum> FromWire = BuildFromWire();
    private static readonly IReadOnlyDictionary<TEnum, string> ToWire =
        FromWire.ToDictionary(pair => pair.Value, pair => pair.Key);

    public override TEnum Read(ref Utf8JsonReader reader, Type typeToConvert, JsonSerializerOptions options)
    {
        if (reader.TokenType != JsonTokenType.String) throw new JsonException("Contract enum must be a string.");
        var value = reader.GetString();
        if (value is null || !FromWire.TryGetValue(value, out var parsed))
            throw new JsonException("Contract enum value is invalid.");
        return parsed;
    }

    public override void Write(Utf8JsonWriter writer, TEnum value, JsonSerializerOptions options)
    {
        if (!ToWire.TryGetValue(value, out var wireValue))
            throw new JsonException("Contract enum value is invalid.");
        writer.WriteStringValue(wireValue);
    }

    private static IReadOnlyDictionary<string, TEnum> BuildFromWire()
    {
        var values = new Dictionary<string, TEnum>(StringComparer.Ordinal);
        foreach (var value in Enum.GetValues<TEnum>())
        {
            var field = typeof(TEnum).GetField(value.ToString())
                ?? throw new JsonException("Contract enum field is missing.");
            var wireValue = field.GetCustomAttribute<JsonStringEnumMemberNameAttribute>()?.Name
                ?? throw new JsonException("Contract enum field has no wire name.");
            if (!values.TryAdd(wireValue, value))
                throw new JsonException("Contract enum has duplicate wire names.");
        }
        return values;
    }
}
