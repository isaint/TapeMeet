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

/// <summary>The gateway's model catalogue, split into what each picker can offer.</summary>
public sealed record ModelCatalogue(IReadOnlyList<string> Transcription, IReadOnlyList<string> Text, IReadOnlyList<string> All);

/// <summary>Local Azure CLI sign-in and Cognitive Services token readiness (never carries raw tokens).</summary>
public sealed record AzureCliAuthStatus(
    bool Installed,
    bool LoggedIn,
    string? Account,
    string? Subscription,
    string? Detail,
    bool TokenReady = false,
    string? TokenDetail = null);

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
        return new ModelCatalogue(Strings(payload, "transcription"), Strings(payload, "text"), Strings(payload, "all"));
    }

    /// <summary>Check local Azure CLI installation and signed-in account without prompting.</summary>
    public async Task<AzureCliAuthStatus> GetAzureCliStatusAsync(CancellationToken cancellationToken = default)
    {
        var payload = await GetJsonAsync("v1/auth/azure-cli/status", cancellationToken).ConfigureAwait(false);
        return ReadAzureCliStatus(payload);
    }

    /// <summary>Verify an existing Azure CLI session can mint a Cognitive Services bearer token.</summary>
    public async Task<AzureCliAuthStatus> VerifyAzureCliAsync(CancellationToken cancellationToken = default)
    {
        using var request = Authorized(HttpMethod.Post, "v1/auth/azure-cli/verify");
        var payload = await SendAsync(request, cancellationToken).ConfigureAwait(false);
        return ReadAzureCliStatus(payload);
    }

    /// <summary>Run interactive <c>az login</c> (opens system browser) and verify token minting.</summary>
    public async Task<AzureCliAuthStatus> LoginAzureCliAsync(CancellationToken cancellationToken = default)
    {
        using var request = Authorized(HttpMethod.Post, "v1/auth/azure-cli/login");
        var payload = await SendAsync(request, cancellationToken).ConfigureAwait(false);
        return ReadAzureCliStatus(payload);
    }

    private static AzureCliAuthStatus ReadAzureCliStatus(JsonElement payload) => new(
        Flag(payload, "installed"),
        Flag(payload, "loggedIn"),
        Text(payload, "account"),
        Text(payload, "subscription"),
        Text(payload, "detail"),
        Flag(payload, "tokenReady"),
        Text(payload, "tokenDetail"));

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
            // JsonContent streams without a length, so HttpClient sends it chunked. The engine's
            // http.server reads only Content-Length bodies and would see an empty request
            // (every config update / key write / connection apply silently became "{}").
            if (request.Content is not null)
            {
                await request.Content.LoadIntoBufferAsync(cancellationToken).ConfigureAwait(false);
            }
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
