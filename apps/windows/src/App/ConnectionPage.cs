namespace AIMeetings.App;

/// <summary>
/// 设置 →「连接」：与 macOS 版同一套两种一等连接方式。
/// <list type="number">
/// <item>Azure CLI（Entra ID / AAD）：零 API Key。一键 az login → 选订阅 → 经 ARM 自动发现
/// Cognitive Services / AI Foundry / OpenAI / Speech 资源与模型部署。</item>
/// <item>API 网关（Key）：OpenAI 兼容网关地址 + Key，GET /v1/models 后按同样规则归类。</item>
/// </list>
/// 发现结果按能力分桶（实时字幕 / 会后转写 / AI 文本与看屏幕），推荐项自动预选，点「应用」一次写入运行时配置。
/// </summary>
public sealed class ConnectionPage : UserControl
{
    private const string NoChange = "（不更改）";

    private readonly QueueControlClient _queue;
    private readonly float _s;
    private int Px(int logical) => BrandTheme.S(_s, logical);
    private Size Sz(int w, int h) => BrandTheme.Sz(_s, w, h);
    private Padding Pad(int l, int t, int r, int b) => BrandTheme.Pad(_s, l, t, r, b);

    private readonly PillButton _modeAzure;
    private readonly PillButton _modeGateway;
    private readonly Panel _azurePanel = new() { Dock = DockStyle.Fill, BackColor = BrandTheme.SurfaceAlt };
    private readonly Panel _gatewayPanel = new() { Dock = DockStyle.Fill, BackColor = BrandTheme.SurfaceAlt, Visible = false };
    private readonly RoundedCardPanel _modeCard = new() { Dock = DockStyle.Fill, FillColor = BrandTheme.SurfaceAlt, BorderColor = BrandTheme.Border, CornerRadius = 10 };

    private readonly StatusPill _cliPill = new() { Text = "检测 Azure CLI…" };
    private readonly Label _cliAccount = new() { AutoEllipsis = true, ForeColor = BrandTheme.TextSecondary, BackColor = BrandTheme.SurfaceAlt };
    private readonly PillButton _cliConnect;
    private readonly PillButton _cliSwitch;
    private readonly ModernComboBox _subscription = new();
    private readonly PillButton _discoverAzure;

    private readonly ModernTextBox _gatewayEndpoint = new() { PlaceholderText = "https://your-gateway.example.com" };
    private readonly ModernTextBox _gatewayKey = new() { UseSystemPasswordChar = true, PlaceholderText = "留空则沿用已保存的 Key" };
    private readonly PillButton _discoverGateway;

    private readonly Dictionary<string, ModernComboBox> _pickers = [];
    private readonly Dictionary<string, Label> _pickerNotes = [];
    private readonly Dictionary<string, PillButton> _bucketProbeBtns = [];
    private readonly PillButton _apply;
    private readonly Label _status = new() { Dock = DockStyle.Fill, ForeColor = BrandTheme.TextSecondary, BackColor = BrandTheme.Surface, AutoEllipsis = true };

    private bool _azureMode = true;
    private bool _loadingSubscriptions;
    private bool _loggedIn;
    private DiscoveryCatalog? _catalog;
    private string? _catalogScope;
    private IReadOnlyList<ProviderInfo> _currentProviders = [];

    private static readonly (string Bucket, string Label, string Hint)[] Rows =
    [
        (CapabilityBuckets.SpeechStreaming, "实时字幕", "Speech Universal v2 实时流式（WebSocket）"),
        (CapabilityBuckets.FastTranscription, "会后转写", "首选 MAI-Transcribe-2.5（自动中英混说 + 说话人分离）"),
        (CapabilityBuckets.AiText, "AI 文本", "总结、问 AI、会中画板与看屏幕（选「可看屏幕」的模型）"),
    ];

    public ConnectionPage(QueueControlClient queue, float? scale = null)
    {
        _queue = queue;
        AutoScaleMode = AutoScaleMode.None;
        _s = scale ?? BrandTheme.ScaleFactor(this);
        BackColor = BrandTheme.Surface;
        Font = BrandTheme.Typography.Body();

        _modeAzure = new PillButton { Text = "Azure CLI（Entra ID · 免 Key）", Size = Sz(238, 36), Font = BrandTheme.Typography.Control(bold: true), Margin = Pad(0, 0, 8, 0) };
        _modeGateway = new PillButton { Text = "API 网关（Key）", Size = Sz(156, 36), Font = BrandTheme.Typography.Control(bold: true) };
        _cliConnect = new PillButton { Text = "一键连接 Azure", Variant = PillButtonVariant.Primary, Size = Sz(138, 34), Font = BrandTheme.Typography.Control(bold: true), Margin = Pad(0, 0, 8, 0) };
        _cliSwitch = new PillButton { Text = "切换账号", Variant = PillButtonVariant.Secondary, Size = Sz(90, 34), Font = BrandTheme.Typography.Control() };
        _discoverAzure = new PillButton { Text = "加载 / 刷新 Azure 资源", Variant = PillButtonVariant.Secondary, Size = Sz(184, 34), Font = BrandTheme.Typography.Control() };
        _discoverGateway = new PillButton { Text = "测试连接并加载模型", Variant = PillButtonVariant.Primary, Size = Sz(172, 34), Font = BrandTheme.Typography.Control(bold: true) };
        _apply = new PillButton { Text = "应用并测试", Variant = PillButtonVariant.Primary, Size = Sz(124, 38), Font = BrandTheme.Typography.Control(bold: true), Enabled = false };

        var layout = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, RowCount = 6, BackColor = BrandTheme.Surface };
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, Px(46)));   // mode switch
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, Px(132)));  // mode card
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, Px(34)));   // section title
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, Px(204)));  // 3 pickers * (42 + 24) + 6
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, Px(52)));   // apply
        layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));       // hint

        var modes = new FlowLayoutPanel { Dock = DockStyle.Fill, FlowDirection = FlowDirection.LeftToRight, WrapContents = false, BackColor = BrandTheme.Surface, Padding = Pad(0, 2, 0, 0) };
        modes.Controls.AddRange([_modeAzure, _modeGateway]);
        layout.Controls.Add(modes, 0, 0);

        BuildAzurePanel();
        BuildGatewayPanel();
        _modeCard.Padding = Pad(16, 12, 16, 12);
        _modeCard.Margin = Pad(0, 0, 0, 8);
        _modeCard.Controls.Add(_azurePanel);
        _modeCard.Controls.Add(_gatewayPanel);
        layout.Controls.Add(_modeCard, 0, 1);

        layout.Controls.Add(new Label
        {
            Text = "按能力选择模型（推荐项已自动选中）",
            Font = BrandTheme.Typography.SectionTitle(),
            ForeColor = BrandTheme.TextPrimary,
            AutoSize = true,
            Anchor = AnchorStyles.Left | AnchorStyles.Bottom,
            BackColor = BrandTheme.Surface,
            Margin = Pad(0, 6, 0, 4)
        }, 0, 2);

        var grid = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 3, RowCount = Rows.Length * 2, BackColor = BrandTheme.Surface, Padding = Pad(0, 4, 0, 0) };
        grid.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, Px(98)));
        grid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        grid.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, Px(84)));
        for (var i = 0; i < Rows.Length; i++)
        {
            grid.RowStyles.Add(new RowStyle(SizeType.Absolute, Px(40)));
            grid.RowStyles.Add(new RowStyle(SizeType.Absolute, Px(26)));
            var (bucket, label, hint) = Rows[i];
            var combo = new ModernComboBox
            {
                Anchor = AnchorStyles.Left | AnchorStyles.Right,
                Font = BrandTheme.Typography.Body(),
                Margin = Pad(0, 2, 8, 2),
                Enabled = false
            };
            combo.Items.Add(NoChange);
            combo.SelectedIndex = 0;
            combo.SelectedIndexChanged += (_, _) => UpdatePickerNote(bucket);
            var probeBtn = new PillButton
            {
                Text = "实测",
                Variant = PillButtonVariant.Secondary,
                Size = Sz(74, 32),
                Font = BrandTheme.Typography.Caption(bold: true),
                Anchor = AnchorStyles.Right,
                Margin = Pad(0, 2, 0, 2),
                Enabled = false,
                AccessibleName = $"实测{label}"
            };
            var capturedBucket = bucket;
            probeBtn.Click += async (_, _) => await RunAsync(() => ProbeBucketAsync(capturedBucket));
            var note = new Label
            {
                Text = hint,
                Dock = DockStyle.Fill,
                TextAlign = ContentAlignment.TopLeft,
                AutoEllipsis = true,
                ForeColor = BrandTheme.TextMuted,
                BackColor = BrandTheme.Surface,
                Font = BrandTheme.Typography.Caption(),
                Padding = Pad(2, 2, 0, 0),
                Margin = Padding.Empty
            };
            _pickers[bucket] = combo;
            _pickerNotes[bucket] = note;
            _bucketProbeBtns[bucket] = probeBtn;
            grid.Controls.Add(new Label
            {
                Text = label,
                AutoSize = true,
                Anchor = AnchorStyles.Left,
                Font = BrandTheme.Typography.Body(bold: true),
                ForeColor = BrandTheme.TextPrimary,
                BackColor = BrandTheme.Surface,
                Margin = Pad(0, 0, 8, 0)
            }, 0, i * 2);
            grid.Controls.Add(combo, 1, i * 2);
            grid.Controls.Add(probeBtn, 2, i * 2);
            grid.Controls.Add(new Panel { Height = 1, BackColor = BrandTheme.Surface }, 0, i * 2 + 1);
            grid.Controls.Add(note, 1, i * 2 + 1);
            grid.SetColumnSpan(note, 2);
        }
        layout.Controls.Add(grid, 0, 3);

        var applyBar = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, BackColor = BrandTheme.Surface, Padding = Pad(0, 8, 0, 0) };
        applyBar.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        applyBar.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        _apply.Margin = Pad(0, 0, 14, 0);
        _status.Font = BrandTheme.Typography.Caption();
        _status.TextAlign = ContentAlignment.MiddleLeft;
        applyBar.Controls.Add(_apply, 0, 0);
        applyBar.Controls.Add(_status, 1, 0);
        layout.Controls.Add(applyBar, 0, 4);

        layout.Controls.Add(new Label
        {
            Text = "所需权限：列出资源需订阅或资源组的 Reader；调用需 Cognitive Services User（或 OpenAI User / Speech User）。\n"
                 + "Windows 实时字幕使用 Azure Speech 资源；网关的流式模型暂只在 Mac 版可用。Key 只存 Windows 凭据管理器。",
            Dock = DockStyle.Fill,
            ForeColor = BrandTheme.TextMuted,
            BackColor = BrandTheme.Surface,
            Font = BrandTheme.Typography.Caption(),
            Padding = Pad(0, 6, 0, 0)
        }, 0, 5);

        Controls.Add(layout);

        _modeAzure.Click += (_, _) => SetMode(azure: true);
        _modeGateway.Click += (_, _) => SetMode(azure: false);
        _cliConnect.Click += async (_, _) => await RunAsync(() => ConnectAzureAsync(forceLogin: false));
        _cliSwitch.Click += async (_, _) => await RunAsync(() => ConnectAzureAsync(forceLogin: true));
        _discoverAzure.Click += async (_, _) => await RunAsync(DiscoverAzureAsync);
        _discoverGateway.Click += async (_, _) => await RunAsync(DiscoverGatewayAsync);
        _subscription.SelectedIndexChanged += async (_, _) =>
        {
            if (_loadingSubscriptions || _subscription.SelectedItem is not AzureSubscription sub) return;
            await RunAsync(async () =>
            {
                Report($"正在切换到订阅「{sub.Name}」…");
                await _queue.SetAzureSubscriptionAsync(sub.Id).ConfigureAwait(true);
                await DiscoverAzureAsync().ConfigureAwait(true);
            });
        };
        _apply.Click += async (_, _) => await RunAsync(ApplyAsync);

        SetMode(azure: true);
        _ = RunAsync(InitialLoadAsync);
    }

    private void BuildAzurePanel()
    {
        var grid = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, RowCount = 2, BackColor = BrandTheme.SurfaceAlt };
        grid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        grid.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        grid.RowStyles.Add(new RowStyle(SizeType.Absolute, Px(54)));
        grid.RowStyles.Add(new RowStyle(SizeType.Percent, 100));

        var info = new Panel { Dock = DockStyle.Fill, BackColor = BrandTheme.SurfaceAlt };
        _cliPill.Location = BrandTheme.Pt(_s, 0, 0);
        _cliPill.Size = Sz(164, 26);
        _cliPill.Font = BrandTheme.Typography.Caption(bold: true);
        _cliAccount.Location = BrandTheme.Pt(_s, 0, 30);
        _cliAccount.Size = Sz(380, 22);
        _cliAccount.Font = BrandTheme.Typography.Caption();
        _cliAccount.Text = "正在检查本机 Azure CLI 登录状态…";
        info.Controls.AddRange([_cliPill, _cliAccount]);

        var buttons = new FlowLayoutPanel { AutoSize = true, FlowDirection = FlowDirection.LeftToRight, WrapContents = false, Anchor = AnchorStyles.Right | AnchorStyles.Top, BackColor = BrandTheme.SurfaceAlt, Padding = Pad(0, 4, 0, 0) };
        buttons.Controls.AddRange([_cliConnect, _cliSwitch]);

        var subRow = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 3, BackColor = BrandTheme.SurfaceAlt, Padding = Pad(0, 4, 0, 0) };
        subRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        subRow.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        subRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        subRow.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        subRow.Controls.Add(new Label { Text = "订阅", AutoSize = true, Anchor = AnchorStyles.Left, Font = BrandTheme.Typography.Control(bold: true), ForeColor = BrandTheme.TextSecondary, BackColor = BrandTheme.SurfaceAlt, Margin = Pad(0, 0, 10, 0) }, 0, 0);
        _subscription.Font = BrandTheme.Typography.Body();
        _subscription.Anchor = AnchorStyles.Left | AnchorStyles.Right;
        _subscription.Margin = Pad(0, 0, 10, 0);
        _discoverAzure.Anchor = AnchorStyles.Right;
        _discoverAzure.Margin = Pad(0, 0, 0, 0);
        subRow.Controls.Add(_subscription, 1, 0);
        subRow.Controls.Add(_discoverAzure, 2, 0);

        grid.Controls.Add(info, 0, 0);
        grid.Controls.Add(buttons, 1, 0);
        grid.Controls.Add(subRow, 0, 1);
        grid.SetColumnSpan(subRow, 2);
        _azurePanel.Controls.Add(grid);
    }

    private void BuildGatewayPanel()
    {
        var grid = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 3, RowCount = 2, BackColor = BrandTheme.SurfaceAlt };
        grid.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, Px(70)));
        grid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        grid.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        grid.RowStyles.Add(new RowStyle(SizeType.Absolute, Px(44)));
        grid.RowStyles.Add(new RowStyle(SizeType.Absolute, Px(44)));
        // Every cell is vertically centred in a fixed-height row so labels, boxes and the button line up.
        Label L(string t) => new() { Text = t, AutoSize = true, Anchor = AnchorStyles.Left, ForeColor = BrandTheme.TextSecondary, BackColor = BrandTheme.SurfaceAlt, Margin = Pad(0, 0, 8, 0) };
        _gatewayEndpoint.Height = Px(32);
        _gatewayEndpoint.Anchor = AnchorStyles.Left | AnchorStyles.Right;
        _gatewayEndpoint.Margin = Pad(0, 0, 10, 0);
        _gatewayKey.Height = Px(32);
        _gatewayKey.Anchor = AnchorStyles.Left | AnchorStyles.Right;
        _gatewayKey.Margin = Pad(0, 0, 10, 0);
        _discoverGateway.Anchor = AnchorStyles.Right;
        _discoverGateway.Margin = Pad(0, 0, 0, 0);
        grid.Controls.Add(L("网关地址"), 0, 0);
        grid.Controls.Add(_gatewayEndpoint, 1, 0);
        grid.Controls.Add(L("API Key"), 0, 1);
        grid.Controls.Add(_gatewayKey, 1, 1);
        grid.Controls.Add(_discoverGateway, 2, 1);
        _gatewayPanel.Controls.Add(grid);
    }

    private void SetMode(bool azure)
    {
        _azureMode = azure;
        _modeAzure.Variant = azure ? PillButtonVariant.Primary : PillButtonVariant.Secondary;
        _modeGateway.Variant = azure ? PillButtonVariant.Secondary : PillButtonVariant.Primary;
        _modeAzure.Invalidate();
        _modeGateway.Invalidate();
        _azurePanel.Visible = azure;
        _gatewayPanel.Visible = !azure;
        var scope = azure ? "azure" : "gateway";
        ShowCatalog(_catalogScope == scope ? _catalog : null);
    }

    private async Task InitialLoadAsync()
    {
        // Settings can open while the engine is still starting (first launch, right after an
        // upgrade): wait for it instead of showing "unknown" until the user clicks something.
        IReadOnlyList<ProviderInfo>? providers = null;
        for (var attempt = 0; providers is null && attempt < 15 && !IsDisposed; attempt++)
        {
            try { providers = await _queue.ListProvidersAsync().ConfigureAwait(true); }
            catch (QueueApiException)
            {
                Report("正在等待转写引擎启动…");
                await Task.Delay(2000).ConfigureAwait(true);
            }
        }
        if (IsDisposed) return;
        _currentProviders = providers ?? [];
        // Start in the mode the current config already uses; only a real (non-placeholder)
        // gateway counts as "already on the gateway".
        var ai = providers?.FirstOrDefault(p => p.Name == "ai_draft");
        if (ai is { UsesKey: true } && GatewayBase(ai.Endpoint) is { Length: > 0 } gateway)
        {
            _gatewayEndpoint.Text = gateway;
            SetMode(azure: false);
        }
        Report("正在检查本机 Azure CLI 登录状态…");
        var subStatus = await RefreshSubscriptionsAsync().ConfigureAwait(true);
        if (_azureMode && subStatus is { LoggedIn: true })
        {
            try
            {
                await DiscoverAzureAsync().ConfigureAwait(true);
                return;
            }
            catch (QueueApiException) { }
        }
        Report(providers is null
            ? "转写引擎没有响应：到「转写引擎」页查看状态后再试。"
            : "选择连接方式：Azure CLI 免 Key（推荐），或填写 API 网关地址与 Key。");
    }

    public static string GatewayBase(string endpoint)
    {
        var t = (endpoint ?? "").Trim();
        if (t.Length == 0 || t.Contains("YOUR-", StringComparison.OrdinalIgnoreCase)) return "";
        if (!Uri.TryCreate(t, UriKind.Absolute, out var uri)) return t;
        return uri.GetLeftPart(UriPartial.Authority);
    }

    private async Task<AzureSubscriptionsStatus?> RefreshSubscriptionsAsync()
    {
        AzureSubscriptionsStatus? status;
        try { status = await _queue.GetAzureSubscriptionsAsync().ConfigureAwait(true); }
        catch (QueueApiException) { status = null; }
        ShowCliStatus(status);
        return status;
    }

    private void ShowCliStatus(AzureSubscriptionsStatus? status)
    {
        _loadingSubscriptions = true;
        _subscription.Items.Clear();
        if (status is { LoggedIn: true })
        {
            foreach (var sub in status.Subscriptions) _subscription.Items.Add(sub);
            var current = status.Subscriptions.FirstOrDefault(s => s.Id == status.Current?.Id);
            if (current is not null) _subscription.SelectedItem = current;
        }
        _loadingSubscriptions = false;
        _loggedIn = status is { LoggedIn: true };
        _subscription.Enabled = _discoverAzure.Enabled = _loggedIn;

        if (status is null)
        {
            Pill("Azure CLI 未知", BrandTheme.Surface, BrandTheme.TextSecondary, BrandTheme.TextMuted);
            _cliAccount.Text = "无法查询本机 Azure CLI 状态，请确认转写引擎运行正常。";
            _cliSwitch.Visible = false;
        }
        else if (!status.Installed)
        {
            Pill("未安装 Azure CLI", BrandTheme.WarningSoft, BrandTheme.Warning, BrandTheme.Warning);
            _cliAccount.Text = "先安装：winget install Microsoft.AzureCLI，装好后点「一键连接 Azure」。";
            _cliConnect.Text = "重新检测";
            _cliSwitch.Visible = false;
        }
        else if (!status.LoggedIn)
        {
            Pill("Azure CLI 未登录", BrandTheme.BrandBlueSoft, BrandTheme.BrandBlue, BrandTheme.BrandBlue);
            _cliAccount.Text = "点「一键连接 Azure」：浏览器登录 → 选订阅 → 自动发现资源与模型。";
            _cliConnect.Text = "一键连接 Azure";
            _cliSwitch.Visible = false;
        }
        else
        {
            Pill("Azure CLI 已登录", BrandTheme.SuccessSoft, BrandTheme.SuccessText, BrandTheme.Success);
            _cliAccount.Text = $"{status.Current?.User} · {status.Subscriptions.Count} 个订阅";
            _cliConnect.Text = "验证并发现";
            _cliSwitch.Visible = true;
        }
    }

    private void Pill(string text, Color back, Color fore, Color dot)
    {
        _cliPill.Text = text;
        _cliPill.PillBackColor = back;
        _cliPill.PillForeColor = fore;
        _cliPill.DotColor = dot;
        _cliPill.Invalidate();
    }

    /// <summary>一键：（必要时）az login → 验证令牌 → 列订阅 → 发现资源并预选推荐项。</summary>
    private async Task ConnectAzureAsync(bool forceLogin)
    {
        AzureCliAuthStatus auth;
        if (forceLogin)
        {
            Report("正在打开浏览器登录 Azure，请在浏览器里完成授权…");
            auth = await _queue.LoginAzureCliAsync().ConfigureAwait(true);
        }
        else
        {
            Report("正在验证本机 Azure CLI 登录…");
            auth = await _queue.VerifyAzureCliAsync().ConfigureAwait(true);
            if (auth.Installed && (!auth.LoggedIn || !auth.TokenReady))
            {
                Report("尚未登录或会话已过期，正在打开浏览器登录 Azure…");
                auth = await _queue.LoginAzureCliAsync().ConfigureAwait(true);
            }
        }
        var status = await RefreshSubscriptionsAsync().ConfigureAwait(true);
        if (!auth.Installed || status is not { LoggedIn: true })
        {
            Report(auth.Installed ? "Azure 登录未完成：" + (auth.TokenDetail ?? auth.Detail ?? "请重试") : "未检测到 Azure CLI：winget install Microsoft.AzureCLI");
            return;
        }
        if (!auth.TokenReady)
        {
            Report("已登录，但获取 Cognitive Services 令牌失败：" + (auth.TokenDetail ?? "请检查租户与权限"));
            return;
        }
        await DiscoverAzureAsync().ConfigureAwait(true);
    }

    private async Task DiscoverAzureAsync()
    {
        var sub = _subscription.SelectedItem as AzureSubscription;
        Report($"正在发现「{sub?.Name ?? "当前订阅"}」下的 AI 资源与模型部署…");
        var catalog = await _queue.DiscoverAzureAsync(sub?.Id).ConfigureAwait(true);
        _catalog = catalog;
        _catalogScope = "azure";
        ShowCatalog(catalog);
        Report(catalog.AccountCount == 0
            ? "这个订阅下没有 Cognitive Services / AI Foundry 资源，换一个订阅试试。"
            : $"发现 {catalog.AccountCount} 个资源、{catalog.DeploymentCount} 个部署，已选中推荐项。确认后点「应用并测试」。");
    }

    private async Task DiscoverGatewayAsync()
    {
        var endpoint = _gatewayEndpoint.Text.Trim();
        if (endpoint.Length == 0) throw new InvalidOperationException("请先填写网关地址。");
        Report("正在连接网关并读取 /v1/models…");
        var started = DateTime.UtcNow;
        var catalog = await _queue.DiscoverGatewayAsync(endpoint, _gatewayKey.Text).ConfigureAwait(true);
        _catalog = catalog;
        _catalogScope = "gateway";
        ShowCatalog(catalog);
        Report($"已连接 · {catalog.DeploymentCount} 个模型 · {(DateTime.UtcNow - started).TotalSeconds:0.0} 秒。已选中推荐项，确认后点「应用并测试」。");
    }

    private void ShowCatalog(DiscoveryCatalog? catalog)
    {
        var activeTrans = _currentProviders.FirstOrDefault(p => p.Kind == "transcription" && p.Active);
        var activeSpeech = _currentProviders.FirstOrDefault(p => p.Name == "azure_speech");
        var activeAi = _currentProviders.FirstOrDefault(p => p.Name == "ai_draft" && p.Active);

        foreach (var (bucket, _, _) in Rows)
        {
            var combo = _pickers[bucket];
            combo.BeginUpdate();
            combo.Items.Clear();
            combo.Items.Add(NoChange);
            // Windows can only drive a subset of the wire formats; text options cover the vision bucket too.
            var options = catalog?.Options(bucket) ?? [];
            foreach (var option in options) combo.Items.Add(option);

            // Match what is currently configured first so the user always sees their live model,
            // falling back to the catalog recommendation when nothing is matched yet.
            DiscoveredOption? matched = catalog is null ? null : MatchConfigured(bucket, options, activeSpeech, activeTrans, activeAi);
            var recommended = matched ?? catalog?.RecommendedFor(bucket);
            if (matched is null && bucket == CapabilityBuckets.AiText && catalog is not null)
            {
                // Prefer a model that can also read the shared screen, as the Mac does for 看屏幕.
                recommended = options.Where(o => o.SupportedOnWindows && o.VisionCapable).OrderBy(o => o.Raw.TryGetProperty("priority", out var p) ? p.GetInt32() : 99).FirstOrDefault() ?? recommended;
            }
            combo.SelectedItem = recommended is null ? NoChange : recommended;
            combo.EndUpdate();
            combo.Enabled = catalog is not null && options.Count > 0;
            UpdatePickerNote(bucket);
        }
        _apply.Enabled = catalog is not null;
    }

    private static DiscoveredOption? MatchConfigured(
        string bucket,
        IReadOnlyList<DiscoveredOption> options,
        ProviderInfo? speech,
        ProviderInfo? activeTrans,
        ProviderInfo? activeAi)
    {
        static string Host(string url) =>
            Uri.TryCreate((url ?? "").Trim(), UriKind.Absolute, out var u) ? u.Host : (url ?? "").Trim();

        if (bucket == CapabilityBuckets.SpeechStreaming && speech is not null && !string.IsNullOrWhiteSpace(speech.Endpoint))
        {
            var host = Host(speech.Endpoint);
            return options.FirstOrDefault(o => o.SupportedOnWindows && string.Equals(Host(o.Endpoint), host, StringComparison.OrdinalIgnoreCase));
        }
        if (bucket == CapabilityBuckets.FastTranscription && activeTrans is not null && !string.IsNullOrWhiteSpace(activeTrans.Endpoint))
        {
            var host = Host(activeTrans.Endpoint);
            var model = (activeTrans.Model ?? "").Trim();
            return options.FirstOrDefault(o =>
                       o.SupportedOnWindows
                       && string.Equals(Host(o.Endpoint), host, StringComparison.OrdinalIgnoreCase)
                       && string.Equals(o.Model, model, StringComparison.OrdinalIgnoreCase))
                   ?? options.FirstOrDefault(o =>
                       o.SupportedOnWindows
                       && string.Equals(Host(o.Endpoint), host, StringComparison.OrdinalIgnoreCase));
        }
        if (bucket == CapabilityBuckets.AiText && activeAi is not null && !string.IsNullOrWhiteSpace(activeAi.Model))
        {
            var host = Host(activeAi.Endpoint);
            var model = activeAi.Model.Trim();
            return options.FirstOrDefault(o =>
                       o.SupportedOnWindows
                       && string.Equals(Host(o.Endpoint), host, StringComparison.OrdinalIgnoreCase)
                       && string.Equals(o.Model, model, StringComparison.OrdinalIgnoreCase))
                   ?? options.FirstOrDefault(o =>
                       o.SupportedOnWindows
                       && string.Equals(o.Model, model, StringComparison.OrdinalIgnoreCase));
        }
        return null;
    }

    private void UpdatePickerNote(string bucket)
    {
        var hint = Rows.First(r => r.Bucket == bucket).Hint;
        var count = _catalog is not null && _catalogScope == (_azureMode ? "azure" : "gateway") ? _catalog.Count(bucket) : -1;
        var note = _pickerNotes[bucket];
        if (_pickers[bucket].SelectedItem is DiscoveredOption option)
        {
            note.Text = option.SupportedOnWindows ? $"{option.Detail}" : "Windows 暂不支持这种协议，选它不会生效";
            note.ForeColor = option.SupportedOnWindows ? BrandTheme.TextMuted : BrandTheme.Warning;
            if (_bucketProbeBtns.TryGetValue(bucket, out var btn)) btn.Enabled = option.SupportedOnWindows;
        }
        else
        {
            note.Text = count == 0 ? $"{hint} · 没有发现可用项" : hint;
            note.ForeColor = BrandTheme.TextMuted;
            if (_bucketProbeBtns.TryGetValue(bucket, out var btn)) btn.Enabled = false;
        }
    }

    /// <summary>Per-bucket live probe matching macOS SettingsWindow's single-bucket verify action.</summary>
    private async Task ProbeBucketAsync(string bucket)
    {
        var scope = _azureMode ? "azure" : "gateway";
        if (_catalogScope != scope || _pickers[bucket].SelectedItem is not DiscoveredOption { SupportedOnWindows: true } option)
        {
            Report("请先为该能力选择一个可用模型。");
            return;
        }
        var note = _pickerNotes[bucket];
        note.ForeColor = BrandTheme.BrandBlue;
        note.Text = "正在应用并实测该能力…";
        var selections = new Dictionary<string, DiscoveredOption> { [bucket] = option };
        if (bucket == CapabilityBuckets.AiText && option.VisionCapable)
            selections[CapabilityBuckets.AiVision] = option;

        var started = DateTime.UtcNow;
        var written = await _queue.ApplyConnectionAsync(scope, selections, _azureMode ? null : _gatewayKey.Text).ConfigureAwait(true);
        if (written.Count > 0) _gatewayKey.Text = "";
        _currentProviders = await _queue.ListProvidersAsync().ConfigureAwait(true);

        if (bucket == CapabilityBuckets.SpeechStreaming)
        {
            try
            {
                var rt = await _queue.IssueRealtimeTokenAsync().ConfigureAwait(true);
                var secs = (DateTime.UtcNow - started).TotalSeconds;
                note.ForeColor = BrandTheme.SuccessText;
                note.Text = $"✓ 实测通过 ({secs:0.1}s) · 实时令牌就绪（{rt.Region}）";
                Report($"实时字幕实测通过 ✓（{rt.Region}，{secs:0.1}s）");
            }
            catch (QueueApiException ex)
            {
                note.ForeColor = BrandTheme.Danger;
                note.Text = "✗ 实测失败：" + ex.Message;
                Report("实时字幕实测失败：" + ex.Message);
            }
            return;
        }

        var providerName = bucket == CapabilityBuckets.AiText
            ? "ai_draft"
            : _currentProviders.FirstOrDefault(p => p.Kind == "transcription" && p.Active)?.Name ?? "azure_speech";
        var res = await _queue.TestProviderAsync(providerName).ConfigureAwait(true);
        var elapsed = (DateTime.UtcNow - started).TotalSeconds;
        if (res.Ok)
        {
            note.ForeColor = BrandTheme.SuccessText;
            note.Text = $"✓ 实测通过 ({elapsed:0.1}s) · {option.Detail}";
            Report($"{Friendly(providerName)} 实测通过 ✓（{elapsed:0.1}s）");
        }
        else
        {
            note.ForeColor = BrandTheme.Danger;
            note.Text = $"✗ 实测失败：{res.Detail ?? res.Endpoint}";
            Report($"{Friendly(providerName)} 实测失败：{res.Detail ?? res.Endpoint}");
        }
    }

    private async Task ApplyAsync()
    {
        var scope = _azureMode ? "azure" : "gateway";
        if (_catalogScope != scope) throw new InvalidOperationException("请先加载资源或模型。");
        var selections = new Dictionary<string, DiscoveredOption>();
        foreach (var (bucket, _, _) in Rows)
        {
            if (_pickers[bucket].SelectedItem is DiscoveredOption { SupportedOnWindows: true } option) selections[bucket] = option;
        }
        if (selections.Count == 0) throw new InvalidOperationException("没有选择任何可用的模型。");
        if (selections.TryGetValue(CapabilityBuckets.AiText, out var text) && text.VisionCapable)
        {
            selections[CapabilityBuckets.AiVision] = text;
        }
        Report("正在写入配置…");
        var written = await _queue.ApplyConnectionAsync(scope, selections, _azureMode ? null : _gatewayKey.Text).ConfigureAwait(true);
        if (written.Count > 0) _gatewayKey.Text = "";

        // Exercise what was just configured so a wrong pick shows up now, not after the next meeting.
        var results = new List<string>();
        var providers = await _queue.ListProvidersAsync().ConfigureAwait(true);
        _currentProviders = providers;
        foreach (var provider in providers.Where(p => p.Active))
        {
            var test = await _queue.TestProviderAsync(provider.Name).ConfigureAwait(true);
            results.Add($"{Friendly(provider.Name)}{(test.Ok ? " ✓" : " ✗")}");
        }
        // Also verify real Speech Universal v2 token minting when speechStreaming was selected.
        if (selections.ContainsKey(CapabilityBuckets.SpeechStreaming))
        {
            try
            {
                var rt = await _queue.IssueRealtimeTokenAsync().ConfigureAwait(true);
                results.Add($"实时字幕令牌 ({rt.Region}) ✓");
            }
            catch (QueueApiException)
            {
                results.Add("实时字幕令牌 ✗");
            }
        }
        Report("已应用" + (written.Count > 0 ? "（Key 已存入凭据管理器）" : "") + "。实测：" + string.Join("，", results));
    }

    public static string Friendly(string provider) => provider switch
    {
        "azure_speech" => "会后转写（Azure Speech）",
        "litellm_speech" => "会后转写（网关）",
        "aoai_transcription" => "会后转写（Azure OpenAI）",
        "ai_draft" => "AI 文本",
        _ => provider
    };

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
        foreach (var b in new[] { _cliConnect, _cliSwitch, _discoverGateway, _modeAzure, _modeGateway }) b.Enabled = !busy;
        foreach (var (bucket, btn) in _bucketProbeBtns)
            btn.Enabled = !busy && _pickers[bucket].SelectedItem is DiscoveredOption { SupportedOnWindows: true };
        _discoverAzure.Enabled = !busy && _loggedIn;
        _apply.Enabled = !busy && _catalog is not null && _catalogScope == (_azureMode ? "azure" : "gateway");
        _subscription.Enabled = !busy && _loggedIn && _subscription.Items.Count > 0;
        Cursor = busy ? Cursors.WaitCursor : Cursors.Default;
    }

    private void Report(string message) => _status.Text = message;
}
