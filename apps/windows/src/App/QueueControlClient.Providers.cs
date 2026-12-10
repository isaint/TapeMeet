using System.Net;
using System.Net.Http.Json;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace AIMeetings.App;

/// <summary>Where a provider's secret comes from.</summary>
public enum ProviderAuth
{
    /// <summary>A bearer token minted by running the configured token command.</summary>
    Aad,

    /// <summary>A static key held in Windows Credential Manager.</summary>
    ApiKey
}

/// <summary>Whether the credential a provider is configured to use actually exists.</summary>
public sealed record ProviderKeyStatus(bool Configured, bool Present, string? Detail);

/// <summary>
/// One transcription or drafting backend as the queue currently sees it.
/// </summary>
/// <param name="Active">
/// True for the selected transcription provider, and for <c>ai_draft</c> when drafting is
/// switched on. Reported by the queue rather than inferred, so the UI shows the provider a
/// recording would actually go to.
/// </param>
public sealed record ProviderInfo(
    string Name,
    string Kind,
    bool Active,
    string Endpoint,
    string Model,
    ProviderAuth Auth,
    ProviderKeyStatus? Key,
    bool AadConfigured)
{
    /// <summary>True when this provider stores its secret in Credential Manager.</summary>
    public bool UsesKey => Auth == ProviderAuth.ApiKey;

    /// <summary>
    /// One line describing whether this provider could authenticate right now. Deliberately
    /// says which credential is missing: "no key" and "no token command" are fixed in
    /// different places, and collapsing them into "not configured" sends people to the
    /// wrong one.
    /// </summary>
    public string CredentialSummary => Auth switch
    {
        ProviderAuth.ApiKey when Key is { Present: true } => "Key stored in Credential Manager",
        ProviderAuth.ApiKey when Key is { Configured: false } => "Key location not configured" + Suffix(Key.Detail),
        ProviderAuth.ApiKey => "No key stored" + Suffix(Key?.Detail),
        _ => AadConfigured ? "Azure AD token command configured" : "No Azure AD token command configured"
    };

    private static string Suffix(string? detail) => string.IsNullOrWhiteSpace(detail) ? "" : $" — {detail}";
}

/// <summary>
/// The result of asking the queue to actually exercise a provider's credential and
/// endpoint. <paramref name="Credential"/> and <paramref name="Endpoint"/> are reported
/// separately because they fail for unrelated reasons and only one of them is ever the
/// thing to fix.
/// </summary>
public sealed record ProviderTestResult(bool Ok, string Credential, string Endpoint, string? Detail)
{
    public string Summary => Ok
        ? $"OK — credential {Credential}, endpoint {Endpoint}"
        : $"Failed — credential {Credential}, endpoint {Endpoint}" + (string.IsNullOrWhiteSpace(Detail) ? "" : $": {Detail}");
}

/// <summary>A short-lived Azure Speech token, scoped to a region, for realtime captions.</summary>
public sealed record RealtimeToken(string Token, string Region, IReadOnlyList<string> Locales)
{
    /// <summary>
    /// The locale captions should recognize. Falls back to the queue's first configured
    /// locale so captions and the final transcript agree on the language.
    /// </summary>
    public string Locale(string? preferred) =>
        !string.IsNullOrWhiteSpace(preferred) ? preferred : Locales.FirstOrDefault() ?? "en-US";
}

/// <summary>One enabled Azure subscription returned by <c>GET /v1/azure/status</c>.</summary>
public sealed record AzureSubscriptionInfo(
    string Id,
    string Name,
    string TenantId,
    string UserName,
    bool IsDefault,
    string DisplayLabel)
{
    public override string ToString() => string.IsNullOrWhiteSpace(DisplayLabel) ? Id : DisplayLabel;
}

/// <summary>Azure CLI installation and Entra ID login state.</summary>
public sealed record AzureCliStatusInfo(
    bool Installed,
    bool LoggedIn,
    string Message,
    AzureSubscriptionInfo? Current,
    IReadOnlyList<AzureSubscriptionInfo> Subscriptions);

/// <summary>One discovered Azure or Gateway option in one of the 4 capability buckets.</summary>
public sealed record DiscoveredOptionInfo(
    string Id,
    string Bucket,
    string Endpoint,
    string Model,
    string WireFormat,
    string DisplayName,
    string AccountName,
    string Location,
    string Detail,
    string Group = "",
    string SkuName = "",
    bool? SupportsDiarization = null,
    bool PrivateOnly = false)
{
    public override string ToString()
    {
        var label = string.IsNullOrWhiteSpace(DisplayName) ? Model : DisplayName;
        return string.IsNullOrWhiteSpace(Group) ? label : $"[{Group}] {label}";
    }
}

/// <summary>4-bucket capability discovery catalog shared across macOS and Windows.</summary>
public sealed record DiscoveryCatalogInfo(
    int AccountCount,
    int DeploymentCount,
    IReadOnlyList<DiscoveredOptionInfo> SpeechStreaming,
    IReadOnlyList<DiscoveredOptionInfo> FastTranscription,
    IReadOnlyList<DiscoveredOptionInfo> AiText,
    IReadOnlyList<DiscoveredOptionInfo> AiVision,
    string TranslatorEndpoint = "",
    int FilteredCount = 0,
    string FilteredSummary = "",
    int SkippedAccountCount = 0,
    IReadOnlyList<string>? RbacWarnings = null);

/// <summary>Selected binding sent to <c>POST /v1/connection/apply</c>.</summary>
public sealed record RoleBindingPayload(string Endpoint, string Model, string WireFormat);

/// <summary>Payload for <c>POST /v1/connection/apply</c>.</summary>
public sealed record ConnectionApplyRequest(
    string Mode,
    string SubscriptionId,
    string GatewayEndpoint,
    IReadOnlyDictionary<string, RoleBindingPayload> Roles);

/// <summary>The gateway's model catalogue, split into what each picker can offer.</summary>
public sealed record ModelCatalogue(
    IReadOnlyList<string> Transcription,
    IReadOnlyList<string> Text,
    IReadOnlyList<string> All,
    DiscoveryCatalogInfo? Buckets = null);

/// <summary>Raised when the queue answers an admin call with something other than success.</summary>
public sealed class QueueApiException : Exception
{
    public QueueApiException(string message, HttpStatusCode? status = null) : base(message) => Status = status;

    public HttpStatusCode? Status { get; }
}

public sealed partial class QueueControlClient
{
    private static readonly JsonSerializerOptions AdminJson = new()
    {
        PropertyNameCaseInsensitive = true,
        DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull
    };

    /// <summary>Providers the queue exposes, with the credential state of each.</summary>
    public async Task<IReadOnlyList<ProviderInfo>> ListProvidersAsync(CancellationToken cancellationToken = default)
    {
        var payload = await GetJsonAsync("v1/providers", cancellationToken).ConfigureAwait(false);
        if (!payload.TryGetProperty("providers", out var providers) || providers.ValueKind != JsonValueKind.Array)
        {
            throw new QueueApiException("The transcription engine returned no provider list.");
        }
        return [.. providers.EnumerateArray().Select(ReadProvider)];
    }

    /// <summary>
    /// Store a provider's API key. The secret goes to the queue, which writes it into
    /// Windows Credential Manager — it is never written to the settings file, and never
    /// comes back out over this API.
    /// </summary>
    public async Task WriteProviderKeyAsync(string provider, string secret, CancellationToken cancellationToken = default)
    {
        if (string.IsNullOrWhiteSpace(secret)) throw new ArgumentException("A key is required.", nameof(secret));
        using var request = Authorized(HttpMethod.Post, $"v1/providers/{provider}/key");
        request.Content = JsonContent.Create(new { secret });
        await SendAsync(request, cancellationToken).ConfigureAwait(false);
    }

    /// <summary>Remove a provider's stored key. Returns false when there was none.</summary>
    public async Task<bool> DeleteProviderKeyAsync(string provider, CancellationToken cancellationToken = default)
    {
        using var request = Authorized(HttpMethod.Delete, $"v1/providers/{provider}/key");
        using var response = await SendRawAsync(request, cancellationToken).ConfigureAwait(false);
        if (response.StatusCode == HttpStatusCode.NotFound) return false;
        await EnsureSuccessAsync(response, cancellationToken).ConfigureAwait(false);
        return true;
    }

    /// <summary>Ask the queue to mint a credential and reach the provider's endpoint.</summary>
    public async Task<ProviderTestResult> TestProviderAsync(string provider, CancellationToken cancellationToken = default)
    {
        using var request = Authorized(HttpMethod.Post, $"v1/providers/{provider}/test-connection");
        var payload = await SendAsync(request, cancellationToken).ConfigureAwait(false);
        return new ProviderTestResult(
            Flag(payload, "ok"),
            Text(payload, "credential") ?? "unknown",
            Text(payload, "endpoint") ?? "unknown",
            Text(payload, "detail"));
    }

    /// <summary>The gateway's model catalogue, so a model is picked rather than typed.</summary>
    public async Task<ModelCatalogue> ListModelsAsync(CancellationToken cancellationToken = default)
    {
        var payload = await GetJsonAsync("v1/models", cancellationToken).ConfigureAwait(false);
        DiscoveryCatalogInfo? buckets = null;
        if (payload.TryGetProperty("buckets", out var b) && b.ValueKind == JsonValueKind.Object)
        {
            buckets = ReadCatalog(b);
        }
        return new ModelCatalogue(Strings(payload, "transcription"), Strings(payload, "text"), Strings(payload, "all"), buckets);
    }

    /// <summary>Inspect local Azure CLI installation and Entra ID login state.</summary>
    public async Task<AzureCliStatusInfo> GetAzureCliStatusAsync(CancellationToken cancellationToken = default)
    {
        var payload = await GetJsonAsync("v1/azure/status", cancellationToken).ConfigureAwait(false);
        AzureSubscriptionInfo? current = null;
        if (payload.TryGetProperty("current", out var cur) && cur.ValueKind == JsonValueKind.Object)
        {
            current = ReadSubscription(cur);
        }
        var subs = payload.TryGetProperty("subscriptions", out var arr) && arr.ValueKind == JsonValueKind.Array
            ? arr.EnumerateArray().Where(e => e.ValueKind == JsonValueKind.Object).Select(ReadSubscription).ToList()
            : [];
        return new AzureCliStatusInfo(
            Flag(payload, "installed"),
            Flag(payload, "loggedIn"),
            Text(payload, "message") ?? "",
            current,
            subs);
    }

    /// <summary>Discover Cognitive Services / AI Foundry / Speech accounts &amp; deployments into 4 buckets.</summary>
    public async Task<DiscoveryCatalogInfo> DiscoverAzureResourcesAsync(string subscriptionId, CancellationToken cancellationToken = default)
    {
        if (string.IsNullOrWhiteSpace(subscriptionId))
            throw new ArgumentException("A subscription ID is required.", nameof(subscriptionId));
        using var request = Authorized(HttpMethod.Post, "v1/azure/discover");
        request.Content = JsonContent.Create(new { subscriptionId = subscriptionId.Trim() });
        var payload = await SendAsync(request, cancellationToken).ConfigureAwait(false);
        return ReadCatalog(payload);
    }

    /// <summary>Atomically apply a 4-bucket Azure CLI or API Gateway selection to the runtime config.</summary>
    public async Task ApplyConnectionRolesAsync(ConnectionApplyRequest apply, CancellationToken cancellationToken = default)
    {
        using var request = Authorized(HttpMethod.Post, "v1/connection/apply");
        request.Content = JsonContent.Create(new
        {
            mode = apply.Mode,
            subscriptionId = apply.SubscriptionId,
            gatewayEndpoint = apply.GatewayEndpoint,
            roles = apply.Roles.ToDictionary(
                kv => kv.Key,
                kv => new { endpoint = kv.Value.Endpoint, model = kv.Value.Model, wireFormat = kv.Value.WireFormat })
        }, options: AdminJson);
        await SendAsync(request, cancellationToken).ConfigureAwait(false);
    }

    /// <summary>
    /// Merge a whitelisted update into the queue's config file. The queue validates and
    /// hot-reloads it, so a rejected update leaves the running configuration untouched.
    /// </summary>
    public async Task UpdateConfigAsync(IReadOnlyDictionary<string, object?> update, CancellationToken cancellationToken = default)
    {
        using var request = Authorized(HttpMethod.Put, "v1/config");
        request.Content = JsonContent.Create(update, options: AdminJson);
        await SendAsync(request, cancellationToken).ConfigureAwait(false);
    }

    /// <summary>
    /// Mint a short-lived Azure Speech token for realtime captions.
    ///
    /// The app holds no Azure credential of its own: the subscription key or token command
    /// lives with the queue, and this hands back something that expires on its own within
    /// minutes.
    /// </summary>
    public async Task<RealtimeToken> IssueRealtimeTokenAsync(CancellationToken cancellationToken = default)
    {
        using var request = Authorized(HttpMethod.Post, "v1/providers/azure_speech/realtime-token");
        var payload = await SendAsync(request, cancellationToken).ConfigureAwait(false);
        var token = Text(payload, "token");
        var region = Text(payload, "region");
        if (string.IsNullOrWhiteSpace(token) || string.IsNullOrWhiteSpace(region))
        {
            throw new QueueApiException("The transcription engine issued an incomplete realtime token.");
        }
        return new RealtimeToken(token, region, Strings(payload, "locales"));
    }

    private static ProviderInfo ReadProvider(JsonElement element)
    {
        var auth = Text(element, "auth") == "keychain" ? ProviderAuth.ApiKey : ProviderAuth.Aad;
        ProviderKeyStatus? key = null;
        if (element.TryGetProperty("key", out var keyElement) && keyElement.ValueKind == JsonValueKind.Object)
        {
            key = new ProviderKeyStatus(Flag(keyElement, "configured"), Flag(keyElement, "present"), Text(keyElement, "detail"));
        }
        var aadConfigured = element.TryGetProperty("aad", out var aad)
            && aad.ValueKind == JsonValueKind.Object
            && Flag(aad, "configured");
        return new ProviderInfo(
            Text(element, "name") ?? "",
            Text(element, "kind") ?? "transcription",
            Flag(element, "active"),
            Text(element, "endpoint") ?? "",
            Text(element, "model") ?? "",
            auth,
            key,
            aadConfigured);
    }

    private async Task<JsonElement> GetJsonAsync(string path, CancellationToken cancellationToken)
    {
        using var request = Authorized(HttpMethod.Get, path);
        return await SendAsync(request, cancellationToken).ConfigureAwait(false);
    }

    private async Task<JsonElement> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
    {
        using var response = await SendRawAsync(request, cancellationToken).ConfigureAwait(false);
        return await EnsureSuccessAsync(response, cancellationToken).ConfigureAwait(false);
    }

    private async Task<HttpResponseMessage> SendRawAsync(HttpRequestMessage request, CancellationToken cancellationToken)
    {
        try
        {
            return await _adminHttp.SendAsync(request, cancellationToken).ConfigureAwait(false);
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
        {
            throw;
        }
        catch (Exception ex) when (ex is HttpRequestException or TaskCanceledException)
        {
            SetStatus(new QueueStatus(QueueControlState.Unreachable, Message: ex.Message));
            throw new QueueApiException("The transcription engine is not responding. Try again.");
        }
    }

    /// <summary>
    /// Turn a non-2xx answer into an exception that names what the queue objected to.
    /// The body carries the queue's own <c>error</c>/<c>detail</c> fields, and those are
    /// the only text that distinguishes "no key stored" from "Credential Manager refused
    /// the write".
    /// </summary>
    private static async Task<JsonElement> EnsureSuccessAsync(HttpResponseMessage response, CancellationToken cancellationToken)
    {
        var body = await response.Content.ReadAsStringAsync(cancellationToken).ConfigureAwait(false);
        JsonElement payload = default;
        var parsed = false;
        try
        {
            using var document = JsonDocument.Parse(string.IsNullOrWhiteSpace(body) ? "{}" : body);
            payload = document.RootElement.Clone();
            parsed = true;
        }
        catch (JsonException) { }

        if (response.IsSuccessStatusCode)
        {
            if (!parsed) throw new QueueApiException("The transcription engine returned a response that could not be parsed.", response.StatusCode);
            return payload;
        }

        var detail = parsed ? Text(payload, "detail") ?? Text(payload, "error") : null;
        throw new QueueApiException(detail ?? $"The transcription engine rejected the request ({(int)response.StatusCode}).", response.StatusCode);
    }

    private static AzureSubscriptionInfo ReadSubscription(JsonElement element) =>
        new(
            Text(element, "id") ?? "",
            Text(element, "name") ?? "",
            Text(element, "tenantId") ?? "",
            Text(element, "userName") ?? "",
            Flag(element, "isDefault"),
            Text(element, "displayLabel") ?? Text(element, "name") ?? Text(element, "id") ?? "");

    private static DiscoveredOptionInfo ReadOption(JsonElement element) =>
        new(
            Text(element, "id") ?? "",
            Text(element, "bucket") ?? "",
            Text(element, "endpoint") ?? "",
            Text(element, "model") ?? "",
            Text(element, "wireFormat") ?? "",
            Text(element, "displayName") ?? Text(element, "model") ?? "",
            Text(element, "accountName") ?? "",
            Text(element, "location") ?? "",
            Text(element, "detail") ?? "",
            Text(element, "group") ?? "",
            Text(element, "skuName") ?? "",
            NullableFlag(element, "supportsDiarization"),
            Flag(element, "privateOnly"));

    private static IReadOnlyList<DiscoveredOptionInfo> ReadOptions(JsonElement element, string name) =>
        element.ValueKind == JsonValueKind.Object && element.TryGetProperty(name, out var arr) && arr.ValueKind == JsonValueKind.Array
            ? [.. arr.EnumerateArray().Where(v => v.ValueKind == JsonValueKind.Object).Select(ReadOption)]
            : [];

    private static int Number(JsonElement element, string name) =>
        element.ValueKind == JsonValueKind.Object && element.TryGetProperty(name, out var val) && val.TryGetInt32(out var i) ? i : 0;

    private static int ArrayCount(JsonElement element, string name) =>
        element.ValueKind == JsonValueKind.Object && element.TryGetProperty(name, out var arr) && arr.ValueKind == JsonValueKind.Array
            ? arr.GetArrayLength()
            : 0;

    private static bool? NullableFlag(JsonElement element, string name)
    {
        if (element.ValueKind != JsonValueKind.Object || !element.TryGetProperty(name, out var val)) return null;
        return val.ValueKind switch
        {
            JsonValueKind.True => true,
            JsonValueKind.False => false,
            _ => null
        };
    }

    private static DiscoveryCatalogInfo ReadCatalog(JsonElement element) =>
        new(
            Number(element, "accountCount"),
            Number(element, "deploymentCount"),
            ReadOptions(element, "speechStreaming"),
            ReadOptions(element, "fastTranscription"),
            ReadOptions(element, "aiText"),
            ReadOptions(element, "aiVision"),
            Text(element, "translatorEndpoint") ?? "",
            ArrayCount(element, "filteredDeployments"),
            Text(element, "filteredSummary") ?? "",
            ArrayCount(element, "skippedAccounts"),
            Strings(element, "rbacWarnings"));

    private static string? Text(JsonElement element, string name) =>
        element.ValueKind == JsonValueKind.Object && element.TryGetProperty(name, out var value) && value.ValueKind == JsonValueKind.String
            ? value.GetString()
            : null;

    private static bool Flag(JsonElement element, string name) =>
        element.ValueKind == JsonValueKind.Object && element.TryGetProperty(name, out var value) && value.ValueKind == JsonValueKind.True;

    private static IReadOnlyList<string> Strings(JsonElement element, string name) =>
        element.ValueKind == JsonValueKind.Object && element.TryGetProperty(name, out var value) && value.ValueKind == JsonValueKind.Array
            ? [.. value.EnumerateArray().Where(v => v.ValueKind == JsonValueKind.String).Select(v => v.GetString()!)]
            : [];
}
