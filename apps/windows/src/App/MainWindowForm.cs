using System.ComponentModel;
using System.Diagnostics;
using System.Drawing.Drawing2D;
using System.Drawing.Text;
using AIMeetings.Detection;

namespace AIMeetings.App;

public enum SettingsSection { General, Connection, Providers, LiveBoard, Apps, Audio, Storage, Engine, Captions, Advanced }

/// <summary>
/// Modern Windows 11 Fluent-inspired main window for TapeMeet:
/// left navigation rail with brand mark + right card workspace (Overview & Recent Meetings).
/// Explicitly scaled from 96-DPI logical coordinates using DeviceDpi so 100%/125%/150%/200%
/// displays render with zero clipping or crowding.
/// </summary>
public sealed class MainWindowForm : Form
{
    private readonly AppPaths _paths;
    private readonly AppSettings _settings;
    private readonly RecordingCoordinator _coordinator;
    private readonly QueueControlClient _queue;
    private readonly Func<Task> _toggleRecording;
    private readonly Action<string?> _openBoard;
    private readonly Action<SettingsSection> _openSettings;
    private readonly Action _openRecordings;
    private readonly Action _openOutputs;
    private readonly Action _quit;

    private readonly float _s;
    private int Px(int logical) => BrandTheme.S(_s, logical);
    private Size Sz(int w, int h) => BrandTheme.Sz(_s, w, h);
    private Point Pt(int x, int y) => BrandTheme.Pt(_s, x, y);
    private Padding Pad(int l, int t, int r, int b) => BrandTheme.Pad(_s, l, t, r, b);
    private Padding Pad(int all) => BrandTheme.Pad(_s, all);

    private readonly Panel _contentHost = new() { Dock = DockStyle.Fill, BackColor = BrandTheme.Canvas };
    private readonly Panel _overviewPage = new() { Dock = DockStyle.Fill, BackColor = BrandTheme.Canvas, AutoScroll = true };
    private readonly Panel _meetingsPage = new() { Dock = DockStyle.Fill, BackColor = BrandTheme.Canvas };

    private readonly NavItemButton _navOverview = new() { Text = "工作台", Glyph = "◉", Selected = true };
    private readonly NavItemButton _navMeetings = new() { Text = "最近会议", Glyph = "◷" };
    private readonly NavItemButton _navAi = new() { Text = "连接 Azure / 网关", Glyph = "◈" };
    private readonly NavItemButton _navSettings = new() { Text = "偏好设置", Glyph = "⚙" };
    private readonly NavItemButton _navWeb = new() { Text = "转写管理面板", Glyph = "↗" };

    // Overview dynamic controls
    private readonly StatusPill _enginePill = new() { Text = "正在检查引擎…" };
    private readonly Label _heroStateTitle = new() { AutoSize = true, ForeColor = Color.White, BackColor = Color.Transparent };
    private readonly Label _heroStateSub = new() { AutoSize = true, ForeColor = Color.FromArgb(0xE2, 0xDC, 0xF7), BackColor = Color.Transparent };
    private readonly Panel _heroAccentDot = new() { BackColor = Color.Transparent };
    private readonly PillButton _recordBtn = new() { Text = "● 开始录音", Variant = PillButtonVariant.HeroSolid };
    private readonly PillButton _latestBoardBtn = new() { Text = "打开最近画板", Variant = PillButtonVariant.HeroGlass };
    private readonly RoundedCardPanel _heroCard = new()
    {
        CornerRadius = 16,
        FillColor = Color.FromArgb(0x5B, 0x3A, 0xB8),
        TopGradientEnd = Color.FromArgb(0x28, 0x16, 0x5E),
        BorderColor = Color.FromArgb(0x4A, 0x2D, 0x9C)
    };
    private readonly Label _modelSummaryChip = new() { AutoSize = true, ForeColor = Color.FromArgb(0xC7, 0xF9, 0xF1), BackColor = Color.Transparent };

    private readonly RoundedCardPanel _setupBanner = new()
    {
        FillColor = BrandTheme.BrandBlueSoft,
        BorderColor = Color.FromArgb(0xBF, 0xDB, 0xFE),
        Visible = false
    };
    private readonly Label _setupTitle = new() { AutoSize = true, ForeColor = BrandTheme.BrandBlue, BackColor = BrandTheme.BrandBlueSoft };
    private readonly Label _setupSub = new() { AutoSize = true, ForeColor = BrandTheme.TextSecondary, BackColor = BrandTheme.BrandBlueSoft };
    private readonly PillButton _setupBtn = new() { Text = "立即配置", Variant = PillButtonVariant.Primary };

    private readonly Label _outputDirLabel = new() { AutoEllipsis = true, ForeColor = BrandTheme.TextSecondary, BackColor = BrandTheme.Surface };
    private readonly FlowLayoutPanel _overviewRecentList = new()
    {
        Dock = DockStyle.Top,
        FlowDirection = FlowDirection.TopDown,
        WrapContents = false,
        AutoSize = true,
        AutoSizeMode = AutoSizeMode.GrowAndShrink,
        BackColor = BrandTheme.Canvas
    };

    // Meetings page controls
    private readonly FlowLayoutPanel _allMeetingsList = new()
    {
        Dock = DockStyle.Fill,
        FlowDirection = FlowDirection.TopDown,
        WrapContents = false,
        AutoScroll = true,
        BackColor = BrandTheme.Canvas
    };
    private readonly Label _meetingsCountLabel = new() { AutoSize = true, ForeColor = BrandTheme.TextSecondary, BackColor = BrandTheme.Canvas };

    private readonly Bitmap _brandBitmap;
    private Color _heroDotColor = BrandTheme.Success;
    private bool _allowClose;
    private bool _setupCheckInFlight;
    private DateTime _lastRecentRefreshUtc = DateTime.MinValue;

    public MainWindowForm(
        AppPaths paths,
        AppSettings settings,
        RecordingCoordinator coordinator,
        QueueControlClient queue,
        Func<Task> toggleRecording,
        Action<string?> openBoard,
        Action<SettingsSection> openSettings,
        Action openRecordings,
        Action openOutputs,
        Action quit)
    {
        _paths = paths;
        _settings = settings;
        _coordinator = coordinator;
        _queue = queue;
        _toggleRecording = toggleRecording;
        _openBoard = openBoard;
        _openSettings = openSettings;
        _openRecordings = openRecordings;
        _openOutputs = openOutputs;
        _quit = quit;

        AutoScaleMode = AutoScaleMode.None;
        _s = BrandTheme.ScaleFactor(this);

        Font = BrandTheme.Typography.Body();
        Text = $"{Brand.ProductName} · {Brand.Tagline}";
        ClientSize = Sz(980, 680);
        MinimumSize = Sz(840, 580);
        StartPosition = FormStartPosition.CenterScreen;
        BackColor = BrandTheme.Canvas;
        Icon = BrandLogo.CreateIcon(64);
        _brandBitmap = BrandLogo.Render(Px(46));

        var root = new TableLayoutPanel
        {
            Dock = DockStyle.Fill,
            ColumnCount = 2,
            RowCount = 1,
            Margin = Padding.Empty,
            Padding = Padding.Empty,
            BackColor = BrandTheme.Canvas
        };
        root.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, Px(224)));
        root.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        root.RowStyles.Add(new RowStyle(SizeType.Percent, 100));

        root.Controls.Add(BuildSidebar(), 0, 0);
        BuildOverviewPage();
        BuildMeetingsPage();
        _contentHost.Controls.Add(_meetingsPage);
        _contentHost.Controls.Add(_overviewPage);
        _meetingsPage.Visible = false;
        root.Controls.Add(_contentHost, 1, 0);

        Controls.Add(root);

        HandleCreated += (_, _) => BrandTheme.ApplyWindowChrome(this, BrandTheme.Canvas);
        Resize += (_, _) => ResizeFlowChildren();

        RefreshStatus();
        RefreshRecentMeetings(force: true);
    }

    private Panel BuildSidebar()
    {
        var sidebar = new Panel
        {
            Dock = DockStyle.Fill,
            BackColor = BrandTheme.Sidebar,
            Padding = Pad(14, 18, 14, 14)
        };
        sidebar.Paint += (_, e) =>
        {
            using var pen = new Pen(BrandTheme.Border, Math.Max(1, Px(1)));
            e.Graphics.DrawLine(pen, sidebar.Width - 1, 0, sidebar.Width - 1, sidebar.Height);
        };

        // Top brand lockup
        var brandPanel = new Panel { Dock = DockStyle.Top, Height = Px(68), BackColor = BrandTheme.Sidebar };
        var logoBox = new PictureBox
        {
            Image = _brandBitmap,
            SizeMode = PictureBoxSizeMode.Zoom,
            Location = Pt(4, 6),
            Size = Sz(44, 44),
            BackColor = BrandTheme.Sidebar
        };
        var brandName = new Label
        {
            Text = Brand.ProductName,
            Font = BrandTheme.Typography.HeroTitle(),
            ForeColor = BrandTheme.TextPrimary,
            Location = Pt(56, 3),
            AutoSize = true,
            BackColor = BrandTheme.Sidebar
        };
        var ver = typeof(MainWindowForm).Assembly.GetName().Version;
        var verLabel = ver is not null ? $"v{ver.Major}.{ver.Minor}" : "v3.0";
        var brandSub = new Label
        {
            Text = $"会议助手 · {verLabel}",
            Font = BrandTheme.Typography.Caption(),
            ForeColor = BrandTheme.TextMuted,
            Location = Pt(57, 33),
            AutoSize = true,
            BackColor = BrandTheme.Sidebar
        };
        brandPanel.Controls.AddRange([logoBox, brandName, brandSub]);

        // Main navigation list
        var navStack = new Panel { Dock = DockStyle.Top, Height = Px(300), BackColor = BrandTheme.Sidebar };
        ConfigureNavButton(_navOverview, 10, () => SwitchPage(overview: true));
        ConfigureNavButton(_navMeetings, 58, () => { SwitchPage(overview: false); RefreshRecentMeetings(force: true); });
        var divider = new Panel { Location = Pt(6, 112), Size = Sz(184, 1), BackColor = BrandTheme.Border };
        ConfigureNavButton(_navAi, 124, () => _openSettings(SettingsSection.Connection));
        ConfigureNavButton(_navSettings, 172, () => _openSettings(SettingsSection.General));
        ConfigureNavButton(_navWeb, 220, () => _queue.OpenControlPanel());
        navStack.Controls.AddRange([_navOverview, _navMeetings, divider, _navAi, _navSettings, _navWeb]);

        // Bottom footer
        var footer = new Panel { Dock = DockStyle.Bottom, Height = Px(74), BackColor = BrandTheme.Sidebar };
        var hotkeyHint = new Label
        {
            Text = "快捷键  Ctrl+Alt+R",
            Font = BrandTheme.Typography.Caption(),
            ForeColor = BrandTheme.TextMuted,
            Location = Pt(6, 6),
            AutoSize = true,
            BackColor = BrandTheme.Sidebar
        };
        var quitBtn = new PillButton
        {
            Text = $"完全退出 {Brand.ProductName}",
            Variant = PillButtonVariant.Ghost,
            Font = BrandTheme.Typography.Control(),
            Location = Pt(0, 34),
            Size = Sz(194, 34)
        };
        quitBtn.Click += (_, _) => _quit();
        footer.Controls.AddRange([hotkeyHint, quitBtn]);

        sidebar.Controls.Add(navStack);
        sidebar.Controls.Add(brandPanel);
        sidebar.Controls.Add(footer);
        return sidebar;
    }

    private void ConfigureNavButton(NavItemButton btn, int topLogical, Action onClick)
    {
        btn.Location = Pt(0, topLogical);
        btn.Size = Sz(194, 42);
        btn.Font = BrandTheme.Typography.Control();
        btn.Click += (_, _) => onClick();
    }

    private void SwitchPage(bool overview)
    {
        _navOverview.Selected = overview;
        _navMeetings.Selected = !overview;
        _overviewPage.Visible = overview;
        _meetingsPage.Visible = !overview;
        ResizeFlowChildren();
    }

    private void BuildOverviewPage()
    {
        var container = new TableLayoutPanel
        {
            Dock = DockStyle.Top,
            AutoSize = true,
            AutoSizeMode = AutoSizeMode.GrowAndShrink,
            ColumnCount = 1,
            Padding = Pad(26, 22, 26, 24),
            BackColor = BrandTheme.Canvas
        };
        container.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));

        // 1. Top header row
        var headerRow = new TableLayoutPanel
        {
            Dock = DockStyle.Top,
            Height = Px(48),
            ColumnCount = 2,
            Margin = Pad(0, 0, 0, 16),
            BackColor = BrandTheme.Canvas
        };
        headerRow.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        headerRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        var pageTitle = new Label
        {
            Text = "工作台",
            Font = BrandTheme.Typography.PageTitle(),
            ForeColor = BrandTheme.TextPrimary,
            AutoSize = true,
            Anchor = AnchorStyles.Left | AnchorStyles.Top,
            BackColor = BrandTheme.Canvas
        };
        _enginePill.Size = Sz(164, 32);
        _enginePill.Font = BrandTheme.Typography.Caption(bold: true);
        _enginePill.Anchor = AnchorStyles.Right;
        headerRow.Controls.Add(pageTitle, 0, 0);
        headerRow.Controls.Add(_enginePill, 1, 0);
        container.Controls.Add(headerRow);

        // 2. Setup guidance banner (auto-hidden once gateway is configured)
        _setupBanner.Dock = DockStyle.Top;
        _setupBanner.Height = Px(82);
        _setupBanner.Margin = Pad(0, 0, 0, 16);
        _setupBanner.Padding = Pad(20, 14, 20, 14);
        var setupGrid = new TableLayoutPanel
        {
            Dock = DockStyle.Fill,
            ColumnCount = 2,
            BackColor = BrandTheme.BrandBlueSoft
        };
        setupGrid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        setupGrid.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        var setupTextStack = new Panel { Dock = DockStyle.Fill, BackColor = BrandTheme.BrandBlueSoft };
        _setupTitle.Text = "连接 Azure 或 API 网关，即可自动转写与生成一图流";
        _setupTitle.Font = BrandTheme.Typography.Body(bold: true);
        _setupTitle.Location = Pt(0, 2);
        _setupSub.Text = "推荐 Azure CLI 一键登录（免 Key，自动发现资源与模型）；也可填写网关地址与 Key";
        _setupSub.Font = BrandTheme.Typography.Caption();
        _setupSub.Location = Pt(0, 28);
        setupTextStack.Controls.AddRange([_setupTitle, _setupSub]);
        _setupBtn.Size = Sz(110, 36);
        _setupBtn.Font = BrandTheme.Typography.Control(bold: true);
        _setupBtn.Anchor = AnchorStyles.Right;
        _setupBtn.Click += (_, _) => _openSettings(SettingsSection.Connection);
        setupGrid.Controls.Add(setupTextStack, 0, 0);
        setupGrid.Controls.Add(_setupBtn, 1, 0);
        _setupBanner.Controls.Add(setupGrid);
        container.Controls.Add(_setupBanner);

        // 3. Hero Recording Card (TapeMeet deep-violet cassette signature banner)
        _heroCard.Dock = DockStyle.Top;
        _heroCard.Height = Px(184);
        _heroCard.Margin = Pad(0, 0, 0, 18);
        _heroCard.Padding = Pad(24, 22, 24, 20);

        var heroLayout = new TableLayoutPanel
        {
            Dock = DockStyle.Fill,
            ColumnCount = 1,
            RowCount = 2,
            BackColor = Color.Transparent
        };
        heroLayout.RowStyles.Add(new RowStyle(SizeType.Percent, 60));
        heroLayout.RowStyles.Add(new RowStyle(SizeType.Percent, 40));

        var heroStatusPanel = new Panel { Dock = DockStyle.Fill, BackColor = Color.Transparent };
        _heroAccentDot.Size = Sz(12, 12);
        _heroAccentDot.Location = Pt(0, 10);
        _heroAccentDot.Paint += (_, e) =>
        {
            e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
            using var ring = new SolidBrush(Color.FromArgb(65, _heroDotColor));
            e.Graphics.FillEllipse(ring, 0, 0, _heroAccentDot.Width - 1, _heroAccentDot.Height - 1);
            using var b = new SolidBrush(_heroDotColor);
            var inset = Math.Max(2, Px(2));
            e.Graphics.FillEllipse(b, inset, inset, _heroAccentDot.Width - 1 - inset * 2, _heroAccentDot.Height - 1 - inset * 2);
        };
        _heroStateTitle.Font = BrandTheme.Typography.HeroTitle();
        _heroStateTitle.Location = Pt(22, 0);
        _heroStateSub.Font = BrandTheme.Typography.Caption();
        _heroStateSub.Location = Pt(22, 34);
        _modelSummaryChip.Font = BrandTheme.Typography.Caption(bold: true);
        _modelSummaryChip.Location = Pt(22, 58);
        _modelSummaryChip.Text = "Azure CLI 免 Key · MAI-Transcribe-2.5";
        heroStatusPanel.Controls.AddRange([_heroAccentDot, _heroStateTitle, _heroStateSub, _modelSummaryChip]);

        var heroActions = new FlowLayoutPanel
        {
            Dock = DockStyle.Fill,
            FlowDirection = FlowDirection.LeftToRight,
            WrapContents = false,
            BackColor = Color.Transparent,
            Padding = Pad(0, 10, 0, 0)
        };
        _recordBtn.Size = Sz(150, 40);
        _recordBtn.CornerRadius = 10;
        _recordBtn.Font = BrandTheme.Typography.Control(bold: true);
        _recordBtn.Margin = Pad(0, 0, 12, 0);
        _recordBtn.Click += async (_, _) => await _toggleRecording();

        _latestBoardBtn.Size = Sz(148, 40);
        _latestBoardBtn.CornerRadius = 10;
        _latestBoardBtn.Variant = PillButtonVariant.HeroGlass;
        _latestBoardBtn.Font = BrandTheme.Typography.Control();
        _latestBoardBtn.Margin = Pad(0, 0, 12, 0);
        _latestBoardBtn.Click += (_, _) => _openBoard(null);

        var openSettingsQuick = new PillButton
        {
            Text = "会中画板与看屏幕…",
            Variant = PillButtonVariant.HeroGlass,
            CornerRadius = 10,
            Size = Sz(172, 40),
            Font = BrandTheme.Typography.Control()
        };
        openSettingsQuick.Click += (_, _) => _openSettings(SettingsSection.LiveBoard);

        heroActions.Controls.AddRange([_recordBtn, _latestBoardBtn, openSettingsQuick]);
        heroLayout.Controls.Add(heroStatusPanel, 0, 0);
        heroLayout.Controls.Add(heroActions, 0, 1);
        _heroCard.Controls.Add(heroLayout);
        container.Controls.Add(_heroCard);

        // 4. Quick Action Cards (3 columns with tinted icon badges)
        var actionsGrid = new TableLayoutPanel
        {
            Dock = DockStyle.Top,
            Height = Px(90),
            ColumnCount = 3,
            RowCount = 1,
            Margin = Pad(0, 0, 0, 20),
            BackColor = BrandTheme.Canvas
        };
        actionsGrid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 33.33f));
        actionsGrid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 33.33f));
        actionsGrid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 33.34f));
        actionsGrid.RowStyles.Add(new RowStyle(SizeType.Percent, 100));

        actionsGrid.Controls.Add(QuickTile("总结文件夹", "纪要与一图流", "▤", BrandTheme.BrandBlue, _openOutputs, Pad(0, 0, 8, 0)), 0, 0);
        actionsGrid.Controls.Add(QuickTile("录音文件夹", "音频与元数据", "♪", BrandTheme.AccentTeal, _openRecordings, Pad(4, 0, 4, 0)), 1, 0);
        actionsGrid.Controls.Add(QuickTile("转写管理面板", "浏览器队列面板", "↗", BrandTheme.AccentAmber, () => _queue.OpenControlPanel(), Pad(8, 0, 0, 0)), 2, 0);
        container.Controls.Add(actionsGrid);

        // 5. Recent Meetings section header
        var recentHeader = new TableLayoutPanel
        {
            Dock = DockStyle.Top,
            Height = Px(34),
            ColumnCount = 2,
            Margin = Pad(0, 2, 0, 10),
            BackColor = BrandTheme.Canvas
        };
        recentHeader.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        recentHeader.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        var recentTitle = new Label
        {
            Text = "最近会议",
            Font = BrandTheme.Typography.SectionTitle(),
            ForeColor = BrandTheme.TextPrimary,
            AutoSize = true,
            BackColor = BrandTheme.Canvas
        };
        var seeAll = new LinkLabel
        {
            Text = "查看全部 →",
            AutoSize = true,
            Font = BrandTheme.Typography.Control(),
            LinkColor = BrandTheme.BrandBlue,
            LinkBehavior = LinkBehavior.HoverUnderline,
            BackColor = BrandTheme.Canvas
        };
        seeAll.LinkClicked += (_, _) => { SwitchPage(overview: false); RefreshRecentMeetings(force: true); };
        recentHeader.Controls.Add(recentTitle, 0, 0);
        recentHeader.Controls.Add(seeAll, 1, 0);
        container.Controls.Add(recentHeader);

        container.Controls.Add(_overviewRecentList);

        // 6. Output folder footer strip
        var pathCard = new RoundedCardPanel
        {
            Dock = DockStyle.Top,
            Height = Px(46),
            Margin = Pad(0, 12, 0, 0),
            Padding = Pad(18, 10, 18, 10)
        };
        _outputDirLabel.Font = BrandTheme.Typography.Caption();
        _outputDirLabel.Dock = DockStyle.Fill;
        _outputDirLabel.TextAlign = ContentAlignment.MiddleLeft;
        pathCard.Controls.Add(_outputDirLabel);
        container.Controls.Add(pathCard);

        _overviewPage.Controls.Add(container);
    }

    private static PillButton QuickTile(string title, string subtitle, string glyph, Color accent, Action onClick, Padding margin)
    {
        var tile = new PillButton
        {
            Text = title,
            Subtitle = subtitle,
            BadgeGlyph = glyph,
            AccentBadgeColor = accent,
            Variant = PillButtonVariant.Secondary,
            CornerRadius = 12,
            Dock = DockStyle.Fill,
            Font = BrandTheme.Typography.Body(bold: true),
            Margin = margin
        };
        tile.Click += (_, _) => onClick();
        return tile;
    }

    private void BuildMeetingsPage()
    {
        var layout = new TableLayoutPanel
        {
            Dock = DockStyle.Fill,
            ColumnCount = 1,
            RowCount = 2,
            Padding = Pad(26, 22, 26, 18),
            BackColor = BrandTheme.Canvas
        };
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, Px(48)));
        layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));

        var topBar = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 3, BackColor = BrandTheme.Canvas };
        topBar.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        topBar.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        topBar.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));

        var title = new Label
        {
            Text = "最近会议",
            Font = BrandTheme.Typography.PageTitle(),
            ForeColor = BrandTheme.TextPrimary,
            AutoSize = true,
            BackColor = BrandTheme.Canvas
        };
        _meetingsCountLabel.Font = BrandTheme.Typography.Control();
        _meetingsCountLabel.Margin = Pad(12, 10, 0, 0);

        var actions = new FlowLayoutPanel { AutoSize = true, FlowDirection = FlowDirection.LeftToRight, WrapContents = false, BackColor = BrandTheme.Canvas };
        var refreshBtn = new PillButton { Text = "刷新", Variant = PillButtonVariant.Secondary, Size = Sz(80, 36), Font = BrandTheme.Typography.Control(), Margin = Pad(0, 0, 8, 0) };
        refreshBtn.Click += (_, _) => RefreshRecentMeetings(force: true);
        var folderBtn = new PillButton { Text = "打开目录", Variant = PillButtonVariant.Secondary, Size = Sz(98, 36), Font = BrandTheme.Typography.Control() };
        folderBtn.Click += (_, _) => _openOutputs();
        actions.Controls.AddRange([refreshBtn, folderBtn]);

        topBar.Controls.Add(title, 0, 0);
        topBar.Controls.Add(_meetingsCountLabel, 1, 0);
        topBar.Controls.Add(actions, 2, 0);

        layout.Controls.Add(topBar, 0, 0);
        layout.Controls.Add(_allMeetingsList, 0, 1);
        _meetingsPage.Controls.Add(layout);
    }

    public void RefreshStatus(bool deviceWarning = false)
    {
        if (IsDisposed) return;
        var recording = _coordinator.State == RecordingCoordinatorState.Recording;
        var meeting = _coordinator.CurrentMeeting;
        _heroStateTitle.Text = _coordinator.State switch
        {
            RecordingCoordinatorState.Recording => $"正在录音 · {meeting?.Title ?? "手动录音"}   {_coordinator.RecordingElapsed:mm\\:ss}",
            RecordingCoordinatorState.MeetingDetected => $"检测到会议 · {meeting?.Title ?? meeting?.AppName ?? "会议"}",
            _ => "已就绪 · 等待会议或手动开始"
        };
        _heroDotColor = deviceWarning || _coordinator.SilenceWarningActive
            ? BrandTheme.Warning
            : recording ? BrandTheme.Danger : BrandTheme.Success;
        _heroAccentDot.Invalidate();

        var liveSummary = _settings.LiveBoardEnabled
            ? (_settings.ScreenWatchEnabled ? "会中画板 + 看屏幕 已开启" : "会中画板 已开启")
            : "会后自动总结与一图流";
        var captionsSummary = _settings.LiveCaptions ? "实时字幕 已开启" : "实时字幕 未开启";
        _heroStateSub.Text = $"自动检测：{(_settings.AutoRecord ? "已开启" : "已关闭")}   ·   {captionsSummary}   ·   {liveSummary}";

        _recordBtn.Text = recording ? "■ 停止录音" : "● 开始录音";
        _recordBtn.Variant = recording ? PillButtonVariant.Danger : PillButtonVariant.HeroSolid;

        (_enginePill.Text, _enginePill.PillBackColor, _enginePill.PillForeColor, _enginePill.DotColor) = _queue.Current.State switch
        {
            QueueControlState.Running => ("转写引擎运行中", BrandTheme.SuccessSoft, BrandTheme.SuccessText, BrandTheme.Success),
            QueueControlState.Starting => ("引擎启动中…", BrandTheme.BrandBlueSoft, BrandTheme.BrandBlue, BrandTheme.BrandBlue),
            QueueControlState.Unreachable => ("引擎未连接", BrandTheme.DangerSoft, BrandTheme.Danger, BrandTheme.Danger),
            QueueControlState.Disabled => ("引擎已禁用", BrandTheme.WarningSoft, BrandTheme.Warning, BrandTheme.Warning),
            _ => ("正在检查引擎…", BrandTheme.SurfaceAlt, BrandTheme.TextSecondary, BrandTheme.TextMuted)
        };
        _enginePill.Invalidate();

        var outputDir = LatestCompanionLookup.ResolveOutputFolder(_settings.VaultRoot, _paths.QueueConfigPath);
        _outputDirLabel.Text = $"输出目录：{outputDir}";

        if (_queue.Current.State == QueueControlState.Running && !_setupCheckInFlight)
            _ = RefreshSetupBannerAsync();

        if ((DateTime.UtcNow - _lastRecentRefreshUtc).TotalSeconds >= 20)
            RefreshRecentMeetings(force: false);
    }

    private async Task RefreshSetupBannerAsync()
    {
        _setupCheckInFlight = true;
        try
        {
            var providers = await _queue.ListProvidersAsync().ConfigureAwait(true);
            if (IsDisposed) return;
            var activeTrans = providers.FirstOrDefault(p => p.Kind == "transcription" && p.Active);
            var activeAi = providers.FirstOrDefault(p => p.Kind == "ai_draft" && p.Active);
            var needsSetup = activeTrans is null
                || activeTrans.Endpoint.Contains("YOUR-", StringComparison.OrdinalIgnoreCase)
                || (activeTrans.UsesKey && activeTrans.Key?.Present != true);
            _setupBanner.Visible = needsSetup;
            if (!needsSetup && activeTrans is not null)
            {
                var authTag = activeTrans.UsesKey ? "API 网关" : "Azure CLI 免 Key";
                var transModel = string.IsNullOrWhiteSpace(activeTrans.Model) ? "Azure Speech 标准" : activeTrans.Model;
                var aiTag = activeAi is not null && !string.IsNullOrWhiteSpace(activeAi.Model) ? $"  ·  AI {activeAi.Model}" : "";
                _modelSummaryChip.Text = $"{authTag}  ·  转写 {transModel}{aiTag}";
            }
            else
            {
                _modelSummaryChip.Text = "尚未连接 AI 服务 — 点击左侧「连接 Azure / 网关」完成配置";
            }
        }
        catch (Exception) { }
        finally { _setupCheckInFlight = false; }
    }

    public void RefreshRecentMeetings(bool force = false)
    {
        if (IsDisposed) return;
        _lastRecentRefreshUtc = DateTime.UtcNow;
        var folder = LatestCompanionLookup.ResolveOutputFolder(_settings.VaultRoot, _paths.QueueConfigPath);
        var entries = RecentMeetingsIndex.ListRecent(folder, limit: 30);

        PopulateMeetingCards(_overviewRecentList, entries.Take(3).ToArray(), emptyCompact: true);
        PopulateMeetingCards(_allMeetingsList, entries, emptyCompact: false);
        _meetingsCountLabel.Text = entries.Count == 0 ? "暂无记录" : $"共 {entries.Count} 场";
        ResizeFlowChildren();
    }

    private void PopulateMeetingCards(FlowLayoutPanel host, IReadOnlyList<RecentMeetingEntry> entries, bool emptyCompact)
    {
        host.SuspendLayout();
        try
        {
            while (host.Controls.Count > 0)
            {
                var c = host.Controls[0];
                host.Controls.RemoveAt(0);
                c.Dispose();
            }

            if (entries.Count == 0)
            {
                var empty = new RoundedCardPanel
                {
                    Height = Px(emptyCompact ? 80 : 124),
                    Margin = Pad(0, 0, 0, 8),
                    Padding = Pad(20, 16, 20, 16)
                };
                var msg = new Label
                {
                    Text = "还没有会议记录 — 加入 Teams / Zoom / 飞书 / 腾讯会议自动开始，或点击「开始录音」手动录制。",
                    Font = BrandTheme.Typography.Control(),
                    ForeColor = BrandTheme.TextMuted,
                    Dock = DockStyle.Fill,
                    TextAlign = ContentAlignment.MiddleLeft,
                    BackColor = BrandTheme.Surface
                };
                empty.Controls.Add(msg);
                host.Controls.Add(empty);
                return;
            }

            foreach (var entry in entries)
            {
                host.Controls.Add(BuildMeetingRow(entry));
            }
        }
        finally
        {
            host.ResumeLayout();
        }
    }

    private Control BuildMeetingRow(RecentMeetingEntry entry)
    {
        var card = new RoundedCardPanel
        {
            Height = Px(80),
            Margin = Pad(0, 0, 0, 10),
            Padding = Pad(20, 14, 18, 14)
        };
        var row = new TableLayoutPanel
        {
            Dock = DockStyle.Fill,
            ColumnCount = 2,
            RowCount = 1,
            BackColor = BrandTheme.Surface
        };
        row.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        row.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));

        var info = new Panel { Dock = DockStyle.Fill, BackColor = BrandTheme.Surface };
        var titleLbl = new Label
        {
            Text = entry.Title + (entry.Live ? "  ● 会中" : ""),
            Font = BrandTheme.Typography.Body(bold: true),
            ForeColor = BrandTheme.TextPrimary,
            AutoSize = true,
            Location = Pt(0, 2),
            BackColor = BrandTheme.Surface
        };
        var tags = new List<string>();
        if (!string.IsNullOrWhiteSpace(entry.StartedDisplay)) tags.Add(entry.StartedDisplay);
        if (!string.IsNullOrWhiteSpace(entry.App)) tags.Add(entry.App);
        if (entry.CompanionPath is not null) tags.Add("AI 画板");
        if (entry.SummaryPath is not null) tags.Add("Markdown 纪要");
        var metaLbl = new Label
        {
            Text = string.Join(" · ", tags),
            Font = BrandTheme.Typography.Caption(),
            ForeColor = BrandTheme.TextMuted,
            AutoSize = true,
            Location = Pt(0, 30),
            BackColor = BrandTheme.Surface
        };
        info.Controls.AddRange([titleLbl, metaLbl]);

        var btns = new FlowLayoutPanel
        {
            AutoSize = true,
            FlowDirection = FlowDirection.LeftToRight,
            WrapContents = false,
            Anchor = AnchorStyles.Right,
            BackColor = BrandTheme.Surface,
            Padding = Pad(0, 8, 0, 0)
        };
        if (entry.CompanionPath is not null)
        {
            var boardBtn = new PillButton
            {
                Text = "打开画板",
                Variant = PillButtonVariant.Primary,
                Size = Sz(94, 34),
                Font = BrandTheme.Typography.Control(bold: true),
                Margin = Pad(0, 0, 8, 0)
            };
            var path = entry.CompanionPath;
            boardBtn.Click += (_, _) => _openBoard(path);
            btns.Controls.Add(boardBtn);
        }
        if (entry.SummaryPath is not null)
        {
            var mdBtn = new PillButton
            {
                Text = "打开纪要",
                Variant = PillButtonVariant.Secondary,
                Size = Sz(90, 34),
                Font = BrandTheme.Typography.Control()
            };
            var path = entry.SummaryPath;
            mdBtn.Click += (_, _) =>
            {
                try { Process.Start(new ProcessStartInfo(path) { UseShellExecute = true }); }
                catch (Exception) { }
            };
            btns.Controls.Add(mdBtn);
        }

        row.Controls.Add(info, 0, 0);
        row.Controls.Add(btns, 1, 0);
        card.Controls.Add(row);
        return card;
    }

    private void ResizeFlowChildren()
    {
        var overviewWidth = Math.Max(Px(360), _overviewRecentList.ClientSize.Width - Px(4));
        foreach (Control c in _overviewRecentList.Controls) c.Width = overviewWidth;
        var meetingsWidth = Math.Max(Px(360), _allMeetingsList.ClientSize.Width - SystemInformation.VerticalScrollBarWidth - Px(6));
        foreach (Control c in _allMeetingsList.Controls) c.Width = meetingsWidth;
    }

    public void ShowAndActivate()
    {
        RefreshStatus();
        RefreshRecentMeetings(force: true);
        if (!Visible) Show();
        if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
        TopMost = true;
        BringToFront();
        Activate();
        TopMost = false;
    }

    public void ForceClose()
    {
        _allowClose = true;
        Close();
    }

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        if (!_allowClose && e.CloseReason == CloseReason.UserClosing)
        {
            e.Cancel = true;
            Hide();
            return;
        }
        base.OnFormClosing(e);
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            _brandBitmap.Dispose();
            Icon?.Dispose();
        }
        base.Dispose(disposing);
    }

    private sealed class NavItemButton : Control
    {
        private bool _hovered;
        private bool _selected;

        public NavItemButton()
        {
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer |
                     ControlStyles.UserPaint | ControlStyles.ResizeRedraw | ControlStyles.StandardClick, true);
            Cursor = Cursors.Hand;
            TabStop = true;
        }

        [DesignerSerializationVisibility(DesignerSerializationVisibility.Hidden)]
        public bool Selected
        {
            get => _selected;
            set { _selected = value; Invalidate(); }
        }

        [DesignerSerializationVisibility(DesignerSerializationVisibility.Hidden)]
        public string Glyph { get; set; } = "";

        protected override void OnMouseEnter(EventArgs e) { _hovered = true; Invalidate(); base.OnMouseEnter(e); }
        protected override void OnMouseLeave(EventArgs e) { _hovered = false; Invalidate(); base.OnMouseLeave(e); }
        protected override void OnKeyDown(KeyEventArgs e)
        {
            if (e.KeyCode is Keys.Space or Keys.Enter) { OnClick(EventArgs.Empty); e.Handled = true; }
            base.OnKeyDown(e);
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;
            g.Clear(Parent?.BackColor ?? BrandTheme.Sidebar);

            var scale = DeviceDpi / 96f;
            var rect = new RectangleF(1f, 1f, Width - 2f, Height - 2f);
            if (_selected || _hovered)
            {
                using var path = BrandTheme.RoundedRect(rect, 9f * scale);
                using var fill = new SolidBrush(_selected ? BrandTheme.BrandBlueSoft : Color.FromArgb(0xE9, 0xE5, 0xF5));
                g.FillPath(fill, path);
            }
            if (_selected)
            {
                var barH = Height * 0.48f;
                var barRect = new RectangleF(4f * scale, (Height - barH) / 2f, 3.5f * scale, barH);
                using var barPath = BrandTheme.RoundedRect(barRect, 1.8f * scale);
                using var barFill = new SolidBrush(BrandTheme.BrandBlue);
                g.FillPath(barFill, barPath);
            }

            var fg = _selected ? BrandTheme.BrandBlue : BrandTheme.TextPrimary;
            var textLeft = (int)(16 * scale);
            if (!string.IsNullOrEmpty(Glyph))
            {
                var glyphRect = new Rectangle((int)(12 * scale), 0, (int)(22 * scale), Height);
                using var gf = BrandTheme.UiFont(10f, FontStyle.Regular);
                TextRenderer.DrawText(g, Glyph, gf, glyphRect, _selected ? BrandTheme.BrandBlue : BrandTheme.TextMuted,
                    TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPrefix);
                textLeft = (int)(36 * scale);
            }

            var textRect = new Rectangle(textLeft, 0, Width - textLeft - (int)(8 * scale), Height);
            using var font = BrandTheme.UiFont(9.5f, _selected ? FontStyle.Bold : FontStyle.Regular);
            TextRenderer.DrawText(g, Text, font, textRect, fg,
                TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);
        }
    }
}
