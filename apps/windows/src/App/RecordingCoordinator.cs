using AIMeetings.Audio;
using AIMeetings.Detection;

namespace AIMeetings.App;

public enum RecordingCoordinatorState { Idle, MeetingDetected, Recording }

public sealed record RecordingCompletedEventArgs(RecordingResult Result, RecordingMetadata Metadata);
public sealed record RecordingDiscardedEventArgs(RecordingResult Result, RecordingMetadata Metadata, TimeSpan Duration);
public sealed record RecordingFailedEventArgs(string Operation, Exception Exception);

public interface IMeetingDetector
{
    event EventHandler<DetectedMeeting>? MeetingStarted;
    event EventHandler<DetectedMeeting>? MeetingEnded;
    DetectedMeeting? Current { get; }
    DetectedMeeting? Poll();
    void Reset();
}

public sealed class MeetingDetectorAdapter : IMeetingDetector
{
    private readonly MeetingDetector _inner;
    public MeetingDetectorAdapter(MeetingDetector inner) => _inner = inner;
    public event EventHandler<DetectedMeeting>? MeetingStarted { add => _inner.MeetingStarted += value; remove => _inner.MeetingStarted -= value; }
    public event EventHandler<DetectedMeeting>? MeetingEnded { add => _inner.MeetingEnded += value; remove => _inner.MeetingEnded -= value; }
    public DetectedMeeting? Current => _inner.Current;
    public DetectedMeeting? Poll() => _inner.Poll();
    public void Reset() => _inner.Reset();
}

public sealed class RecordingCoordinator : IAsyncDisposable
{
    private readonly AppPaths _paths;
    private readonly AppSettings _settings;
    private readonly IMeetingDetector _detector;
    private readonly IClock _clock;
    private readonly Func<RecordingSessionOptions, IRecordingSession> _sessionFactory;
    private readonly IAppLogger _logger;
    private readonly TimeSpan _pollInterval;
    private readonly Func<bool> _isOnBattery;
    private readonly Func<bool> _isSessionLocked;
    private readonly SemaphoreSlim _gate = new(1, 1);
    private CancellationTokenSource? _pollCts;
    private Task? _pollTask;
    private IRecordingSession? _session;
    private DetectedMeeting? _recordingMeeting;
    private DateTimeOffset _startedAt;
    private bool _manualRecording;
    private bool _suppressAutoStart;
    private readonly RecordingWatchdog _watchdog;
    private double _lastMicDbfs = double.NegativeInfinity;
    private double _lastAppDbfs = double.NegativeInfinity;

    public RecordingCoordinator(
        AppPaths paths,
        AppSettings settings,
        IWindowEnumerator windows,
        IMicrophoneUsageDetector microphone,
        IClock? clock = null,
        Func<RecordingSessionOptions, IRecordingSession>? sessionFactory = null,
        IAppLogger? logger = null,
        TimeSpan? pollInterval = null,
        Func<bool>? isOnBattery = null,
        Func<bool>? isSessionLocked = null)
        : this(paths, settings, new MeetingDetectorAdapter(new MeetingDetector(windows, microphone, new MeetingDetectorOptions { Patterns = settings.SelectedPatterns() })), clock, sessionFactory, logger, pollInterval, isOnBattery, isSessionLocked)
    {
    }

    public RecordingCoordinator(
        AppPaths paths,
        AppSettings settings,
        IMeetingDetector detector,
        IClock? clock = null,
        Func<RecordingSessionOptions, IRecordingSession>? sessionFactory = null,
        IAppLogger? logger = null,
        TimeSpan? pollInterval = null,
        Func<bool>? isOnBattery = null,
        Func<bool>? isSessionLocked = null)
    {
        _paths = paths;
        _settings = settings;
        _detector = detector;
        _clock = clock ?? new SystemClock();
        _sessionFactory = sessionFactory ?? (options => new RecordingSession(options));
        _logger = logger ?? new NullLogger();
        _pollInterval = pollInterval ?? WatchdogPolicy.PollInterval;
        _isOnBattery = isOnBattery ?? DefaultIsOnBattery;
        _isSessionLocked = isSessionLocked ?? (() => false);
        _watchdog = new RecordingWatchdog(
            silenceAutoStop: TimeSpan.FromSeconds(settings.SilenceAutoStopSeconds),
            maxRecording: TimeSpan.FromSeconds(settings.MaxRecordingSeconds));
        _detector.MeetingStarted += OnMeetingStarted;
        _detector.MeetingEnded += OnMeetingEnded;
    }

    /// <summary>
    /// Adaptive battery-aware polling interval so idle background detection does not prevent
    /// laptop Modern Standby / CPU C-states:
    /// - Recording or meeting detected: base interval (3 s) for responsive stop/watchdog
    /// - Screen locked &amp; idle: 15 s
    /// - Running on laptop battery &amp; idle: 8 s (saves ~62% idle wakeups)
    /// - Plugged in &amp; idle: base interval (3 s)
    /// </summary>
    public TimeSpan EffectivePollInterval()
    {
        if (State != RecordingCoordinatorState.Idle) return _pollInterval;
        if (_isSessionLocked()) return TimeSpan.FromMilliseconds(Math.Max(_pollInterval.TotalMilliseconds, 15_000));
        if (_isOnBattery()) return TimeSpan.FromMilliseconds(Math.Max(_pollInterval.TotalMilliseconds, 8_000));
        return _pollInterval;
    }

    private static bool DefaultIsOnBattery()
    {
        try { return System.Windows.Forms.SystemInformation.PowerStatus.PowerLineStatus == System.Windows.Forms.PowerLineStatus.Offline; }
        catch (Exception) { return false; }
    }

    public RecordingCoordinatorState State { get; private set; }
    public DetectedMeeting? CurrentMeeting => _recordingMeeting ?? _detector.Current;
    public TimeSpan RecordingElapsed => State == RecordingCoordinatorState.Recording ? _clock.Now - _startedAt : TimeSpan.Zero;
    public bool SilenceWarningActive { get; private set; }

    /// <summary>Stem of the recording in progress, identical to the one used for its <c>_meta.json</c>.</summary>
    public string? CurrentStem { get; private set; }
    public DateTimeOffset RecordingStartedAt => _startedAt;

    /// <summary>
    /// Why the last automatic stop happened, or null if the last stop was manual.
    /// Named identically on all three platforms; see docs/WATCHDOG_PARITY.md.
    /// </summary>
    public RecordingStopReason? LastAutomaticStopReason { get; private set; }

    public event EventHandler? StateChanged;
    public event EventHandler<DetectedMeeting>? RecordingStarted;
    public event EventHandler<RecordingCompletedEventArgs>? RecordingCompleted;
    public event EventHandler<RecordingDiscardedEventArgs>? RecordingDiscarded;
    public event EventHandler<RecordingFailedEventArgs>? Failed;
    public event EventHandler<bool>? SilenceWarningChanged;

    /// <summary>Raised when the watchdog, not the detector, ended a recording.</summary>
    public event EventHandler<RecordingStopReason>? AutomaticallyStopped;

    /// <summary>
    /// Capture audio, normalized to 16 kHz mono, while a recording is in progress. Only
    /// published when live captions or the live board are on — the microphone track is archived at
    /// its native rate, so publishing it costs a resample that nothing would consume.
    /// </summary>
    public event EventHandler<AudioFrameEvent>? FrameCaptured;

    public void StartPolling()
    {
        if (_pollTask is not null) return;
        _pollCts = new CancellationTokenSource();
        _pollTask = Task.Run(() => PollLoopAsync(_pollCts.Token));
    }

    public async Task PollOnceAsync()
    {
        try
        {
            if (State == RecordingCoordinatorState.Recording && !_manualRecording)
            {
                // The detector can only see whether a meeting window is still
                // there. It cannot see that the capture died, or that a session
                // nobody closed has been running since yesterday, so those two
                // stop conditions are evaluated here instead.
                var reason = _watchdog.Observe(RecordingElapsed, _lastMicDbfs, _lastAppDbfs, _clock.Now);
                if (reason is not null)
                {
                    await StopAutomaticallyAsync(reason.Value).ConfigureAwait(false);
                    return;
                }
            }

            var current = _detector.Poll();
            if (current is null && State != RecordingCoordinatorState.Recording)
            {
                _suppressAutoStart = false;
                SetState(RecordingCoordinatorState.Idle);
            }
            else if (current is not null && State == RecordingCoordinatorState.Idle)
            {
                SetState(RecordingCoordinatorState.MeetingDetected);
            }
        }
        catch (Exception ex)
        {
            _logger.Error("Detector poll failed.", ex);
            Failed?.Invoke(this, new RecordingFailedEventArgs("Detector", ex));
        }
        await Task.CompletedTask.ConfigureAwait(false);
    }

    public async Task StartManualAsync(CancellationToken cancellationToken = default) =>
        await StartRecordingAsync(new DetectedMeeting("Manual", "Manual Recording", 0, DetectionSource.WindowTitle), manual: true, cancellationToken).ConfigureAwait(false);

    public async Task StopManualAsync(CancellationToken cancellationToken = default)
    {
        await StopRecordingAsync(manualStop: true, cancellationToken).ConfigureAwait(false);
        _detector.Reset();
        _suppressAutoStart = true;
    }

    public async Task ToggleManualAsync(CancellationToken cancellationToken = default)
    {
        if (State == RecordingCoordinatorState.Recording) await StopManualAsync(cancellationToken).ConfigureAwait(false);
        else await StartManualAsync(cancellationToken).ConfigureAwait(false);
    }

    /// <summary>
    /// Flush and cleanly finalize an active recording before Windows enters Sleep / Suspend / Shutdown
    /// so audio is never truncated or left corrupted on lid close.
    /// </summary>
    public async Task FlushForSystemSuspendAsync(CancellationToken cancellationToken = default)
    {
        if (State != RecordingCoordinatorState.Recording) return;
        _logger.Info("System suspending or shutting down: finalizing active recording safely.");
        await StopRecordingAsync(manualStop: false, cancellationToken).ConfigureAwait(false);
    }

    private async Task PollLoopAsync(CancellationToken cancellationToken)
    {
        while (!cancellationToken.IsCancellationRequested)
        {
            await PollOnceAsync().ConfigureAwait(false);
            try { await Task.Delay(EffectivePollInterval(), cancellationToken).ConfigureAwait(false); }
            catch (OperationCanceledException) { break; }
        }
    }

    private void OnMeetingStarted(object? sender, DetectedMeeting meeting)
    {
        _ = Task.Run(async () =>
        {
            if (!_settings.AutoRecord || _suppressAutoStart) { SetState(RecordingCoordinatorState.MeetingDetected); return; }
            await StartRecordingAsync(meeting, manual: false, CancellationToken.None).ConfigureAwait(false);
        });
    }

    private void OnMeetingEnded(object? sender, DetectedMeeting meeting)
    {
        _ = Task.Run(async () =>
        {
            if (State == RecordingCoordinatorState.Recording && !_manualRecording)
            {
                await StopAutomaticallyAsync(RecordingStopReason.MeetingEnded).ConfigureAwait(false);
            }
            SetState(RecordingCoordinatorState.Idle);
        });
    }

    private async Task StartRecordingAsync(DetectedMeeting meeting, bool manual, CancellationToken cancellationToken)
    {
        await _gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            if (_session is not null) return;
            Directory.CreateDirectory(_settings.RecordingsDirectory);
            _recordingMeeting = meeting;
            _startedAt = _clock.Now;
            _manualRecording = manual;
            var options = new RecordingSessionOptions
            {
                OutputDirectory = _settings.RecordingsDirectory,
                Stem = RecordingFileSuffix.CreateStem(_startedAt),
                FfmpegPath = _settings.FfmpegPath
            };
            CurrentStem = options.Stem;
            _session = _sessionFactory(options);
            _watchdog.Reset();
            LastAutomaticStopReason = null;
            _lastMicDbfs = double.NegativeInfinity;
            _lastAppDbfs = double.NegativeInfinity;
            _session.SilenceWarning += OnSilenceWarning;
            _session.LevelUpdated += OnAudioLevel;
            if (_settings.LiveCaptions || _settings.LiveBoardEnabled) _session.FrameCaptured += OnSessionFrame;
            await _session.StartAsync(cancellationToken).ConfigureAwait(false);
            ActiveSessionBreadcrumb.Write(
                _settings.RecordingsDirectory,
                new ActiveSessionBreadcrumb(options.Stem!, meeting.Title, meeting.AppName, _startedAt));
            _logger.Info("Recording started.");
            SetState(RecordingCoordinatorState.Recording);
            RecordingStarted?.Invoke(this, meeting);
        }
        catch (Exception ex)
        {
            await CleanupFailedStartAsync().ConfigureAwait(false);
            _logger.Error("Recording start failed.", ex);
            Failed?.Invoke(this, new RecordingFailedEventArgs("StartRecording", ex));
        }
        finally
        {
            _gate.Release();
        }
    }

    private async Task StopRecordingAsync(bool manualStop, CancellationToken cancellationToken)
    {
        await _gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            if (_session is null || _recordingMeeting is null) return;
            var stoppedAt = _clock.Now;
            var duration = stoppedAt - _startedAt;
            var metadata = new RecordingMetadata(_recordingMeeting.Title, _recordingMeeting.AppName, _startedAt, stoppedAt, NoteRelativePath: _settings.ConsumePendingNoteRelativePath(_paths));
            var session = _session;
            _session = null;
            session.SilenceWarning -= OnSilenceWarning;
            session.LevelUpdated -= OnAudioLevel;
            session.FrameCaptured -= OnSessionFrame;
            _watchdog.Reset();
            RecordingResult result;
            try
            {
                result = await session.StopAsync(metadata, cancellationToken).ConfigureAwait(false);
            }
            finally
            {
                await session.DisposeAsync().ConfigureAwait(false);
                if (!string.IsNullOrWhiteSpace(CurrentStem))
                    ActiveSessionBreadcrumb.Delete(_settings.RecordingsDirectory, CurrentStem);
            }
            _recordingMeeting = null;
            SilenceWarningActive = false;
            SilenceWarningChanged?.Invoke(this, false);
            SetState(_detector.Current is null || manualStop ? RecordingCoordinatorState.Idle : RecordingCoordinatorState.MeetingDetected);
            if (duration.TotalSeconds < _settings.MinimumRecordingSeconds)
            {
                DeleteResultFiles(result);
                RecordingDiscarded?.Invoke(this, new RecordingDiscardedEventArgs(result, metadata, duration));
                _logger.Info("Recording discarded as too short.");
            }
            else
            {
                RecordingCompleted?.Invoke(this, new RecordingCompletedEventArgs(result, metadata));
                _logger.Info("Recording completed.");
            }
        }
        catch (Exception ex)
        {
            _session = null;
            _recordingMeeting = null;
            SetState(RecordingCoordinatorState.Idle);
            _logger.Error("Recording stop failed.", ex);
            Failed?.Invoke(this, new RecordingFailedEventArgs("StopRecording", ex));
        }
        finally
        {
            _gate.Release();
        }
    }

    private async Task CleanupFailedStartAsync()
    {
        if (_session is not null)
        {
            try { await _session.DisposeAsync().ConfigureAwait(false); } catch (Exception ex) { _logger.Error("Recording cleanup failed.", ex); }
        }
        _session = null;
        _recordingMeeting = null;
        SetState(RecordingCoordinatorState.Idle);
    }

    private void OnSessionFrame(object? sender, AudioFrameEvent frame) => FrameCaptured?.Invoke(this, frame);

    private void OnAudioLevel(object? sender, AudioLevelEvent level)
    {
        if (level.Role == RecordingRole.Mic) _lastMicDbfs = level.Dbfs;
        else if (level.Role == RecordingRole.App) _lastAppDbfs = level.Dbfs;
    }

    private async Task StopAutomaticallyAsync(RecordingStopReason reason)
    {
        _logger.Info($"Watchdog stopping the recording: {reason}.");
        LastAutomaticStopReason = reason;
        await StopRecordingAsync(manualStop: false, CancellationToken.None).ConfigureAwait(false);
        AutomaticallyStopped?.Invoke(this, reason);
    }

    private void OnSilenceWarning(object? sender, SilenceWarning warning)
    {
        var active = warning.State.MicSilentWhileAppHasAudio ||
            warning.State.BothSilent ||
            (!_manualRecording && warning.State.AppSilentWhileMicHasAudio);
        if (SilenceWarningActive == active) return;
        SilenceWarningActive = active;
        SilenceWarningChanged?.Invoke(this, active);
    }

    private static void DeleteResultFiles(RecordingResult result)
    {
        foreach (var path in new[] { result.MixPath, result.AppPath, result.MicPath, result.SidecarPath }.Where(p => !string.IsNullOrWhiteSpace(p)))
        {
            try { File.Delete(path!); } catch (IOException) { } catch (UnauthorizedAccessException) { }
        }
    }

    private void SetState(RecordingCoordinatorState state)
    {
        if (State == state) return;
        State = state;
        StateChanged?.Invoke(this, EventArgs.Empty);
    }

    public async ValueTask DisposeAsync()
    {
        _pollCts?.Cancel();
        if (_pollTask is not null)
        {
            try { await _pollTask.ConfigureAwait(false); } catch (OperationCanceledException) { }
        }
        if (_session is not null)
        {
            await _session.DisposeAsync().ConfigureAwait(false);
        }
        _detector.MeetingStarted -= OnMeetingStarted;
        _detector.MeetingEnded -= OnMeetingEnded;
        _pollCts?.Dispose();
        _gate.Dispose();
    }
}
