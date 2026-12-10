using System.Text.Json;
using System.Text.Json.Serialization;
using AIMeetings.Detection;

namespace AIMeetings.App;

public sealed class AppSettings
{
    private static readonly JsonSerializerOptions JsonOptions = new()
    {
        WriteIndented = true,
        DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull,
        PropertyNamingPolicy = JsonNamingPolicy.CamelCase
    };

    public event EventHandler? Changed;

    public bool AutoRecord { get; set; } = true;
    public string[] WatchedApps { get; set; } = [.. MeetingPatterns.Defaults.Select(p => p.AppName)];
    public bool WatchObsidian { get; set; }
    public bool WatchBrowserMeetings { get; set; }
    public string RecordingsDirectory { get; set; } = AppPaths.Default().RecordingsDirectory;
    public string VaultRoot { get; set; } = string.Empty;
    public string? PreferredRenderDeviceId { get; set; }
    public string? PreferredCaptureDeviceId { get; set; }
    public double MinimumRecordingSeconds { get; set; } = 10;
    public bool StartAtLogin { get; set; }
    public bool ShowNotifications { get; set; } = true;
    public bool VerboseDiagnostics { get; set; }
    public string? FfmpegPath { get; set; }
    public int QueueControlPort { get; set; } = 9877;
    public string? PendingNoteRelativePath { get; set; }
    public double AsymmetricSilenceWarningSeconds { get; set; } = 90;

    /// <summary>
    /// Stop a recording whose mic and app channels have both been at the noise
    /// floor this long. Requirement 11's "long silence stops the recording":
    /// symmetric silence for ten minutes is never a quiet meeting, it is a dead
    /// mic or a lost tap, and letting it run fills the disk and then the queue
    /// with something that transcribes to nothing.
    ///
    /// Far above <see cref="AsymmetricSilenceWarningSeconds"/> on purpose --
    /// the warning fires early so the input can still be fixed mid-meeting,
    /// stopping is the last resort after it went unanswered. Values match
    /// docs/WATCHDOG_PARITY.md.
    /// </summary>
    public bool AutoStopOnSilence { get; set; } = true;
    public double SilenceAutoStopSeconds { get; set; } = 600;

    /// <summary>Hard ceiling on one recording, so a forgotten session cannot fill the disk.</summary>
    public double MaxRecordingSeconds { get; set; } = 14400;

    /// <summary>
    /// Show live captions while recording. Off by default: captions stream audio to Azure
    /// Speech continuously, which is a materially different privacy posture from a local
    /// recording that is uploaded once at the end, so it is opted into rather than out of.
    /// </summary>
    public bool LiveCaptions { get; set; }

    /// <summary>
    /// Recognition language for captions. Empty means "whatever the queue has configured
    /// for transcription", so captions and the final transcript agree by default.
    /// </summary>
    public string? CaptionLocale { get; set; }

    public bool CaptionMicrophoneChannel { get; set; } = true;
    public bool CaptionMeetingAudioChannel { get; set; } = true;
    public int CaptionHistoryLines { get; set; } = 3;
    public int CaptionOpacityPercent { get; set; } = 85;

    /// <summary>
    /// In-meeting board: periodically send the latest recorded audio to the user's gateway.
    /// Off by default because it roughly doubles transcription cost and sends audio mid-meeting.
    /// </summary>
    public bool LiveBoardEnabled { get; set; }

    /// <summary>Screen watch: capture only the meeting window, in memory. Effective only with <see cref="LiveBoardEnabled"/>.</summary>
    public bool ScreenWatchEnabled { get; set; }
    public double LiveBoardIntervalMinutes { get; set; } = 4;
    public int ScreenWatchIntervalSeconds { get; set; } = 60;
    [JsonIgnore] public bool ScreenWatchEffective => LiveBoardEnabled && ScreenWatchEnabled;

    public static AppSettings Defaults(AppPaths paths) => new()
    {
        RecordingsDirectory = paths.RecordingsDirectory,
        VaultRoot = DefaultVaultRoot()
    };

    public static AppSettings Load(AppPaths paths)
    {
        Directory.CreateDirectory(paths.ConfigDirectory);
        if (!File.Exists(paths.SettingsPath))
        {
            var defaults = Defaults(paths);
            defaults.Save(paths);
            return defaults;
        }

        try
        {
            var loaded = JsonSerializer.Deserialize<AppSettings>(File.ReadAllText(paths.SettingsPath), JsonOptions) ?? Defaults(paths);
            loaded.Validate(paths);
            return loaded;
        }
        catch (JsonException)
        {
            var backup = paths.SettingsPath + ".corrupt-" + DateTimeOffset.UtcNow.ToString("yyyyMMddHHmmss");
            File.Copy(paths.SettingsPath, backup, overwrite: true);
            var defaults = Defaults(paths);
            defaults.Save(paths);
            return defaults;
        }
    }

    public void Save(AppPaths paths)
    {
        Validate(paths);
        Directory.CreateDirectory(paths.ConfigDirectory);
        Directory.CreateDirectory(RecordingsDirectory);
        var json = JsonSerializer.Serialize(this, JsonOptions);
        var temp = paths.SettingsPath + ".tmp";
        File.WriteAllText(temp, json);
        File.Move(temp, paths.SettingsPath, overwrite: true);
        Changed?.Invoke(this, EventArgs.Empty);
    }

    public string? ConsumePendingNoteRelativePath(AppPaths paths)
    {
        var value = string.IsNullOrWhiteSpace(PendingNoteRelativePath) ? null : PendingNoteRelativePath;
        if (value is not null)
        {
            PendingNoteRelativePath = null;
            Save(paths);
        }
        return value;
    }

    public IReadOnlyList<MeetingPattern> SelectedPatterns()
    {
        var names = WatchedApps.ToHashSet(StringComparer.OrdinalIgnoreCase);
        return [.. MeetingPatterns.All.Where(p => names.Contains(p.AppName))];
    }

    private static string DefaultVaultRoot() => Brand.DefaultOutputFolder();

    private void Validate(AppPaths paths)
    {
        var known = MeetingPatterns.All.Select(p => p.AppName).ToHashSet(StringComparer.OrdinalIgnoreCase);
        WatchedApps = [.. WatchedApps.Where(known.Contains).Distinct(StringComparer.OrdinalIgnoreCase)];
        if (WatchedApps.Length == 0)
        {
            WatchedApps = [.. MeetingPatterns.Defaults.Select(p => p.AppName)];
        }
        if (string.IsNullOrWhiteSpace(RecordingsDirectory))
        {
            RecordingsDirectory = paths.RecordingsDirectory;
        }
        MinimumRecordingSeconds = Math.Clamp(MinimumRecordingSeconds, 0, 3600);
        QueueControlPort = Math.Clamp(QueueControlPort, 1, 65535);
        AsymmetricSilenceWarningSeconds = Math.Clamp(AsymmetricSilenceWarningSeconds, 5, 3600);
        // Same clamp macOS applies on write (AppSettings.swift:256-260), so a
        // hand-edited config cannot produce a stop window one platform accepts
        // and another silently reinterprets.
        SilenceAutoStopSeconds = Math.Clamp(
            SilenceAutoStopSeconds,
            WatchdogPolicy.SilenceAutoStopMin.TotalSeconds,
            WatchdogPolicy.SilenceAutoStopMax.TotalSeconds);
        MaxRecordingSeconds = Math.Clamp(MaxRecordingSeconds, 60, 86400);
        CaptionHistoryLines = Math.Clamp(CaptionHistoryLines, 1, 8);
        // Below roughly a third the overlay stops being readable over a bright slide, and
        // a fully opaque bar hides whatever it covers.
        CaptionOpacityPercent = Math.Clamp(CaptionOpacityPercent, 30, 100);
        if (string.IsNullOrWhiteSpace(CaptionLocale)) CaptionLocale = null;
        LiveBoardIntervalMinutes = double.IsFinite(LiveBoardIntervalMinutes) ? Math.Clamp(LiveBoardIntervalMinutes, 1, 30) : 4;
        ScreenWatchIntervalSeconds = Math.Clamp(ScreenWatchIntervalSeconds, 15, 600);
        // Captions with neither channel enabled would open sockets, stream nothing, and
        // look like a broken feature rather than a disabled one.
        if (LiveCaptions && !CaptionMicrophoneChannel && !CaptionMeetingAudioChannel)
        {
            CaptionMicrophoneChannel = true;
            CaptionMeetingAudioChannel = true;
        }
    }
}
