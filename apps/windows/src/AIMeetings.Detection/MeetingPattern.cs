using System.Text.RegularExpressions;

namespace AIMeetings.Detection;

/// <summary>
/// Pattern definition for detecting active meetings from window titles.
/// Windows port of the macOS <c>AppMeetingPattern</c>: <c>ownerNames</c> matched
/// against Cocoa owner names becomes <see cref="ProcessNames"/> matched against
/// Win32 process image names (without the .exe suffix).
/// </summary>
public sealed class MeetingPattern
{
    public string AppName { get; }

    /// <summary>Process image names, without extension, matched case-insensitively.</summary>
    public IReadOnlyList<string> ProcessNames { get; }

    /// <summary>A window title matching any of these means a meeting is in progress.</summary>
    public IReadOnlyList<Regex> MeetingPatterns { get; }

    /// <summary>
    /// A window title matching any of these is explicitly *not* a meeting. Idle
    /// patterns win over meeting patterns, because mis-recording a chat window is
    /// a privacy incident whereas a missed detection is merely an annoyance.
    /// </summary>
    public IReadOnlyList<Regex> IdlePatterns { get; }

    public int MinWindowWidth { get; }
    public int MinWindowHeight { get; }

    /// <summary>
    /// When true the app is only watched if the user opts in, because it is also
    /// a general-purpose app and auto-recording it would be a privacy surprise.
    /// </summary>
    public bool OptIn { get; }

    public MeetingPattern(
        string appName,
        IReadOnlyList<string> processNames,
        IReadOnlyList<string> meetingPatterns,
        IReadOnlyList<string>? idlePatterns = null,
        int minWindowWidth = 200,
        int minWindowHeight = 200,
        bool optIn = false)
    {
        AppName = appName;
        ProcessNames = processNames;
        MeetingPatterns = Compile(meetingPatterns);
        IdlePatterns = Compile(idlePatterns ?? []);
        MinWindowWidth = minWindowWidth;
        MinWindowHeight = minWindowHeight;
        OptIn = optIn;
    }

    private static Regex[] Compile(IReadOnlyList<string> patterns) =>
        [.. patterns.Select(p => new Regex(p, RegexOptions.Compiled | RegexOptions.CultureInvariant))];

    public bool MatchesProcess(string processName)
    {
        var trimmed = TrimExe(processName);
        return ProcessNames.Any(n => string.Equals(TrimExe(n), trimmed, StringComparison.OrdinalIgnoreCase));
    }

    private static string TrimExe(string name) =>
        name.EndsWith(".exe", StringComparison.OrdinalIgnoreCase) ? name[..^4] : name;

    /// <summary>
    /// Classifies a window title. Idle patterns are evaluated first and take
    /// precedence, mirroring the macOS <c>MeetingTitleMatcher</c>.
    /// </summary>
    public TitleClassification Classify(string title)
    {
        if (string.IsNullOrWhiteSpace(title))
        {
            return TitleClassification.Unknown;
        }

        if (IdlePatterns.Any(r => r.IsMatch(title)))
        {
            return TitleClassification.Idle;
        }

        if (MeetingPatterns.Any(r => r.IsMatch(title)))
        {
            return TitleClassification.Meeting;
        }

        return TitleClassification.Unknown;
    }
}

public enum TitleClassification
{
    Unknown,
    Idle,
    Meeting,
}
