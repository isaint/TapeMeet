namespace AIMeetings.Detection;

/// <summary>
/// Why an automatic recording stopped on its own.
///
/// The four names are shared verbatim with macOS
/// (<c>AutomaticRecordingStopReason</c>, RecordingStopAlert.swift:4-12) and with
/// Android (<c>RecordingStopReason</c>). They reach logs, notifications and the
/// recording sidecar, so a per-platform vocabulary would make a cross-platform
/// support question unanswerable.
///
/// <see cref="SilenceTimeout"/> is deliberately not folded into
/// <see cref="MeetingEnded"/>: the meeting may still be running while the
/// *capture* died — another app grabbed the microphone, the system switched
/// default input — and what the user has to do about it is entirely different.
/// </summary>
public enum RecordingStopReason
{
    /// <summary>The meeting application's process disappeared.</summary>
    AppExited,

    /// <summary>Detection signal went away and stayed away past the end grace.</summary>
    MeetingEnded,

    /// <summary>
    /// Both channels sat below the silence threshold for the auto-stop window.
    /// </summary>
    SilenceTimeout,

    /// <summary>The recording hit the hard duration ceiling.</summary>
    MaxDurationExceeded,
}

/// <summary>
/// The cross-platform watchdog constants, transcribed from macOS.
///
/// docs/WATCHDOG_PARITY.md is the single source of truth for every value here,
/// and WatchdogParityTests parses that file and asserts these match it. Editing
/// one without the other is a build failure by design: silent constant drift
/// between three platforms is invisible until a user reports that "it stops too
/// early on Windows", which is not a bug report anyone can act on.
/// </summary>
public static class WatchdogPolicy
{
    /// <summary>Consecutive positive polls before a meeting counts as started.</summary>
    public const int StartConfirmations = 2;

    /// <summary>How long the same app is ignored after a meeting is cleared.</summary>
    public static readonly TimeSpan RedetectCooldown = TimeSpan.FromSeconds(5);

    /// <summary>How long detection may stay negative before the meeting is over.</summary>
    public static readonly TimeSpan EndGrace = TimeSpan.FromSeconds(60);

    /// <summary>Interval between detector observations.</summary>
    public static readonly TimeSpan PollInterval = TimeSpan.FromSeconds(3);

    /// <summary>At or below this level, a channel counts as silent.</summary>
    public const double SilenceThresholdDbfs = -60;

    /// <summary>
    /// At or above this level, a channel counts as carrying speech again. The
    /// 10 dB gap to <see cref="SilenceThresholdDbfs"/> is hysteresis: a channel
    /// hovering at the noise floor is still a dead channel, and a single
    /// threshold would make the warning flap.
    /// </summary>
    public const double SpeechThresholdDbfs = -50;

    /// <summary>Silence long enough to warn the user about, but not to stop for.</summary>
    public static readonly TimeSpan SilenceWarning = TimeSpan.FromSeconds(90);

    /// <summary>
    /// Silence long enough to stop for. Far above <see cref="SilenceWarning"/>
    /// on purpose: the warning fires early so the input can still be fixed
    /// mid-meeting, and stopping is the last resort after it went unanswered.
    /// Collapsing the two would delete the warning behaviour.
    /// </summary>
    public static readonly TimeSpan SilenceAutoStop = TimeSpan.FromSeconds(600);

    /// <summary>Lower clamp for a user-configured silence auto-stop window.</summary>
    public static readonly TimeSpan SilenceAutoStopMin = TimeSpan.FromSeconds(120);

    /// <summary>Upper clamp for a user-configured silence auto-stop window.</summary>
    public static readonly TimeSpan SilenceAutoStopMax = TimeSpan.FromSeconds(7200);

    /// <summary>Hard ceiling on a single recording.</summary>
    public static readonly TimeSpan MaxRecording = TimeSpan.FromSeconds(14400);

    /// <summary>Applies the same clamp macOS applies on write (AppSettings.swift:256-260).</summary>
    public static TimeSpan ClampSilenceAutoStop(TimeSpan requested) =>
        requested < SilenceAutoStopMin ? SilenceAutoStopMin
        : requested > SilenceAutoStopMax ? SilenceAutoStopMax
        : requested;
}

/// <summary>
/// Decides when a running recording must stop for a reason the meeting detector
/// cannot see: the capture went silent, or the recording ran too long.
///
/// Pure and clock-injected, like <see cref="MeetingDetector"/>, and for the same
/// reason: it is then testable without audio hardware, a Windows box or a real
/// four-hour wait. <see cref="RecordingCoordinator"/> owns the wiring; this type
/// owns the policy.
///
/// The state it keeps is one timestamp — when the current unbroken run of
/// symmetric silence began. Everything else is derived, so there is no way for
/// the machine to hold a stale opinion after a recording restarts.
/// </summary>
public sealed class RecordingWatchdog
{
    private readonly TimeSpan _silenceThresholdSeconds;
    private readonly TimeSpan _maxRecording;
    private DateTimeOffset? _bothSilentSince;

    public RecordingWatchdog(TimeSpan? silenceAutoStop = null, TimeSpan? maxRecording = null)
    {
        _silenceThresholdSeconds = WatchdogPolicy.ClampSilenceAutoStop(
            silenceAutoStop ?? WatchdogPolicy.SilenceAutoStop);
        _maxRecording = maxRecording ?? WatchdogPolicy.MaxRecording;
    }

    /// <summary>When the current run of symmetric silence started, if any.</summary>
    public DateTimeOffset? SilentSince => _bothSilentSince;

    /// <summary>
    /// Feeds one observation and returns the reason to stop, or null to continue.
    ///
    /// Order matters: the duration ceiling is checked first, because a recording
    /// that is both over-long and silent is over-long — reporting it as a
    /// silence timeout would send the user looking for a microphone fault that
    /// is not there.
    /// </summary>
    public RecordingStopReason? Observe(
        TimeSpan elapsed, double micDbfs, double appDbfs, DateTimeOffset now)
    {
        if (elapsed >= _maxRecording)
        {
            return RecordingStopReason.MaxDurationExceeded;
        }

        var anySpeech = micDbfs >= WatchdogPolicy.SpeechThresholdDbfs
            || appDbfs >= WatchdogPolicy.SpeechThresholdDbfs;
        var bothSilent = micDbfs <= WatchdogPolicy.SilenceThresholdDbfs
            && appDbfs <= WatchdogPolicy.SilenceThresholdDbfs;

        if (anySpeech)
        {
            _bothSilentSince = null;
            return null;
        }

        if (!bothSilent)
        {
            // Inside the hysteresis band. Neither silent enough to start the
            // clock nor loud enough to clear it, so an episode already running
            // keeps running: a channel idling at the noise floor is dead, and
            // resetting here would let it evade the timeout indefinitely.
            return null;
        }

        _bothSilentSince ??= now;
        return now - _bothSilentSince.Value >= _silenceThresholdSeconds
            ? RecordingStopReason.SilenceTimeout
            : null;
    }

    /// <summary>Forgets the silence episode. Call whenever a recording starts or stops.</summary>
    public void Reset() => _bothSilentSince = null;
}
