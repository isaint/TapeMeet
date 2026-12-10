namespace AIMeetings.App;

/// <summary>
/// Administration for the transcription and drafting backends: which one is active, where
/// it lives, which model it uses, API keys (stored in Windows Credential Manager), and
/// one-click Azure CLI authentication (az login + automatic AAD switch + token verification).
/// Explicitly DPI-scaled for 100%–200% displays.
/// </summary>
public sealed class ProvidersTabPage : UserControl
{
    private readonly QueueControlClient _queue;
    private readonly float _s;
    private int Px(int logical) => BrandTheme.S(_s, logical);
    private Size Sz(int w, int h) => BrandTheme.Sz(_s, w, h);
    private Padding Pad(int l, int t, int r, int b) => BrandTheme.Pad(_s, l, t, r, b);

    private readonly RoundedCardPanel _cliCard = new()
    {
        Dock = DockStyle.Fill,
        FillColor = BrandTheme.SurfaceAlt,
        BorderColor = BrandTheme.Border,
        CornerRadius = 10
    };
    private readonly StatusPill _cliPill = new() { Text = "检测 Azure CLI…" };
    private readonly Label _cliAccountLabel = new()
    {
        AutoEllipsis = true,
        ForeColor = BrandTheme.TextSecondary,
        BackColor = BrandTheme.SurfaceAlt
    };
    private readonly PillButton _cliAuthBtn;
    private readonly PillButton _cliSwitchBtn;

    private readonly ListView _list = new()
    {
        Dock = DockStyle.Fill,
        View = View.Details,
        FullRowSelect = true,
        MultiSelect = false,
        HideSelection = false,
        BorderStyle = BorderStyle.FixedSingle,
        BackColor = BrandTheme.Surface
    };
    private readonly ModernTextBox _endpoint = new() { Dock = DockStyle.Fill };
    private readonly ComboBox _model = new() { Dock = DockStyle.Fill };
    private readonly ModernComboBox _auth = new() { Dock = DockStyle.Fill };
    private readonly ModernToggle _enabled = new() { Text = "启用 AI 会议总结与一图流画板", Visible = false };
    private readonly PillButton _save;
    private readonly PillButton _test;
    private readonly PillButton _setKey;
    private readonly PillButton _clearKey;
    private readonly PillButton _refresh;
    private readonly Label _status = new()
    {
        Dock = DockStyle.Fill,
        ForeColor = BrandTheme.TextSecondary,
        BackColor = BrandTheme.Surface,
        Font = BrandTheme.Typography.Caption()
    };

    private IReadOnlyList<ProviderInfo> _providers = [];
    private ModelCatalogue? _models;
    private AzureCliAuthStatus? _cliStatus;

    public ProvidersTabPage(QueueControlClient queue, float? scale = null)
    {
        _queue = queue;
        AutoScaleMode = AutoScaleMode.None;
        _s = scale ?? BrandTheme.ScaleFactor(this);

        BackColor = BrandTheme.Surface;
        Font = BrandTheme.Typography.Body();

        _cliAuthBtn = new PillButton { Text = "Azure CLI 一键认证", Variant = PillButtonVariant.Primary, Size = Sz(164, 34), Font = BrandTheme.Typography.Control(bold: true) };
        _cliSwitchBtn = new PillButton { Text = "切换账号", Variant = PillButtonVariant.Secondary, Size = Sz(92, 34), Font = BrandTheme.Typography.Control() };

        _save = new PillButton { Text = "保存配置", Variant = PillButtonVariant.Primary, Size = Sz(96, 36) };
        _test = new PillButton { Text = "测试连接", Variant = PillButtonVariant.Secondary, Size = Sz(96, 36) };
        _setKey = new PillButton { Text = "设置 Key…", Variant = PillButtonVariant.Secondary, Size = Sz(96, 36) };
        _clearKey = new PillButton { Text = "清除 Key", Variant = PillButtonVariant.Secondary, Size = Sz(92, 36) };
        _refresh = new PillButton { Text = "刷新", Variant = PillButtonVariant.Ghost, Size = Sz(68, 36) };

        _list.Columns.Add("服务", Px(142));
        _list.Columns.Add("状态", Px(58));
        _list.Columns.Add("认证", Px(82));
        _list.Columns.Add("凭据", Px(136));
        _list.Columns.Add("模型", Px(200));
        _auth.Items.AddRange(["Azure CLI（AAD 免 Key 令牌）", "API Key（凭据管理器）"]);
        _endpoint.Height = Px(34);
        _enabled.Size = Sz(380, 30);
        _enabled.Font = BrandTheme.Typography.Body();

        var layout = new TableLayoutPanel
        {
            Dock = DockStyle.Fill,
            ColumnCount = 1,
            RowCount = 5,
            BackColor = BrandTheme.Surface
        };
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, Px(82)));
        layout.RowStyles.Add(new RowStyle(SizeType.Percent, 42));
        layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, Px(48)));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, Px(44)));

        // Row 0: Azure CLI One-Click Auth Card
        _cliCard.Margin = Pad(0, 0, 0, 10);
        _cliCard.Padding = Pad(16, 12, 16, 12);
        var cliGrid = new TableLayoutPanel
        {
            Dock = DockStyle.Fill,
            ColumnCount = 2,
            RowCount = 1,
            BackColor = BrandTheme.SurfaceAlt
        };
        cliGrid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        cliGrid.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));

        var cliInfo = new Panel { Dock = DockStyle.Fill, BackColor = BrandTheme.SurfaceAlt };
        _cliPill.Location = BrandTheme.Pt(_s, 0, 0);
        _cliPill.Size = Sz(156, 26);
        _cliPill.Font = BrandTheme.Typography.Caption(bold: true);
        _cliAccountLabel.Location = BrandTheme.Pt(_s, 0, 30);
        _cliAccountLabel.Size = Sz(360, 22);
        _cliAccountLabel.Font = BrandTheme.Typography.Caption();
        _cliAccountLabel.Text = "正在检查本机 Azure CLI 登录状态…";
        cliInfo.Controls.AddRange([_cliPill, _cliAccountLabel]);

        var cliBtns = new FlowLayoutPanel
        {
            AutoSize = true,
            FlowDirection = FlowDirection.LeftToRight,
            WrapContents = false,
            Anchor = AnchorStyles.Right,
            BackColor = BrandTheme.SurfaceAlt,
            Padding = Pad(0, 6, 0, 0)
        };
        _cliAuthBtn.Margin = Pad(0, 0, 8, 0);
        cliBtns.Controls.AddRange([_cliAuthBtn, _cliSwitchBtn]);
        cliGrid.Controls.Add(cliInfo, 0, 0);
        cliGrid.Controls.Add(cliBtns, 1, 0);
        _cliCard.Controls.Add(cliGrid);
        layout.Controls.Add(_cliCard, 0, 0);

        // Row 1: Provider table
        layout.Controls.Add(_list, 0, 1);

        // Row 2: Selected provider form
        var fields = new TableLayoutPanel
        {
            Dock = DockStyle.Top,
            AutoSize = true,
            ColumnCount = 2,
            RowCount = 4,
            Padding = Pad(0, 12, 0, 6),
            BackColor = BrandTheme.Surface
        };
        fields.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, Px(96)));
        fields.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));

        fields.Controls.Add(FieldLabel("接口地址"), 0, 0);
        fields.Controls.Add(_endpoint, 1, 0);
        fields.Controls.Add(FieldLabel("模型名称"), 0, 1);
        fields.Controls.Add(_model, 1, 1);
        fields.Controls.Add(FieldLabel("认证方式"), 0, 2);
        fields.Controls.Add(_auth, 1, 2);
        fields.Controls.Add(new Panel { Height = Px(28), BackColor = BrandTheme.Surface }, 0, 3);
        _enabled.Margin = Pad(0, 6, 0, 0);
        fields.Controls.Add(_enabled, 1, 3);
        layout.Controls.Add(fields, 0, 2);

        // Row 3: Action bar
        var bar = new FlowLayoutPanel
        {
            Dock = DockStyle.Fill,
            FlowDirection = FlowDirection.LeftToRight,
            WrapContents = false,
            Padding = Pad(0, 6, 0, 0),
            BackColor = BrandTheme.Surface
        };
        foreach (var b in new[] { _save, _test, _setKey, _clearKey, _refresh })
        {
            b.Font = BrandTheme.Typography.Control(bold: b == _save);
            b.Margin = Pad(0, 0, 8, 0);
            bar.Controls.Add(b);
        }
        layout.Controls.Add(bar, 0, 3);

        // Row 4: Status line
        layout.Controls.Add(_status, 0, 4);

        Controls.Add(layout);

        _list.SelectedIndexChanged += (_, _) => ShowSelection();
        _cliAuthBtn.Click += async (_, _) => await RunAsync(() => AzureCliOneClickAuthAsync(forceInteractiveLogin: false));
        _cliSwitchBtn.Click += async (_, _) => await RunAsync(() => AzureCliOneClickAuthAsync(forceInteractiveLogin: true));
        _save.Click += async (_, _) => await RunAsync(SaveAsync);
        _test.Click += async (_, _) => await RunAsync(TestAsync);
        _setKey.Click += async (_, _) => await RunAsync(SetKeyAsync);
        _clearKey.Click += async (_, _) => await RunAsync(ClearKeyAsync);
        _refresh.Click += async (_, _) => await RunAsync(ReloadAsync);
        _ = RunAsync(ReloadAsync);
    }

    private static string FormatCredential(ProviderInfo provider) => provider.Auth switch
    {
        ProviderAuth.ApiKey when provider.Key is { Present: true } => "已存凭据管理器",
        ProviderAuth.ApiKey when provider.Key is { Configured: false } => "未配置凭据槽",
        ProviderAuth.ApiKey => "未保存 Key",
        _ => provider.AadConfigured ? "Azure CLI 令牌" : "未配置令牌命令"
    };

    private Label FieldLabel(string text) => new()
    {
        Text = text,
        AutoSize = true,
        Anchor = AnchorStyles.Left,
        ForeColor = BrandTheme.TextSecondary,
        BackColor = BrandTheme.Surface,
        Margin = Pad(0, 6, 8, 6)
    };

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
                provider.Active ? "启用" : "",
                provider.UsesKey ? "API Key" : "Azure CLI",
                FormatCredential(provider),
                provider.Model
            ]));
        }
        _list.EndUpdate();
        var index = selectedName is null ? 0 : Math.Max(0, _providers.ToList().FindIndex(p => p.Name == selectedName));
        if (_list.Items.Count > index) _list.Items[index].Selected = true;
        ShowSelection();
        await RefreshAzureCliStatusAsync().ConfigureAwait(true);
        await LoadModelsAsync().ConfigureAwait(true);
        Report($"已加载 {_providers.Count} 个服务配置。可直接点击上方「Azure CLI 一键认证」免 Key 认证，或手动填写网关与 API Key。");
    }

    private async Task RefreshAzureCliStatusAsync()
    {
        try
        {
            _cliStatus = await _queue.GetAzureCliStatusAsync().ConfigureAwait(true);
        }
        catch (QueueApiException)
        {
            _cliStatus = null;
        }
        UpdateAzureCliBanner();
    }

    private void UpdateAzureCliBanner()
    {
        if (_cliStatus is null)
        {
            _cliPill.Text = "Azure CLI 未知";
            _cliPill.PillBackColor = BrandTheme.Surface;
            _cliPill.PillForeColor = BrandTheme.TextSecondary;
            _cliPill.DotColor = BrandTheme.TextMuted;
            _cliAccountLabel.Text = "无法查询本机 Azure CLI 状态，请确认转写引擎运行正常。";
            _cliSwitchBtn.Visible = false;
        }
        else if (!_cliStatus.Installed)
        {
            _cliPill.Text = "未安装 Azure CLI";
            _cliPill.PillBackColor = BrandTheme.WarningSoft;
            _cliPill.PillForeColor = BrandTheme.Warning;
            _cliPill.DotColor = BrandTheme.Warning;
            _cliAccountLabel.Text = "请先安装 Azure CLI（winget install Microsoft.AzureCLI），或改用 API Key。";
            _cliAuthBtn.Text = "重新检测 CLI";
            _cliSwitchBtn.Visible = false;
        }
        else if (!_cliStatus.LoggedIn)
        {
            _cliPill.Text = "Azure CLI 未登录";
            _cliPill.PillBackColor = BrandTheme.BrandBlueSoft;
            _cliPill.PillForeColor = BrandTheme.BrandBlue;
            _cliPill.DotColor = BrandTheme.BrandBlue;
            _cliAccountLabel.Text = "点击「Azure CLI 一键认证」将拉起浏览器登录并自动为当前服务启用 AAD 令牌。";
            _cliAuthBtn.Text = "Azure CLI 一键认证";
            _cliSwitchBtn.Visible = false;
        }
        else
        {
            _cliPill.Text = _cliStatus.TokenReady ? "Azure CLI 已认证" : "Azure CLI 已登录";
            _cliPill.PillBackColor = BrandTheme.SuccessSoft;
            _cliPill.PillForeColor = BrandTheme.SuccessText;
            _cliPill.DotColor = BrandTheme.Success;
            var acct = string.IsNullOrWhiteSpace(_cliStatus.Account) ? "已登录账号" : _cliStatus.Account;
            var sub = string.IsNullOrWhiteSpace(_cliStatus.Subscription) ? "" : $" · {_cliStatus.Subscription}";
            _cliAccountLabel.Text = $"{acct}{sub}";
            _cliAuthBtn.Text = "一键启用 CLI 认证";
            _cliSwitchBtn.Visible = true;
        }
        _cliPill.Invalidate();
    }

    /// <summary>
    /// One-click Azure CLI authentication flow:
    /// 1. Check current az CLI login (or run interactive az login in browser when not logged in / switching account).
    /// 2. Verify Cognitive Services access token minting right away.
    /// 3. Switch the currently selected provider (default azure_speech) to auth_mode="aad" automatically.
    /// </summary>
    private async Task AzureCliOneClickAuthAsync(bool forceInteractiveLogin)
    {
        var target = Selected?.Name ?? "azure_speech";
        Report(forceInteractiveLogin
            ? "正在打开浏览器进行 Azure CLI 登录，请在浏览器中完成授权…"
            : "正在验证本机 Azure CLI 认证与令牌…");

        var status = forceInteractiveLogin
            ? await _queue.LoginAzureCliAsync().ConfigureAwait(true)
            : await _queue.VerifyAzureCliAsync().ConfigureAwait(true);

        if (!forceInteractiveLogin && status.Installed && (!status.LoggedIn || !status.TokenReady))
        {
            Report("本机 Azure CLI 未登录或会话已过期，正在打开浏览器拉起 az login…");
            status = await _queue.LoginAzureCliAsync().ConfigureAwait(true);
        }

        _cliStatus = status;
        UpdateAzureCliBanner();

        if (!status.Installed)
        {
            Report("未检测到 Azure CLI。请运行 winget install Microsoft.AzureCLI 后再试。");
            return;
        }
        if (!status.LoggedIn || !status.TokenReady)
        {
            Report("Azure CLI 令牌获取失败：" + (status.TokenDetail ?? status.Detail ?? "请重试登录"));
            return;
        }

        // Automatically configure the selected provider to use Azure CLI AAD tokens.
        await _queue.UpdateConfigAsync(new Dictionary<string, object?>
        {
            [target] = new Dictionary<string, object?> { ["auth_mode"] = "aad" }
        }).ConfigureAwait(true);

        await ReloadAsync().ConfigureAwait(true);
        _cliStatus = status;
        UpdateAzureCliBanner();
        Report($"✓ Azure CLI 一键认证成功（{status.Account}），已验证令牌并将 {target} 设为 Azure CLI 认证。");
    }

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
        _enabled.Visible = provider?.Name == "ai_draft";
        _enabled.Enabled = provider?.Name == "ai_draft";
        if (provider is null) return;
        _endpoint.Text = provider.Endpoint;
        _auth.SelectedIndex = provider.UsesKey ? 1 : 0;
        _enabled.Checked = provider.Active;
        _model.Items.Clear();
        var catalogue = provider.Kind == "ai_draft" ? _models?.Text : _models?.Transcription;
        if (catalogue is { Count: > 0 }) _model.Items.AddRange([.. catalogue]);
        _model.Text = provider.Model;
    }

    private async Task SaveAsync()
    {
        var provider = Selected ?? throw new InvalidOperationException("请先选中一个服务。");
        var section = new Dictionary<string, object?>
        {
            ["endpoint"] = _endpoint.Text.Trim(),
            ["auth_mode"] = _auth.SelectedIndex == 1 ? "api_key" : "aad"
        };
        if (provider.Name == "ai_draft") section["enabled"] = _enabled.Checked;
        var model = _model.Text.Trim();
        if (provider.Name == "azure_speech")
        {
            section["model"] = model;
        }
        else if (!string.IsNullOrWhiteSpace(model))
        {
            section[provider.Name == "aoai_transcription" ? "deployment" : "model"] = model;
            if (provider.Name == "aoai_transcription") section["model"] = model;
        }
        await _queue.UpdateConfigAsync(new Dictionary<string, object?> { [provider.Name] = section }).ConfigureAwait(true);
        await ReloadAsync().ConfigureAwait(true);
        Report($"已保存 {provider.Name}。");
    }

    private async Task TestAsync()
    {
        var provider = Selected ?? throw new InvalidOperationException("请先选中一个服务。");
        Report($"正在测试 {provider.Name} 连接…");
        var result = await _queue.TestProviderAsync(provider.Name).ConfigureAwait(true);
        Report(result.Summary);
    }

    private async Task SetKeyAsync()
    {
        var provider = Selected ?? throw new InvalidOperationException("请先选中一个服务。");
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
        Report($"已将 {provider.Name} 的 Key 存入 Windows 凭据管理器。");
    }

    private async Task ClearKeyAsync()
    {
        var provider = Selected ?? throw new InvalidOperationException("请先选中一个服务。");
        if (MessageBox.Show(this, $"确认移除 {provider.Name} 已保存的 Key？", "移除 Key", MessageBoxButtons.YesNo, MessageBoxIcon.Question) != DialogResult.Yes) return;
        var removed = await _queue.DeleteProviderKeyAsync(provider.Name).ConfigureAwait(true);
        await ReloadAsync().ConfigureAwait(true);
        Report(removed ? $"已移除 {provider.Name} 的 Key。" : $"{provider.Name} 尚未保存 Key。");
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
        foreach (var button in new[] { _cliAuthBtn, _cliSwitchBtn, _save, _test, _setKey, _clearKey, _refresh }) button.Enabled = !busy;
        if (!busy) ShowSelection();
        Cursor = busy ? Cursors.WaitCursor : Cursors.Default;
    }

    private void Report(string message) => _status.Text = message;
}

internal sealed class SecretPromptForm : Form
{
    private readonly ModernTextBox _secret;

    public SecretPromptForm(string provider)
    {
        AutoScaleMode = AutoScaleMode.None;
        var s = BrandTheme.ScaleFactor(this);

        Font = BrandTheme.Typography.Body();
        Text = $"设置 {provider} 的 API Key";
        ClientSize = BrandTheme.Sz(s, 480, 162);
        FormBorderStyle = FormBorderStyle.FixedDialog;
        StartPosition = FormStartPosition.CenterParent;
        MinimizeBox = false;
        MaximizeBox = false;
        BackColor = BrandTheme.Surface;
        HandleCreated += (_, _) => BrandTheme.ApplyWindowChrome(this, BrandTheme.Surface);

        _secret = new ModernTextBox { Location = BrandTheme.Pt(s, 22, 54), Size = BrandTheme.Sz(s, 436, 36), UseSystemPasswordChar = true, Font = BrandTheme.Typography.Body() };
        var ok = new PillButton { Text = "保存 Key", Variant = PillButtonVariant.Primary, Location = BrandTheme.Pt(s, 270, 108), Size = BrandTheme.Sz(s, 96, 36), Font = BrandTheme.Typography.Control(bold: true) };
        var cancel = new PillButton { Text = "取消", Variant = PillButtonVariant.Secondary, Location = BrandTheme.Pt(s, 374, 108), Size = BrandTheme.Sz(s, 84, 36), Font = BrandTheme.Typography.Control() };
        ok.Click += (_, _) =>
        {
            if (_secret.Text.Trim().Length == 0) return;
            DialogResult = DialogResult.OK;
            Close();
        };
        cancel.Click += (_, _) => { DialogResult = DialogResult.Cancel; Close(); };
        Controls.AddRange([
            new Label { Text = "Key 将安全存入 Windows 凭据管理器，不会写入配置文件：", Location = BrandTheme.Pt(s, 20, 20), AutoSize = true, ForeColor = BrandTheme.TextSecondary, BackColor = BrandTheme.Surface },
            _secret, ok, cancel
        ]);
    }

    public string Secret => _secret.Text.Trim();
}
