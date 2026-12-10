using AIMeetings.Detection;

namespace AIMeetings.Detection.Tests;

/// <summary>Deterministic stand-ins so the state machine is testable without a desktop.</summary>
internal sealed class FakeWindows : IWindowEnumerator
{
    public List<WindowInfo> Windows { get; } = [];
    public Exception? Throw { get; set; }

    public IReadOnlyList<WindowInfo> GetVisibleWindows() =>
        Throw is not null ? throw Throw : Windows;

    public FakeWindows With(string process, string title, int width = 800, int height = 600, int pid = 42)
    {
        Windows.Add(new WindowInfo(1, title, pid, process, width, height));
        return this;
    }

    public void Clear() => Windows.Clear();
}

internal sealed class FakeMic : IMicrophoneUsageDetector
{
    public HashSet<string> Active { get; } = new(StringComparer.OrdinalIgnoreCase);
    public Exception? Throw { get; set; }

    public IReadOnlySet<string> GetActiveCaptureProcesses() =>
        Throw is not null ? throw Throw : Active;
}

public class MeetingPatternTests
{
    [Theory]
    [InlineData("Weekly Sync | Microsoft Teams", TitleClassification.Meeting)]
    [InlineData("Microsoft Teams", TitleClassification.Idle)]
    [InlineData("Microsoft Teams (work or school)", TitleClassification.Idle)]
    [InlineData("Chat | Microsoft Teams", TitleClassification.Idle)]
    [InlineData("Calendar | Microsoft Teams", TitleClassification.Idle)]
    [InlineData("Calls | Microsoft Teams", TitleClassification.Idle)]
    [InlineData("Something Else", TitleClassification.Unknown)]
    public void TeamsTitlesClassify(string title, TitleClassification expected) =>
        Assert.Equal(expected, MeetingPatterns.Teams.Classify(title));

    [Fact]
    public void IdlePatternsBeatMeetingPatterns()
    {
        // "Chat | Microsoft Teams" matches the meeting regex too; idle must win,
        // because recording a chat window is a privacy incident.
        Assert.Matches(@".+\s+\|\s+Microsoft Teams", "Chat | Microsoft Teams");
        Assert.Equal(TitleClassification.Idle, MeetingPatterns.Teams.Classify("Chat | Microsoft Teams"));
    }

    [Theory]
    [InlineData("Zoom Meeting", TitleClassification.Meeting)]
    [InlineData("Zoom Webinar", TitleClassification.Meeting)]
    [InlineData("Standup - Zoom", TitleClassification.Meeting)]
    [InlineData("Zoom", TitleClassification.Idle)]
    [InlineData("Zoom Workplace", TitleClassification.Idle)]
    public void ZoomTitlesClassify(string title, TitleClassification expected) =>
        Assert.Equal(expected, MeetingPatterns.Zoom.Classify(title));

    [Theory]
    [InlineData("产品评审 视频会议", TitleClassification.Meeting)]
    [InlineData("飞书会议", TitleClassification.Meeting)]
    [InlineData("Lark Meetings", TitleClassification.Meeting)]
    [InlineData("[会议] 周会", TitleClassification.Meeting)]
    [InlineData("飞书", TitleClassification.Idle)]
    [InlineData("消息", TitleClassification.Idle)]
    public void FeishuTitlesClassify(string title, TitleClassification expected) =>
        Assert.Equal(expected, MeetingPatterns.Feishu.Classify(title));

    [Theory]
    [InlineData("周会 - 腾讯会议", TitleClassification.Meeting)]
    [InlineData("会议中", TitleClassification.Meeting)]
    [InlineData("快速会议", TitleClassification.Meeting)]
    [InlineData("腾讯会议", TitleClassification.Idle)]
    [InlineData("VooV Meeting", TitleClassification.Idle)]
    public void TencentTitlesClassify(string title, TitleClassification expected) =>
        Assert.Equal(expected, MeetingPatterns.TencentMeeting.Classify(title));

    [Theory]
    [InlineData("视频通话", TitleClassification.Meeting)]
    [InlineData("语音通话", TitleClassification.Meeting)]
    [InlineData("通话中", TitleClassification.Meeting)]
    [InlineData("微信", TitleClassification.Idle)]
    [InlineData("WeChat", TitleClassification.Idle)]
    public void WeChatTitlesClassify(string title, TitleClassification expected) =>
        Assert.Equal(expected, MeetingPatterns.WeChat.Classify(title));

    [Theory]
    [InlineData("钉钉会议", TitleClassification.Meeting)]
    [InlineData("钉钉", TitleClassification.Idle)]
    public void DingTalkTitlesClassify(string title, TitleClassification expected) =>
        Assert.Equal(expected, MeetingPatterns.DingTalk.Classify(title));

    [Fact]
    public void EmptyTitleIsUnknown() =>
        Assert.Equal(TitleClassification.Unknown, MeetingPatterns.Teams.Classify("   "));

    /// <summary>
    /// Regression: captured verbatim from a live Chinese Teams client during
    /// porting. The macOS English-only idle list classified this chat window as a
    /// meeting, which would have recorded a private conversation.
    /// </summary>
    [Theory]
    [InlineData("聊天 | Alex Chen | Microsoft | davidzhang@contoso.com | Microsoft Teams")]
    [InlineData("Chat | Jane Doe | Contoso | jane@contoso.com | Microsoft Teams")]
    [InlineData("チャット | 山田 | Microsoft Teams")]
    [InlineData("채팅 | Kim | Microsoft Teams")]
    [InlineData("日历 | Microsoft Teams")]
    [InlineData("行事曆 | Microsoft Teams")]
    [InlineData("Kalender | Microsoft Teams")]
    [InlineData("Calendrier | Microsoft Teams")]
    [InlineData("Calendario | Microsoft Teams")]
    [InlineData("Календарь | Microsoft Teams")]
    [InlineData("Activity | Contoso | Microsoft Teams")]
    public void LocalizedTeamsChatWindowsAreNeverTreatedAsMeetings(string title) =>
        Assert.NotEqual(TitleClassification.Meeting, MeetingPatterns.Teams.Classify(title));

    [Fact]
    public void AnyTeamsTitleContainingAnEmailAddressIsIdle() =>
        Assert.Equal(
            TitleClassification.Idle,
            MeetingPatterns.Teams.Classify("Weekly Sync | someone@contoso.com | Microsoft Teams"));

    [Fact]
    public void TeamsTitlesWithMultipleSeparatorsAreIdle() =>
        Assert.Equal(
            TitleClassification.Idle,
            MeetingPatterns.Teams.Classify("A | B | Microsoft Teams"));

    [Theory]
    [InlineData("Weekly Sync | Microsoft Teams")]
    [InlineData("产品评审 | Microsoft Teams")]
    [InlineData("Q3 Planning | Microsoft Teams (work or school)")]
    [InlineData("Meeting in progress")]
    public void GenuineTeamsMeetingWindowsStillStart(string title) =>
        Assert.Equal(TitleClassification.Meeting, MeetingPatterns.Teams.Classify(title));

    [Theory]
    [InlineData("Teams", true)]
    [InlineData("teams", true)]
    [InlineData("Teams.exe", true)]
    [InlineData("ms-teams", true)]
    [InlineData("MS-TEAMS.EXE", true)]
    [InlineData("Zoom", false)]
    public void ProcessMatchingIsCaseAndExtensionInsensitive(string process, bool expected) =>
        Assert.Equal(expected, MeetingPatterns.Teams.MatchesProcess(process));

    [Fact]
    public void ObsidianAndBrowserAreOptInAndExcludedFromDefaults()
    {
        Assert.True(MeetingPatterns.Obsidian.OptIn);
        Assert.True(MeetingPatterns.BrowserMeet.OptIn);
        Assert.DoesNotContain(MeetingPatterns.Obsidian, MeetingPatterns.Defaults);
        Assert.DoesNotContain(MeetingPatterns.BrowserMeet, MeetingPatterns.Defaults);
        Assert.Contains(MeetingPatterns.Teams, MeetingPatterns.Defaults);
    }

    [Fact]
    public void EveryBuiltInAppIsResolvableByName()
    {
        foreach (var pattern in MeetingPatterns.All)
        {
            Assert.Same(pattern, MeetingPatterns.ForAppName(pattern.AppName));
            Assert.Same(pattern, MeetingPatterns.ForAppName(pattern.AppName.ToUpperInvariant()));
        }
    }

    [Fact]
    public void UnknownAppNameResolvesToNull() =>
        Assert.Null(MeetingPatterns.ForAppName("Skype"));

    [Fact]
    public void AllPatternsPortedFromMacOsArePresent()
    {
        string[] expected = ["Microsoft Teams", "Zoom", "Webex", "Feishu", "DingTalk", "WeChat", "TencentMeeting", "Obsidian"];
        foreach (var name in expected)
        {
            Assert.NotNull(MeetingPatterns.ForAppName(name));
        }
    }
}

public class MeetingDetectorTests
{
    private static MeetingDetector Build(
        FakeWindows windows,
        FakeMic mic,
        MeetingDetectorOptions? options = null) =>
        new(windows, mic, options ?? new MeetingDetectorOptions());

    [Fact]
    public void DoesNotStartBeforeConfirmationThreshold()
    {
        var windows = new FakeWindows().With("Teams", "Weekly Sync | Microsoft Teams");
        var detector = Build(windows, new FakeMic());

        Assert.Null(detector.Poll());     // first sighting only
        Assert.NotNull(detector.Poll());  // confirmed on the second
    }

    [Fact]
    public void RaisesStartedExactlyOnce()
    {
        var windows = new FakeWindows().With("Teams", "Weekly Sync | Microsoft Teams");
        var detector = Build(windows, new FakeMic());
        var started = 0;
        detector.MeetingStarted += (_, _) => started++;

        for (var i = 0; i < 6; i++)
        {
            detector.Poll();
        }

        Assert.Equal(1, started);
    }

    [Fact]
    public void CapturesTitleAndAppOnStart()
    {
        var windows = new FakeWindows().With("Zoom", "Standup - Zoom", pid: 77);
        var detector = Build(windows, new FakeMic());
        detector.Poll();
        var meeting = detector.Poll();

        Assert.NotNull(meeting);
        Assert.Equal("Zoom", meeting.AppName);
        Assert.Equal("Standup - Zoom", meeting.Title);
        Assert.Equal(77, meeting.ProcessId);
        Assert.Equal(DetectionSource.WindowTitle, meeting.Source);
    }

    [Fact]
    public void FlickeringCandidateNeverStarts()
    {
        var windows = new FakeWindows();
        var detector = Build(windows, new FakeMic());
        var started = 0;
        detector.MeetingStarted += (_, _) => started++;

        for (var i = 0; i < 10; i++)
        {
            windows.Clear();
            if (i % 2 == 0)
            {
                windows.With("Teams", "Weekly Sync | Microsoft Teams");
            }

            detector.Poll();
        }

        Assert.Equal(0, started);
    }

    [Fact]
    public void DoesNotStopUntilStopThresholdIsReached()
    {
        var windows = new FakeWindows().With("Teams", "Weekly Sync | Microsoft Teams");
        var detector = Build(windows, new FakeMic());
        detector.Poll();
        detector.Poll();
        Assert.NotNull(detector.Current);

        windows.Clear();
        detector.Poll();
        Assert.NotNull(detector.Current);
        detector.Poll();
        Assert.NotNull(detector.Current);
        detector.Poll();
        Assert.Null(detector.Current);
    }

    [Fact]
    public void TransientTitleLossDoesNotEndTheMeeting()
    {
        // Screen share and layout changes briefly retitle the window; a spurious
        // stop truncates a recording, which cannot be undone.
        var windows = new FakeWindows().With("Teams", "Weekly Sync | Microsoft Teams");
        var detector = Build(windows, new FakeMic());
        detector.Poll();
        detector.Poll();

        windows.Clear();
        detector.Poll();
        windows.With("Teams", "Weekly Sync | Microsoft Teams");
        detector.Poll();

        Assert.NotNull(detector.Current);
    }

    [Fact]
    public void RaisesEndedOnceWithTheMeetingThatEnded()
    {
        var windows = new FakeWindows().With("Zoom", "Standup - Zoom");
        var detector = Build(windows, new FakeMic());
        detector.Poll();
        detector.Poll();

        DetectedMeeting? ended = null;
        var count = 0;
        detector.MeetingEnded += (_, m) => { ended = m; count++; };

        windows.Clear();
        for (var i = 0; i < 8; i++)
        {
            detector.Poll();
        }

        Assert.Equal(1, count);
        Assert.NotNull(ended);
        Assert.Equal("Zoom", ended.AppName);
    }

    [Fact]
    public void TitleChangeWithinTheSameAppDoesNotRestart()
    {
        var windows = new FakeWindows().With("Teams", "Weekly Sync | Microsoft Teams");
        var detector = Build(windows, new FakeMic());
        var started = 0;
        var ended = 0;
        detector.MeetingStarted += (_, _) => started++;
        detector.MeetingEnded += (_, _) => ended++;

        detector.Poll();
        detector.Poll();

        windows.Clear();
        windows.With("Teams", "Screen sharing | Microsoft Teams");
        detector.Poll();
        detector.Poll();

        Assert.Equal(1, started);
        Assert.Equal(0, ended);
    }

    [Fact]
    public void IdleWindowNeverStarts()
    {
        var windows = new FakeWindows().With("Teams", "Chat | Microsoft Teams");
        var detector = Build(windows, new FakeMic());
        for (var i = 0; i < 5; i++)
        {
            detector.Poll();
        }

        Assert.Null(detector.Current);
    }

    [Fact]
    public void WindowsSmallerThanTheMinimumAreIgnored()
    {
        // Notification toasts and thumbnails carry meeting titles but are tiny.
        var windows = new FakeWindows().With("Teams", "Weekly Sync | Microsoft Teams", width: 120, height: 60);
        var detector = Build(windows, new FakeMic());
        for (var i = 0; i < 5; i++)
        {
            detector.Poll();
        }

        Assert.Null(detector.Current);
    }

    [Fact]
    public void UnwatchedProcessIsIgnored()
    {
        var windows = new FakeWindows().With("notepad", "Weekly Sync | Microsoft Teams");
        var detector = Build(windows, new FakeMic());
        for (var i = 0; i < 5; i++)
        {
            detector.Poll();
        }

        Assert.Null(detector.Current);
    }

    [Fact]
    public void OptInAppIsIgnoredUnlessExplicitlyWatched()
    {
        var windows = new FakeWindows().With("Obsidian", "notes - vault - Obsidian v1.5");
        var detector = Build(windows, new FakeMic());
        for (var i = 0; i < 5; i++)
        {
            detector.Poll();
        }

        Assert.Null(detector.Current);

        var opted = Build(windows, new FakeMic(), new MeetingDetectorOptions
        {
            Patterns = [MeetingPatterns.Obsidian],
        });
        opted.Poll();
        Assert.NotNull(opted.Poll());
    }

    [Fact]
    public void MicrophoneFallbackStartsWeakTitledApps()
    {
        var windows = new FakeWindows();
        var mic = new FakeMic();
        mic.Active.Add("WeChat");
        var detector = Build(windows, mic);

        detector.Poll();
        var meeting = detector.Poll();

        Assert.NotNull(meeting);
        Assert.Equal("WeChat", meeting.AppName);
        Assert.Equal(DetectionSource.MicrophoneUsage, meeting.Source);
    }

    [Fact]
    public void MicrophoneFallbackDoesNotFireWhenTheWindowIsExplicitlyIdle()
    {
        // WeChat open on the chat list while the mic is held by a voice message
        // is not a call.
        var windows = new FakeWindows().With("WeChat", "微信");
        var mic = new FakeMic();
        mic.Active.Add("WeChat");
        var detector = Build(windows, mic);

        for (var i = 0; i < 5; i++)
        {
            detector.Poll();
        }

        Assert.Null(detector.Current);
    }

    [Fact]
    public void MicrophoneFallbackIsLimitedToTheAllowList()
    {
        // Teams holding the mic is not on its own evidence of a meeting.
        var mic = new FakeMic();
        mic.Active.Add("Teams");
        var detector = Build(new FakeWindows(), mic);

        for (var i = 0; i < 5; i++)
        {
            detector.Poll();
        }

        Assert.Null(detector.Current);
    }

    [Fact]
    public void MicrophoneFallbackCanBeDisabled()
    {
        var mic = new FakeMic();
        mic.Active.Add("WeChat");
        var detector = Build(new FakeWindows(), mic, new MeetingDetectorOptions { UseMicrophoneFallback = false });

        for (var i = 0; i < 5; i++)
        {
            detector.Poll();
        }

        Assert.Null(detector.Current);
    }

    [Fact]
    public void WindowTitleWinsOverMicrophoneFallback()
    {
        var windows = new FakeWindows().With("Zoom", "Standup - Zoom");
        var mic = new FakeMic();
        mic.Active.Add("WeChat");
        var detector = Build(windows, mic);

        detector.Poll();
        var meeting = detector.Poll();

        Assert.NotNull(meeting);
        Assert.Equal("Zoom", meeting.AppName);
    }

    [Fact]
    public void EnumerationFailureDoesNotThrow()
    {
        // A failed enumeration must never take the tray app down mid-meeting.
        var windows = new FakeWindows { Throw = new InvalidOperationException("boom") };
        var mic = new FakeMic { Throw = new UnauthorizedAccessException("denied") };
        var detector = Build(windows, mic);

        var exception = Record.Exception(() => detector.Poll());

        Assert.Null(exception);
        Assert.Null(detector.Current);
    }

    [Fact]
    public void ResetClearsEverythingWithoutRaisingEnded()
    {
        var windows = new FakeWindows().With("Teams", "Weekly Sync | Microsoft Teams");
        var detector = Build(windows, new FakeMic());
        detector.Poll();
        detector.Poll();

        var ended = 0;
        detector.MeetingEnded += (_, _) => ended++;
        detector.Reset();

        Assert.Null(detector.Current);
        Assert.Equal(0, ended);
    }

    [Fact]
    public void RestartsCleanlyAfterAMeetingEnds()
    {
        var windows = new FakeWindows().With("Zoom", "Standup - Zoom");
        var detector = Build(windows, new FakeMic());
        var started = 0;
        detector.MeetingStarted += (_, _) => started++;

        detector.Poll();
        detector.Poll();
        windows.Clear();
        for (var i = 0; i < 4; i++)
        {
            detector.Poll();
        }

        windows.With("Zoom", "Retro - Zoom");
        detector.Poll();
        detector.Poll();

        Assert.Equal(2, started);
        Assert.Equal("Retro - Zoom", detector.Current?.Title);
    }

    [Fact]
    public void ThresholdsAreConfigurable()
    {
        var windows = new FakeWindows().With("Teams", "Weekly Sync | Microsoft Teams");
        var detector = Build(windows, new FakeMic(), new MeetingDetectorOptions { StartConfirmations = 1 });

        Assert.NotNull(detector.Poll());
    }
}

public class MicrophoneUsageDetectorTests
{
    [Theory]
    [InlineData(@"C:#Program Files#Tencent#WeChat#WeChat.exe", "WeChat")]
    [InlineData(@"C:#Users#me#AppData#Local#Microsoft#Teams#current#Teams.exe", "Teams")]
    [InlineData("MSTeams_8wekyb3d8bbwe", "MSTeams")]
    [InlineData("Microsoft.SkypeApp_kzf8qxf38zg5c", "Microsoft.SkypeApp")]
    [InlineData(@"D:#apps#WeMeetApp.EXE", "WeMeetApp")]
    public void ExtractsProcessNameFromBothKeyShapes(string key, string expected) =>
        Assert.Equal(expected, MicrophoneUsageDetector.ExtractProcessName(key));

    [WindowsOnlyFact]
    public void ReadingTheRegistryNeverThrows()
    {
        var detector = new MicrophoneUsageDetector();
        var exception = Record.Exception(() => detector.GetActiveCaptureProcesses());
        Assert.Null(exception);
    }
}

public class Win32WindowEnumeratorTests
{
    [WindowsOnlyFact]
    public void EnumeratesRealWindowsWithoutThrowing()
    {
        var enumerator = new Win32WindowEnumerator();
        var windows = enumerator.GetVisibleWindows();

        // Any desktop session has at least one titled top-level window.
        Assert.NotNull(windows);
        Assert.All(windows, w =>
        {
            Assert.False(string.IsNullOrEmpty(w.Title));
            Assert.False(string.IsNullOrEmpty(w.ProcessName));
            Assert.True(w.ProcessId > 0);
        });
    }
}
