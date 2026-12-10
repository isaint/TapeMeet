using System.Buffers.Binary;
using System.Globalization;
using System.Net.Http.Headers;
using System.Text.Json;
using System.Text.RegularExpressions;
using AIMeetings.Audio;

namespace AIMeetings.App;

/// <summary>In-memory PCM helpers for the live board. Nothing here touches the disk.</summary>
public static class LiveAudioMath
{
    public const int SampleRate = 16_000;

    /// <summary>Downmix interleaved float audio to mono, resample to 16 kHz and quantise to 16-bit.</summary>
    public static short[] ToPcm16Mono(ReadOnlySpan<float> interleaved, int channels, int sampleRate)
    {
        if (channels <= 0) throw new ArgumentOutOfRangeException(nameof(channels));
        if (sampleRate <= 0) throw new ArgumentOutOfRangeException(nameof(sampleRate));
        var frames = interleaved.Length / channels;
        var mono = new float[frames];
        for (var i = 0; i < frames; i++)
        {
            var sum = 0f;
            for (var c = 0; c < channels; c++) sum += interleaved[i * channels + c];
            mono[i] = sum / channels;
        }
        var resampled = sampleRate == SampleRate ? mono : AudioMath.ResampleLinear(mono, sampleRate, SampleRate);
        var output = new short[resampled.Length];
        for (var i = 0; i < output.Length; i++)
        {
            var value = resampled[i];
            output[i] = float.IsFinite(value) ? (short)Math.Round(Math.Clamp(value, -1f, 1f) * short.MaxValue) : (short)0;
        }
        return output;
    }

    /// <summary>A canonical 44-byte-header PCM WAV built in memory.</summary>
    public static byte[] BuildWav(ReadOnlySpan<short> samples, int sampleRate = SampleRate)
    {
        var dataBytes = checked(samples.Length * 2);
        var wav = new byte[44 + dataBytes];
        var span = wav.AsSpan();
        "RIFF"u8.CopyTo(span);
        BinaryPrimitives.WriteInt32LittleEndian(span[4..], 36 + dataBytes);
        "WAVE"u8.CopyTo(span[8..]);
        "fmt "u8.CopyTo(span[12..]);
        BinaryPrimitives.WriteInt32LittleEndian(span[16..], 16);
        BinaryPrimitives.WriteInt16LittleEndian(span[20..], 1);
        BinaryPrimitives.WriteInt16LittleEndian(span[22..], 1);
        BinaryPrimitives.WriteInt32LittleEndian(span[24..], sampleRate);
        BinaryPrimitives.WriteInt32LittleEndian(span[28..], sampleRate * 2);
        BinaryPrimitives.WriteInt16LittleEndian(span[32..], 2);
        BinaryPrimitives.WriteInt16LittleEndian(span[34..], 16);
        "data"u8.CopyTo(span[36..]);
        BinaryPrimitives.WriteInt32LittleEndian(span[40..], dataBytes);
        for (var i = 0; i < samples.Length; i++) BinaryPrimitives.WriteInt16LittleEndian(span[(44 + i * 2)..], samples[i]);
        return wav;
    }
}

/// <summary>
/// A bounded ring of the recording's mix on the same clock as the archived files: each
/// role is placed by sample count from its first frame, offset by the first-frame delay
/// to the earliest role (exactly what <see cref="AudioMath.MixAligned"/> does at the end),
/// and overlapping roles are averaged.
/// </summary>
public sealed class LiveAudioTimeline
{
    private readonly object _sync = new();
    private readonly short[] _ring;
    private readonly byte[] _coverage;
    private readonly Dictionary<RecordingRole, (long Offset, long Count)> _roles = [];
    private DateTimeOffset? _origin;
    private long _end;

    public LiveAudioTimeline(int capacitySamples)
    {
        if (capacitySamples <= 0) throw new ArgumentOutOfRangeException(nameof(capacitySamples));
        _ring = new short[capacitySamples];
        _coverage = new byte[capacitySamples];
    }

    public int Capacity => _ring.Length;
    public long Available { get { lock (_sync) return _end; } }
    public long Earliest { get { lock (_sync) return Math.Max(0, _end - _ring.Length); } }

    public void Append(RecordingRole role, ReadOnlySpan<short> samples, DateTimeOffset timestamp)
    {
        if (samples.IsEmpty) return;
        lock (_sync)
        {
            _origin ??= timestamp;
            if (!_roles.TryGetValue(role, out var state))
                state = (Math.Max(0, (long)Math.Round((timestamp - _origin.Value).TotalSeconds * LiveAudioMath.SampleRate)), 0);
            var start = state.Offset + state.Count;
            _roles[role] = (state.Offset, state.Count + samples.Length);
            var end = start + samples.Length;
            if (end > _end)
            {
                for (var p = Math.Max(_end, end - _ring.Length); p < end; p++)
                {
                    var slot = (int)(p % _ring.Length);
                    _ring[slot] = 0;
                    _coverage[slot] = 0;
                }
                _end = end;
            }
            var floor = _end - _ring.Length;
            var bit = role == RecordingRole.Mic ? (byte)2 : (byte)1;
            for (var i = 0; i < samples.Length; i++)
            {
                var position = start + i;
                if (position < floor) continue;
                var slot = (int)(position % _ring.Length);
                var covered = _coverage[slot];
                _ring[slot] = covered == 0 || (covered & bit) != 0 ? samples[i] : (short)((_ring[slot] + samples[i]) / 2);
                _coverage[slot] = (byte)(covered | bit);
            }
        }
    }

    public short[] Read(long start, long end)
    {
        lock (_sync)
        {
            start = Math.Max(start, Math.Max(0, _end - _ring.Length));
            end = Math.Min(end, _end);
            if (end <= start) return [];
            var output = new short[end - start];
            for (var i = 0; i < output.Length; i++) output[i] = _ring[(int)((start + i) % _ring.Length)];
            return output;
        }
    }
}

public readonly record struct LiveWindow(long StartSample, long EndSample)
{
    public double OffsetSeconds => StartSample / (double)LiveAudioMath.SampleRate;
    public double DurationSeconds => (EndSample - StartSample) / (double)LiveAudioMath.SampleRate;
}

public static class LiveWindowPlanner
{
    public const double OverlapSeconds = 20;
    /// <summary>14 minutes of 16 kHz 16-bit mono is ~27 MB, under the runtime's 32 MB body limit.</summary>
    public const double MaxWindowSeconds = 14 * 60;
    public const double MinimumNewSeconds = 1;

    public static long Samples(double seconds) => (long)Math.Round(seconds * LiveAudioMath.SampleRate);

    /// <summary>Due once a full interval of new audio exists, or earlier if the window would outgrow the upload limit.</summary>
    public static bool IsDue(long lastSentEnd, long available, double intervalMinutes)
    {
        var pending = available - lastSentEnd;
        var interval = Samples(Math.Clamp(intervalMinutes, 1, 30) * 60);
        return pending >= Samples(MinimumNewSeconds) &&
            (pending >= interval || pending + Samples(OverlapSeconds) >= Samples(MaxWindowSeconds));
    }

    /// <summary>[lastSentEnd − 20 s, now], the first window starting at 0; clamped to what the ring still holds and to the upload limit.</summary>
    public static LiveWindow? Plan(long lastSentEnd, long available, long earliest)
    {
        if (available - lastSentEnd < Samples(MinimumNewSeconds)) return null;
        var start = lastSentEnd <= 0 ? 0 : lastSentEnd - Samples(OverlapSeconds);
        start = Math.Max(Math.Max(0, start), earliest);
        var end = Math.Min(available, start + Samples(MaxWindowSeconds));
        return end - start >= Samples(MinimumNewSeconds) ? new LiveWindow(start, end) : null;
    }

    public static int CapacityFor(double intervalMinutes)
    {
        var interval = Math.Min(Math.Clamp(intervalMinutes, 1, 30) * 60, MaxWindowSeconds - OverlapSeconds);
        return (int)Samples(interval + OverlapSeconds + 120);
    }
}

public sealed record LiveAudioUpload(string Stem, double OffsetSeconds, string Title, string App, DateTimeOffset Started, byte[] Wav);
public sealed record LiveBoardResponse(int StatusCode, string? Status = null, string? Error = null, int Count = 0)
{
    public bool Ok => StatusCode == 200;
    public bool Disabled => StatusCode == 409 && Error is "live_board_disabled" or "screen_watch_disabled";
}

public interface ILiveBoardClient
{
    Task<LiveBoardResponse> PostAudioAsync(LiveAudioUpload upload, CancellationToken cancellationToken);
    Task<LiveBoardResponse> PostScreenAsync(string stem, double atSeconds, byte[] image, string contentType, CancellationToken cancellationToken);
}

/// <summary>Loopback client for /v1/live-board. Never logs and never surfaces URLs, which carry the meeting title.</summary>
public sealed class LiveBoardClient : ILiveBoardClient, IDisposable
{
    private readonly HttpClient _http;
    private readonly Func<Uri> _baseUri;
    private readonly Func<string?> _token;

    public LiveBoardClient(Func<Uri> baseUri, Func<string?> token, HttpMessageHandler? handler = null)
    {
        _baseUri = baseUri;
        _token = token;
        // Transcription plus a text-model call takes 30–120 s.
        _http = handler is null ? new HttpClient() : new HttpClient(handler, disposeHandler: false);
        _http.Timeout = TimeSpan.FromMinutes(5);
    }

    public static string? ReadToken(AppPaths paths)
    {
        try { return File.Exists(paths.QueueTokenPath) ? File.ReadAllText(paths.QueueTokenPath).Trim() : null; }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { return null; }
    }

    public static string AudioPath(LiveAudioUpload upload) =>
        "v1/live-board/audio?stem=" + Uri.EscapeDataString(upload.Stem) +
        "&offset=" + upload.OffsetSeconds.ToString("0.###", CultureInfo.InvariantCulture) +
        "&title=" + Uri.EscapeDataString(upload.Title) +
        "&app=" + Uri.EscapeDataString(upload.App) +
        "&started=" + Uri.EscapeDataString(upload.Started.ToUniversalTime().ToString("yyyy-MM-dd'T'HH:mm:ss'Z'", CultureInfo.InvariantCulture));

    public static string ScreenPath(string stem, double atSeconds) =>
        "v1/live-board/screen?stem=" + Uri.EscapeDataString(stem) + "&at=" + atSeconds.ToString("0.###", CultureInfo.InvariantCulture);

    public Task<LiveBoardResponse> PostAudioAsync(LiveAudioUpload upload, CancellationToken cancellationToken) =>
        PostAsync(AudioPath(upload), upload.Wav, "audio/wav", "newLines", cancellationToken);

    public Task<LiveBoardResponse> PostScreenAsync(string stem, double atSeconds, byte[] image, string contentType, CancellationToken cancellationToken) =>
        PostAsync(ScreenPath(stem, atSeconds), image, contentType, "pages", cancellationToken);

    private async Task<LiveBoardResponse> PostAsync(string path, byte[] body, string contentType, string countField, CancellationToken cancellationToken)
    {
        using var request = new HttpRequestMessage(HttpMethod.Post, new Uri(_baseUri(), path));
        var token = _token();
        if (!string.IsNullOrWhiteSpace(token)) request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", token);
        request.Content = new ByteArrayContent(body);
        request.Content.Headers.ContentType = new MediaTypeHeaderValue(contentType);
        try
        {
            using var response = await _http.SendAsync(request, cancellationToken).ConfigureAwait(false);
            var text = await response.Content.ReadAsStringAsync(cancellationToken).ConfigureAwait(false);
            string? status = null, error = null;
            var count = 0;
            try
            {
                using var json = JsonDocument.Parse(text);
                if (json.RootElement.ValueKind == JsonValueKind.Object)
                {
                    if (json.RootElement.TryGetProperty("status", out var s) && s.ValueKind == JsonValueKind.String) status = s.GetString();
                    if (json.RootElement.TryGetProperty("error", out var e) && e.ValueKind == JsonValueKind.String) error = e.GetString();
                    if (json.RootElement.TryGetProperty(countField, out var c) && c.ValueKind == JsonValueKind.Number && c.TryGetInt32(out var n)) count = n;
                }
            }
            catch (JsonException) { }
            return new LiveBoardResponse((int)response.StatusCode, status, error, count);
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested) { throw; }
        catch (Exception ex) when (ex is HttpRequestException or TaskCanceledException) { return new LiveBoardResponse(0, Error: "unreachable"); }
    }

    public void Dispose() => _http.Dispose();
}

public enum LiveTickResult { NotRecording, Disabled, Halted, SkippedInFlight, NotDue, Sent, Failed, Cancelled }

/// <summary>
/// While a recording runs with the live board on, keeps a bounded in-memory mix and every
/// interval posts [lastSentEnd − 20 s, now] as an in-memory WAV. No queueing: a tick that finds
/// an upload in flight is skipped. Logs status codes and counts only.
/// </summary>
public sealed class LiveBoardUploader : IDisposable
{
    public static readonly Regex StemPattern = new("^[A-Za-z0-9][A-Za-z0-9_.-]{0,119}$", RegexOptions.CultureInvariant);
    private readonly ILiveBoardClient _client;
    private readonly AppSettings _settings;
    private readonly IAppLogger _logger;
    private readonly TimeSpan _checkInterval;
    private volatile Session? _session;

    private sealed class Session(string stem, string title, string app, DateTimeOffset started, LiveAudioTimeline timeline)
    {
        public string Stem { get; } = stem;
        public string Title { get; } = title;
        public string App { get; } = app;
        public DateTimeOffset Started { get; } = started;
        public LiveAudioTimeline Timeline { get; } = timeline;
        public CancellationTokenSource Cts { get; } = new();
        public long LastSentEnd;
        public int InFlight;
        public volatile bool Halted;
    }

    /// <param name="checkInterval">How often due-ness is checked; <see cref="Timeout.InfiniteTimeSpan"/> disables the timer (tests drive <see cref="TickAsync"/>).</param>
    public LiveBoardUploader(ILiveBoardClient client, AppSettings settings, IAppLogger? logger = null, TimeSpan? checkInterval = null)
    {
        _client = client;
        _settings = settings;
        _logger = logger ?? new NullLogger();
        _checkInterval = checkInterval ?? TimeSpan.FromSeconds(10);
    }

    public bool Active => _session is not null;
    public int Uploads;
    public int Failures;
    public int SkippedInFlight;
    public int DisabledResponses;

    public void Start(string stem, string title, string app, DateTimeOffset startedAt)
    {
        Stop();
        if (!_settings.LiveBoardEnabled) return;
        if (!StemPattern.IsMatch(stem)) { _logger.Info("Live board not started: recording stem is not accepted by the runtime."); return; }
        var session = new Session(stem, title, app, startedAt, new LiveAudioTimeline(LiveWindowPlanner.CapacityFor(_settings.LiveBoardIntervalMinutes)));
        _session = session;
        _logger.Info("Live board audio started.");
        if (_checkInterval != Timeout.InfiniteTimeSpan) _ = Task.Run(() => LoopAsync(session));
    }

    public void Ingest(AudioFrameEvent frame)
    {
        var session = _session;
        if (session is null || session.Halted || frame.Samples.Length == 0) return;
        session.Timeline.Append(frame.Role, LiveAudioMath.ToPcm16Mono(frame.Samples, 1, frame.SampleRate), frame.Timestamp);
    }

    public void Stop()
    {
        var session = Interlocked.Exchange(ref _session, null);
        if (session is null) return;
        session.Cts.Cancel();
        _logger.Info($"Live board audio stopped. uploads={Uploads} failures={Failures} skipped={SkippedInFlight} disabled={DisabledResponses}");
    }

    private async Task LoopAsync(Session session)
    {
        using var timer = new PeriodicTimer(_checkInterval);
        try
        {
            while (await timer.WaitForNextTickAsync(session.Cts.Token).ConfigureAwait(false))
                _ = TickAsync(); // fire and forget: an upload in flight makes later ticks skip, never queue
        }
        catch (OperationCanceledException) { }
    }

    public async Task<LiveTickResult> TickAsync(bool force = false)
    {
        var session = _session;
        if (session is null) return LiveTickResult.NotRecording;
        if (!_settings.LiveBoardEnabled) return LiveTickResult.Disabled;
        if (session.Halted) return LiveTickResult.Halted;
        if (Interlocked.CompareExchange(ref session.InFlight, 1, 0) != 0)
        {
            Interlocked.Increment(ref SkippedInFlight);
            return LiveTickResult.SkippedInFlight;
        }
        try
        {
            var available = session.Timeline.Available;
            var last = Interlocked.Read(ref session.LastSentEnd);
            if (!force && !LiveWindowPlanner.IsDue(last, available, _settings.LiveBoardIntervalMinutes)) return LiveTickResult.NotDue;
            if (LiveWindowPlanner.Plan(last, available, session.Timeline.Earliest) is not { } window) return LiveTickResult.NotDue;
            var wav = LiveAudioMath.BuildWav(session.Timeline.Read(window.StartSample, window.EndSample));
            var response = await _client.PostAudioAsync(
                new LiveAudioUpload(session.Stem, window.OffsetSeconds, session.Title, session.App, session.Started, wav),
                session.Cts.Token).ConfigureAwait(false);
            if (response.Ok)
            {
                Interlocked.Exchange(ref session.LastSentEnd, window.EndSample);
                Interlocked.Increment(ref Uploads);
                _logger.Info($"Live board audio upload: status=200 result={Safe(response.Status)} newLines={response.Count}");
                return LiveTickResult.Sent;
            }
            Interlocked.Increment(ref Failures);
            if (response.Disabled)
            {
                // The runtime's config says the live board is off (stale or switched off): stop for this meeting, no retry loop.
                session.Halted = true;
                Interlocked.Increment(ref DisabledResponses);
                _logger.Info("Live board audio upload: status=409 disabled by runtime; stopped for this recording.");
                return LiveTickResult.Halted;
            }
            _logger.Info($"Live board audio upload: status={response.StatusCode} error={Safe(response.Error)}");
            return LiveTickResult.Failed;
        }
        catch (OperationCanceledException) when (session.Cts.IsCancellationRequested) { return LiveTickResult.Cancelled; }
        catch (Exception ex)
        {
            Interlocked.Increment(ref Failures);
            _logger.Info("Live board audio upload failed: " + ex.GetType().Name);
            return LiveTickResult.Failed;
        }
        finally { Interlocked.Exchange(ref session.InFlight, 0); }
    }

    /// <summary>Server status/error tokens are short identifiers; anything else is not echoed to the log.</summary>
    public static string Safe(string? token) =>
        token is not null && token.Length <= 40 && token.All(c => char.IsAsciiLetterOrDigit(c) || c == '_') ? token : "-";

    public void Dispose() => Stop();
}
