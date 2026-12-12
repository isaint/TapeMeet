using AIMeetings.Audio;
using AIMeetings.Captions;
using AIMeetings.Detection;
using Microsoft.Win32;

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
    private readonly LiveBoardClient _liveClient;
    private readonly LiveBoardUploader _liveAudio;
    private readonly ScreenWatcher _screenWatch;
    private readonly NotifyIcon _notify;
    private readonly System.Windows.Forms.Timer _uiTimer = new() { Interval = 1000 };
    private readonly Icon _idleIcon = TrayIcons.Create(Color.SeaGreen);
    private readonly Icon _recordingIcon = TrayIcons.Create(Color.Firebrick);
    private readonly Icon _warningIcon = TrayIcons.Create(Color.OrangeRed);
    private readonly GlobalHotKey _hotKey = new();
    private readonly SynchronizationContext _uiContext;
    private readonly MainWindowForm _mainWindow;
    private readonly EventWaitHandle _activateEvent = new(false, EventResetMode.AutoReset, Program.ActivateEventName);
    private readonly RegisteredWaitHandle _activateRegistration;
    private SettingsForm? _settingsForm;
    private CaptionBoard _board;
    private CaptionsOverlayForm? _overlay;
    private bool _deviceWarning;
    private volatile bool _sessionLocked;

    public TrayApplicationContext(
        AppPaths paths, AppSettings settings, FileAppLogger logger, IRuntimeSupervisor runtime, bool showMainWindowOnStart = true)
    {
        _paths = paths;
        _settings = settings;
        _logger = logger;
        _uiContext = SynchronizationContext.Current ?? new WindowsFormsSynchronizationContext();
        _runtime = runtime;
        _queue = new QueueControlClient(paths, settings, logger: logger, runtimeSupervisor: runtime);
        _coordinator = new RecordingCoordinator(paths, settings, new Win32WindowEnumerator(), new MicrophoneUsageDetector(), logger: logger, isSessionLocked: () => _sessionLocked);
        _captions = new LiveCaptionsController(settings, _queue, logger);
        _liveClient = new LiveBoardClient(() => _queue.BaseUri, () => LiveBoardClient.ReadToken(paths));
        _liveAudio = new LiveBoardUploader(_liveClient, settings, logger);
        _screenWatch = new ScreenWatcher(_liveClient, settings, new Win32MeetingWindowLocator(new Win32WindowEnumerator()), new Win32WindowImageSource(), logger);
        _board = new CaptionBoard(settings.CaptionHistoryLines);
        _mainWindow = new MainWindowForm(
            _paths, _settings, _coordinator, _queue,
            () => UiSafeAsync(() => _coordinator.ToggleManualAsync()),
            OpenMeetingBoard,
            OpenSettings,
            OpenRecordingsFolder,
            OpenOutputFolder,
            ExitThread);
        _notify = new NotifyIcon { Text = Brand.ProductName, Visible = true, Icon = _idleIcon, ContextMenuStrip = BuildMenu() };
        _notify.MouseClick += (_, e) => { if (e.Button == MouseButtons.Left) ShowMainWindow(); };
        _notify.DoubleClick += (_, _) => ShowMainWindow();
        _activateRegistration = ThreadPool.RegisterWaitForSingleObject(
            _activateEvent,
            (_, timedOut) => { if (!timedOut) OnUi(ShowMainWindow); },
            null,
            Timeout.Infinite,
            executeOnlyOnce: false);
        WireEvents();
        if (showMainWindowOnStart) ShowMainWindow();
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
        menu.Items.Add($"打开 {Brand.ProductName} 主窗口", null, (_, _) => ShowMainWindow());
        menu.Items.Add(StatusText()).Enabled = false;
        menu.Items.Add(new ToolStripSeparator());
        menu.Items.Add("开始录音", null, async (_, _) => await UiSafeAsync(() => _coordinator.StartManualAsync())).Enabled = _coordinator.State != RecordingCoordinatorState.Recording;
        menu.Items.Add("停止录音", null, async (_, _) => await UiSafeAsync(() => _coordinator.StopManualAsync())).Enabled = _coordinator.State == RecordingCoordinatorState.Recording;
        menu.Items.Add("打开最近会议画板", null, (_, _) => OpenMeetingBoard(null));
        menu.Items.Add("打开总结与画板文件夹", null, (_, _) => OpenOutputFolder());
        menu.Items.Add("打开录音文件夹", null, (_, _) => OpenRecordingsFolder());
        menu.Items.Add("打开转写管理面板 (Web)", null, (_, _) => _queue.OpenControlPanel());
        menu.Items.Add("转写引擎：" + _queue.Current.State).Enabled = false;
        var captions = new ToolStripMenuItem("实时字幕", null, (_, _) => ToggleCaptions()) { Checked = _settings.LiveCaptions, CheckOnClick = false };
        menu.Items.Add(captions);
        menu.Items.Add("连接 Azure / 网关…", null, (_, _) => OpenSettings(SettingsSection.Connection));
        menu.Items.Add("偏好设置…", null, (_, _) => OpenSettings(SettingsSection.General));
        menu.Items.Add("诊断信息…", null, (_, _) => MessageBox.Show(
            $"应用日志：{_logger.CurrentLogPath}{Environment.NewLine}" +
            $"引擎 stdout：{_paths.RuntimeStdoutLogPath}{Environment.NewLine}" +
            $"引擎 stderr：{_paths.RuntimeStderrLogPath}{Environment.NewLine}" +
            $"转写引擎：{_queue.Current.State}", $"{Brand.ProductName} 诊断信息"));
        menu.Items.Add(new ToolStripSeparator());
        menu.Items.Add("完全退出", null, (_, _) => ExitThread());
    }

    private void ShowMainWindow() => _mainWindow.ShowAndActivate();

    private void OpenSettings(SettingsSection section = SettingsSection.General)
    {
        if (_settingsForm is { IsDisposed: false })
        {
            _settingsForm.Close();
            _settingsForm.Dispose();
            _settingsForm = null;
        }
        _settingsForm = new SettingsForm(_paths, _settings, _queue, section);
        _settingsForm.FormClosed += (_, _) => _settingsForm = null;
        _settingsForm.Show();
        _settingsForm.Activate();
    }

    private void OpenRecordingsFolder()
    {
        Directory.CreateDirectory(_settings.RecordingsDirectory);
        System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(_settings.RecordingsDirectory) { UseShellExecute = true });
    }

    private void OpenOutputFolder()
    {
        var folder = LatestCompanionLookup.ResolveOutputFolder(_settings.VaultRoot, _paths.QueueConfigPath);
        Directory.CreateDirectory(folder);
        System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(folder) { UseShellExecute = true });
    }

    private void OpenMeetingBoard(string? explicitPath)
    {
        var path = explicitPath;
        if (string.IsNullOrWhiteSpace(path))
        {
            var folder = LatestCompanionLookup.ResolveOutputFolder(_settings.VaultRoot, _paths.QueueConfigPath);
            path = LatestCompanionLookup.FindNewest(folder);
        }
        if (path is null || !File.Exists(path))
        {
            MessageBox.Show("还没有会议画板。开启 AI 总结并完成一场录音后，画板会自动生成。", Brand.ProductName, MessageBoxButtons.OK, MessageBoxIcon.Information);
            return;
        }
        MeetingBoardForm? form = null;
        try { form = new MeetingBoardForm(path); form.Show(); }
        catch (Exception)
        {
            form?.Dispose();
            MessageBox.Show("无法打开会议画板，请稍后重试。", Brand.ProductName, MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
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
            // Only tick the 1-second UI timer while actively recording so idle mode causes zero periodic UI wakeups.
            OnUi(() => { _uiTimer.Enabled = _coordinator.State == RecordingCoordinatorState.Recording; });
            if (_coordinator.State != RecordingCoordinatorState.Recording)
            {
                _ = StopCaptionsAsync();
                _liveAudio.Stop();
                _screenWatch.Stop();
            }
        };
        _coordinator.SilenceWarningChanged += (_, active) =>
        {
            OnUi(UpdateIcon);
            if (active)
            {
                Balloon("No meeting audio detected", "Check that the microphone is connected, unmuted, and close enough to the room speakers.");
            }
        };
        _coordinator.RecordingStarted += (_, meeting) =>
        {
            Balloon("开始录音", $"{Brand.ProductName} 正在录音。");
            _ = StartCaptionsAsync();
            StartLiveBoard(meeting);
        };
        _coordinator.FrameCaptured += (_, frame) =>
        {
            _captions.Ingest(frame);
            _liveAudio.Ingest(frame);
        };
        _coordinator.RecordingCompleted += (_, e) => Balloon("Recording finished", $"Duration: {e.Result.MixDuration:mm\\:ss}");
        _coordinator.RecordingDiscarded += (_, e) => Balloon("Recording discarded", $"Too short: {e.Duration.TotalSeconds:F1}s");
        _coordinator.Failed += (_, e) => Balloon("Capture failed", e.Exception.Message);
        _captions.CaptionReceived += (_, caption) => { _board.Apply(caption); OnUi(RefreshOverlay); };
        // Captions failing must not read as a quiet meeting: recording carries on, but the
        // overlay would otherwise sit empty with nothing saying why.
        _captions.Unavailable += (_, message) =>
        {
            Balloon("实时字幕", message);
            OnUi(() =>
            {
                if (_settings.LiveCaptions && _coordinator.State == RecordingCoordinatorState.Recording)
                {
                    _overlay ??= new CaptionsOverlayForm(_settings.CaptionOpacityPercent);
                    _overlay.ShowStatus("⚠ 实时字幕不可用：" + message);
                }
            });
        };
        _queue.StatusChanged += (_, s) =>
        {
            OnUi(UpdateIcon);
            if (s.State is QueueControlState.Unreachable or QueueControlState.Disabled)
                Balloon("Transcription engine unavailable", s.Message ?? "The built-in transcription engine is not responding.");
        };
        _settings.Changed += async (_, _) =>
        {
            OnUi(ApplyCaptionSettings);
            await UiSafeAsync(ReconfigureRuntimeAsync);
        };
        _uiTimer.Tick += (_, _) => UpdateIcon();
        // Start _uiTimer only during active recordings (saves ~3600 idle UI wakeups/hour on laptops).
        _uiTimer.Enabled = _coordinator.State == RecordingCoordinatorState.Recording;
        SystemEvents.PowerModeChanged += OnPowerModeChanged;
        SystemEvents.SessionSwitch += OnSessionSwitch;
        SystemEvents.SessionEnding += OnSessionEnding;
        if (!_hotKey.Register()) _logger.Info("Ctrl+Alt+R hotkey is already in use.");
        _hotKey.Pressed += async (_, _) => await UiSafeAsync(() => _coordinator.ToggleManualAsync());
    }

    private void OnPowerModeChanged(object? sender, PowerModeChangedEventArgs e)
    {
        if (e.Mode == PowerModes.Suspend)
        {
            try { _coordinator.FlushForSystemSuspendAsync().GetAwaiter().GetResult(); }
            catch (Exception ex) { _logger.Error("Failed to finalize recording on system suspend.", ex); }
        }
        else if (e.Mode == PowerModes.Resume)
        {
            _logger.Info("System resumed from sleep; re-checking audio devices.");
            _deviceWarning = !HasAudioDevices();
            OnUi(UpdateIcon);
        }
    }

    private void OnSessionSwitch(object? sender, SessionSwitchEventArgs e)
    {
        if (e.Reason == SessionSwitchReason.SessionLock) _sessionLocked = true;
        else if (e.Reason == SessionSwitchReason.SessionUnlock) _sessionLocked = false;
    }

    private void OnSessionEnding(object? sender, SessionEndingEventArgs e)
    {
        try { _coordinator.FlushForSystemSuspendAsync().GetAwaiter().GetResult(); }
        catch (Exception ex) { _logger.Error("Failed to finalize recording on session ending.", ex); }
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
        var context = RuntimeContext.FromSettings(_settings);
        var state = await _runtime.ReconfigureAsync(context).ConfigureAwait(false);
        if (state.Kind is RuntimeSupervisorStateKind.Disabled or RuntimeSupervisorStateKind.Failed)
            throw new RuntimeSupervisorException(state.Message ?? "The transcription engine could not restart.");
    }

    /// <summary>
    /// Like captions, the live board follows the settings at recording start: the coordinator
    /// only publishes audio frames if it was on when the session opened.
    /// </summary>
    private void StartLiveBoard(DetectedMeeting meeting)
    {
        if (!_settings.LiveBoardEnabled || _coordinator.CurrentStem is not { } stem) return;
        try
        {
            _liveAudio.Start(stem, meeting.Title, meeting.AppName, _coordinator.RecordingStartedAt);
            _screenWatch.Start(stem, meeting, _coordinator.RecordingStartedAt);
        }
        catch (Exception ex) { _logger.Error("Live board failed to start.", ex); }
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
            _logger.Info($"{Brand.ProductName} starting.");
            StartupLogin.Refresh(Application.ExecutablePath);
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
        _mainWindow.RefreshStatus(_deviceWarning);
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
        catch (Exception ex) { _logger.Error("UI action failed.", ex); Balloon($"{Brand.ProductName} 出错", ex.Message); }
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            SystemEvents.PowerModeChanged -= OnPowerModeChanged;
            SystemEvents.SessionSwitch -= OnSessionSwitch;
            SystemEvents.SessionEnding -= OnSessionEnding;
            _activateRegistration.Unregister(null);
            _activateEvent.Dispose();
            try { _settingsForm?.Close(); _settingsForm?.Dispose(); } catch (Exception) { }
            try { _mainWindow.ForceClose(); _mainWindow.Dispose(); } catch (Exception) { }
            try { _coordinator.DisposeAsync().AsTask().GetAwaiter().GetResult(); } catch (Exception ex) { _logger.Error("Coordinator dispose failed.", ex); }
            try { _captions.DisposeAsync().AsTask().GetAwaiter().GetResult(); } catch (Exception ex) { _logger.Error("Captions dispose failed.", ex); }
            _liveAudio.Dispose();
            _screenWatch.Dispose();
            _liveClient.Dispose();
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
