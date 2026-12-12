using System.Text.Json;

namespace AIMeetings.App;

public static class LatestCompanionLookup
{
    public static string ResolveOutputFolder(string? vaultRoot, string queueConfigPath, Func<string>? defaultFolder = null)
    {
        if (!string.IsNullOrWhiteSpace(vaultRoot)) return vaultRoot;
        try
        {
            if (File.Exists(queueConfigPath))
            {
                using var parsed = JsonDocument.Parse(File.ReadAllText(queueConfigPath));
                if (parsed.RootElement.ValueKind == JsonValueKind.Object && parsed.RootElement.TryGetProperty("vault_root", out var folder) &&
                    folder.ValueKind == JsonValueKind.String && !string.IsNullOrWhiteSpace(folder.GetString())) return folder.GetString()!;
            }
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException) { }
        return defaultFolder?.Invoke() ?? Brand.DefaultOutputFolder();
    }

    public static string? FindNewest(string folder)
    {
        try
        {
            if (!Directory.Exists(folder)) return null;
            // Summaries may be grouped in subfolders by the runtime; do not follow directory junctions.
            return new DirectoryInfo(folder).EnumerateFiles("*_companion.json", new EnumerationOptions
                { RecurseSubdirectories = true, IgnoreInaccessible = true, AttributesToSkip = FileAttributes.ReparsePoint })
                .OrderByDescending(f => f.LastWriteTimeUtc).ThenBy(f => f.FullName, StringComparer.OrdinalIgnoreCase).FirstOrDefault()?.FullName;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or ArgumentException) { return null; }
    }
}

public sealed class MeetingBoardForm : Form
{
    private readonly string _companionPath;
    private MeetingCompanionDocument _document = new();
    private readonly MeetingBoardRenderer _renderer = new();
    private readonly List<PillButton> _viewButtons = [];
    private readonly List<PictureBox> _canvases = [];
    private readonly List<Panel> _scrollPanels = [];
    private int _selectedIndex;

    public MeetingBoardView CurrentView => (MeetingBoardView)_selectedIndex;

    public MeetingBoardForm(string companionPath)
    {
        _companionPath = companionPath;
        AutoScaleMode = AutoScaleMode.None;
        var s = BrandTheme.ScaleFactor(this);
        Font = BrandTheme.Typography.Body();
        Text = $"{Brand.ProductName} · 会议画板";
        ClientSize = BrandTheme.Sz(s, 1140, 780);
        MinimumSize = BrandTheme.Sz(s, 620, 460);
        StartPosition = FormStartPosition.CenterScreen;
        BackColor = BrandTheme.Canvas;
        Icon = BrandLogo.CreateIcon(64);
        HandleCreated += (_, _) => BrandTheme.ApplyWindowChrome(this, BrandTheme.Surface);

        // Modern top toolbar: segmented view switcher on the left, live indicator + actions on the right.
        var toolbar = new Panel
        {
            Dock = DockStyle.Top,
            Height = BrandTheme.S(s, 58),
            Padding = BrandTheme.Pad(s, 18, 11, 18, 11),
            BackColor = BrandTheme.Surface
        };
        toolbar.Paint += (_, e) =>
        {
            using var pen = new Pen(BrandTheme.Border, Math.Max(1, BrandTheme.S(s, 1)));
            e.Graphics.DrawLine(pen, 0, toolbar.Height - 1, toolbar.Width, toolbar.Height - 1);
        };

        var leftNav = new FlowLayoutPanel
        {
            Dock = DockStyle.Left,
            AutoSize = true,
            FlowDirection = FlowDirection.LeftToRight,
            WrapContents = false,
            BackColor = BrandTheme.Surface
        };
        var contentHost = new Panel { Dock = DockStyle.Fill, BackColor = MeetingBoardRenderer.Surface };

        string[] viewNames = ["画板", "时间线", "脑图"];
        for (var i = 0; i < viewNames.Length; i++)
        {
            var idx = i;
            var name = viewNames[i];
            var btn = new PillButton
            {
                Text = name,
                Variant = idx == 0 ? PillButtonVariant.Primary : PillButtonVariant.Secondary,
                CornerRadius = 9,
                Size = BrandTheme.Sz(s, 84, 34),
                Font = BrandTheme.Typography.Control(bold: idx == 0),
                Margin = BrandTheme.Pad(s, 0, 0, 8, 0),
                AccessibleName = name + "视图"
            };
            btn.Click += (_, _) => SelectView(idx);
            _viewButtons.Add(btn);
            leftNav.Controls.Add(btn);

            var scroll = new Panel
            {
                Dock = DockStyle.Fill,
                AutoScroll = true,
                BackColor = MeetingBoardRenderer.Surface,
                TabStop = true,
                Visible = idx == 0,
                AccessibleName = name + "滚动画布"
            };
            var canvas = new PictureBox
            {
                Location = Point.Empty,
                SizeMode = PictureBoxSizeMode.StretchImage,
                BackColor = MeetingBoardRenderer.Surface,
                AccessibleName = name + "完整画布"
            };
            scroll.Controls.Add(canvas);
            contentHost.Controls.Add(scroll);
            _canvases.Add(canvas);
            _scrollPanels.Add(scroll);
        }

        var rightBtns = new FlowLayoutPanel
        {
            Dock = DockStyle.Right,
            AutoSize = true,
            FlowDirection = FlowDirection.RightToLeft,
            WrapContents = false,
            BackColor = BrandTheme.Surface
        };
        var export = new PillButton
        {
            Text = "导出 PNG…",
            Variant = PillButtonVariant.Primary,
            CornerRadius = 9,
            Size = BrandTheme.Sz(s, 108, 34),
            Font = BrandTheme.Typography.Control(bold: true),
            AccessibleName = "导出 PNG",
            Margin = BrandTheme.Pad(s, 8, 0, 0, 0)
        };
        export.Click += (_, _) => ExportPng();
        var copyMd = new PillButton
        {
            Text = "复制 Markdown",
            Variant = PillButtonVariant.Secondary,
            CornerRadius = 9,
            Size = BrandTheme.Sz(s, 128, 34),
            Font = BrandTheme.Typography.Control(),
            AccessibleName = "复制 Markdown 纪要",
            Margin = BrandTheme.Pad(s, 8, 0, 0, 0)
        };
        copyMd.Click += async (_, _) => await CopyMarkdownAsync(copyMd);
        var exportSub = new PillButton
        {
            Text = "导出字幕…",
            Variant = PillButtonVariant.Secondary,
            CornerRadius = 9,
            Size = BrandTheme.Sz(s, 96, 34),
            Font = BrandTheme.Typography.Control(),
            AccessibleName = "导出 SRT 或 VTT 字幕",
            Margin = BrandTheme.Pad(s, 8, 0, 0, 0)
        };
        exportSub.Click += (_, _) => ExportSubtitles();
        var refresh = new PillButton
        {
            Text = "刷新",
            Variant = PillButtonVariant.Secondary,
            CornerRadius = 9,
            Size = BrandTheme.Sz(s, 76, 34),
            Font = BrandTheme.Typography.Control(),
            AccessibleName = "刷新画板",
            Margin = BrandTheme.Pad(s, 8, 0, 0, 0)
        };
        refresh.Click += (_, _) => RefreshNow();
        rightBtns.Controls.Add(export);
        rightBtns.Controls.Add(copyMd);
        rightBtns.Controls.Add(exportSub);
        rightBtns.Controls.Add(refresh);
        rightBtns.Controls.Add(_liveMarker);

        toolbar.Controls.Add(rightBtns);
        toolbar.Controls.Add(leftNav);
        Controls.Add(contentHost);
        Controls.Add(toolbar);

        Reload();
        _stamp = FileStamp.Read(_companionPath);
        // The runtime rewrites the companion file during a live meeting; a cheap mtime/size poll
        // avoids FileSystemWatcher's duplicate and missed events on synced folders.
        _reloadTimer.Tick += (_, _) => CheckForChanges();
        _reloadTimer.Start();
    }

    public const int ReloadIntervalMilliseconds = 10_000;
    private readonly System.Windows.Forms.Timer _reloadTimer = new() { Interval = ReloadIntervalMilliseconds };
    private readonly Label _liveMarker = new()
    {
        Text = "● 会中自动更新", AutoSize = true, Visible = false, ForeColor = BrandTheme.BrandBlue,
        BackColor = BrandTheme.Surface, Margin = new Padding(8, 8, 12, 0), AccessibleName = "会中，画板会自动更新"
    };
    private (DateTime WriteTimeUtc, long Length)? _stamp;

    public bool IsLive => _document.Live;
    public string BoardTitle => _document.Title;
    public Image? CurrentImage => _canvases[_selectedIndex].Image;

    public void SelectView(MeetingBoardView view) => SelectView((int)view);

    private void SelectView(int index)
    {
        if (index < 0 || index >= _scrollPanels.Count) return;
        _selectedIndex = index;
        for (var i = 0; i < _scrollPanels.Count; i++)
        {
            var active = i == index;
            _scrollPanels[i].Visible = active;
            if (active) _scrollPanels[i].BringToFront();
            _viewButtons[i].Variant = active ? PillButtonVariant.Primary : PillButtonVariant.Secondary;
            var oldFont = _viewButtons[i].Font;
            _viewButtons[i].Font = BrandTheme.Typography.Control(bold: active);
            oldFont?.Dispose();
            _viewButtons[i].Invalidate();
        }
        RenderCurrent();
    }

    public void Reload()
    {
        // Parse first: a partially-written live document never replaces the last readable board.
        var document = MeetingCompanionDocument.Load(_companionPath);
        _document = document;
        _liveMarker.Visible = document.Live;
        Text = document.Live ? $"{Brand.ProductName} · 会议画板（会中）" : $"{Brand.ProductName} · 会议画板";
        var scroll = _scrollPanels[_selectedIndex].AutoScrollPosition;
        foreach (var canvas in _canvases) { var previous = canvas.Image; canvas.Image = null; previous?.Dispose(); }
        RenderCurrent();
        _scrollPanels[_selectedIndex].AutoScrollPosition = new Point(-scroll.X, -scroll.Y);
    }

    /// <summary>Reloads when the file's write time or size changed. Unreadable or half-written files keep the last good board.</summary>
    public bool CheckForChanges()
    {
        var stamp = FileStamp.Read(_companionPath);
        if (stamp is null || stamp == _stamp) return false;
        try
        {
            Reload();
            _stamp = stamp;
            return true;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or FormatException or JsonException)
        {
            return false; // retried on the next tick, once the writer has finished
        }
    }

    private static class FileStamp
    {
        public static (DateTime, long)? Read(string path)
        {
            try
            {
                var info = new FileInfo(path);
                return info.Exists ? (info.LastWriteTimeUtc, info.Length) : null;
            }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or ArgumentException) { return null; }
        }
    }

    private void RenderCurrent()
    {
        var canvas = _canvases[_selectedIndex];
        if (canvas.Image is not null) return;
        var image = _renderer.Render(_document, CurrentView);
        canvas.Image = image;
        // Image is rendered at 2x scale; display at native DPI ratio so 200% displays show crisp 1:1 pixels.
        var factor = Math.Max(0.5f, (DeviceDpi / 96f) / 2f);
        canvas.Size = new Size(Math.Max(1, (int)MathF.Round(image.Width * factor)), Math.Max(1, (int)MathF.Round(image.Height * factor)));
        _scrollPanels[_selectedIndex].AutoScrollMinSize = canvas.Size;
    }

    private void RefreshNow()
    {
        try
        {
            Reload();
            _stamp = FileStamp.Read(_companionPath);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or FormatException or JsonException)
        {
            MessageBox.Show(this, "暂时无法读取会议画板，请稍后再试。", "会议画板", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
    }

    private async Task CopyMarkdownAsync(PillButton button)
    {
        try
        {
            // Prefer the full sibling `<stem>_summary.md` when available, otherwise render from companion JSON.
            var siblingMd = _companionPath.EndsWith("_companion.json", StringComparison.OrdinalIgnoreCase)
                ? _companionPath[..^"_companion.json".Length] + "_summary.md"
                : null;
            var markdown = siblingMd is not null && File.Exists(siblingMd)
                ? File.ReadAllText(siblingMd)
                : _document.ToMarkdown();
            Clipboard.SetText(markdown);
            button.Text = "已复制 ✓";
            button.Invalidate();
            await Task.Delay(1600).ConfigureAwait(true);
            if (!IsDisposed) { button.Text = "复制 Markdown"; button.Invalidate(); }
        }
        catch (Exception)
        {
            MessageBox.Show(this, "无法写入剪贴板，请稍后再试。", "会议画板", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
    }

    private void ExportSubtitles()
    {
        var postTranscript = _companionPath.EndsWith("_companion.json", StringComparison.OrdinalIgnoreCase)
            ? _companionPath[..^"_companion.json".Length] + "_post_transcript.json"
            : null;
        if (postTranscript is null || !File.Exists(postTranscript))
        {
            MessageBox.Show(this, "当前会议尚未生成带时间戳的逐字稿（将在停录转写完成后自动可用）。", "导出字幕", MessageBoxButtons.OK, MessageBoxIcon.Information);
            return;
        }
        var stem = string.IsNullOrWhiteSpace(_document.Stem) ? "meeting" : _document.Stem;
        using var dialog = new SaveFileDialog
        {
            Title = "导出会议字幕",
            Filter = "SubRip 字幕 (*.srt)|*.srt|WebVTT 字幕 (*.vtt)|*.vtt",
            DefaultExt = "srt",
            AddExtension = true,
            FileName = stem + ".srt"
        };
        if (dialog.ShowDialog(this) != DialogResult.OK) return;
        try
        {
            var isVtt = dialog.FilterIndex == 2 || dialog.FileName.EndsWith(".vtt", StringComparison.OrdinalIgnoreCase);
            var content = MeetingCompanionDocument.RenderSubtitlesFromPostTranscript(postTranscript, webVtt: isVtt);
            if (string.IsNullOrWhiteSpace(content))
            {
                MessageBox.Show(this, "逐字稿中没有可导出的有效时间段。", "导出字幕", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }
            File.WriteAllText(dialog.FileName, content, System.Text.Encoding.UTF8);
        }
        catch (Exception)
        {
            MessageBox.Show(this, "无法导出字幕文件，请检查保存位置。", "导出字幕", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
    }

    private void ExportPng()
    {
        var stem = string.IsNullOrWhiteSpace(_document.Stem) ? "会议画板" : _document.Stem;
        var suffix = CurrentView switch { MeetingBoardView.Timeline => "_timeline", MeetingBoardView.Mind => "_mind", _ => "_overview" };
        using var dialog = new SaveFileDialog { Title = "导出会议画板", Filter = "PNG 图像 (*.png)|*.png", DefaultExt = "png", AddExtension = true, FileName = stem + suffix + ".png" };
        if (dialog.ShowDialog(this) != DialogResult.OK) return;
        try { _renderer.SavePng(_document, dialog.FileName, CurrentView); }
        catch (Exception) { MessageBox.Show(this, "无法导出 PNG，请检查保存位置。", "会议画板", MessageBoxButtons.OK, MessageBoxIcon.Warning); }
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            _reloadTimer.Dispose();
            Icon?.Dispose();
            foreach (var canvas in _canvases) { var image = canvas.Image; canvas.Image = null; image?.Dispose(); }
            _renderer.Dispose();
        }
        base.Dispose(disposing);
    }
}
