using AIMeetings.Audio;
using AIMeetings.Detection;

namespace AIMeetings.App;

public sealed class SettingsForm : Form
{
    private readonly AppPaths _paths;
    private readonly AppSettings _settings;
    private readonly QueueControlClient _queue;

    public SettingsForm(AppPaths paths, AppSettings settings, QueueControlClient queue)
    {
        _paths = paths;
        _settings = settings;
        _queue = queue;
        Text = "AIMeetings Settings";
        Width = 760;
        Height = 560;
        StartPosition = FormStartPosition.CenterScreen;
        Build();
    }

    private void Build()
    {
        var tabs = new TabControl { Dock = DockStyle.Fill };
        tabs.TabPages.Add(GeneralTab());
        tabs.TabPages.Add(AppsTab());
        tabs.TabPages.Add(AudioTab());
        tabs.TabPages.Add(StorageTab());
        tabs.TabPages.Add(EngineTab());
        tabs.TabPages.Add(new ProvidersTabPage(_queue));
        tabs.TabPages.Add(CaptionsTab());
        tabs.TabPages.Add(AdvancedTab());
        Controls.Add(tabs);
        var save = new Button { Text = "Save", Dock = DockStyle.Bottom, Height = 36 };
        save.Click += (_, _) => { try { StartupLogin.SetEnabled(_settings.StartAtLogin, Application.ExecutablePath); _settings.Save(_paths); Close(); } catch (Exception ex) { MessageBox.Show(ex.Message, "Save failed"); } };
        Controls.Add(save);
    }

    private TabPage GeneralTab()
    {
        var page = Page("General");
        AddCheck(page, "Auto-record detected meetings", _settings.AutoRecord, v => _settings.AutoRecord = v);
        AddCheck(page, "Start at login", _settings.StartAtLogin, v => _settings.StartAtLogin = v);
        AddCheck(page, "Show notifications", _settings.ShowNotifications, v => _settings.ShowNotifications = v);
        return page;
    }

    private TabPage AppsTab()
    {
        var page = Page("Apps");
        var list = new CheckedListBox { Dock = DockStyle.Fill, CheckOnClick = true };
        var watched = _settings.WatchedApps.ToHashSet(StringComparer.OrdinalIgnoreCase);
        foreach (var pattern in MeetingPatterns.All) list.Items.Add(pattern.AppName + (pattern.OptIn ? " (opt-in)" : ""), watched.Contains(pattern.AppName));
        list.ItemCheck += (_, _) => BeginInvoke(() => _settings.WatchedApps = [.. list.CheckedItems.Cast<string>().Select(s => s.Replace(" (opt-in)", "", StringComparison.Ordinal))]);
        page.Controls.Add(list);
        return page;
    }

    private TabPage AudioTab()
    {
        var page = Page("Audio");
        var render = new ComboBox { Left = 16, Top = 32, Width = 680, DropDownStyle = ComboBoxStyle.DropDownList };
        var capture = new ComboBox { Left = 16, Top = 92, Width = 680, DropDownStyle = ComboBoxStyle.DropDownList };
        try
        {
            var e = new AudioDeviceEnumerator();
            FillDevices(render, e.ListRenderEndpoints(), _settings.PreferredRenderDeviceId);
            FillDevices(capture, e.ListCaptureEndpoints(), _settings.PreferredCaptureDeviceId);
        }
        catch (Exception ex) { page.Controls.Add(new Label { Text = "Device enumeration failed: " + ex.Message, Left = 16, Top = 150, Width = 680 }); }
        render.SelectedIndexChanged += (_, _) => _settings.PreferredRenderDeviceId = (render.SelectedItem as DeviceItem)?.Id;
        capture.SelectedIndexChanged += (_, _) => _settings.PreferredCaptureDeviceId = (capture.SelectedItem as DeviceItem)?.Id;
        page.Controls.AddRange([
            new Label { Text = "Render device", Left = 16, Top = 12 }, render,
            new Label { Text = "Capture device", Left = 16, Top = 72 }, capture,
            new Label
            {
                Text = "ffmpeg is bundled with AIMeetings and managed automatically.",
                Left = 16, Top = 140, Width = 680, ForeColor = SystemColors.GrayText
            }
        ]);
        return page;
    }

    private TabPage StorageTab()
    {
        var page = Page("Storage");
        var dir = new TextBox { Left = 16, Top = 36, Width = 600, Text = _settings.RecordingsDirectory };
        dir.TextChanged += (_, _) => _settings.RecordingsDirectory = dir.Text;
        var browse = new Button { Text = "Browse", Left = 625, Top = 34 };
        browse.Click += (_, _) => { using var d = new FolderBrowserDialog(); if (d.ShowDialog() == DialogResult.OK) dir.Text = d.SelectedPath; };
        var vault = new TextBox { Left = 16, Top = 96, Width = 600, Text = _settings.VaultRoot };
        vault.TextChanged += (_, _) => _settings.VaultRoot = vault.Text;
        var browseVault = new Button { Text = "Browse", Left = 625, Top = 94 };
        browseVault.Click += (_, _) =>
        {
            using var dialog = new FolderBrowserDialog();
            if (dialog.ShowDialog() == DialogResult.OK) vault.Text = dialog.SelectedPath;
        };
        var min = new NumericUpDown { Left = 16, Top = 160, Width = 120, Minimum = 0, Maximum = 3600, DecimalPlaces = 1, Value = (decimal)_settings.MinimumRecordingSeconds };
        min.ValueChanged += (_, _) => _settings.MinimumRecordingSeconds = (double)min.Value;
        page.Controls.AddRange([
            new Label { Text = "Recordings directory", Left = 16, Top = 16 }, dir, browse,
            new Label { Text = "Notes vault", Left = 16, Top = 76 }, vault, browseVault,
            new Label { Text = "Minimum duration seconds", Left = 16, Top = 138 }, min
        ]);
        return page;
    }

    private TabPage EngineTab()
    {
        var page = Page("Transcription Engine");
        var endpoint = new Label
        {
            Left = 16, Top = 36, Width = 680,
            Text = $"Loopback API: http://127.0.0.1:{_settings.QueueControlPort}"
        };
        var token = new Label { Left = 16, Top = 80, Width = 680, Text = File.Exists(_paths.QueueTokenPath) ? "Token file exists" : "Token file pending first start" };
        var state = new Label { Left = 16, Top = 112, Width = 680, Text = "Transcription engine: " + _queue.Current.State };
        _queue.StatusChanged += (_, s) =>
        {
            if (!IsDisposed) BeginInvoke(() => state.Text = "Transcription engine: " + s.State
                + (string.IsNullOrWhiteSpace(s.Message) ? "" : " — " + s.Message));
        };
        var open = new Button { Text = "Open Control Panel", Left = 16, Top = 145, Width = 160 };
        open.Click += (_, _) => _queue.OpenControlPanel();
        page.Controls.AddRange([new Label { Text = "App-managed runtime", Left = 16, Top = 16 }, endpoint, token, state, open]);
        return page;
    }

    private TabPage CaptionsTab()
    {
        var page = Page("Captions");
        var enabled = new CheckBox { Text = "Show live captions while recording", Left = 16, Top = 16, Width = 420, Checked = _settings.LiveCaptions };
        enabled.CheckedChanged += (_, _) => _settings.LiveCaptions = enabled.Checked;
        var notice = new Label
        {
            Left = 16,
            Top = 44,
            Width = 690,
            Height = 34,
            ForeColor = SystemColors.GrayText,
            Text = "Captions stream meeting audio to Azure Speech continuously while recording, using credentials held by the transcription engine. Recordings themselves are still uploaded only once, at the end."
        };
        var mic = new CheckBox { Text = "Caption the microphone", Left = 16, Top = 88, Width = 320, Checked = _settings.CaptionMicrophoneChannel };
        mic.CheckedChanged += (_, _) => _settings.CaptionMicrophoneChannel = mic.Checked;
        var app = new CheckBox { Text = "Caption the meeting audio", Left = 350, Top = 88, Width = 320, Checked = _settings.CaptionMeetingAudioChannel };
        app.CheckedChanged += (_, _) => _settings.CaptionMeetingAudioChannel = app.Checked;
        var locale = new TextBox { Left = 16, Top = 144, Width = 200, Text = _settings.CaptionLocale ?? "" };
        locale.TextChanged += (_, _) => _settings.CaptionLocale = string.IsNullOrWhiteSpace(locale.Text) ? null : locale.Text.Trim();
        var lines = new NumericUpDown { Left = 240, Top = 144, Width = 80, Minimum = 1, Maximum = 8, Value = _settings.CaptionHistoryLines };
        lines.ValueChanged += (_, _) => _settings.CaptionHistoryLines = (int)lines.Value;
        var opacity = new NumericUpDown { Left = 344, Top = 144, Width = 80, Minimum = 30, Maximum = 100, Increment = 5, Value = _settings.CaptionOpacityPercent };
        opacity.ValueChanged += (_, _) => _settings.CaptionOpacityPercent = (int)opacity.Value;
        page.Controls.AddRange([
            enabled, notice, mic, app,
            new Label { Text = "Language (blank follows the transcription engine)", Left = 16, Top = 124, Width = 220 }, locale,
            new Label { Text = "Lines kept", Left = 240, Top = 124, Width = 90 }, lines,
            new Label { Text = "Opacity %", Left = 344, Top = 124, Width = 90 }, opacity
        ]);
        return page;
    }

    private TabPage AdvancedTab()
    {
        var page = Page("Advanced");
        AddCheck(page, "Verbose diagnostics", _settings.VerboseDiagnostics, v => _settings.VerboseDiagnostics = v);
        var logs = new Button { Text = "Open logs folder", Left = 16, Top = 64, Width = 160 };
        logs.Click += (_, _) => System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(_paths.LogsDirectory) { UseShellExecute = true });
        var recover = new Button { Text = "Run crash recovery now", Left = 16, Top = 104, Width = 180 };
        recover.Click += async (_, _) => { try { var count = (await new CrashRecovery(new FlacArchiver(_settings.FfmpegPath)).RecoverOrphansAsync(_settings.RecordingsDirectory)).Count; MessageBox.Show($"Recovered {count} recording(s)."); } catch (Exception ex) { MessageBox.Show(ex.Message); } };
        page.Controls.AddRange([logs, recover]);
        return page;
    }

    private static TabPage Page(string text) => new(text) { Padding = new Padding(12) };
    private static void AddCheck(Control parent, string text, bool value, Action<bool> set)
    {
        var check = new CheckBox { Text = text, Left = 16, Top = 16 + parent.Controls.Count * 36, Width = 360, Checked = value };
        check.CheckedChanged += (_, _) => set(check.Checked);
        parent.Controls.Add(check);
    }

    private static void FillDevices(ComboBox box, IReadOnlyList<AudioDeviceInfo> devices, string? selected)
    {
        foreach (var d in devices) box.Items.Add(new DeviceItem(d.Id, d.Name + (d.IsDefault ? " (default)" : "")));
        if (box.Items.Count > 0) box.SelectedIndex = Math.Max(0, box.Items.Cast<DeviceItem>().ToList().FindIndex(i => i.Id == selected));
    }

    private sealed record DeviceItem(string Id, string Name)
    {
        public override string ToString() => Name;
    }
}
