namespace AIMeetings.Detection;

/// <summary>A meeting the detector believes is currently in progress.</summary>
public sealed record DetectedMeeting(string AppName, string Title, int ProcessId, DetectionSource Source);

public enum DetectionSource
{
    /// <summary>Matched a window title against the app's meeting patterns.</summary>
    WindowTitle,

    /// <summary>The app is holding the microphone open (weak-title fallback).</summary>
    MicrophoneUsage,
}

public sealed class MeetingDetectorOptions
{
    /// <summary>Apps to watch. Defaults to everything not marked opt-in.</summary>
    public IReadOnlyList<MeetingPattern> Patterns { get; init; } = MeetingPatterns.Defaults;

    /// <summary>
    /// Consecutive polls a meeting must be seen before recording starts. Debounces
    /// the window-title flicker every conferencing app produces while joining.
    /// The value comes from <see cref="WatchdogPolicy"/> so it stays equal to the
    /// macOS and Android detectors; see docs/WATCHDOG_PARITY.md.
    /// </summary>
    public int StartConfirmations { get; init; } = WatchdogPolicy.StartConfirmations;

    /// <summary>
    /// Consecutive polls a meeting must be absent before recording stops. Higher
    /// than the start threshold on purpose: apps briefly retitle their window during
    /// screen share and layout changes, and a spurious stop truncates a recording,
    /// which cannot be undone.
    /// Note: With a 3s poll interval, 6 consecutive misses ≈ 18s debounce, preventing
    /// premature stops during Teams/Feishu/Zoom window switches or transient freezes.
    /// </summary>
    public int StopConfirmations { get; init; } = 3;

    /// <summary>
    /// Whether an app may be detected purely because it holds the microphone. Only
    /// consulted for apps whose titles are too weak to be trusted, e.g. WeChat.
    /// </summary>
    public bool UseMicrophoneFallback { get; init; } = true;

    /// <summary>
    /// Apps allowed to trigger on the microphone signal alone. Restricted by
    /// default, because "some app is using the mic" is otherwise far too broad —
    /// it would fire for voice assistants and dictation.
    /// Includes WeChat &amp; Feishu/Lark voice calls whose floating call bar can carry weak titles.
    /// </summary>
    public IReadOnlyList<string> MicrophoneFallbackApps { get; init; } = ["WeChat", "Feishu"];
}

/// <summary>
/// Polls the desktop and decides when a meeting starts and stops. This is the
/// Windows port of the macOS <c>MeetingDetector</c> + <c>WatchLoop</c> pairing:
/// the same two-signal design (window titles, plus a title-independent
/// "app is in a call" channel) and the same debounce semantics.
///
/// Pure and synchronous — <see cref="Poll"/> is driven by a timer owned by the
/// caller, which keeps the whole state machine unit-testable without hardware.
/// </summary>
public sealed class MeetingDetector
{
    private readonly IWindowEnumerator _windows;
    private readonly IMicrophoneUsageDetector _microphone;
    private readonly MeetingDetectorOptions _options;

    private DetectedMeeting? _candidate;
    private int _candidateSeen;
    private int _missCount;

    public MeetingDetector(
        IWindowEnumerator windows,
        IMicrophoneUsageDetector microphone,
        MeetingDetectorOptions? options = null)
    {
        _windows = windows;
        _microphone = microphone;
        _options = options ?? new MeetingDetectorOptions();
    }

    /// <summary>The meeting currently confirmed as in progress, if any.</summary>
    public DetectedMeeting? Current { get; private set; }

    /// <summary>Raised once when a meeting is confirmed started.</summary>
    public event EventHandler<DetectedMeeting>? MeetingStarted;

    /// <summary>Raised once when a confirmed meeting is confirmed ended.</summary>
    public event EventHandler<DetectedMeeting>? MeetingEnded;

    /// <summary>
    /// Samples the current desktop state and advances the state machine. Returns
    /// the confirmed meeting, or null when idle.
    /// </summary>
    public DetectedMeeting? Poll()
    {
        var observed = Observe();

        if (Current is not null)
        {
            // Treat any meeting from the same app as a continuation: apps retitle
            // their window constantly (participant joins, screen share, layout
            // changes) and none of that should end the recording.
            if (observed is not null && observed.AppName == Current.AppName)
            {
                _missCount = 0;
                return Current;
            }

            _missCount++;
            if (_missCount >= _options.StopConfirmations)
            {
                var ended = Current;
                Current = null;
                _missCount = 0;
                _candidate = null;
                _candidateSeen = 0;
                MeetingEnded?.Invoke(this, ended);
            }

            return Current;
        }

        if (observed is null)
        {
            _candidate = null;
            _candidateSeen = 0;
            return null;
        }

        if (_candidate is not null && _candidate.AppName == observed.AppName)
        {
            _candidateSeen++;
        }
        else
        {
            _candidate = observed;
            _candidateSeen = 1;
        }

        if (_candidateSeen >= _options.StartConfirmations)
        {
            // Adopt the freshest title rather than the one first seen: the title at
            // the moment of confirmation names the meeting far more often than the
            // transient "joining" title does.
            Current = observed;
            _candidate = null;
            _candidateSeen = 0;
            _missCount = 0;
            MeetingStarted?.Invoke(this, Current);
        }

        return Current;
    }

    /// <summary>Forgets all state, e.g. after the user stops recording manually.</summary>
    public void Reset()
    {
        Current = null;
        _candidate = null;
        _candidateSeen = 0;
        _missCount = 0;
    }

    private DetectedMeeting? Observe()
    {
        var windows = SafeGetWindows();

        foreach (var window in windows)
        {
            var pattern = _options.Patterns.FirstOrDefault(p => p.MatchesProcess(window.ProcessName));
            if (pattern is null)
            {
                continue;
            }

            if (window.Width < pattern.MinWindowWidth || window.Height < pattern.MinWindowHeight)
            {
                continue;
            }

            if (pattern.Classify(window.Title) == TitleClassification.Meeting)
            {
                return new DetectedMeeting(pattern.AppName, window.Title, window.ProcessId, DetectionSource.WindowTitle);
            }
        }

        if (!_options.UseMicrophoneFallback)
        {
            return null;
        }

        var capturing = SafeGetCaptureProcesses();
        if (capturing.Count == 0)
        {
            return null;
        }

        foreach (var pattern in _options.Patterns)
        {
            if (!_options.MicrophoneFallbackApps.Contains(pattern.AppName, StringComparer.OrdinalIgnoreCase))
            {
                continue;
            }

            if (!pattern.ProcessNames.Any(capturing.Contains))
            {
                continue;
            }

            // An idle-titled window means the app is open but not in a call; the mic
            // is being held by something else in the same process (a voice message,
            // say). Do not start on that.
            var idleWindow = windows.Any(w =>
                pattern.MatchesProcess(w.ProcessName) && pattern.Classify(w.Title) == TitleClassification.Idle);

            var title = windows.FirstOrDefault(w => pattern.MatchesProcess(w.ProcessName))?.Title ?? pattern.AppName;

            if (!idleWindow)
            {
                return new DetectedMeeting(pattern.AppName, title, 0, DetectionSource.MicrophoneUsage);
            }
        }

        return null;
    }

    private IReadOnlyList<WindowInfo> SafeGetWindows()
    {
        try
        {
            return _windows.GetVisibleWindows();
        }
        catch (Exception)
        {
            // A failed enumeration must never take the tray app down mid-meeting.
            return [];
        }
    }

    private IReadOnlySet<string> SafeGetCaptureProcesses()
    {
        try
        {
            return _microphone.GetActiveCaptureProcesses();
        }
        catch (Exception)
        {
            return new HashSet<string>();
        }
    }
}
