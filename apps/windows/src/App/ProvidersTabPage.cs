namespace AIMeetings.App;

/// <summary>
/// Administration for the transcription and drafting backends: which one is active, where
/// it lives, which model it uses, and — the part that has no other home on Windows — the
/// API keys, which are written into Credential Manager by the queue and never stored in
/// this app's settings file.
/// </summary>
public sealed class ProvidersTabPage : TabPage
{
    private readonly QueueControlClient _queue;
    private readonly ListView _list = new()
    {
        Left = 12,
        Top = 12,
        Width = 700,
        Height = 190,
        View = View.Details,
        FullRowSelect = true,
        MultiSelect = false,
        HideSelection = false
    };
    private readonly TextBox _endpoint = new() { Left = 110, Top = 240, Width = 602 };
    private readonly ComboBox _model = new() { Left = 110, Top = 272, Width = 380 };
    private readonly ComboBox _auth = new() { Left = 110, Top = 304, Width = 200, DropDownStyle = ComboBoxStyle.DropDownList };
    private readonly Button _save = new() { Text = "Save", Left = 110, Top = 340, Width = 96 };
    private readonly Button _test = new() { Text = "Test connection", Left = 214, Top = 340, Width = 130 };
    private readonly Button _setKey = new() { Text = "Set key…", Left = 352, Top = 340, Width = 100 };
    private readonly Button _clearKey = new() { Text = "Remove key", Left = 460, Top = 340, Width = 110 };
    private readonly Button _refresh = new() { Text = "Refresh", Left = 616, Top = 340, Width = 96 };
    private readonly Label _status = new() { Left = 12, Top = 380, Width = 700, Height = 56, ForeColor = SystemColors.GrayText };

    private IReadOnlyList<ProviderInfo> _providers = [];
    private ModelCatalogue? _models;

    public ProvidersTabPage(QueueControlClient queue) : base("AI & Keys")
    {
        _queue = queue;
        Padding = new Padding(12);
        _list.Columns.Add("Provider", 150);
        _list.Columns.Add("Use", 60);
        _list.Columns.Add("Auth", 80);
        _list.Columns.Add("Credential", 220);
        _list.Columns.Add("Model", 170);
        _auth.Items.AddRange(["Azure AD token", "API key"]);
        Controls.AddRange([
            _list,
            new Label { Text = "Endpoint", Left = 12, Top = 243, Width = 92 }, _endpoint,
            new Label { Text = "Model", Left = 12, Top = 275, Width = 92 }, _model,
            new Label { Text = "Authentication", Left = 12, Top = 307, Width = 92 }, _auth,
            _save, _test, _setKey, _clearKey, _refresh, _status
        ]);
        _list.SelectedIndexChanged += (_, _) => ShowSelection();
        _save.Click += async (_, _) => await RunAsync(SaveAsync);
        _test.Click += async (_, _) => await RunAsync(TestAsync);
        _setKey.Click += async (_, _) => await RunAsync(SetKeyAsync);
        _clearKey.Click += async (_, _) => await RunAsync(ClearKeyAsync);
        _refresh.Click += async (_, _) => await RunAsync(ReloadAsync);
        _ = RunAsync(ReloadAsync);
    }

    private ProviderInfo? Selected => _list.SelectedItems.Count == 0 ? null : _providers.ElementAtOrDefault(_list.SelectedItems[0].Index);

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
        ShowSelection();
        await LoadModelsAsync().ConfigureAwait(true);
        Report("Loaded " + _providers.Count + " provider(s).");
    }

    /// <summary>
    /// Populate the model picker from the gateway catalogue. A failure here is not an
    /// error worth interrupting anyone with — the catalogue only exists for LiteLLM, and a
    /// model can always be typed by hand — so it degrades to a free-text box.
    /// </summary>
    private async Task LoadModelsAsync()
    {
        try { _models = await _queue.ListModelsAsync().ConfigureAwait(true); }
        catch (QueueApiException) { _models = null; }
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
        // Azure Speech direct has no model; through an OpenAI-compatible gateway the model
        // (e.g. mai-transcribe-2.5) selects the route, so the field stays editable.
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
            // Azure OpenAI routes on the deployment name; the others route on the model.
            // Sending only `model` there leaves requests pointed at the previous deployment.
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
        // A provider that has never held a key has nowhere to put one. Naming the
        // Credential Manager entry here means "Set key" works on a fresh install instead
        // of failing with a message about fields the user has never seen.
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
        foreach (var button in new[] { _save, _test, _setKey, _clearKey, _refresh }) button.Enabled = !busy;
        if (!busy) ShowSelection();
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
