using System.Globalization;
using System.Text.Json;
using AIMeetings.Audio;
using Xunit;

namespace AIMeetings.Audio.Tests;

/// <summary>
/// The sidecar is built by string concatenation rather than a serializer, so the
/// usual guarantees do not apply. These tests pin the cases that would silently
/// produce a sidecar the Python queue cannot parse — which fails the recording
/// permanently rather than merely degrading it.
/// </summary>
public class SidecarRobustnessTests
{
    private static RecordingMetadata Meta(string title = "T", string app = "A",
        IReadOnlyList<string>? participants = null, string? note = null) =>
        new(title, app,
            DateTimeOffset.Parse("2026-08-09T10:00:00Z", CultureInfo.InvariantCulture),
            DateTimeOffset.Parse("2026-08-09T10:30:00Z", CultureInfo.InvariantCulture),
            participants, note);

    private static JsonDocument Parse(string json) => JsonDocument.Parse(json);

    [Theory]
    [InlineData(double.NaN)]
    [InlineData(double.PositiveInfinity)]
    [InlineData(double.NegativeInfinity)]
    public void NonFiniteMicDelayStillProducesParseableJson(double delay)
    {
        // JSON cannot express NaN/Infinity; .NET would emit a bare token and make
        // the entire sidecar unparseable.
        var json = RecordingSidecar.Serialize(Meta(), delay, "s_mix.flac", null, null);
        using var doc = Parse(json);
        Assert.Equal(0, doc.RootElement.GetProperty("micDelaySeconds").GetDouble());
    }

    [Theory]
    [InlineData(0.0, "0")]
    [InlineData(0.488, "0.488")]
    [InlineData(-3.25, "-3.25")]
    [InlineData(0.0001, "0")]
    public void FiniteMicDelaysAreRenderedInvariantly(double delay, string expected) =>
        Assert.Equal(expected, RecordingSidecar.FormatDelay(delay));

    [Fact]
    public void MicDelayIsCultureInvariant()
    {
        // A comma decimal separator would produce "0,488" and invalid JSON.
        var original = Thread.CurrentThread.CurrentCulture;
        try
        {
            Thread.CurrentThread.CurrentCulture = new CultureInfo("de-DE");
            var json = RecordingSidecar.Serialize(Meta(), 0.488, "s_mix.flac", null, null);
            using var doc = Parse(json);
            Assert.Equal(0.488, doc.RootElement.GetProperty("micDelaySeconds").GetDouble(), 3);
            Assert.Contains("0.488", json, StringComparison.Ordinal);
        }
        finally
        {
            Thread.CurrentThread.CurrentCulture = original;
        }
    }

    [Fact]
    public void TimestampsAreCultureInvariantAndUtc()
    {
        var original = Thread.CurrentThread.CurrentCulture;
        try
        {
            // A non-Gregorian calendar would otherwise render a different year.
            Thread.CurrentThread.CurrentCulture = new CultureInfo("th-TH");
            var json = RecordingSidecar.Serialize(Meta(), 0.5, "s_mix.flac", null, null);
            using var doc = Parse(json);
            Assert.Equal("2026-08-09T10:00:00Z", doc.RootElement.GetProperty("startedAt").GetString());
            Assert.Equal("2026-08-09T10:30:00Z", doc.RootElement.GetProperty("stoppedAt").GetString());
        }
        finally
        {
            Thread.CurrentThread.CurrentCulture = original;
        }
    }

    [Theory]
    [InlineData("He said \"hi\"")]
    [InlineData(@"C:\path\to\file")]
    [InlineData("line1\nline2\ttab")]
    [InlineData("bell\u0007and\u0001control")]
    [InlineData("会议 🎉 <script>alert(1)</script>")]
    [InlineData("")]
    [InlineData("}{\"version\": 99")]
    public void HostileTitlesRoundTripExactly(string title)
    {
        var json = RecordingSidecar.Serialize(Meta(title), 0.5, "s_mix.flac", null, null);
        using var doc = Parse(json);
        Assert.Equal(title, doc.RootElement.GetProperty("title").GetString());
        Assert.Equal(2, doc.RootElement.GetProperty("version").GetInt32());
    }

    [Fact]
    public void HostileParticipantsRoundTripExactly()
    {
        string[] participants = ["a\"b", @"李四\x", "line\nbreak"];
        var json = RecordingSidecar.Serialize(Meta(participants: participants), 0.5, "s_mix.flac", null, null);
        using var doc = Parse(json);
        var actual = doc.RootElement.GetProperty("participants").EnumerateArray().Select(e => e.GetString()).ToArray();
        Assert.Equal(participants, actual);
    }

    [Fact]
    public void NoteRelativePathRoundTripsAndDefaultsToNull()
    {
        using (var doc = Parse(RecordingSidecar.Serialize(Meta(), 0.5, "s_mix.flac", null, null)))
        {
            Assert.Equal(JsonValueKind.Null, doc.RootElement.GetProperty("noteRelativePath").ValueKind);
        }

        using (var doc = Parse(RecordingSidecar.Serialize(Meta(note: "10 Inbox/a.md"), 0.5, "s_mix.flac", null, null)))
        {
            Assert.Equal("10 Inbox/a.md", doc.RootElement.GetProperty("noteRelativePath").GetString());
        }
    }

    [Fact]
    public void KeysAreAlphabeticallySortedAtEveryLevel()
    {
        // The macOS encoder uses .sortedKeys; the contract says sorted, so pin it.
        var json = RecordingSidecar.Serialize(Meta(), 0.5, "s_mix.flac", "s_app.flac", "s_mic.flac");
        using var doc = Parse(json);

        var top = doc.RootElement.EnumerateObject().Select(p => p.Name).ToList();
        Assert.Equal(top.OrderBy(k => k, StringComparer.Ordinal), top);
        Assert.Equal(
            ["appName", "files", "micDelaySeconds", "noteRelativePath", "participants", "startedAt", "stoppedAt", "title", "version"],
            top);

        var files = doc.RootElement.GetProperty("files").EnumerateObject().Select(p => p.Name).ToList();
        Assert.Equal(["app", "mic", "mix"], files);
    }

    [Fact]
    public void AbsentTracksAreNullAndMixIsAlwaysPresent()
    {
        var json = RecordingSidecar.Serialize(Meta(), 0.5, "s_mix.flac", null, null);
        using var doc = Parse(json);
        var files = doc.RootElement.GetProperty("files");
        Assert.Equal(JsonValueKind.Null, files.GetProperty("app").ValueKind);
        Assert.Equal(JsonValueKind.Null, files.GetProperty("mic").ValueKind);
        Assert.Equal("s_mix.flac", files.GetProperty("mix").GetString());
    }

    [Fact]
    public void SerializedShapeMatchesTheMacOsContractExactly()
    {
        var json = RecordingSidecar.Serialize(
            new RecordingMetadata("Weekly Sync", "Microsoft Teams",
                DateTimeOffset.Parse("2026-08-09T10:00:00Z", CultureInfo.InvariantCulture),
                DateTimeOffset.Parse("2026-08-09T10:03:00Z", CultureInfo.InvariantCulture)),
            0.123, "20260809_100000_mix.flac", "20260809_100000_app.flac", "20260809_100000_mic.flac");

        const string expected = """
{
  "appName": "Microsoft Teams",
  "files": {
    "app": "20260809_100000_app.flac",
    "mic": "20260809_100000_mic.flac",
    "mix": "20260809_100000_mix.flac"
  },
  "micDelaySeconds": 0.123,
  "noteRelativePath": null,
  "participants": [],
  "startedAt": "2026-08-09T10:00:00Z",
  "stoppedAt": "2026-08-09T10:03:00Z",
  "title": "Weekly Sync",
  "version": 2
}
""";
        Assert.Equal(expected.Replace("\r\n", "\n").Trim(), json.Replace("\r\n", "\n").Trim());
    }
}
