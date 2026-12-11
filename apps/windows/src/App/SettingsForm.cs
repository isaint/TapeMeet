using AIMeetings.Audio;
using AIMeetings.Detection;

namespace AIMeetings.App;

/// <summary>
/// Modern Fluent settings window with left-rail navigation and clean white card pages.
/// Explicitly DPI-scaled from 96-DPI logical coordinates via DeviceDpi.
/// </summary>
public sealed class SettingsForm : Form
{
    private readonly AppPaths _paths;
    private readonly AppSettings _settings;
    private readonly QueueControlClient _queue;
    private readonly float _s;
    private int Px(int logical) => BrandTheme.S(_s, logical);
    private Size Sz(int w, int h) => BrandTheme.Sz(_s, w, h);
    private Point Pt(int x, int y) => BrandTheme.Pt(_s, x, y);
    private Padding Pad(int l, int t, int r, int b) => BrandTheme.Pad(_s, l, t, r, b);

    private readonly ListBox _nav = new();
    private readonly Panel _pageHost = new() { Dock = DockStyle.Fill, BackColor = BrandTheme.Canvas };
    private readonly List<Panel> _pages = [];

    public SettingsForm(AppPaths paths, AppSettings settings, QueueControlClient queue, SettingsSection initial = SettingsSection.General)
    {
        _paths = paths;
        _settings = settings;
        _queue = queue;

        AutoScaleMode = AutoScaleMode.None;
        _s = BrandTheme.ScaleFactor(this);

        Font = BrandTheme.Typography.Body();
        Text = $"{Brand.ProductName} 设置";
        ClientSize = Sz(1020, 720);
        MinimumSize = Sz(880, 620);
        StartPosition = FormStartPosition.CenterScreen;
        BackColor = BrandTheme.Canvas;
        Icon = BrandLogo.CreateIcon(64);
        _pageHost.Padding = Pad(26, 22, 26, 16);
        HandleCreated += (_, _) => BrandTheme.ApplyWindowChrome(this, BrandTheme.Canvas);

        Build(initial);
    }

    private void Build(SettingsSection initial)
    {
        var root = new TableLayoutPanel
        {
            Dock = DockStyle.Fill,
            ColumnCount = 2,
            RowCount = 2,
            BackColor = BrandTheme.Canvas,
            Margin = Padding.Empty
        };
        root.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, Px(214)));
        root.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        root.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        root.RowStyles.Add(new RowStyle(SizeType.Absolute, Px(64)));

        var rail = new Panel { Dock = DockStyle.Fill, BackColor = BrandTheme.Sidebar, Padding = Pad(12, 16, 12, 12) };
        rail.Paint += (_, e) =>
        {
            using var pen = new Pen(BrandTheme.Border, Math.Max(1, Px(1)));
            e.Graphics.DrawLine(pen, rail.Width - 1, 0, rail.Width - 1, rail.Height);
        };

        var items = new (SettingsSection Section, string Label, Func<Panel> Factory)[]
        {
            (SettingsSection.General, "常规", GeneralPage),
            (SettingsSection.Connection, "连接（Azure / 网关）", ConnectionSettingsPage),
            (SettingsSection.Providers, "服务详情（高级）", ProvidersPage),
            (SettingsSection.LiveBoard, "会中画板与看屏幕", LiveBoardPage),
            (SettingsSection.Apps, "监控会议软件", AppsPage),
            (SettingsSection.Audio, "音频设备", AudioPage),
            (SettingsSection.Storage, "文件存储", StoragePage),
            (SettingsSection.Engine, "转写引擎", EnginePage),
            (SettingsSection.Captions, "实时字幕", CaptionsPage),
            (SettingsSection.Advanced, "高级与诊断", AdvancedPage),
        };

        _nav.Dock = DockStyle.Fill;
        _nav.BorderStyle = BorderStyle.None;
        _nav.BackColor = BrandTheme.Sidebar;
        _nav.ForeColor = BrandTheme.TextPrimary;
        _nav.Font = BrandTheme.Typography.Control();
        _nav.DrawMode = DrawMode.OwnerDrawFixed;
        _nav.ItemHeight = Px(42);
        _nav.DrawItem += OnDrawNavItem;

        foreach (var (_, label, factory) in items)
        {
            _nav.Items.Add(label);
            var page = factory();
            page.Dock = DockStyle.Fill;
            page.Visible = false;
            _pages.Add(page);
            _pageHost.Controls.Add(page);
        }

        void ShowPage(int idx)
        {
            if (idx < 0 || idx >= _pages.Count) return;
            for (var i = 0; i < _pages.Count; i++)
            {
                var active = i == idx;
                _pages[i].Visible = active;
                if (active) _pages[i].BringToFront();
            }
        }

        _nav.SelectedIndexChanged += (_, _) => ShowPage(_nav.SelectedIndex);

        rail.Controls.Add(_nav);
        root.Controls.Add(rail, 0, 0);
        root.Controls.Add(_pageHost, 1, 0);

        // Bottom save bar spanning both columns
        var bottomBar = new Panel { Dock = DockStyle.Fill, BackColor = BrandTheme.Surface, Padding = Pad(20, 11, 20, 11) };
        bottomBar.Paint += (_, e) =>
        {
            using var pen = new Pen(BrandTheme.Border, Math.Max(1, Px(1)));
            e.Graphics.DrawLine(pen, 0, 0, bottomBar.Width, 0);
        };
        var footerNote = new Label
        {
            Text = "「连接」与「服务详情」页内的操作即时生效；其余偏好点击右侧保存。",
            Font = BrandTheme.Typography.Caption(),
            ForeColor = BrandTheme.TextMuted,
            Dock = DockStyle.Fill,
            TextAlign = ContentAlignment.MiddleLeft,
            BackColor = BrandTheme.Surface
        };
        var buttons = new FlowLayoutPanel { Dock = DockStyle.Right, Width = Px(220), FlowDirection = FlowDirection.RightToLeft, WrapContents = false, BackColor = BrandTheme.Surface };
        var save = new PillButton { Text = "保存并关闭", Variant = PillButtonVariant.Primary, Size = Sz(118, 38), Font = BrandTheme.Typography.Control(bold: true), Margin = Pad(8, 0, 0, 0) };
        save.Click += (_, _) =>
        {
            try
            {
                StartupLogin.SetEnabled(_settings.StartAtLogin, Application.ExecutablePath);
                _settings.Save(_paths);
                Close();
            }
            catch (Exception ex) { MessageBox.Show(this, ex.Message, "保存失败", MessageBoxButtons.OK, MessageBoxIcon.Warning); }
        };
        var cancel = new PillButton { Text = "关闭", Variant = PillButtonVariant.Secondary, Size = Sz(80, 38), Font = BrandTheme.Typography.Control() };
        cancel.Click += (_, _) => Close();
        buttons.Controls.AddRange([save, cancel]);
        bottomBar.Controls.Add(footerNote);
        bottomBar.Controls.Add(buttons);
        root.Controls.Add(bottomBar, 0, 1);
        root.SetColumnSpan(bottomBar, 2);

        Controls.Add(root);

        var startIdx = Array.FindIndex(items, x => x.Section == initial);
        var chosen = startIdx >= 0 ? startIdx : 0;
        _nav.SelectedIndex = chosen;
        ShowPage(chosen);
    }

    private void OnDrawNavItem(object? sender, DrawItemEventArgs e)
    {
        if (e.Index < 0) return;
        var g = e.Graphics;
        g.SmoothingMode = System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
        using var bgClear = new SolidBrush(BrandTheme.Sidebar);
        g.FillRectangle(bgClear, e.Bounds);

        var selected = (e.State & DrawItemState.Selected) != 0;
        if (selected)
        {
            var r = new RectangleF(e.Bounds.X + Px(2), e.Bounds.Y + Px(2), e.Bounds.Width - Px(4), e.Bounds.Height - Px(4));
            using var path = BrandTheme.RoundedRect(r, 7f * _s);
            using var fill = new SolidBrush(BrandTheme.BrandBlueSoft);
            g.FillPath(fill, path);

            var barH = e.Bounds.Height * 0.46f;
            var barRect = new RectangleF(e.Bounds.X + Px(5), e.Bounds.Y + (e.Bounds.Height - barH) / 2f, 3f * _s, barH);
            using var bp = BrandTheme.RoundedRect(barRect, 1.5f * _s);
            using var bf = new SolidBrush(BrandTheme.BrandBlue);
            g.FillPath(bf, bp);
        }

        var text = _nav.Items[e.Index]?.ToString() ?? "";
        var textRect = new Rectangle(e.Bounds.X + Px(16), e.Bounds.Y, e.Bounds.Width - Px(20), e.Bounds.Height);
        using var f = BrandTheme.Typography.Control(bold: selected);
        TextRenderer.DrawText(g, text, f, textRect, selected ? BrandTheme.BrandBlue : BrandTheme.TextPrimary,
            TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);
    }

    private Panel PageShell(string title, string subtitle, out RoundedCardPanel card)
    {
        var page = new Panel { BackColor = BrandTheme.Canvas, AutoScroll = true };
        var header = new Panel { Dock = DockStyle.Top, Height = Px(68), BackColor = BrandTheme.Canvas };
        header.Controls.Add(new Label
        {
            Text = title,
            Font = BrandTheme.Typography.PageTitle(),
            ForeColor = BrandTheme.TextPrimary,
            AutoSize = true,
            Location = Pt(0, 0),
            BackColor = BrandTheme.Canvas
        });
        header.Controls.Add(new Label
        {
            Text = subtitle,
            Font = BrandTheme.Typography.Caption(),
            ForeColor = BrandTheme.TextSecondary,
            AutoSize = true,
            Location = Pt(0, 38),
            BackColor = BrandTheme.Canvas
        });

        card = new RoundedCardPanel
        {
            Dock = DockStyle.Fill,
            Padding = Pad(24, 22, 24, 22)
        };
        page.Controls.Add(card);
        page.Controls.Add(header);
        return page;
    }

    private Panel GeneralPage()
    {
        var page = PageShell("常规", "控制自动录音、开机自启与桌面提示。", out var card);
        var stack = new FlowLayoutPanel { Dock = DockStyle.Fill, FlowDirection = FlowDirection.TopDown, WrapContents = false, BackColor = BrandTheme.Surface };
        AddCheck(stack, "检测到会议时自动开始录音", _settings.AutoRecord, v => _settings.AutoRecord = v);
        AddCheck(stack, "登录 Windows 时自动启动（最小化到托盘）", _settings.StartAtLogin, v => _settings.StartAtLogin = v);
        AddCheck(stack, "显示桌面状态通知", _settings.ShowNotifications, v => _settings.ShowNotifications = v);
        card.Controls.Add(stack);
        return page;
    }

    private Panel ConnectionSettingsPage()
    {
        var page = PageShell("连接", "Azure CLI 免 Key 自动发现资源与模型，或使用 OpenAI 兼容 API 网关。与 Mac 版同一套连接方式。", out var card);
        card.Controls.Add(new ConnectionPage(_queue, _s) { Dock = DockStyle.Fill, BackColor = BrandTheme.Surface });
        return page;
    }

    private Panel ProvidersPage()
    {
        var page = PageShell("服务详情（高级）", "逐个查看与修改转写 / AI 服务的地址、模型与认证；Key 仅保存在 Windows 凭据管理器。", out var card);
        var inner = new ProvidersTabPage(_queue, _s) { Dock = DockStyle.Fill, BackColor = BrandTheme.Surface };
        card.Controls.Add(inner);
        return page;
    }

    private Panel LiveBoardPage()
    {
        var page = PageShell("会中画板与看屏幕", "开启后会在会议进行中定时增量更新画板，并可智能抓取共享屏幕内容。", out var card);
        var live = new ModernToggle { Text = "开启会中画板（录音时定时增量更新会议画板）", Location = Pt(24, 20), Size = Sz(560, 30), Font = BrandTheme.Typography.Body(bold: true), Checked = _settings.LiveBoardEnabled };
        var liveNote = new Label
        {
            Location = Pt(76, 54), Size = Sz(580, 40), ForeColor = BrandTheme.TextSecondary, BackColor = BrandTheme.Surface, Font = BrandTheme.Typography.Caption(),
            Text = "每隔 N 分钟把最近录音发往转写服务并增量更新画板（额外约 1 倍转写费用，每小时约 15 次文字模型调用）。"
        };
        var intervalLbl = new Label { Text = "更新间隔（分钟）", Location = Pt(76, 102), AutoSize = true, Font = BrandTheme.Typography.Control(), BackColor = BrandTheme.Surface };
        var interval = new NumericUpDown
        {
            Location = Pt(218, 99), Width = Px(92), Minimum = 1, Maximum = 30, DecimalPlaces = 0,
            Value = (decimal)Math.Clamp(Math.Round(_settings.LiveBoardIntervalMinutes), 1, 30)
        };
        interval.ValueChanged += (_, _) => _settings.LiveBoardIntervalMinutes = (double)interval.Value;

        var screen = new ModernToggle { Text = "开启看屏幕（仅截取会议窗口，内存处理不落盘，支持 Teams/Zoom 共享屏）", Location = Pt(24, 152), Size = Sz(620, 30), Font = BrandTheme.Typography.Body(bold: true), Checked = _settings.ScreenWatchEnabled };
        var screenNote = new Label
        {
            Location = Pt(76, 186), Size = Sz(580, 40), ForeColor = BrandTheme.TextSecondary, BackColor = BrandTheme.Surface, Font = BrandTheme.Typography.Caption(),
            Text = "开启「看屏幕」会自动联动开启「会中画板」。画面不变自动跳过，需所选 AI 文本模型支持识图。"
        };
        var screenIntervalLbl = new Label { Text = "截屏间隔（秒）", Location = Pt(76, 234), AutoSize = true, Font = BrandTheme.Typography.Control(), BackColor = BrandTheme.Surface };
        var screenInterval = new NumericUpDown
        {
            Location = Pt(218, 231), Width = Px(92), Minimum = 15, Maximum = 600, Increment = 15,
            Value = Math.Clamp(_settings.ScreenWatchIntervalSeconds, 15, 600)
        };
        screenInterval.ValueChanged += (_, _) => _settings.ScreenWatchIntervalSeconds = (int)screenInterval.Value;

        void Sync()
        {
            screenInterval.Enabled = live.Checked && screen.Checked;
            interval.Enabled = live.Checked;
        }
        live.CheckedChanged += (_, _) =>
        {
            _settings.LiveBoardEnabled = live.Checked;
            if (!live.Checked && screen.Checked) screen.Checked = false;
            Sync();
        };
        screen.CheckedChanged += (_, _) =>
        {
            _settings.ScreenWatchEnabled = screen.Checked;
            if (screen.Checked && !live.Checked) live.Checked = true;
            Sync();
        };
        Sync();

        var foot = new Label
        {
            Location = Pt(24, 286), Size = Sz(620, 36), ForeColor = BrandTheme.TextMuted, BackColor = BrandTheme.Surface, Font = BrandTheme.Typography.Caption(),
            Text = "保存后转写引擎会按新设置自动重启；开关在下一次录音开始时生效。"
        };
        card.Controls.AddRange([live, liveNote, intervalLbl, interval, screen, screenNote, screenIntervalLbl, screenInterval, foot]);
        return page;
    }

    private Panel AppsPage()
    {
        var page = PageShell("监控会议软件", "勾选需要自动检测并开始录音的会议应用。", out var card);
        var list = new CheckedListBox { Dock = DockStyle.Fill, CheckOnClick = true, BorderStyle = BorderStyle.None, BackColor = BrandTheme.Surface, Font = BrandTheme.Typography.Body() };
        var watched = _settings.WatchedApps.ToHashSet(StringComparer.OrdinalIgnoreCase);
        foreach (var pattern in MeetingPatterns.All) list.Items.Add(pattern.AppName + (pattern.OptIn ? " (可选)" : ""), watched.Contains(pattern.AppName));
        list.ItemCheck += (_, _) => BeginInvoke(() => _settings.WatchedApps = [.. list.CheckedItems.Cast<string>().Select(s => s.Replace(" (可选)", "", StringComparison.Ordinal))]);
        card.Controls.Add(list);
        return page;
    }

    private Panel AudioPage()
    {
        var page = PageShell("音频设备", "选择录制的系统扬声器与麦克风设备。", out var card);
        var render = new ModernComboBox { Location = Pt(24, 52), Width = Px(580), Font = BrandTheme.Typography.Body() };
        var capture = new ModernComboBox { Location = Pt(24, 134), Width = Px(580), Font = BrandTheme.Typography.Body() };
        try
        {
            var e = new AudioDeviceEnumerator();
            FillDevices(render, e.ListRenderEndpoints(), _settings.PreferredRenderDeviceId);
            FillDevices(capture, e.ListCaptureEndpoints(), _settings.PreferredCaptureDeviceId);
        }
        catch (Exception ex) { card.Controls.Add(new Label { Text = "音频设备枚举失败：" + ex.Message, Location = Pt(24, 194), AutoSize = true, BackColor = BrandTheme.Surface }); }
        render.SelectedIndexChanged += (_, _) => _settings.PreferredRenderDeviceId = (render.SelectedItem as DeviceItem)?.Id;
        capture.SelectedIndexChanged += (_, _) => _settings.PreferredCaptureDeviceId = (capture.SelectedItem as DeviceItem)?.Id;
        card.Controls.AddRange([
            new Label { Text = "系统声音输出设备（录制对方声音）", Location = Pt(24, 22), AutoSize = true, Font = BrandTheme.Typography.Body(bold: true), BackColor = BrandTheme.Surface }, render,
            new Label { Text = "麦克风输入设备（录制自己声音）", Location = Pt(24, 104), AutoSize = true, Font = BrandTheme.Typography.Body(bold: true), BackColor = BrandTheme.Surface }, capture,
            new Label { Text = "FFmpeg（LGPL）已内置随安装包分发，无需单独安装。", Location = Pt(24, 192), AutoSize = true, ForeColor = BrandTheme.TextMuted, Font = BrandTheme.Typography.Caption(), BackColor = BrandTheme.Surface }
        ]);
        return page;
    }

    private Panel StoragePage()
    {
        var page = PageShell("文件存储", "设置会议录音与本地总结 / 画板的保存目录。", out var card);
        var dir = new ModernTextBox { Location = Pt(24, 52), Size = Sz(504, 34), Text = _settings.RecordingsDirectory, Font = BrandTheme.Typography.Body() };
        dir.TextChanged += (_, _) => _settings.RecordingsDirectory = dir.Text;
        var browse = new PillButton { Text = "浏览…", Variant = PillButtonVariant.Secondary, Location = Pt(538, 52), Size = Sz(84, 34), Font = BrandTheme.Typography.Control() };
        browse.Click += (_, _) => { using var d = new FolderBrowserDialog(); if (d.ShowDialog() == DialogResult.OK) dir.Text = d.SelectedPath; };

        var vault = new ModernTextBox { Location = Pt(24, 134), Size = Sz(504, 34), Text = _settings.VaultRoot, Font = BrandTheme.Typography.Body() };
        vault.TextChanged += (_, _) => _settings.VaultRoot = vault.Text;
        var browseVault = new PillButton { Text = "浏览…", Variant = PillButtonVariant.Secondary, Location = Pt(538, 134), Size = Sz(84, 34), Font = BrandTheme.Typography.Control() };
        browseVault.Click += (_, _) => { using var dialog = new FolderBrowserDialog(); if (dialog.ShowDialog() == DialogResult.OK) vault.Text = dialog.SelectedPath; };

        var min = new NumericUpDown { Location = Pt(24, 218), Width = Px(118), Minimum = 0, Maximum = 3600, DecimalPlaces = 1, Value = (decimal)_settings.MinimumRecordingSeconds };
        min.ValueChanged += (_, _) => _settings.MinimumRecordingSeconds = (double)min.Value;

        card.Controls.AddRange([
            new Label { Text = "录音保存目录", Location = Pt(24, 22), AutoSize = true, Font = BrandTheme.Typography.Body(bold: true), BackColor = BrandTheme.Surface }, dir, browse,
            new Label { Text = "总结与画板输出目录（留空则默认 文档\\TapeMeet）", Location = Pt(24, 104), AutoSize = true, Font = BrandTheme.Typography.Body(bold: true), BackColor = BrandTheme.Surface }, vault, browseVault,
            new Label { Text = "最短有效录音时长（秒，低于此值自动丢弃）", Location = Pt(24, 188), AutoSize = true, Font = BrandTheme.Typography.Body(bold: true), BackColor = BrandTheme.Surface }, min
        ]);
        return page;
    }

    private Panel EnginePage()
    {
        var page = PageShell("转写引擎", "本地内嵌 Python 转写队列运行状态。", out var card);
        var endpoint = new Label { Location = Pt(24, 24), AutoSize = true, Font = BrandTheme.Typography.Body(), BackColor = BrandTheme.Surface, Text = $"本地控制接口：http://127.0.0.1:{_settings.QueueControlPort}" };
        var token = new Label { Location = Pt(24, 58), AutoSize = true, Font = BrandTheme.Typography.Body(), BackColor = BrandTheme.Surface, Text = File.Exists(_paths.QueueTokenPath) ? "访问令牌：已生成" : "访问令牌：首次启动时生成" };
        var state = new Label { Location = Pt(24, 92), AutoSize = true, Font = BrandTheme.Typography.Body(bold: true), ForeColor = BrandTheme.BrandBlue, BackColor = BrandTheme.Surface, Text = "引擎状态：" + _queue.Current.State };
        _queue.StatusChanged += (_, s) =>
        {
            if (!IsDisposed && IsHandleCreated) BeginInvoke(() => state.Text = "引擎状态：" + s.State + (string.IsNullOrWhiteSpace(s.Message) ? "" : " — " + s.Message));
        };
        var open = new PillButton { Text = "打开 Web 管理面板", Variant = PillButtonVariant.Primary, Location = Pt(24, 140), Size = Sz(184, 38), Font = BrandTheme.Typography.Control(bold: true) };
        open.Click += (_, _) => _queue.OpenControlPanel();
        card.Controls.AddRange([endpoint, token, state, open]);
        return page;
    }

    private Panel CaptionsPage()
    {
        var page = PageShell("实时字幕（Azure Speech 直连）", "使用 Azure CLI 连接 Speech 资源即可开启实时双语字幕；网关模式暂不支持。", out var card);
        var enabled = new ModernToggle { Text = "录音时显示悬浮实时字幕", Location = Pt(24, 22), Size = Sz(440, 30), Font = BrandTheme.Typography.Body(bold: true), Checked = _settings.LiveCaptions };
        enabled.CheckedChanged += (_, _) => _settings.LiveCaptions = enabled.Checked;
        var mic = new ModernToggle { Text = "识别麦克风", Location = Pt(24, 68), Size = Sz(180, 28), Font = BrandTheme.Typography.Control(), Checked = _settings.CaptionMicrophoneChannel };
        mic.CheckedChanged += (_, _) => _settings.CaptionMicrophoneChannel = mic.Checked;
        var app = new ModernToggle { Text = "识别系统会议声音", Location = Pt(224, 68), Size = Sz(220, 28), Font = BrandTheme.Typography.Control(), Checked = _settings.CaptionMeetingAudioChannel };
        app.CheckedChanged += (_, _) => _settings.CaptionMeetingAudioChannel = app.Checked;
        var locale = new ModernTextBox { Location = Pt(24, 142), Size = Sz(220, 34), Text = _settings.CaptionLocale ?? "", PlaceholderText = "如 zh-CN（留空跟随引擎）", Font = BrandTheme.Typography.Body() };
        locale.TextChanged += (_, _) => _settings.CaptionLocale = string.IsNullOrWhiteSpace(locale.Text) ? null : locale.Text.Trim();
        var lines = new NumericUpDown { Location = Pt(268, 144), Width = Px(90), Minimum = 1, Maximum = 8, Value = _settings.CaptionHistoryLines };
        lines.ValueChanged += (_, _) => _settings.CaptionHistoryLines = (int)lines.Value;
        var opacity = new NumericUpDown { Location = Pt(382, 144), Width = Px(90), Minimum = 30, Maximum = 100, Increment = 5, Value = _settings.CaptionOpacityPercent };
        opacity.ValueChanged += (_, _) => _settings.CaptionOpacityPercent = (int)opacity.Value;
        var previewStatus = new Label { Location = Pt(24, 248), Size = Sz(620, 44), ForeColor = BrandTheme.TextSecondary, BackColor = BrandTheme.Surface, Font = BrandTheme.Typography.Caption(), Text = "" };
        var testCaptionBtn = new PillButton { Text = "实测字幕连接并预览浮层", Variant = PillButtonVariant.Secondary, Location = Pt(24, 198), Size = Sz(210, 36), Font = BrandTheme.Typography.Control(bold: true) };
        testCaptionBtn.Click += async (_, _) =>
        {
            testCaptionBtn.Enabled = false;
            previewStatus.ForeColor = BrandTheme.TextSecondary;
            previewStatus.Text = "正在向转写引擎申请 Azure Speech 实时令牌…";
            try
            {
                var rt = await _queue.IssueRealtimeTokenAsync().ConfigureAwait(true);
                var chosenLocale = rt.Locale(_settings.CaptionLocale);
                previewStatus.ForeColor = BrandTheme.SuccessText;
                previewStatus.Text = $"实时字幕就绪 ✓（区域：{rt.Region}，语言：{chosenLocale}，已展示 4 秒预览浮层）";
                var preview = new CaptionsOverlayForm(_settings.CaptionOpacityPercent);
                preview.Show([
                    "我：TapeMeet 实时字幕通道连接成功，支持悬浮拖动不抢焦点。",
                    $"说话人1：Azure Speech Universal v2 已就绪（{rt.Region} · {chosenLocale}）。"
                ]);
                await Task.Delay(4000).ConfigureAwait(true);
                if (!preview.IsDisposed) preview.Close();
                preview.Dispose();
            }
            catch (Exception ex)
            {
                previewStatus.ForeColor = BrandTheme.Danger;
                previewStatus.Text = "实时字幕暂不可用：" + ex.Message;
            }
            finally
            {
                if (!IsDisposed) testCaptionBtn.Enabled = true;
            }
        };
        card.Controls.AddRange([
            enabled, mic, app,
            new Label { Text = "识别语言", Location = Pt(24, 114), AutoSize = true, Font = BrandTheme.Typography.Body(bold: true), BackColor = BrandTheme.Surface }, locale,
            new Label { Text = "保留行数", Location = Pt(268, 114), AutoSize = true, Font = BrandTheme.Typography.Body(bold: true), BackColor = BrandTheme.Surface }, lines,
            new Label { Text = "透明度 %", Location = Pt(382, 114), AutoSize = true, Font = BrandTheme.Typography.Body(bold: true), BackColor = BrandTheme.Surface }, opacity,
            testCaptionBtn, previewStatus
        ]);
        return page;
    }

    private Panel AdvancedPage()
    {
        var page = PageShell("高级与诊断", "查看本地运行日志或执行异常录音恢复。", out var card);
        var verbose = new ModernToggle { Text = "启用详细诊断日志", Location = Pt(24, 22), Size = Sz(360, 30), Font = BrandTheme.Typography.Body(bold: true), Checked = _settings.VerboseDiagnostics };
        verbose.CheckedChanged += (_, _) => _settings.VerboseDiagnostics = verbose.Checked;
        var logs = new PillButton { Text = "打开日志文件夹", Variant = PillButtonVariant.Secondary, Location = Pt(24, 74), Size = Sz(172, 38), Font = BrandTheme.Typography.Control() };
        logs.Click += (_, _) => System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(_paths.LogsDirectory) { UseShellExecute = true });
        var recover = new PillButton { Text = "立即执行崩溃恢复", Variant = PillButtonVariant.Secondary, Location = Pt(210, 74), Size = Sz(180, 38), Font = BrandTheme.Typography.Control() };
        recover.Click += async (_, _) =>
        {
            try
            {
                var count = (await new CrashRecovery(new FlacArchiver(_settings.FfmpegPath)).RecoverOrphansAsync(_settings.RecordingsDirectory)).Count;
                MessageBox.Show(this, $"已恢复 {count} 条未完成录音。", "崩溃恢复", MessageBoxButtons.OK, MessageBoxIcon.Information);
            }
            catch (Exception ex) { MessageBox.Show(this, ex.Message, "崩溃恢复", MessageBoxButtons.OK, MessageBoxIcon.Warning); }
        };
        card.Controls.AddRange([verbose, logs, recover]);
        return page;
    }

    private void AddCheck(FlowLayoutPanel parent, string text, bool value, Action<bool> set)
    {
        var toggle = new ModernToggle { Text = text, Size = Sz(540, 34), Margin = Pad(0, 0, 0, 14), Font = BrandTheme.Typography.Body(), Checked = value };
        toggle.CheckedChanged += (_, _) => set(toggle.Checked);
        parent.Controls.Add(toggle);
    }

    private static void FillDevices(ComboBox box, IReadOnlyList<AudioDeviceInfo> devices, string? selected)
    {
        foreach (var d in devices) box.Items.Add(new DeviceItem(d.Id, d.Name + (d.IsDefault ? " (默认)" : "")));
        if (box.Items.Count > 0) box.SelectedIndex = Math.Max(0, box.Items.Cast<DeviceItem>().ToList().FindIndex(i => i.Id == selected));
    }

    private sealed record DeviceItem(string Id, string Name)
    {
        public override string ToString() => Name;
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing) Icon?.Dispose();
        base.Dispose(disposing);
    }
}
