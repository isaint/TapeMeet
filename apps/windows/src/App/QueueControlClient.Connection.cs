using System.Net.Http.Json;
using System.Text.Json;

namespace AIMeetings.App;

/// <summary>The four capability buckets shared with the macOS 「连接」 tab.</summary>
public static class CapabilityBuckets
{
    public const string SpeechStreaming = "speechStreaming";
    public const string FastTranscription = "fastTranscription";
    public const string AiText = "aiText";
    public const string AiVision = "aiVision";

    public static readonly IReadOnlyList<string> All = [SpeechStreaming, FastTranscription, AiText, AiVision];
}

public sealed record AzureSubscription(string Id, string Name, string User, bool IsDefault)
{
    public override string ToString() => IsDefault ? $"{Name}（默认）" : Name;
}

public sealed record AzureSubscriptionsStatus(
    bool Installed,
    bool LoggedIn,
    AzureSubscription? Current,
    IReadOnlyList<AzureSubscription> Subscriptions,
    string? Detail);

/// <summary>One resource / deployment / gateway model the runtime discovered for a bucket.</summary>
public sealed record DiscoveredOption(
    string Id,
    string Bucket,
    string DisplayName,
    string Detail,
    string Endpoint,
    string Model,
    string WireFormat,
    string Location,
    bool VisionCapable,
    bool SupportedOnWindows,
    JsonElement Raw)
{
    public override string ToString()
    {
        var label = DisplayName;
        if (Bucket == CapabilityBuckets.AiText && VisionCapable) label += " · 可看屏幕";
        if (!SupportedOnWindows) label += "（Windows 暂不支持）";
        return label;
    }
}

public sealed record DiscoveryCatalog(
    IReadOnlyDictionary<string, IReadOnlyList<DiscoveredOption>> Buckets,
    IReadOnlyDictionary<string, string?> Recommended,
    int AccountCount,
    int DeploymentCount)
{
    public IReadOnlyList<DiscoveredOption> Options(string bucket) =>
        Buckets.TryGetValue(bucket, out var list) ? list : [];

    public DiscoveredOption? RecommendedFor(string bucket) =>
        Recommended.TryGetValue(bucket, out var id) && id is not null
            ? Options(bucket).FirstOrDefault(o => o.Id == id)
            : null;

    public int Count(string bucket) => Options(bucket).Count;
}

public sealed partial class QueueControlClient
{
    /// <summary><c>az account show</c> + <c>az account list</c>: login state and enabled subscriptions.</summary>
    public async Task<AzureSubscriptionsStatus> GetAzureSubscriptionsAsync(CancellationToken cancellationToken = default)
    {
        var payload = await GetJsonAsync("v1/azure/subscriptions", cancellationToken).ConfigureAwait(false);
        return ReadSubscriptions(payload);
    }

    /// <summary><c>az account set</c>; every later AAD token (and ARM discovery) uses it.</summary>
    public async Task<AzureSubscriptionsStatus> SetAzureSubscriptionAsync(string subscriptionId, CancellationToken cancellationToken = default)
    {
        using var request = Authorized(HttpMethod.Post, "v1/azure/subscription");
        request.Content = JsonContent.Create(new { subscriptionId });
        return ReadSubscriptions(await SendAsync(request, cancellationToken).ConfigureAwait(false));
    }

    /// <summary>ARM discovery of Cognitive Services / AI Foundry / OpenAI / Speech resources and deployments.</summary>
    public async Task<DiscoveryCatalog> DiscoverAzureAsync(string? subscriptionId, CancellationToken cancellationToken = default)
    {
        using var request = Authorized(HttpMethod.Post, "v1/azure/discover");
        request.Content = JsonContent.Create(new { subscriptionId });
        return ReadCatalog(await SendAsync(request, cancellationToken).ConfigureAwait(false));
    }

    /// <summary>
    /// <c>GET /v1/models</c> on an OpenAI-compatible gateway, classified into the same buckets.
    /// An empty <paramref name="key"/> reuses the key already stored for a provider.
    /// </summary>
    public async Task<DiscoveryCatalog> DiscoverGatewayAsync(string endpoint, string? key, CancellationToken cancellationToken = default)
    {
        using var request = Authorized(HttpMethod.Post, "v1/gateway/discover");
        request.Content = JsonContent.Create(new { endpoint, key = string.IsNullOrWhiteSpace(key) ? null : key }, options: AdminJson);
        return ReadCatalog(await SendAsync(request, cancellationToken).ConfigureAwait(false));
    }

    /// <summary>
    /// Apply the picked options to the runtime config in one validated update. For the gateway
    /// scope a non-empty <paramref name="key"/> is written into Credential Manager for every
    /// provider that now points at the gateway. Returns the providers whose key was written.
    /// </summary>
    public async Task<IReadOnlyList<string>> ApplyConnectionAsync(
        string scope,
        IReadOnlyDictionary<string, DiscoveredOption> selections,
        string? key,
        CancellationToken cancellationToken = default)
    {
        using var request = Authorized(HttpMethod.Post, "v1/connection/apply");
        var body = new Dictionary<string, object?>
        {
            ["scope"] = scope,
            ["selections"] = selections.ToDictionary(p => p.Key, p => (object)p.Value.Raw),
        };
        if (!string.IsNullOrWhiteSpace(key)) body["key"] = key.Trim();
        request.Content = JsonContent.Create(body, options: AdminJson);
        var payload = await SendAsync(request, cancellationToken).ConfigureAwait(false);
        return Strings(payload, "keysWritten");
    }

    public static AzureSubscriptionsStatus ReadSubscriptions(JsonElement payload)
    {
        static AzureSubscription? Sub(JsonElement e) =>
            e.ValueKind == JsonValueKind.Object && Text(e, "id") is { Length: > 0 } id
                ? new AzureSubscription(id, Text(e, "name") ?? id, Text(e, "user") ?? "", Flag(e, "isDefault"))
                : null;
        var subs = payload.TryGetProperty("subscriptions", out var list) && list.ValueKind == JsonValueKind.Array
            ? list.EnumerateArray().Select(Sub).OfType<AzureSubscription>().ToList()
            : [];
        var current = payload.TryGetProperty("current", out var cur) ? Sub(cur) : null;
        return new AzureSubscriptionsStatus(Flag(payload, "installed"), Flag(payload, "loggedIn"), current, subs, Text(payload, "detail"));
    }

    public static DiscoveryCatalog ReadCatalog(JsonElement payload)
    {
        var buckets = new Dictionary<string, IReadOnlyList<DiscoveredOption>>();
        foreach (var bucket in CapabilityBuckets.All)
        {
            buckets[bucket] = payload.TryGetProperty(bucket, out var arr) && arr.ValueKind == JsonValueKind.Array
                ? [.. arr.EnumerateArray().Where(o => o.ValueKind == JsonValueKind.Object).Select(o => new DiscoveredOption(
                    Text(o, "id") ?? "",
                    Text(o, "bucket") ?? bucket,
                    Text(o, "displayName") ?? Text(o, "model") ?? "",
                    Text(o, "detail") ?? "",
                    Text(o, "endpoint") ?? "",
                    Text(o, "model") ?? "",
                    Text(o, "wireFormat") ?? "",
                    Text(o, "location") ?? "",
                    Flag(o, "visionCapable"),
                    Flag(o, "supportedOnWindows"),
                    o.Clone()))]
                : [];
        }
        var recommended = new Dictionary<string, string?>();
        if (payload.TryGetProperty("recommended", out var rec) && rec.ValueKind == JsonValueKind.Object)
        {
            foreach (var bucket in CapabilityBuckets.All) recommended[bucket] = Text(rec, bucket);
        }
        static int Int(JsonElement e, string name) =>
            e.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.Number ? v.GetInt32() : 0;
        return new DiscoveryCatalog(buckets, recommended, Int(payload, "accountCount"), Int(payload, "deploymentCount"));
    }
}
