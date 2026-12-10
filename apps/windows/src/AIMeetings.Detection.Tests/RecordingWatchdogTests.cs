using System.Text.RegularExpressions;
using AIMeetings.Detection;

namespace AIMeetings.Detection.Tests;

/// <summary>
/// Behaviour of the silence / duration watchdog, and the guard that keeps its
/// constants equal to the ones Android and macOS use.
/// </summary>
public class RecordingWatchdogTests
{
    private static readonly DateTimeOffset T0 = new(2026, 9, 1, 12, 0, 0, TimeSpan.Zero);

    private const double Silent = -80;
    private const double Speech = -20;
    private const double NoiseFloor = -55; // inside the hysteresis band

    [Fact]
    public void Silence_shorter_than_the_window_does_not_stop()
    {
        var w = new RecordingWatchdog(silenceAutoStop: TimeSpan.FromSeconds(600));
        Assert.Null(w.Observe(TimeSpan.Zero, Silent, Silent, T0));
        Assert.Null(w.Observe(TimeSpan.FromSeconds(599), Silent, Silent, T0.AddSeconds(599)));
    }

    [Fact]
    public void Silence_for_the_whole_window_stops_with_a_silence_timeout()
    {
        var w = new RecordingWatchdog(silenceAutoStop: TimeSpan.FromSeconds(600));
        w.Observe(TimeSpan.Zero, Silent, Silent, T0);
        Assert.Equal(RecordingStopReason.SilenceTimeout,
            w.Observe(TimeSpan.FromSeconds(600), Silent, Silent, T0.AddSeconds(600)));
    }

    [Fact]
    public void Speech_on_either_channel_clears_the_episode()
    {
        var w = new RecordingWatchdog(silenceAutoStop: TimeSpan.FromSeconds(600));
        w.Observe(TimeSpan.Zero, Silent, Silent, T0);
        Assert.Null(w.Observe(TimeSpan.FromSeconds(300), Speech, Silent, T0.AddSeconds(300)));
        Assert.Null(w.SilentSince);
        // The clock restarts from the new onset, not from the original one.
        w.Observe(TimeSpan.FromSeconds(301), Silent, Silent, T0.AddSeconds(301));
        Assert.Null(w.Observe(TimeSpan.FromSeconds(900), Silent, Silent, T0.AddSeconds(900)));
    }

    [Fact]
    public void App_audio_alone_keeps_the_recording_alive()
    {
        // A participant listening in silence is the common case, and stopping on
        // it would truncate exactly the meetings people most need recorded.
        var w = new RecordingWatchdog(silenceAutoStop: TimeSpan.FromSeconds(600));
        w.Observe(TimeSpan.Zero, Silent, Speech, T0);
        Assert.Null(w.Observe(TimeSpan.FromSeconds(3600), Silent, Speech, T0.AddSeconds(3600)));
    }

    [Fact]
    public void The_hysteresis_band_neither_starts_nor_clears_the_clock()
    {
        // -55 dBFS is above the silence threshold and below the speech one. A
        // channel idling there is dead, so an episode in flight must survive it;
        // otherwise a faint hum would let a dead capture run forever.
        var w = new RecordingWatchdog(silenceAutoStop: TimeSpan.FromSeconds(600));
        w.Observe(TimeSpan.Zero, Silent, Silent, T0);
        Assert.Null(w.Observe(TimeSpan.FromSeconds(300), NoiseFloor, NoiseFloor, T0.AddSeconds(300)));
        Assert.Equal(T0, w.SilentSince);
        Assert.Equal(RecordingStopReason.SilenceTimeout,
            w.Observe(TimeSpan.FromSeconds(600), Silent, Silent, T0.AddSeconds(600)));
    }

    [Fact]
    public void The_hysteresis_band_alone_never_starts_the_clock()
    {
        var w = new RecordingWatchdog(silenceAutoStop: TimeSpan.FromSeconds(600));
        Assert.Null(w.Observe(TimeSpan.FromSeconds(900), NoiseFloor, NoiseFloor, T0.AddSeconds(900)));
        Assert.Null(w.SilentSince);
    }

    [Fact]
    public void Duration_ceiling_stops_a_recording_that_is_otherwise_healthy()
    {
        var w = new RecordingWatchdog(maxRecording: TimeSpan.FromSeconds(14400));
        Assert.Null(w.Observe(TimeSpan.FromSeconds(14399), Speech, Speech, T0));
        Assert.Equal(RecordingStopReason.MaxDurationExceeded,
            w.Observe(TimeSpan.FromSeconds(14400), Speech, Speech, T0));
    }

    [Fact]
    public void Over_long_and_silent_reports_the_duration_not_the_silence()
    {
        // Reporting a silence timeout here would send the user hunting for a
        // microphone fault that does not exist.
        var w = new RecordingWatchdog(
            silenceAutoStop: TimeSpan.FromSeconds(600), maxRecording: TimeSpan.FromSeconds(600));
        w.Observe(TimeSpan.Zero, Silent, Silent, T0);
        Assert.Equal(RecordingStopReason.MaxDurationExceeded,
            w.Observe(TimeSpan.FromSeconds(600), Silent, Silent, T0.AddSeconds(600)));
    }

    [Fact]
    public void Reset_forgets_the_episode_so_a_new_recording_starts_clean()
    {
        var w = new RecordingWatchdog(silenceAutoStop: TimeSpan.FromSeconds(600));
        w.Observe(TimeSpan.Zero, Silent, Silent, T0);
        w.Reset();
        Assert.Null(w.SilentSince);
        Assert.Null(w.Observe(TimeSpan.FromSeconds(600), Silent, Silent, T0.AddSeconds(600)));
    }

    [Theory]
    [InlineData(1, 120)]      // below the floor
    [InlineData(600, 600)]    // untouched
    [InlineData(99999, 7200)] // above the ceiling
    public void A_configured_window_is_clamped_exactly_as_macos_clamps_it(int requested, int expected)
    {
        Assert.Equal(TimeSpan.FromSeconds(expected),
            WatchdogPolicy.ClampSilenceAutoStop(TimeSpan.FromSeconds(requested)));
    }

    [Fact]
    public void The_warning_window_stays_far_below_the_stop_window()
    {
        // Collapsing these two deletes the "warn me that nothing is coming in"
        // behaviour of requirement 11 without failing any other test.
        Assert.True(WatchdogPolicy.SilenceWarning < WatchdogPolicy.SilenceAutoStop);
    }
}

/// <summary>
/// Asserts the Windows constants equal docs/WATCHDOG_PARITY.md, which is the
/// single source of truth shared with macOS and Android.
///
/// Three platforms cannot be kept in step by intent alone; the previous state of
/// this repository had Android's end grace at 1 second against macOS's 60 and
/// nothing anywhere said so. This test makes that class of drift a red build.
/// It parses the document rather than duplicating the numbers, so a table edit
/// that no implementation followed also fails.
/// </summary>
public class WatchdogParityTests
{
    private static readonly Lazy<IReadOnlyDictionary<string, double>> Table = new(Parse);

    private static string FindRepoRoot()
    {
        var dir = new DirectoryInfo(AppContext.BaseDirectory);
        while (dir is not null && !File.Exists(Path.Combine(dir.FullName, "docs", "WATCHDOG_PARITY.md")))
        {
            dir = dir.Parent;
        }

        Assert.True(dir is not null,
            "docs/WATCHDOG_PARITY.md not found above " + AppContext.BaseDirectory +
            " — the parity table is the source of truth and this test cannot run without it");
        return dir!.FullName;
    }

    private static IReadOnlyDictionary<string, double> Parse()
    {
        var path = Path.Combine(FindRepoRoot(), "docs", "WATCHDOG_PARITY.md");
        var values = new Dictionary<string, double>();
        // | `NAME` | 123（note） | ... -- the value cell may carry a Chinese
        // gloss after the number, which is why this stops at the first token.
        var row = new Regex(@"^\|\s*`([A-Z_]+)`\s*\|\s*(-?\d+(?:\.\d+)?)");
        foreach (var line in File.ReadAllLines(path))
        {
            var match = row.Match(line);
            if (match.Success)
            {
                values[match.Groups[1].Value] = double.Parse(
                    match.Groups[2].Value, System.Globalization.CultureInfo.InvariantCulture);
            }
        }

        // Evidence before verdict: if the parse silently produced nothing, every
        // assertion below would pass vacuously against an empty table.
        Assert.True(values.Count >= 11,
            $"parsed only {values.Count} constants from docs/WATCHDOG_PARITY.md; " +
            "the table format changed and this guard stopped measuring anything");
        return values;
    }

    private static double Documented(string name)
    {
        Assert.True(Table.Value.ContainsKey(name),
            $"docs/WATCHDOG_PARITY.md has no row for {name}");
        return Table.Value[name];
    }

    [Fact]
    public void Start_confirmations_match_the_table() =>
        Assert.Equal(WatchdogPolicy.StartConfirmations, Documented("START_CONFIRMATIONS"));

    [Fact]
    public void Redetect_cooldown_matches_the_table() =>
        Assert.Equal(Documented("REDETECT_COOLDOWN_SECONDS"), WatchdogPolicy.RedetectCooldown.TotalSeconds);

    [Fact]
    public void End_grace_matches_the_table() =>
        Assert.Equal(Documented("END_GRACE_SECONDS"), WatchdogPolicy.EndGrace.TotalSeconds);

    [Fact]
    public void Poll_interval_matches_the_table() =>
        Assert.Equal(Documented("POLL_INTERVAL_SECONDS"), WatchdogPolicy.PollInterval.TotalSeconds);

    [Fact]
    public void Silence_threshold_matches_the_table() =>
        Assert.Equal(WatchdogPolicy.SilenceThresholdDbfs, Documented("SILENCE_THRESHOLD_DBFS"));

    [Fact]
    public void Speech_threshold_matches_the_table() =>
        Assert.Equal(WatchdogPolicy.SpeechThresholdDbfs, Documented("SPEECH_THRESHOLD_DBFS"));

    [Fact]
    public void Silence_warning_window_matches_the_table() =>
        Assert.Equal(Documented("SILENCE_WARNING_SECONDS"), WatchdogPolicy.SilenceWarning.TotalSeconds);

    [Fact]
    public void Silence_auto_stop_window_matches_the_table() =>
        Assert.Equal(Documented("SILENCE_AUTO_STOP_SECONDS"), WatchdogPolicy.SilenceAutoStop.TotalSeconds);

    [Fact]
    public void Silence_auto_stop_clamps_match_the_table()
    {
        Assert.Equal(Documented("SILENCE_AUTO_STOP_MIN_SECONDS"), WatchdogPolicy.SilenceAutoStopMin.TotalSeconds);
        Assert.Equal(Documented("SILENCE_AUTO_STOP_MAX_SECONDS"), WatchdogPolicy.SilenceAutoStopMax.TotalSeconds);
    }

    [Fact]
    public void Max_recording_duration_matches_the_table() =>
        Assert.Equal(Documented("MAX_RECORDING_SECONDS"), WatchdogPolicy.MaxRecording.TotalSeconds);

    [Fact]
    public void The_detector_default_start_confirmations_come_from_the_policy() =>
        Assert.Equal(WatchdogPolicy.StartConfirmations, new MeetingDetectorOptions().StartConfirmations);

    [Fact]
    public void Every_stop_reason_in_the_table_exists_in_the_enum()
    {
        // The four names reach logs and notifications on three platforms;
        // renaming one on a single platform makes a support question
        // unanswerable, and nothing else would catch it.
        var documented = File.ReadAllText(Path.Combine(FindRepoRoot(), "docs", "WATCHDOG_PARITY.md"));
        var names = Enum.GetNames<RecordingStopReason>();
        Assert.Equal(4, names.Length);
        foreach (var name in names)
        {
            Assert.Contains($"`{name}`", documented);
        }
    }
}
