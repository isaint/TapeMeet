namespace AIMeetings.App;

/// <summary>
/// Dual-mode Connection &amp; AI administration (parity with macOS Settings -&gt; Connection):
/// 1. Azure CLI (Entra ID / AAD) — zero API keys: checks <c>az login</c>, lists subscriptions,
///    discovers Cognitive Services / AI Foundry / OpenAI / Speech accounts &amp; deployments into
///    4 capability buckets (Speech Streaming, Fast Transcription, AI Text, AI Vision).
/// 2. API Gateway (Key) — OpenAI-compatible endpoint + key stored in Windows Credential Manager,
///    with <c>/v1/models</c> auto-classified into the same 4 capability buckets.
/// 3. Advanced Providers — direct per-provider endpoint/model/credential inspection and testing.
/// </summary>
public sealed class ProvidersTabPage : TabPage
{
    private readonly QueueControlClient _queue;
    private readonly TabControl _modes = new() { Dock = DockStyle.Top, Height = 435 };
    private readonly Label _status = new() { Left = 12, Top = 446, Width = 740, Height = 44, ForeColor = SystemColors.GrayText };

    // --- Tab 1: Azure CLI (Entra ID / AAD) ---
    private readonly Label _azStatus = new() { Left = 14, Top = 14, Width = 470, Height = 34 };
    private readonly Button _azCheck = new() { Text = "Re-check", Left = 492, Top = 12, Width = 100 };
    private readonly Button _azCopyLogin = new() { Text = "Copy `az login`", Left = 600, Top = 12, Width = 124 };
    private readonly ComboBox _azSubs = new() { Left = 160, Top = 58, Width = 380, DropDownStyle = ComboBoxStyle.DropDownList };
    private readonly Button _azDiscover = new() { Text = "Load / Refresh Resources", Left = 548, Top = 56, Width = 176 };
    private readonly ComboBox _azStream = new() { Left = 160, Top = 110, Width = 564, DropDownStyle = ComboBoxStyle.DropDownList };
    private readonly ComboBox _azFast = new() { Left = 160, Top = 148, Width = 564, DropDownStyle = ComboBoxStyle.DropDownList };
    private readonly ComboBox _azText = new() { Left = 160, Top = 186, Width = 564, DropDownStyle = ComboBoxStyle.DropDownList };
    private readonly ComboBox _azVision = new() { Left = 160, Top = 224, Width = 564, DropDownStyle = ComboBoxStyle.DropDownList };
    private readonly Button _azApply = new() { Text = "Apply Azure Selection", Left = 160, Top = 270, Width = 180 };
    private readonly Label _azSummary = new() { Left = 14, Top = 312, Width = 710, Height = 60, ForeColor = SystemColors.GrayText };

    // --- Tab 2: API Gateway (Key) ---
    private readonly TextBox _gwEndpoint = new()
    {
        Left = 160, Top = 14, Width = 564,
        PlaceholderText = "https://your-gateway.example.com"
    };
    private readonly Button _gwSetKey = new() { Text = "Set API Key…", Left = 160, Top = 48, Width = 120 };
    private readonly Button _gwClearKey = new() { Text = "Remove Key", Left = 288, Top = 48, Width = 110 };
    private readonly Button _gwLoad = new() { Text = "Test & Load Models", Left = 406, Top = 48, Width = 156 };
    private readonly Label _gwKeyInfo = new() { Left = 570, Top = 53, Width = 154, ForeColor = SystemColors.GrayText };
    private readonly ComboBox _gwStream = new() { Left = 160, Top = 104, Width = 564, DropDownStyle = ComboBoxStyle.DropDownList };
    private readonly ComboBox _gwFast = new() { Left = 160, Top = 142, Width = 564, DropDownStyle = ComboBoxStyle.DropDownList };
    private readonly ComboBox _gwText = new() { Left = 160, Top = 180, Width = 564, DropDownStyle = ComboBoxStyle.DropDownList };
    private readonly ComboBox _gwVision = new() { Left = 160, Top = 218, Width = 564, DropDownStyle = ComboBoxStyle.DropDownList };
    private readonly Button _gwApply = new() { Text = "Apply Gateway Selection", Left = 160, Top = 264, Width = 190 };
    private readonly Label _gwSummary = new()
    {
        Left = 14, Top = 306, Width = 710, Height = 64, ForeColor = SystemColors.GrayText,
        Text = "API keys are stored only in Windows Credential Manager and never written to config files."
    };

    // --- Tab 3: Advanced Providers ---
    private readonly ListView _list = new()
    {
        Left = 12, Top = 12, Width = 712, Height = 170,
        View = View.Details, FullRowSelect = true, MultiSelect = false, HideSelection = false
    };
    private readonly TextBox _endpoint = new() { Left = 110, Top = 196, Width = 614 };
    private readonly ComboBox _model = new() { Left = 110, Top = 228, Width = 380 };
    private readonly ComboBox _auth = new() { Left = 110, Top = 260, Width = 200, DropDownStyle = ComboBoxStyle.DropDownList };
    private readonly Button _save = new() { Text = "Save", Left = 110, Top = 296, Width = 96 };
    private readonly Button _test = new() { Text = "Test connection", Left = 214, Top = 296, Width = 130 };
    private readonly Button _setKey = new() { Text = "Set key…", Left = 352, Top = 296, Width = 100 };
    private readonly Button _clearKey = new() { Text = "Remove key", Left = 460, Top = 296, Width = 110 };
    private readonly Button _refresh = new() { Text = "Refresh", Left = 628, Top = 296, Width = 96 };

    private IReadOnlyList<ProviderInfo> _providers = [];
    private ModelCatalogue? _models;
    private AzureCliStatusInfo? _cliStatus;

    public ProvidersTabPage(QueueControlClient queue) : base("Connection & AI")
    {
        _queue = queue;
        Padding = new Padding(8);

        _modes.TabPages.Add(BuildAzureTab());
        _modes.TabPages.Add(BuildGatewayTab());
        _modes.TabPages.Add(BuildAdvancedTab());

        Controls.Add(_modes);
        Controls.Add(_status);

        _ = RunAsync(InitializeAsync);
    }

    private TabPage BuildAzureTab()
    {
        var page = new TabPage("Azure CLI (Entra ID / AAD)");
        _azStatus.Text = "Checking Azure CLI (az login) status…";
        page.Controls.AddRange([
            _azStatus, _azCheck, _azCopyLogin,
            new Label { Text = "Azure Subscription", Left = 14, Top = 61, Width = 140 }, _azSubs, _azDiscover,
            new Label { Text = "Speech Streaming", Left = 14, Top = 113, Width = 140 }, _azStream,
            new Label { Text = "Fast Transcription", Left = 14, Top = 151, Width = 140 }, _azFast,
            new Label { Text = "AI Text & Summary", Left = 14, Top = 189, Width = 140 }, _azText,
            new Label { Text = "AI Vision (Screen)", Left = 14, Top = 227, Width = 140 }, _azVision,
            _azApply, _azSummary
        ]);
        _azSummary.Text = "Zero API keys: uses short-lived Entra ID tokens via `az account get-access-token`. Each capability remembers its owning Azure resource endpoint and wire protocol (Anthropic / OpenAI / Speech).";

        _azCheck.Click += async (_, _) => await RunAsync(CheckAzureCliAsync);
        _azCopyLogin.Click += (_, _) =>
        {
            Clipboard.SetText("az login");
            Report("Copied `az login` to clipboard. Run it in Terminal / PowerShell, then click Re-check.");
        };
        _azDiscover.Click += async (_, _) => await RunAsync(DiscoverAzureAsync);
        _azApply.Click += async (_, _) => await RunAsync(ApplyAzureAsync);
        return page;
    }

    private TabPage BuildGatewayTab()
    {
        var page = new TabPage("API Gateway (Key)");
        page.Controls.AddRange([
            new Label { Text = "Gateway Endpoint", Left = 14, Top = 17, Width = 140 }, _gwEndpoint,
            new Label { Text = "API Key", Left = 14, Top = 53, Width = 140 }, _gwSetKey, _gwClearKey, _gwLoad, _gwKeyInfo,
            new Label { Text = "Speech Streaming", Left = 14, Top = 107, Width = 140 }, _gwStream,
            new Label { Text = "Fast Transcription", Left = 14, Top = 145, Width = 140 }, _gwFast,
            new Label { Text = "AI Text & Summary", Left = 14, Top = 183, Width = 140 }, _gwText,
            new Label { Text = "AI Vision (Screen)", Left = 14, Top = 221, Width = 140 }, _gwVision,
            _gwApply, _gwSummary
        ]);

        _gwSetKey.Click += async (_, _) => await RunAsync(SetGatewayKeyAsync);
        _gwClearKey.Click += async (_, _) => await RunAsync(ClearGatewayKeyAsync);
        _gwLoad.Click += async (_, _) => await RunAsync(TestAndLoadGatewayAsync);
        _gwApply.Click += async (_, _) => await RunAsync(ApplyGatewayAsync);
        return page;
    }

    private TabPage BuildAdvancedTab()
    {
        var page = new TabPage("Advanced Providers");
        _list.Columns.Add("Provider", 150);
        _list.Columns.Add("Use", 60);
        _list.Columns.Add("Auth", 80);
        _list.Columns.Add("Credential", 230);
        _list.Columns.Add("Model", 170);
        _auth.Items.AddRange(["Azure AD token", "API key"]);
        page.Controls.AddRange([
            _list,
            new Label { Text = "Endpoint", Left = 12, Top = 199, Width = 92 }, _endpoint,
            new Label { Text = "Model", Left = 12, Top = 231, Width = 92 }, _model,
            new Label { Text = "Authentication", Left = 12, Top = 263, Width = 92 }, _auth,
            _save, _test, _setKey, _clearKey, _refresh
        ]);
        _list.SelectedIndexChanged += (_, _) => ShowSelection();
        _save.Click += async (_, _) => await RunAsync(SaveAsync);
        _test.Click += async (_, _) => await RunAsync(TestAsync);
        _setKey.Click += async (_, _) => await RunAsync(SetKeyAsync);
        _clearKey.Click += async (_, _) => await RunAsync(ClearKeyAsync);
        _refresh.Click += async (_, _) => await RunAsync(ReloadAsync);
        return page;
    }

    private ProviderInfo? Selected => _list.SelectedItems.Count == 0 ? null : _providers.ElementAtOrDefault(_list.SelectedItems[0].Index);

    private async Task InitializeAsync()
    {
        await ReloadAsync().ConfigureAwait(true);
        await CheckAzureCliAsync().ConfigureAwait(true);
    }

    private async Task CheckAzureCliAsync()
    {
        _cliStatus = await _queue.GetAzureCliStatusAsync().ConfigureAwait(true);
        _azSubs.Items.Clear();
        if (_cliStatus.LoggedIn)
        {
            _azStatus.Text = $"Azure CLI signed in ({_cliStatus.Current?.UserName ?? _cliStatus.Current?.Name ?? "Entra ID"}) — {_cliStatus.Subscriptions.Count} subscription(s).";
            foreach (var sub in _cliStatus.Subscriptions) _azSubs.Items.Add(sub);
            if (_azSubs.Items.Count > 0) _azSubs.SelectedIndex = 0;
        }
        else if (!_cliStatus.Installed)
        {
            _azStatus.Text = "Azure CLI (az) not installed. Install Azure CLI or switch to API Gateway (Key).";
        }
        else
        {
            _azStatus.Text = "Azure CLI not signed in. Click 'Copy `az login`', sign in, then Re-check.";
        }
        UpdateActionStates();
    }

    private async Task DiscoverAzureAsync()
    {
        if (_azSubs.SelectedItem is not AzureSubscriptionInfo sub)
            throw new InvalidOperationException("Select an Azure subscription first.");
        Report($"Discovering Cognitive Services / AI Foundry resources in {sub.Name}…");
        var catalog = await _queue.DiscoverAzureResourcesAsync(sub.Id).ConfigureAwait(true);
        FillBuckets(catalog, _azStream, _azFast, _azText, _azVision);
        var filterNote = catalog.FilteredCount > 0 || catalog.SkippedAccountCount > 0
            ? $" | Auto-filtered {catalog.FilteredCount} deployment(s)" + (string.IsNullOrWhiteSpace(catalog.FilteredSummary) ? "" : $" ({catalog.FilteredSummary})")
            : "";
        var rbacNote = catalog.RbacWarnings is { Count: > 0 }
            ? "\nRBAC warning: " + string.Join("; ", catalog.RbacWarnings)
            : "";
        _azSummary.Text = $"Discovered {catalog.AccountCount} account(s), {catalog.DeploymentCount} deployment(s){filterNote}.{rbacNote}";
        Report($"Discovered {catalog.AccountCount} account(s), {catalog.DeploymentCount} deployment(s) "
            + $"(Streaming {catalog.SpeechStreaming.Count} / Fast {catalog.FastTranscription.Count} / Text {catalog.AiText.Count} / Vision {catalog.AiVision.Count}).");
    }

    private async Task ApplyAzureAsync()
    {
        if (_azSubs.SelectedItem is not AzureSubscriptionInfo sub)
            throw new InvalidOperationException("Select an Azure subscription first.");
        var roles = CollectSelectedRoles(_azStream, _azFast, _azText, _azVision);
        if (roles.Count == 0)
            throw new InvalidOperationException("Click 'Load / Refresh Resources' and pick at least one capability first.");
        await _queue.ApplyConnectionRolesAsync(new ConnectionApplyRequest("azure", sub.Id, "", roles)).ConfigureAwait(true);
        await ReloadAsync().ConfigureAwait(true);
        Report($"Applied Azure CLI (Entra ID) configuration for {sub.Name}.");
    }

    private async Task SetGatewayKeyAsync()
    {
        using var prompt = new SecretPromptForm("API Gateway (litellm_speech)");
        if (prompt.ShowDialog(this) != DialogResult.OK) return;
        await EnsureGatewayKeySlotAsync().ConfigureAwait(true);
        await _queue.WriteProviderKeyAsync("litellm_speech", prompt.Secret).ConfigureAwait(true);
        await ReloadAsync().ConfigureAwait(true);
        Report("Gateway API key stored in Windows Credential Manager.");
    }

    private async Task ClearGatewayKeyAsync()
    {
        if (MessageBox.Show("Remove the stored API Gateway key?", "Remove key", MessageBoxButtons.YesNo) != DialogResult.Yes) return;
        var removed = await _queue.DeleteProviderKeyAsync("litellm_speech").ConfigureAwait(true);
        await ReloadAsync().ConfigureAwait(true);
        Report(removed ? "Gateway API key removed." : "No Gateway API key was stored.");
    }

    private async Task EnsureGatewayKeySlotAsync()
    {
        var gw = _providers.FirstOrDefault(p => p.Name == "litellm_speech");
        if (gw?.Key is not { Configured: true })
        {
            await _queue.UpdateConfigAsync(new Dictionary<string, object?>
            {
                ["litellm_speech"] = new Dictionary<string, object?>
                {
                    ["key_service"] = "aimeetings-litellm-speech",
                    ["key_account"] = "default"
                }
            }).ConfigureAwait(true);
        }
    }

    private async Task TestAndLoadGatewayAsync()
    {
        var ep = _gwEndpoint.Text.Trim().TrimEnd('/');
        if (string.IsNullOrWhiteSpace(ep))
            throw new InvalidOperationException("Enter a Gateway endpoint URL (e.g. https://your-gateway.example.com).");
        await _queue.UpdateConfigAsync(new Dictionary<string, object?>
        {
            ["litellm_speech"] = new Dictionary<string, object?>
            {
                ["endpoint"] = ep.EndsWith("/v1/audio/transcriptions", StringComparison.OrdinalIgnoreCase)
                    ? ep
                    : ep + "/v1/audio/transcriptions",
                ["auth_mode"] = "api_key"
            }
        }).ConfigureAwait(true);
        _models = await _queue.ListModelsAsync().ConfigureAwait(true);
        if (_models.Buckets is not null)
        {
            FillBuckets(_models.Buckets, _gwStream, _gwFast, _gwText, _gwVision);
            Report($"Connected to gateway — loaded {_models.All.Count} model(s) into 4 buckets.");
        }
        else
        {
            Report($"Connected to gateway — loaded {_models.All.Count} model(s).");
        }
    }

    private async Task ApplyGatewayAsync()
    {
        var ep = _gwEndpoint.Text.Trim();
        if (string.IsNullOrWhiteSpace(ep))
            throw new InvalidOperationException("Enter a Gateway endpoint URL first.");
        var roles = CollectSelectedRoles(_gwStream, _gwFast, _gwText, _gwVision);
        if (roles.Count == 0)
            throw new InvalidOperationException("Click 'Test & Load Models' and pick at least one model first.");
        await _queue.ApplyConnectionRolesAsync(new ConnectionApplyRequest("gateway", "", ep, roles)).ConfigureAwait(true);
        await ReloadAsync().ConfigureAwait(true);
        Report("Applied API Gateway configuration.");
    }

    private static void FillBuckets(
        DiscoveryCatalogInfo catalog,
        ComboBox stream,
        ComboBox fast,
        ComboBox text,
        ComboBox vision)
    {
        PopulateCombo(stream, catalog.SpeechStreaming);
        PopulateCombo(fast, catalog.FastTranscription);
        PopulateCombo(text, catalog.AiText);
        PopulateCombo(vision, catalog.AiVision);
    }

    private static void PopulateCombo(ComboBox box, IReadOnlyList<DiscoveredOptionInfo> items)
    {
        box.Items.Clear();
        foreach (var item in items) box.Items.Add(item);
        if (box.Items.Count > 0) box.SelectedIndex = 0;
    }

    private static Dictionary<string, RoleBindingPayload> CollectSelectedRoles(
        ComboBox stream,
        ComboBox fast,
        ComboBox text,
        ComboBox vision)
    {
        var roles = new Dictionary<string, RoleBindingPayload>();
        AddIfSelected(roles, "speechStreaming", stream);
        AddIfSelected(roles, "fastTranscription", fast);
        AddIfSelected(roles, "aiText", text);
        AddIfSelected(roles, "aiVision", vision);
        return roles;
    }

    private static void AddIfSelected(Dictionary<string, RoleBindingPayload> roles, string key, ComboBox box)
    {
        if (box.SelectedItem is DiscoveredOptionInfo opt)
        {
            roles[key] = new RoleBindingPayload(opt.Endpoint, opt.Model, opt.WireFormat);
        }
    }

    private async Task ReloadAsync()
    {
        _providers = await _queue.ListProvidersAsync().ConfigureAwait(true);
        var selectedName = Selected?.Name;
        _list.BeginUpdate();
        _list.Items.Clear();
        foreach (var provider in _providers)
        {
            _list.Items.Add(new ListViewItem([
                provider.Name,
                provider.Active ? "active" : "",
                provider.UsesKey ? "API key" : "Azure AD",
                provider.CredentialSummary,
                provider.Model
            ]));
        }
        _list.EndUpdate();
        var index = selectedName is null ? 0 : Math.Max(0, _providers.ToList().FindIndex(p => p.Name == selectedName));
        if (_list.Items.Count > index) _list.Items[index].Selected = true;

        var gw = _providers.FirstOrDefault(p => p.Name == "litellm_speech");
        if (gw is not null)
        {
            if (string.IsNullOrWhiteSpace(_gwEndpoint.Text) && !string.IsNullOrWhiteSpace(gw.Endpoint))
            {
                _gwEndpoint.Text = StripPathSuffix(gw.Endpoint);
            }
            _gwKeyInfo.Text = gw.Key is { Present: true } ? "Key stored ✓" : "No key stored";
        }

        ShowSelection();
        await LoadModelsAsync().ConfigureAwait(true);
        Report("Loaded " + _providers.Count + " provider(s).");
    }

    private static string StripPathSuffix(string endpoint)
    {
        if (!Uri.TryCreate(endpoint, UriKind.Absolute, out var uri)) return endpoint;
        return $"{uri.Scheme}://{uri.Authority}";
    }

    private async Task LoadModelsAsync()
    {
        try
        {
            _models = await _queue.ListModelsAsync().ConfigureAwait(true);
            if (_models.Buckets is not null && _gwText.Items.Count == 0)
            {
                FillBuckets(_models.Buckets, _gwStream, _gwFast, _gwText, _gwVision);
            }
        }
        catch (QueueApiException)
        {
            _models = null;
        }
        ShowSelection();
    }

    private void ShowSelection()
    {
        var provider = Selected;
        var enabled = provider is not null;
        _endpoint.Enabled = _model.Enabled = _auth.Enabled = _save.Enabled = _test.Enabled = enabled;
        _setKey.Enabled = _clearKey.Enabled = provider?.UsesKey == true;
        if (provider is null) return;
        _endpoint.Text = provider.Endpoint;
        _auth.SelectedIndex = provider.UsesKey ? 1 : 0;
        _model.Items.Clear();
        var catalogue = provider.Kind == "ai_draft" ? _models?.Text : _models?.Transcription;
        if (catalogue is { Count: > 0 }) _model.Items.AddRange([.. catalogue]);
        _model.Text = provider.Model;
    }

    private void UpdateActionStates()
    {
        var loggedIn = _cliStatus?.LoggedIn == true;
        _azSubs.Enabled = loggedIn;
        _azDiscover.Enabled = loggedIn && _azSubs.Items.Count > 0;
        _azApply.Enabled = loggedIn;
    }

    private async Task SaveAsync()
    {
        var provider = Selected ?? throw new InvalidOperationException("Select a provider first.");
        var section = new Dictionary<string, object?>
        {
            ["endpoint"] = _endpoint.Text.Trim(),
            ["auth_mode"] = _auth.SelectedIndex == 1 ? "api_key" : "aad"
        };
        if (!string.IsNullOrWhiteSpace(_model.Text))
        {
            section[provider.Name == "aoai_transcription" ? "deployment" : "model"] = _model.Text.Trim();
            if (provider.Name == "aoai_transcription") section["model"] = _model.Text.Trim();
        }
        await _queue.UpdateConfigAsync(new Dictionary<string, object?> { [provider.Name] = section }).ConfigureAwait(true);
        await ReloadAsync().ConfigureAwait(true);
        Report($"Saved {provider.Name}.");
    }

    private async Task TestAsync()
    {
        var provider = Selected ?? throw new InvalidOperationException("Select a provider first.");
        Report($"Testing {provider.Name}…");
        var result = await _queue.TestProviderAsync(provider.Name).ConfigureAwait(true);
        Report(result.Summary);
    }

    private async Task SetKeyAsync()
    {
        var provider = Selected ?? throw new InvalidOperationException("Select a provider first.");
        using var prompt = new SecretPromptForm(provider.Name);
        if (prompt.ShowDialog(this) != DialogResult.OK) return;
        if (provider.Key is not { Configured: true })
        {
            await _queue.UpdateConfigAsync(new Dictionary<string, object?>
            {
                [provider.Name] = new Dictionary<string, object?>
                {
                    ["key_service"] = "aimeetings-" + provider.Name.Replace('_', '-'),
                    ["key_account"] = "default"
                }
            }).ConfigureAwait(true);
        }
        await _queue.WriteProviderKeyAsync(provider.Name, prompt.Secret).ConfigureAwait(true);
        await ReloadAsync().ConfigureAwait(true);
        Report($"Key stored for {provider.Name} in Windows Credential Manager.");
    }

    private async Task ClearKeyAsync()
    {
        var provider = Selected ?? throw new InvalidOperationException("Select a provider first.");
        if (MessageBox.Show($"Remove the stored key for {provider.Name}?", "Remove key", MessageBoxButtons.YesNo) != DialogResult.Yes) return;
        var removed = await _queue.DeleteProviderKeyAsync(provider.Name).ConfigureAwait(true);
        await ReloadAsync().ConfigureAwait(true);
        Report(removed ? $"Key removed for {provider.Name}." : $"No key was stored for {provider.Name}.");
    }

    private async Task RunAsync(Func<Task> action)
    {
        SetBusy(true);
        try { await action().ConfigureAwait(true); }
        catch (QueueApiException ex) { Report(ex.Message); }
        catch (InvalidOperationException ex) { Report(ex.Message); }
        finally { SetBusy(false); }
    }

    private void SetBusy(bool busy)
    {
        foreach (var button in new[] { _save, _test, _setKey, _clearKey, _refresh, _azCheck, _azDiscover, _azApply, _gwSetKey, _gwClearKey, _gwLoad, _gwApply })
        {
            button.Enabled = !busy;
        }
        if (!busy)
        {
            ShowSelection();
            UpdateActionStates();
        }
        Cursor = busy ? Cursors.WaitCursor : Cursors.Default;
    }

    private void Report(string message) => _status.Text = message;
}

/// <summary>
/// Collects an API key without echoing it and without leaving it anywhere. Deliberately a
/// dialog rather than a field on the tab: a masked textbox sitting in a settings window
/// invites the key being pasted, forgotten, and saved with everything else.
/// </summary>
internal sealed class SecretPromptForm : Form
{
    private readonly TextBox _secret = new() { Left = 16, Top = 48, Width = 420, UseSystemPasswordChar = true };

    public SecretPromptForm(string provider)
    {
        Text = $"API key for {provider}";
        Width = 480;
        Height = 170;
        FormBorderStyle = FormBorderStyle.FixedDialog;
        StartPosition = FormStartPosition.CenterParent;
        MinimizeBox = false;
        MaximizeBox = false;
        var ok = new Button { Text = "Store", Left = 260, Top = 88, Width = 84, DialogResult = DialogResult.OK };
        var cancel = new Button { Text = "Cancel", Left = 352, Top = 88, Width = 84, DialogResult = DialogResult.Cancel };
        ok.Click += (_, _) => { if (_secret.Text.Trim().Length == 0) DialogResult = DialogResult.None; };
        Controls.AddRange([
            new Label { Text = "The key is written to Windows Credential Manager by the transcription engine.", Left = 16, Top = 16, Width = 430 },
            _secret, ok, cancel
        ]);
        AcceptButton = ok;
        CancelButton = cancel;
    }

    public string Secret => _secret.Text.Trim();
}
