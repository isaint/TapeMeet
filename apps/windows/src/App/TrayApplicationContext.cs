using AIMeetings.Audio;
using AIMeetings.Captions;
using AIMeetings.Detection;

namespace AIMeetings.App;

public sealed class TrayApplicationContext : ApplicationContext
{
    private readonly AppPaths _paths;
    private readonly AppSettings _settings;
    private readonly FileAppLogger _logger;
    private readonly RecordingCoordinator _coordinator;
    private readonly QueueControlClient _queue;
    private readonly IRuntimeSupervisor _runtime;
    private readonly LiveCaptionsController _captions;
    private readonly NotifyIcon _notify;
    private readonly System.Windows.Forms.Timer _uiTimer = new() { Interval = 1000 };
    private readonly Icon _idleIcon = TrayIcons.Create(Color.SeaGreen);
    private readonly Icon _recordingIcon = TrayIcons.Create(Color.Firebrick);
    private readonly Icon _warningIcon = TrayIcons.Create(Color.OrangeRed);
    private readonly GlobalHotKey _hotKey = new();
    private readonly SynchronizationContext _uiContext;
    private CaptionBoard _board;
    private CaptionsOverlayForm? _overlay;
    private bool _deviceWarning;

    public TrayApplicationContext(
        AppPaths paths, AppSettings settings, FileAppLogger logger, IRuntimeSupervisor runtime)
    {
        _paths = paths;
        _settings = settings;
        _logger = logger;
        _uiContext = SynchronizationContext.Current ?? new WindowsFormsSynchronizationContext();
        _runtime = runtime;
        _queue = new QueueControlClient(paths, settings, logger: logger, runtimeSupervisor: runtime);
        _coordinator = new RecordingCoordinator(paths, settings, new Win32WindowEnumerator(), new MicrophoneUsageDetector(), logger: logger);
        _captions = new LiveCaptionsController(settings, _queue, logger);
        _board = new CaptionBoard(settings.CaptionHistoryLines);
        _notify = new NotifyIcon { Text = "AIMeetings", Visible = true, Icon = _idleIcon, ContextMenuStrip = BuildMenu() };
        WireEvents();
        _ = StartupAsync();
    }

    private ContextMenuStrip BuildMenu()
    {
        var menu = new ContextMenuStrip();
        menu.Opening += (_, _) => RebuildMenu(menu);
        RebuildMenu(menu);
        return menu;
    }

    private void RebuildMenu(ContextMenuStrip menu)
    {
        menu.Items.Clear();
        menu.Items.Add(StatusText()).Enabled = false;
        menu.Items.Add("Start Recording", null, async (_, _) => await UiSafeAsync(() => _coordinator.StartManualAsync())).Enabled = _coordinator.State != RecordingCoordinatorState.Recording;
        menu.Items.Add("Stop Recording", null, async (_, _) => await UiSafeAsync(() => _coordinator.StopManualAsync())).Enabled = _coordinator.State == RecordingCoordinatorState.Recording;
        menu.Items.Add("Open Recordings Folder", null, (_, _) => System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(_settings.RecordingsDirectory) { UseShellExecute = true }));
        menu.Items.Add("Open Transcription Engine Panel", null, (_, _) => _queue.OpenControlPanel());
        menu.Items.Add("Transcription engine: " + _queue.Current.State).Enabled = false;
        var captions = new ToolStripMenuItem("Live Captions", null, (_, _) => ToggleCaptions()) { Checked = _settings.LiveCaptions, CheckOnClick = false };
        menu.Items.Add(captions);
        menu.Items.Add("Settings...", null, (_, _) => new SettingsForm(_paths, _settings, _queue).Show());
        menu.Items.Add("Diagnostics...", null, (_, _) => MessageBox.Show(
            $"App log: {_logger.CurrentLogPath}{Environment.NewLine}" +
            $"Engine stdout: {_paths.RuntimeStdoutLogPath}{Environment.NewLine}" +
            $"Engine stderr: {_paths.RuntimeStderrLogPath}{Environment.NewLine}" +
            $"Transcription engine: {_queue.Current.State}", "Diagnostics"));
        menu.Items.Add("Quit", null, (_, _) => ExitThread());
    }

    private string StatusText()
    {
        var meeting = _coordinator.CurrentMeeting;
        return _coordinator.State switch
        {
            RecordingCoordinatorState.Recording => $"Recording \"{meeting?.Title ?? "Manual"}\" {_coordinator.RecordingElapsed:mm\\:ss}",
            RecordingCoordinatorState.MeetingDetected => "Meeting detected",
            _ => "Idle"
        };
    }

    private void WireEvents()
    {
        _coordinator.StateChanged += (_, _) =>
        {
            OnUi(UpdateIcon);
            if (_coordinator.State != RecordingCoordinatorState.Recording) _ = StopCaptionsAsync();
        };
        _coordinator.SilenceWarningChanged += (_, active) =>
        {
            OnUi(UpdateIcon);
            if (active)
            {
                Balloon("No meeting audio detected", "Check that the microphone is connected, unmuted, and close enough to the room speakers.");
            }
        };
        _coordinator.RecordingStarted += (_, _) => { Balloon("Recording started", "AIMeetings is recording."); _ = StartCaptionsAsync(); };
        _coordinator.FrameCaptured += (_, frame) => _captions.Ingest(frame);
        _coordinator.RecordingCompleted += (_, e) => Balloon("Recording finished", $"Duration: {e.Result.MixDuration:mm\\:ss}");
        _coordinator.RecordingDiscarded += (_, e) => Balloon("Recording discarded", $"Too short: {e.Duration.TotalSeconds:F1}s");
        _coordinator.Failed += (_, e) => Balloon("Capture failed", e.Exception.Message);
        _captions.CaptionReceived += (_, caption) => { _board.Apply(caption); OnUi(RefreshOverlay); };
        // Captions failing must not read as a quiet meeting: recording carries on, but the
        // overlay would otherwise sit empty with nothing saying why.
        _captions.Unavailable += (_, message) => Balloon("Live captions", message);
        _queue.StatusChanged += (_, s) =>
        {
            if (s.State is QueueControlState.Unreachable or QueueControlState.Disabled)
                Balloon("Transcription engine unavailable", s.Message ?? "The built-in transcription engine is not responding.");
        };
        _settings.Changed += async (_, _) =>
        {
            OnUi(ApplyCaptionSettings);
            await UiSafeAsync(ReconfigureRuntimeAsync);
        };
        _uiTimer.Tick += (_, _) => UpdateIcon();
        _uiTimer.Start();
        if (!_hotKey.Register()) _logger.Info("Ctrl+Alt+R hotkey is already in use.");
        _hotKey.Pressed += async (_, _) => await UiSafeAsync(() => _coordinator.ToggleManualAsync());
    }

    private void ToggleCaptions()
    {
        _settings.LiveCaptions = !_settings.LiveCaptions;
        try { _settings.Save(_paths); }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            _logger.Error("Could not save the captions setting.", ex);
        }
        // Only the *next* recording picks up a change made mid-recording: the coordinator
        // decides whether to publish audio frames when the session opens, so switching
        // captions on now would show an overlay nothing ever feeds.
        if (_coordinator.State == RecordingCoordinatorState.Recording)
        {
            if (_settings.LiveCaptions) Balloon("Live captions", "Captions will start with the next recording.");
            else _ = StopCaptionsAsync();
        }
    }

    private async Task ReconfigureRuntimeAsync()
    {
        var context = new RuntimeContext(
            _settings.RecordingsDirectory,
            string.IsNullOrWhiteSpace(_settings.VaultRoot) ? null : _settings.VaultRoot,
            _settings.QueueControlPort);
        var state = await _runtime.ReconfigureAsync(context).ConfigureAwait(false);
        if (state.Kind is RuntimeSupervisorStateKind.Disabled or RuntimeSupervisorStateKind.Failed)
            throw new RuntimeSupervisorException(state.Message ?? "The transcription engine could not restart.");
    }

    private async Task StartCaptionsAsync()
    {
        if (!_settings.LiveCaptions) return;
        _board.Clear();
        OnUi(RefreshOverlay);
        try { await _captions.StartAsync().ConfigureAwait(false); }
        catch (Exception ex)
        {
            _logger.Error("Live captions failed to start.", ex);
            Balloon("Live captions", ex.Message);
        }
    }

    private async Task StopCaptionsAsync()
    {
        if (!_captions.Active) { OnUi(HideOverlay); return; }
        try { await _captions.StopAsync().ConfigureAwait(false); }
        catch (Exception ex) { _logger.Error("Live captions failed to stop.", ex); }
        OnUi(HideOverlay);
    }

    private void RefreshOverlay()
    {
        if (!_settings.LiveCaptions || _coordinator.State != RecordingCoordinatorState.Recording) return;
        _overlay ??= new CaptionsOverlayForm(_settings.CaptionOpacityPercent);
        _overlay.Show(_board.Lines);
    }

    private void HideOverlay()
    {
        _overlay?.Hide();
        _board.Clear();
    }

    private void ApplyCaptionSettings()
    {
        _board = new CaptionBoard(_settings.CaptionHistoryLines);
        _overlay?.SetOpacityPercent(_settings.CaptionOpacityPercent);
    }

    private async Task StartupAsync()
    {
        try
        {
            _logger.Info("AIMeetings starting.");
            try
            {
                var state = await _runtime.EnsureRunningAsync().ConfigureAwait(true);
                if (state.Kind is RuntimeSupervisorStateKind.Disabled or RuntimeSupervisorStateKind.Failed)
                    throw new RuntimeSupervisorException(state.Message ?? "The built-in transcription engine is unavailable.");
            }
            catch (Exception ex) when (ex is RuntimeSupervisorException or IOException or UnauthorizedAccessException)
            {
                _logger.Error("Transcription engine startup failed.", ex);
                Balloon("Transcription engine unavailable", ex.Message);
            }
            var recovered = await new CrashRecovery(new FlacArchiver(_settings.FfmpegPath))
                .RecoverOrphansAsync(_settings.RecordingsDirectory)
                .ConfigureAwait(true);
            _logger.Info($"Crash recovery completed. Recovered {recovered.Count} recording(s).");
            _deviceWarning = !HasAudioDevices();
            _coordinator.StartPolling();
            _queue.StartPolling();
            UpdateIcon();
        }
        catch (Exception ex)
        {
            _logger.Error("Startup failed.", ex);
            Balloon("Startup failed", ex.Message);
        }
    }

    private static bool HasAudioDevices()
    {
        try
        {
            var d = new AudioDeviceEnumerator();
            return d.ListRenderEndpoints().Count > 0 && d.ListCaptureEndpoints().Count > 0;
        }
        catch (Exception) { return false; }
    }

    private void UpdateIcon()
    {
        _notify.Text = StatusText().Length > 63 ? StatusText()[..63] : StatusText();
        _notify.Icon = _deviceWarning || _coordinator.SilenceWarningActive ? _warningIcon :
            _coordinator.State == RecordingCoordinatorState.Recording ? _recordingIcon : _idleIcon;
    }

    private void Balloon(string title, string text)
    {
        if (!_settings.ShowNotifications) return;
        OnUi(() => _notify.ShowBalloonTip(4000, title, text, ToolTipIcon.Info));
    }

    private void OnUi(Action action)
    {
        if (SynchronizationContext.Current == _uiContext)
        {
            try { action(); } catch (Exception ex) { _logger.Error("UI update failed.", ex); }
            return;
        }

        _uiContext.Post(_ =>
        {
            try { action(); } catch (Exception ex) { _logger.Error("UI update failed.", ex); }
        }, null);
    }

    private async Task UiSafeAsync(Func<Task> action)
    {
        try { await action().ConfigureAwait(true); }
        catch (Exception ex) { _logger.Error("UI action failed.", ex); Balloon("AIMeetings error", ex.Message); }
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            try { _coordinator.DisposeAsync().AsTask().GetAwaiter().GetResult(); } catch (Exception ex) { _logger.Error("Coordinator dispose failed.", ex); }
            try { _captions.DisposeAsync().AsTask().GetAwaiter().GetResult(); } catch (Exception ex) { _logger.Error("Captions dispose failed.", ex); }
            _overlay?.Dispose();
            _queue.Dispose();
            _hotKey.Dispose();
            _uiTimer.Dispose();
            _notify.Visible = false;
            _notify.Dispose();
            _idleIcon.Dispose();
            _recordingIcon.Dispose();
            _warningIcon.Dispose();
            _logger.Dispose();
        }
        base.Dispose(disposing);
    }
}
