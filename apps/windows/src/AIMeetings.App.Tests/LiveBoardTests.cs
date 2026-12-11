using System.Buffers.Binary;
using System.Drawing;
using System.Globalization;
using System.Net;
using System.Text;
using System.Text.Json;
using AIMeetings.App;
using AIMeetings.Audio;
using AIMeetings.Detection;

namespace AIMeetings.App.Tests;

// All meeting data in this file is synthetic.
internal static class LiveSamples
{
    public const string Stem = "20261201_100000";
    public static readonly DateTimeOffset Start = new(2026, 12, 1, 10, 0, 0, TimeSpan.FromHours(8));

    public static AudioFrameEvent Frame(RecordingRole role, double atSeconds, int samples = 16_000, float value = 0.1f) =>
        new(role, Enumerable.Repeat(value, samples).ToArray(), 16_000, Start.AddSeconds(atSeconds));

    public static void Feed(LiveBoardUploader uploader, int fromSecond, int seconds)
    {
        for (var s = fromSecond; s < fromSecond + seconds; s++) uploader.Ingest(Frame(RecordingRole.App, s));
    }

    public static string CompanionJson(bool live, string title = "合成示例 · 会中画板") => JsonSerializer.Serialize(new
    {
        schema = MeetingCompanionDocument.Schema, title, app = "Teams", started = "2026-12-01T10:00:00+08:00", stem = Stem, live,
        state = new { topic = "预算", brief = "合成数据。", todos = new[] { new { who = "张大伟", what = "联系 davidzhang@contoso.com", due = "", at = "01:00" } } }
    });

    public static Bitmap Halves(bool vertical, int width = 640, int height = 360)
    {
        var bitmap = new Bitmap(width, height);
        using var g = Graphics.FromImage(bitmap);
        g.Clear(Color.Black);
        g.FillRectangle(Brushes.White, vertical ? new Rectangle(width / 2, 0, width / 2, height) : new Rectangle(0, height / 2, width, height / 2));
        return bitmap;
    }
}

internal sealed class FakeLiveClient : ILiveBoardClient
{
    private readonly object _sync = new();
    public List<LiveAudioUpload> Audio { get; } = [];
    public List<(string Stem, double At, byte[] Image, string ContentType)> Screens { get; } = [];
    public Queue<LiveBoardResponse> Responses { get; } = new();
    public TaskCompletionSource? Gate { get; set; }

    public async Task<LiveBoardResponse> PostAudioAsync(LiveAudioUpload upload, CancellationToken cancellationToken)
    {
        lock (_sync) Audio.Add(upload);
        if (Gate is { } gate) await gate.Task.WaitAsync(cancellationToken);
        return Next(new LiveBoardResponse(200, "updated", Count: 2));
    }

    public Task<LiveBoardResponse> PostScreenAsync(string stem, double atSeconds, byte[] image, string contentType, CancellationToken cancellationToken)
    {
        lock (_sync) Screens.Add((stem, atSeconds, image, contentType));
        return Task.FromResult(Next(new LiveBoardResponse(200, "noted", Count: 1)));
    }

    private LiveBoardResponse Next(LiveBoardResponse fallback) { lock (_sync) return Responses.Count > 0 ? Responses.Dequeue() : fallback; }
}

internal sealed class RecordingHandler(HttpStatusCode code, string body) : HttpMessageHandler
{
    public List<(Uri Uri, string? Authorization, string? ContentType, byte[] Body)> Requests { get; } = [];
    public bool Throw { get; set; }

    protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
    {
        var content = request.Content is null ? [] : await request.Content.ReadAsByteArrayAsync(cancellationToken);
        Requests.Add((request.RequestUri!, request.Headers.Authorization?.ToString(), request.Content?.Headers.ContentType?.MediaType, content));
        if (Throw) throw new HttpRequestException("synthetic failure");
        return new HttpResponseMessage(code) { Content = new StringContent(body, Encoding.UTF8, "application/json") };
    }
}

public sealed class LiveAudioMathTests
{
    [Fact]
    public void Wav_header_describes_16k_mono_16_bit_and_its_length()
    {
        var samples = Enumerable.Range(0, 16_000).Select(i => (short)(i - 8000)).ToArray();
        var wav = LiveAudioMath.BuildWav(samples);
        Assert.Equal(44 + 32_000, wav.Length);
        Assert.Equal("RIFF", Encoding.ASCII.GetString(wav, 0, 4));
        Assert.Equal(36 + 32_000, BinaryPrimitives.ReadInt32LittleEndian(wav.AsSpan(4)));
        Assert.Equal("WAVEfmt ", Encoding.ASCII.GetString(wav, 8, 8));
        Assert.Equal(16, BinaryPrimitives.ReadInt32LittleEndian(wav.AsSpan(16)));
        Assert.Equal(1, BinaryPrimitives.ReadInt16LittleEndian(wav.AsSpan(20)));
        Assert.Equal(1, BinaryPrimitives.ReadInt16LittleEndian(wav.AsSpan(22)));
        Assert.Equal(16_000, BinaryPrimitives.ReadInt32LittleEndian(wav.AsSpan(24)));
        Assert.Equal(32_000, BinaryPrimitives.ReadInt32LittleEndian(wav.AsSpan(28)));
        Assert.Equal(2, BinaryPrimitives.ReadInt16LittleEndian(wav.AsSpan(32)));
        Assert.Equal(16, BinaryPrimitives.ReadInt16LittleEndian(wav.AsSpan(34)));
        Assert.Equal("data", Encoding.ASCII.GetString(wav, 36, 4));
        Assert.Equal(32_000, BinaryPrimitives.ReadInt32LittleEndian(wav.AsSpan(40)));
        Assert.Equal(-8000, BinaryPrimitives.ReadInt16LittleEndian(wav.AsSpan(44)));
        Assert.Equal(7999, BinaryPrimitives.ReadInt16LittleEndian(wav.AsSpan(wav.Length - 2)));
    }

    [Fact]
    public void Empty_wav_is_a_bare_header()
    {
        var wav = LiveAudioMath.BuildWav([]);
        Assert.Equal(44, wav.Length);
        Assert.Equal(0, BinaryPrimitives.ReadInt32LittleEndian(wav.AsSpan(40)));
    }

    [Fact]
    public void Stereo_is_downmixed_and_quantised_with_clipping()
    {
        var pcm = LiveAudioMath.ToPcm16Mono([0.5f, -0.5f, 1f, 1f, 2f, 2f, -3f, -3f, float.NaN, 0f], 2, 16_000);
        Assert.Equal(new short[] { 0, short.MaxValue, short.MaxValue, -short.MaxValue, 0 }, pcm);
    }

    [Fact]
    public void Resampling_to_16k_keeps_the_duration()
    {
        Assert.InRange(LiveAudioMath.ToPcm16Mono(new float[48_000], 1, 48_000).Length, 15_990, 16_010);
        Assert.InRange(LiveAudioMath.ToPcm16Mono(new float[2 * 44_100], 2, 44_100).Length, 15_990, 16_010);
        Assert.Equal(16_000, LiveAudioMath.ToPcm16Mono(new float[16_000], 1, 16_000).Length);
    }

    [Fact]
    public void Roles_are_aligned_on_the_recording_clock_and_mixed_where_they_overlap()
    {
        var timeline = new LiveAudioTimeline(100_000);
        timeline.Append(RecordingRole.App, Enumerable.Repeat((short)1000, 16_000).ToArray(), LiveSamples.Start);
        timeline.Append(RecordingRole.Mic, Enumerable.Repeat((short)3000, 16_000).ToArray(), LiveSamples.Start.AddSeconds(0.5));
        Assert.Equal(24_000, timeline.Available);
        Assert.All(timeline.Read(0, 8000), s => Assert.Equal(1000, s));
        Assert.All(timeline.Read(8000, 16_000), s => Assert.Equal(2000, s));
        Assert.All(timeline.Read(16_000, 24_000), s => Assert.Equal(3000, s));
    }

    [Fact]
    public void Ring_is_bounded_and_keeps_only_the_latest_audio()
    {
        var timeline = new LiveAudioTimeline(1000);
        timeline.Append(RecordingRole.App, Enumerable.Range(0, 2500).Select(i => (short)i).ToArray(), LiveSamples.Start);
        Assert.Equal(2500, timeline.Available);
        Assert.Equal(1500, timeline.Earliest);
        var read = timeline.Read(0, 2500);
        Assert.Equal(1000, read.Length);
        Assert.Equal(1500, read[0]);
        Assert.Equal(2499, read[^1]);
    }
}

public sealed class LiveWindowPlannerTests
{
    private static long S(double seconds) => LiveWindowPlanner.Samples(seconds);

    [Fact]
    public void First_window_starts_at_zero()
    {
        var window = LiveWindowPlanner.Plan(0, S(240), 0)!.Value;
        Assert.Equal(0, window.StartSample);
        Assert.Equal(S(240), window.EndSample);
        Assert.Equal(0, window.OffsetSeconds);
    }

    [Fact]
    public void Later_windows_overlap_the_last_sent_end_by_20_seconds()
    {
        var window = LiveWindowPlanner.Plan(S(240), S(480), 0)!.Value;
        Assert.Equal(220, window.OffsetSeconds);
        Assert.Equal(260, window.DurationSeconds);
    }

    [Fact]
    public void Window_is_clamped_to_the_ring_and_to_the_upload_limit()
    {
        Assert.Equal(300, LiveWindowPlanner.Plan(S(240), S(480), S(300))!.Value.OffsetSeconds);
        var capped = LiveWindowPlanner.Plan(0, S(20 * 60), 0)!.Value;
        Assert.Equal(LiveWindowPlanner.MaxWindowSeconds, capped.DurationSeconds);
        Assert.True(44 + capped.DurationSeconds * 32_000 <= 32 * 1024 * 1024);
    }

    [Fact]
    public void Nothing_to_send_without_new_audio()
    {
        Assert.Null(LiveWindowPlanner.Plan(S(240), S(240.5), 0));
        Assert.Null(LiveWindowPlanner.Plan(0, 0, 0));
    }

    [Fact]
    public void Due_after_a_full_interval_or_before_the_window_outgrows_the_limit()
    {
        Assert.False(LiveWindowPlanner.IsDue(0, S(239), 4));
        Assert.True(LiveWindowPlanner.IsDue(0, S(240), 4));
        Assert.False(LiveWindowPlanner.IsDue(S(240), S(479), 4));
        Assert.True(LiveWindowPlanner.IsDue(S(240), S(480), 4));
        Assert.False(LiveWindowPlanner.IsDue(0, S(13 * 60), 30));
        Assert.True(LiveWindowPlanner.IsDue(0, S(LiveWindowPlanner.MaxWindowSeconds - LiveWindowPlanner.OverlapSeconds), 30));
    }

    [Fact]
    public void Ring_capacity_covers_a_full_window_plus_overlap()
    {
        Assert.True(LiveWindowPlanner.CapacityFor(4) >= S(4 * 60 + 20));
        Assert.True(LiveWindowPlanner.CapacityFor(30) >= S(LiveWindowPlanner.MaxWindowSeconds));
        Assert.True(LiveWindowPlanner.CapacityFor(30) * 2L < 64L * 1024 * 1024);
    }
}

public sealed class LiveBoardClientTests
{
    [Fact]
    public async Task Audio_upload_query_uses_invariant_offset_utc_start_and_bearer_token()
    {
        var previous = CultureInfo.CurrentCulture;
        CultureInfo.CurrentCulture = new CultureInfo("de-DE");
        try
        {
            using var handler = new RecordingHandler(HttpStatusCode.OK, """{"status":"updated","lines":12,"newLines":3,"updatedAt":"x","companion":"y"}""");
            using var client = new LiveBoardClient(() => new Uri("http://127.0.0.1:9877/"), () => "synthetic-token", handler);
            var wav = LiveAudioMath.BuildWav(new short[16]);
            var response = await client.PostAudioAsync(new LiveAudioUpload(LiveSamples.Stem, 220.5, "季度会 & 预算", "Teams", LiveSamples.Start, wav), CancellationToken.None);
            Assert.Equal(200, response.StatusCode);
            Assert.Equal("updated", response.Status);
            Assert.Equal(3, response.Count);
            var request = Assert.Single(handler.Requests);
            Assert.Equal("/v1/live-board/audio", request.Uri.AbsolutePath);
            var query = request.Uri.Query;
            Assert.Contains("stem=20261201_100000", query);
            Assert.Contains("offset=220.5&", query);
            Assert.Contains("title=%E5%AD%A3%E5%BA%A6%E4%BC%9A%20%26%20%E9%A2%84%E7%AE%97", request.Uri.AbsoluteUri);
            Assert.Contains("app=Teams", query);
            Assert.Contains("started=2026-12-01T02%3A00%3A00Z", request.Uri.AbsoluteUri);
            Assert.Equal("Bearer synthetic-token", request.Authorization);
            Assert.Equal("audio/wav", request.ContentType);
            Assert.Equal(wav, request.Body);
        }
        finally { CultureInfo.CurrentCulture = previous; }
    }

    [Fact]
    public void Offsets_are_formatted_without_culture_or_exponent()
    {
        var upload = new LiveAudioUpload("a", 0, "", "", LiveSamples.Start, []);
        Assert.Contains("offset=0&", LiveBoardClient.AudioPath(upload));
        Assert.Contains("offset=3600.125&", LiveBoardClient.AudioPath(upload with { OffsetSeconds = 3600.125 }));
        Assert.EndsWith("at=90.5", LiveBoardClient.ScreenPath("a", 90.5));
    }

    [Fact]
    public async Task Conflict_errors_and_network_failures_are_reported_as_status_only()
    {
        using var conflict = new RecordingHandler(HttpStatusCode.Conflict, """{"error":"live_board_disabled"}""");
        using var client = new LiveBoardClient(() => new Uri("http://127.0.0.1:9877/"), () => null, conflict);
        var response = await client.PostScreenAsync(LiveSamples.Stem, 1, [1, 2, 3], "image/jpeg", CancellationToken.None);
        Assert.Equal(409, response.StatusCode);
        Assert.True(response.Disabled);
        Assert.Null(conflict.Requests[0].Authorization);
        Assert.Equal("image/jpeg", conflict.Requests[0].ContentType);

        using var broken = new RecordingHandler(HttpStatusCode.OK, "{}") { Throw = true };
        using var failing = new LiveBoardClient(() => new Uri("http://127.0.0.1:9877/"), () => null, broken);
        Assert.Equal(0, (await failing.PostScreenAsync(LiveSamples.Stem, 1, [1], "image/jpeg", CancellationToken.None)).StatusCode);
    }

    [Fact]
    public void Busy_is_not_a_disabled_conflict()
    {
        Assert.False(new LiveBoardResponse(409, Error: "live_board_busy").Disabled);
        Assert.True(new LiveBoardResponse(409, Error: "screen_watch_disabled").Disabled);
    }
}

public sealed class LiveBoardUploaderTests
{
    private static AppSettings Settings(bool live = true) => new() { LiveBoardEnabled = live, LiveBoardIntervalMinutes = 1 };
    private static LiveBoardUploader Uploader(ILiveBoardClient client, AppSettings settings) => new(client, settings, checkInterval: Timeout.InfiniteTimeSpan);

    [Fact]
    public async Task Nothing_is_sent_when_the_live_board_is_off()
    {
        using var handler = new RecordingHandler(HttpStatusCode.OK, "{}");
        using var client = new LiveBoardClient(() => new Uri("http://127.0.0.1:9877/"), () => null, handler);
        using var uploader = Uploader(client, Settings(live: false));
        uploader.Start(LiveSamples.Stem, "合成会议", "Teams", LiveSamples.Start);
        LiveSamples.Feed(uploader, 0, 90);
        Assert.False(uploader.Active);
        Assert.Equal(LiveTickResult.NotRecording, await uploader.TickAsync(force: true));
        Assert.Empty(handler.Requests);
    }

    [Fact]
    public async Task Switching_off_mid_meeting_stops_sending()
    {
        var fake = new FakeLiveClient();
        var settings = Settings();
        using var uploader = Uploader(fake, settings);
        uploader.Start(LiveSamples.Stem, "合成会议", "Teams", LiveSamples.Start);
        LiveSamples.Feed(uploader, 0, 70);
        settings.LiveBoardEnabled = false;
        Assert.Equal(LiveTickResult.Disabled, await uploader.TickAsync());
        Assert.Empty(fake.Audio);
    }

    [Fact]
    public async Task Sends_first_window_from_zero_then_overlapping_windows_through_the_real_client()
    {
        using var handler = new RecordingHandler(HttpStatusCode.OK, """{"status":"updated","newLines":4}""");
        using var client = new LiveBoardClient(() => new Uri("http://127.0.0.1:9877/"), () => "t", handler);
        using var uploader = Uploader(client, Settings());
        uploader.Start(LiveSamples.Stem, "合成会议", "Teams", LiveSamples.Start);
        LiveSamples.Feed(uploader, 0, 59);
        Assert.Equal(LiveTickResult.NotDue, await uploader.TickAsync());
        LiveSamples.Feed(uploader, 59, 1);
        Assert.Equal(LiveTickResult.Sent, await uploader.TickAsync());
        LiveSamples.Feed(uploader, 60, 60);
        Assert.Equal(LiveTickResult.Sent, await uploader.TickAsync());
        Assert.Equal(2, handler.Requests.Count);
        Assert.Contains("offset=0&", handler.Requests[0].Uri.Query);
        Assert.Equal(44 + 60 * 32_000, handler.Requests[0].Body.Length);
        Assert.Contains("offset=40&", handler.Requests[1].Uri.Query);
        Assert.Equal(44 + 80 * 32_000, handler.Requests[1].Body.Length);
        Assert.Equal(2, uploader.Uploads);
    }

    [Fact]
    public async Task A_tick_during_an_upload_is_skipped_not_queued()
    {
        var fake = new FakeLiveClient { Gate = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously) };
        using var uploader = Uploader(fake, Settings());
        uploader.Start(LiveSamples.Stem, "合成会议", "Teams", LiveSamples.Start);
        LiveSamples.Feed(uploader, 0, 60);
        var first = uploader.TickAsync();
        Assert.Equal(LiveTickResult.SkippedInFlight, await uploader.TickAsync(force: true));
        fake.Gate.SetResult();
        Assert.Equal(LiveTickResult.Sent, await first);
        Assert.Single(fake.Audio);
        Assert.Equal(1, uploader.SkippedInFlight);
    }

    [Fact]
    public async Task Disabled_conflict_stops_sending_for_this_meeting_without_retrying()
    {
        var fake = new FakeLiveClient();
        fake.Responses.Enqueue(new LiveBoardResponse(409, Error: "live_board_disabled"));
        using var uploader = Uploader(fake, Settings());
        uploader.Start(LiveSamples.Stem, "合成会议", "Teams", LiveSamples.Start);
        LiveSamples.Feed(uploader, 0, 60);
        Assert.Equal(LiveTickResult.Halted, await uploader.TickAsync());
        LiveSamples.Feed(uploader, 60, 120);
        Assert.Equal(LiveTickResult.Halted, await uploader.TickAsync(force: true));
        Assert.Single(fake.Audio);
        Assert.Equal(1, uploader.DisabledResponses);
        Assert.Equal(1, uploader.Failures);

        // The next recording starts fresh.
        uploader.Start("20261201_110000", "合成会议", "Teams", LiveSamples.Start);
        LiveSamples.Feed(uploader, 0, 60);
        Assert.Equal(LiveTickResult.Sent, await uploader.TickAsync());
    }

    [Fact]
    public async Task Busy_or_failed_uploads_are_counted_and_resent_from_the_same_point_next_time()
    {
        var fake = new FakeLiveClient();
        fake.Responses.Enqueue(new LiveBoardResponse(409, Error: "live_board_busy"));
        fake.Responses.Enqueue(new LiveBoardResponse(502, Error: "upstream"));
        using var uploader = Uploader(fake, Settings());
        uploader.Start(LiveSamples.Stem, "合成会议", "Teams", LiveSamples.Start);
        LiveSamples.Feed(uploader, 0, 60);
        Assert.Equal(LiveTickResult.Failed, await uploader.TickAsync());
        Assert.Equal(LiveTickResult.Failed, await uploader.TickAsync());
        Assert.Equal(LiveTickResult.Sent, await uploader.TickAsync());
        Assert.All(fake.Audio, a => Assert.Equal(0, a.OffsetSeconds));
        Assert.Equal(2, uploader.Failures);
    }

    [Fact]
    public async Task Upload_carries_the_recorder_stem_and_meeting_details()
    {
        var fake = new FakeLiveClient();
        using var uploader = Uploader(fake, Settings());
        uploader.Start(LiveSamples.Stem, "合成会议", "Zoom", LiveSamples.Start);
        LiveSamples.Feed(uploader, 0, 60);
        await uploader.TickAsync();
        var upload = Assert.Single(fake.Audio);
        Assert.Equal((LiveSamples.Stem, "合成会议", "Zoom", LiveSamples.Start), (upload.Stem, upload.Title, upload.App, upload.Started));
    }

    [Theory]
    [InlineData("")]
    [InlineData("_starts_with_underscore")]
    [InlineData("has space")]
    [InlineData("../escape")]
    public async Task Stems_the_runtime_rejects_are_never_sent(string stem)
    {
        var fake = new FakeLiveClient();
        using var uploader = Uploader(fake, Settings());
        uploader.Start(stem, "合成会议", "Teams", LiveSamples.Start);
        Assert.False(uploader.Active);
        Assert.Equal(LiveTickResult.NotRecording, await uploader.TickAsync(force: true));
    }

    [Fact]
    public async Task Stop_ends_the_meeting()
    {
        var fake = new FakeLiveClient();
        using var uploader = Uploader(fake, Settings());
        uploader.Start(LiveSamples.Stem, "合成会议", "Teams", LiveSamples.Start);
        LiveSamples.Feed(uploader, 0, 60);
        uploader.Stop();
        Assert.Equal(LiveTickResult.NotRecording, await uploader.TickAsync(force: true));
        Assert.Empty(fake.Audio);
    }

    [Fact]
    public void Log_tokens_from_the_server_are_restricted_to_identifiers()
    {
        Assert.Equal("live_board_busy", LiveBoardUploader.Safe("live_board_busy"));
        Assert.Equal("-", LiveBoardUploader.Safe("会议内容 leak"));
        Assert.Equal("-", LiveBoardUploader.Safe(null));
    }
}

public sealed class ScreenImageMathTests
{
    [Theory]
    [InlineData(2560, 1440, 1280, 720)]
    [InlineData(1440, 2560, 720, 1280)]
    [InlineData(800, 600, 800, 600)]
    [InlineData(1280, 1024, 1280, 1024)]
    [InlineData(3000, 10, 1280, 4)]
    [InlineData(10, 5000, 3, 1280)]
    public void Downscale_fits_the_long_edge(int w, int h, int ew, int eh) =>
        Assert.Equal(new Size(ew, eh), ScreenImageMath.FitWithin(w, h));

    [Fact]
    public void Thumbnail_hash_tolerates_noise_but_not_a_new_slide()
    {
        var a = Enumerable.Range(0, 576).Select(i => (byte)(i % 32 < 16 ? 20 : 220)).ToArray();
        var noisy = a.Select((v, i) => (byte)(i % 97 == 0 ? v + 3 : v)).ToArray();
        var b = Enumerable.Range(0, 576).Select(i => (byte)(i / 32 < 9 ? 20 : 220)).ToArray();
        Assert.Equal(9, ScreenImageMath.Hash(a).Length);
        Assert.Equal(0, ScreenImageMath.Distance(ScreenImageMath.Hash(a), ScreenImageMath.Hash(a)));
        Assert.True(ScreenImageMath.Distance(ScreenImageMath.Hash(a), ScreenImageMath.Hash(noisy)) <= ScreenWatcher.DuplicateDistance);
        Assert.True(ScreenImageMath.Distance(ScreenImageMath.Hash(a), ScreenImageMath.Hash(b)) > 100);
        Assert.True(ScreenImageMath.IsBlank(Enumerable.Repeat((byte)0, 576).ToArray()));
        Assert.False(ScreenImageMath.IsBlank(a));
    }

    [Fact]
    public void Gray_thumbnail_is_32_by_18()
    {
        CompanionSamples.Sta(() =>
        {
            using var bitmap = LiveSamples.Halves(vertical: true);
            var gray = ScreenImageMath.GrayThumbnail(bitmap);
            Assert.Equal(32 * 18, gray.Length);
            Assert.True(gray[9 * 32 + 2] < 30);
            Assert.True(gray[9 * 32 + 29] > 225);
        });
    }

    [Fact]
    public void Jpeg_is_downscaled_and_encoded_in_memory()
    {
        CompanionSamples.Sta(() =>
        {
            using var bitmap = LiveSamples.Halves(vertical: true, 2560, 1440);
            var jpeg = ScreenImageMath.EncodeJpeg(bitmap);
            Assert.Equal(0xFF, jpeg[0]);
            Assert.Equal(0xD8, jpeg[1]);
            using var stream = new MemoryStream(jpeg);
            using var decoded = Image.FromStream(stream);
            Assert.Equal(new Size(1280, 720), decoded.Size);
        });
    }
}

public sealed class ScreenWatcherTests
{
    private sealed class FakeLocator(nint handle) : IMeetingWindowLocator
    {
        public int Calls;
        public nint Find(DetectedMeeting meeting) { Calls++; return handle; }
    }

    private sealed class FakeImages(Func<Bitmap?> next) : IWindowImageSource
    {
        public List<Bitmap> Captured { get; } = [];
        public Bitmap? Capture(nint window) { var b = next(); if (b is not null) Captured.Add(b); return b; }
    }

    private static readonly DetectedMeeting Meeting = new("Teams", "合成会议 | Microsoft Teams", 4242, DetectionSource.WindowTitle);
    private static AppSettings Settings(bool live = true, bool screen = true) => new() { LiveBoardEnabled = live, ScreenWatchEnabled = screen };

    private static ScreenWatcher Watcher(ILiveBoardClient client, AppSettings settings, IMeetingWindowLocator locator, IWindowImageSource images) =>
        new(client, settings, locator, images, now: () => LiveSamples.Start.AddSeconds(90.5), timerEnabled: false);

    [Theory]
    [InlineData(false, true)]
    [InlineData(true, false)]
    public void Screen_watch_needs_both_switches(bool live, bool screen)
    {
        CompanionSamples.Sta(() =>
        {
            var fake = new FakeLiveClient();
            var locator = new FakeLocator(1);
            using var watcher = Watcher(fake, Settings(live, screen), locator, new FakeImages(() => LiveSamples.Halves(true)));
            watcher.Start(LiveSamples.Stem, Meeting, LiveSamples.Start);
            Assert.Equal(ScreenTickResult.NotRecording, watcher.TickAsync().GetAwaiter().GetResult());
            Assert.Equal(0, locator.Calls);
            Assert.Empty(fake.Screens);
        });
    }

    [Fact]
    public void Sends_a_jpeg_then_skips_an_unchanged_window_and_disposes_every_capture()
    {
        CompanionSamples.Sta(() =>
        {
            var fake = new FakeLiveClient();
            var vertical = true;
            var images = new FakeImages(() => LiveSamples.Halves(vertical, 1920, 1080));
            using var watcher = Watcher(fake, Settings(), new FakeLocator(1), images);
            watcher.Start(LiveSamples.Stem, Meeting, LiveSamples.Start);
            Assert.Equal(ScreenTickResult.Sent, watcher.TickAsync().GetAwaiter().GetResult());
            Assert.Equal(ScreenTickResult.Duplicate, watcher.TickAsync().GetAwaiter().GetResult());
            vertical = false;
            Assert.Equal(ScreenTickResult.Sent, watcher.TickAsync().GetAwaiter().GetResult());
            Assert.Equal(2, fake.Screens.Count);
            Assert.Equal(LiveSamples.Stem, fake.Screens[0].Stem);
            Assert.Equal(90.5, fake.Screens[0].At);
            Assert.Equal("image/jpeg", fake.Screens[0].ContentType);
            Assert.True(fake.Screens[0].Image.Length <= ScreenWatcher.MaxUploadBytes);
            Assert.Equal(1, watcher.Duplicates);
            Assert.Equal(3, images.Captured.Count);
            Assert.All(images.Captured, b => Assert.Throws<ArgumentException>(() => b.Width));
        });
    }

    [Fact]
    public void No_window_or_no_capture_or_a_blank_frame_sends_nothing()
    {
        CompanionSamples.Sta(() =>
        {
            var fake = new FakeLiveClient();
            var noWindowImages = new FakeImages(() => LiveSamples.Halves(true));
            using (var watcher = Watcher(fake, Settings(), new FakeLocator(0), noWindowImages))
            {
                watcher.Start(LiveSamples.Stem, Meeting, LiveSamples.Start);
                Assert.Equal(ScreenTickResult.NoWindow, watcher.TickAsync().GetAwaiter().GetResult());
            }
            Assert.Empty(noWindowImages.Captured);
            using (var watcher = Watcher(fake, Settings(), new FakeLocator(1), new FakeImages(() => null)))
            {
                watcher.Start(LiveSamples.Stem, Meeting, LiveSamples.Start);
                Assert.Equal(ScreenTickResult.NotCaptured, watcher.TickAsync().GetAwaiter().GetResult());
            }
            using (var watcher = Watcher(fake, Settings(), new FakeLocator(1), new FakeImages(() => new Bitmap(320, 180))))
            {
                watcher.Start(LiveSamples.Stem, Meeting, LiveSamples.Start);
                Assert.Equal(ScreenTickResult.Blank, watcher.TickAsync().GetAwaiter().GetResult());
            }
            Assert.Empty(fake.Screens);
        });
    }

    [Fact]
    public void Disabled_conflict_stops_screen_watch_for_this_meeting()
    {
        CompanionSamples.Sta(() =>
        {
            var fake = new FakeLiveClient();
            fake.Responses.Enqueue(new LiveBoardResponse(409, Error: "screen_watch_disabled"));
            var vertical = true;
            using var watcher = Watcher(fake, Settings(), new FakeLocator(1), new FakeImages(() => LiveSamples.Halves(vertical = !vertical)));
            watcher.Start(LiveSamples.Stem, Meeting, LiveSamples.Start);
            Assert.Equal(ScreenTickResult.Halted, watcher.TickAsync().GetAwaiter().GetResult());
            Assert.Equal(ScreenTickResult.Halted, watcher.TickAsync().GetAwaiter().GetResult());
            Assert.Single(fake.Screens);
            Assert.Equal(1, watcher.DisabledResponses);
        });
    }

    [Fact]
    public void Locator_picks_only_the_meeting_process_window_and_never_the_desktop()
    {
        WindowInfo W(nint h, string title, int pid, int w = 1200, int hgt = 800) => new(h, title, pid, "ms-teams", w, hgt);
        var windows = new[]
        {
            W(1, "其他窗口", 100), W(2, "聊天 | Microsoft Teams", 4242, 900, 600), W(3, "合成会议 | Microsoft Teams", 4242, 400, 300),
            W(4, "大窗口", 4242, 1600, 900), W(5, "通知", 4242, 120, 80)
        };
        Assert.Equal(3, Win32MeetingWindowLocator.Choose(windows, Meeting));
        Assert.Equal(4, Win32MeetingWindowLocator.Choose(windows, Meeting with { Title = "标题已变化" }));
        Assert.Equal(nint.Zero, Win32MeetingWindowLocator.Choose(windows, Meeting with { ProcessId = 0 }));
        Assert.Equal(nint.Zero, Win32MeetingWindowLocator.Choose(windows, Meeting with { ProcessId = 999 }));
        Assert.Equal(nint.Zero, Win32MeetingWindowLocator.Choose(windows, Meeting with { AppName = "BrowserMeet", Title = "Inbox" }));
        Assert.Equal(nint.Zero, Win32MeetingWindowLocator.Choose(windows, Meeting with { AppName = "Obsidian" }));

        // Multi-process meeting app (e.g. Microsoft Teams WebView2 spawning a larger sibling window for screen sharing)
        var siblingWindows = new[]
        {
            W(6, "聊天 | Microsoft Teams", 4242, 900, 600),
            W(7, "共享屏幕 | Microsoft Teams", 8888, 1600, 900)
        };
        Assert.Equal(7, Win32MeetingWindowLocator.Choose(siblingWindows, new DetectedMeeting("Microsoft Teams", "会议 | Microsoft Teams", 4242, DetectionSource.WindowTitle)));
    }
}

public sealed class LiveBoardSettingsTests
{
    [Fact]
    public void Live_board_and_screen_watch_are_off_by_default()
    {
        using var d = TestDir.Create();
        var s = AppSettings.Load(new AppPaths(d.Path));
        Assert.False(s.LiveBoardEnabled);
        Assert.False(s.ScreenWatchEnabled);
        Assert.False(s.ScreenWatchEffective);
        Assert.Equal(4, s.LiveBoardIntervalMinutes);
        Assert.Equal(60, s.ScreenWatchIntervalSeconds);
    }

    [Fact]
    public void Screen_watch_only_takes_effect_with_the_live_board()
    {
        var s = new AppSettings { ScreenWatchEnabled = true };
        Assert.False(s.ScreenWatchEffective);
        s.LiveBoardEnabled = true;
        Assert.True(s.ScreenWatchEffective);
    }

    [Theory]
    [InlineData(0.2, 1)]
    [InlineData(99, 30)]
    [InlineData(double.NaN, 4)]
    [InlineData(7, 7)]
    public void Live_interval_is_clamped(double value, double expected)
    {
        using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Defaults(p);
        s.LiveBoardIntervalMinutes = value; s.Save(p);
        Assert.Equal(expected, AppSettings.Load(p).LiveBoardIntervalMinutes);
    }

    [Theory]
    [InlineData(1, 15)]
    [InlineData(9999, 600)]
    [InlineData(45, 45)]
    public void Screen_interval_is_clamped(int value, int expected)
    {
        using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Defaults(p);
        s.ScreenWatchIntervalSeconds = value; s.Save(p);
        Assert.Equal(expected, AppSettings.Load(p).ScreenWatchIntervalSeconds);
    }

    [Fact]
    public void Switches_round_trip()
    {
        using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Defaults(p);
        s.LiveBoardEnabled = true; s.ScreenWatchEnabled = true; s.Save(p);
        var loaded = AppSettings.Load(p);
        Assert.True(loaded.LiveBoardEnabled);
        Assert.True(loaded.ScreenWatchEffective);
    }

    [Fact]
    public async Task Frames_are_published_for_the_live_board_and_the_stem_is_exposed()
    {
        using var f = Fixture.Create();
        f.Settings.LiveBoardEnabled = true;
        await f.Coordinator.StartManualAsync();
        Assert.True(f.Sessions[0].PublishesFrames);
        var stem = f.Coordinator.CurrentStem!;
        Assert.Matches(LiveBoardUploader.StemPattern, stem);
        Assert.Equal(f.Clock.Now, f.Coordinator.RecordingStartedAt);
        f.Clock.Advance(20);
        await f.Coordinator.StopManualAsync();
        Assert.Equal(stem + "_meta.json", Path.GetFileName(f.LastCompleted!.Result.SidecarPath));
    }
}

public sealed class LiveMeetingBoardTests
{
    [Fact]
    public void Board_window_reloads_when_the_companion_changes_and_marks_live_meetings()
    {
        using var dir = TestDir.Create();
        var path = Path.Combine(dir.Path, LiveSamples.Stem + "_companion.json");
        File.WriteAllText(path, LiveSamples.CompanionJson(live: true));
        CompanionSamples.Sta(() =>
        {
            using var form = new MeetingBoardForm(path);
            Assert.True(form.IsLive);
            Assert.Contains("会中", form.Text);
            Assert.False(form.CheckForChanges());

            File.WriteAllText(path, "{\"schema\":"); // half-written: keep the last good board
            File.SetLastWriteTimeUtc(path, DateTime.UtcNow.AddSeconds(5));
            Assert.False(form.CheckForChanges());
            Assert.True(form.IsLive);

            File.WriteAllText(path, LiveSamples.CompanionJson(live: false, title: "合成示例 · 会后"));
            File.SetLastWriteTimeUtc(path, DateTime.UtcNow.AddSeconds(10));
            Assert.True(form.CheckForChanges());
            Assert.False(form.IsLive);
            Assert.Equal("合成示例 · 会后", form.BoardTitle);
            Assert.DoesNotContain("会中", form.Text);
        });
    }

    [Fact]
    public void Live_companion_files_are_found_and_parsed()
    {
        using var dir = TestDir.Create();
        var old = Path.Combine(dir.Path, "20261130_090000_companion.json");
        File.WriteAllText(old, LiveSamples.CompanionJson(live: false));
        File.SetLastWriteTimeUtc(old, new DateTime(2026, 11, 30, 1, 0, 0, DateTimeKind.Utc));
        var live = Path.Combine(dir.Path, LiveSamples.Stem + "_companion.json");
        File.WriteAllText(live, LiveSamples.CompanionJson(live: true));
        Assert.Equal(live, LatestCompanionLookup.FindNewest(dir.Path));
        Assert.True(MeetingCompanionDocument.Load(live).Live);
    }

    [Fact]
    public void Live_board_renders()
    {
        CompanionSamples.Sta(() =>
        {
            using var renderer = new MeetingBoardRenderer();
            using var image = renderer.Render(MeetingCompanionDocument.Parse(LiveSamples.CompanionJson(live: true)), MeetingBoardView.Board);
            Assert.True(image.Width > 0 && image.Height > 0);
        });
    }
}
