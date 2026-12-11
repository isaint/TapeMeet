using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Numerics;
using System.Runtime.InteropServices;
using AIMeetings.Detection;

namespace AIMeetings.App;

/// <summary>Finds the top-level window of the meeting being recorded. Never the desktop.</summary>
public interface IMeetingWindowLocator
{
    /// <returns>The window handle, or <see cref="nint.Zero"/> when there is no meeting window to capture.</returns>
    nint Find(DetectedMeeting meeting);
}

/// <summary>Captures exactly one window into an in-memory bitmap.</summary>
public interface IWindowImageSource
{
    /// <returns>A bitmap the caller must dispose, or null when the window is gone, minimized or cannot be captured.</returns>
    Bitmap? Capture(nint window);
}

public sealed class Win32MeetingWindowLocator(IWindowEnumerator windows) : IMeetingWindowLocator
{
    public const int MinWidth = 200;
    public const int MinHeight = 150;

    /// <summary>Apps whose other windows are not the meeting: only the window with the meeting's title qualifies.</summary>
    private static readonly HashSet<string> TitleOnlyApps = new(StringComparer.OrdinalIgnoreCase) { "BrowserMeet" };

    /// <summary>Not meeting apps at all (a notes app used as a recording trigger); never captured.</summary>
    private static readonly HashSet<string> NeverCaptured = new(StringComparer.OrdinalIgnoreCase) { "Obsidian", "Manual" };

    public nint Find(DetectedMeeting meeting) => Choose(windows.GetVisibleWindows(), meeting);

    public static nint Choose(IReadOnlyList<WindowInfo> windows, DetectedMeeting meeting)
    {
        if (meeting.ProcessId <= 0 || NeverCaptured.Contains(meeting.AppName)) return nint.Zero;
        var pattern = MeetingPatterns.All.FirstOrDefault(p => string.Equals(p.AppName, meeting.AppName, StringComparison.OrdinalIgnoreCase));

        // 1. Collect all windows of the meeting process AND (for multi-process meeting apps like
        //    Microsoft Teams WebView2 / Zoom / Feishu / TencentMeeting) sibling processes of the
        //    same app, because the shared-screen stage is frequently hosted in a sibling PID.
        var pidCandidates = windows
            .Where(w => w.ProcessId == meeting.ProcessId && w.Handle != nint.Zero && w.Width >= MinWidth && w.Height >= MinHeight)
            .ToList();
        var exact = pidCandidates.Where(w => string.Equals(w.Title, meeting.Title, StringComparison.Ordinal))
            .OrderByDescending(w => (long)w.Width * w.Height).FirstOrDefault();
        if (exact is not null) return exact.Handle;
        if (TitleOnlyApps.Contains(meeting.AppName)) return nint.Zero;

        var siblingCandidates = pattern is not null
            ? windows
                .Where(w => w.ProcessId != meeting.ProcessId && w.Handle != nint.Zero && w.Width >= MinWidth && w.Height >= MinHeight
                            && pattern.ProcessNames.Contains(w.ProcessName, StringComparer.OrdinalIgnoreCase))
                .ToList()
            : [];
        var siblingExact = !string.IsNullOrWhiteSpace(meeting.Title)
            ? siblingCandidates.Where(w => string.Equals(w.Title, meeting.Title, StringComparison.Ordinal))
                .OrderByDescending(w => (long)w.Width * w.Height).FirstOrDefault()
            : null;
        if (siblingExact is not null) return siblingExact.Handle;

        // Pick the best window across PID + sibling processes: prefer dedicated screen-share / presentation
        // windows (matching macOS MeetingWindowPicker tier 3), then largest area.
        var combined = pidCandidates.Concat(siblingCandidates).ToList();
        static bool IsShareStage(string title) =>
            !string.IsNullOrWhiteSpace(title) && (
                title.Contains("sharing", StringComparison.OrdinalIgnoreCase)
                || title.Contains("screen share", StringComparison.OrdinalIgnoreCase)
                || title.Contains("共享", StringComparison.Ordinal)
                || title.Contains("投屏", StringComparison.Ordinal)
                || title.Contains("演示", StringComparison.Ordinal));
        return combined
            .OrderByDescending(w => IsShareStage(w.Title) ? 1 : 0)
            .ThenByDescending(w => (long)w.Width * w.Height)
            .FirstOrDefault()?.Handle ?? nint.Zero;
    }
}

/// <summary>PrintWindow(PW_RENDERFULLCONTENT), falling back to a BitBlt of that window's own rectangle.</summary>
public sealed partial class Win32WindowImageSource : IWindowImageSource
{
    private const uint PwRenderFullContent = 0x00000002;
    private const int SrcCopy = 0x00CC0020;
    private const int MaxDimension = 8192;

    public Bitmap? Capture(nint window)
    {
        if (window == nint.Zero || !IsWindow(window) || IsIconic(window)) return null;
        if (!GetWindowRect(window, out var rect)) return null;
        var width = rect.Right - rect.Left;
        var height = rect.Bottom - rect.Top;
        if (width <= 0 || height <= 0 || width > MaxDimension || height > MaxDimension) return null;

        var bitmap = new Bitmap(width, height, PixelFormat.Format32bppRgb);
        var ok = false;
        try
        {
            using (var graphics = Graphics.FromImage(bitmap))
            {
                var target = graphics.GetHdc();
                try
                {
                    ok = PrintWindow(window, target, PwRenderFullContent);
                    if (!ok)
                    {
                        var source = GetWindowDC(window);
                        if (source != nint.Zero)
                        {
                            try { ok = BitBlt(target, 0, 0, width, height, source, 0, 0, SrcCopy); }
                            finally { _ = ReleaseDC(window, source); }
                        }
                    }
                }
                finally { graphics.ReleaseHdc(target); }

                // Hardware-accelerated WebView2 / Electron / DirectComposition stages (Teams, Zoom,
                // TencentMeeting screen share) sometimes return true from PrintWindow with an all-black
                // buffer. When the captured frame is blank and the window is currently visible on the
                // desktop, fall back to CopyFromScreen of that window's exact bounds.
                if (ok && ScreenImageMath.IsBlank(ScreenImageMath.GrayThumbnail(bitmap)) && IsWindowVisible(window))
                {
                    try { graphics.CopyFromScreen(rect.Left, rect.Top, 0, 0, new Size(width, height), CopyPixelOperation.SourceCopy); }
                    catch (Exception) { }
                }
            }
            return ok ? bitmap : null;
        }
        finally
        {
            if (!ok) bitmap.Dispose();
        }
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct Rect { public int Left, Top, Right, Bottom; }

    [LibraryImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static partial bool IsWindow(nint hWnd);

    [LibraryImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static partial bool IsIconic(nint hWnd);

    [LibraryImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static partial bool IsWindowVisible(nint hWnd);

    [LibraryImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static partial bool GetWindowRect(nint hWnd, out Rect lpRect);

    [LibraryImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static partial bool PrintWindow(nint hWnd, nint hdcBlt, uint nFlags);

    [LibraryImport("user32.dll")]
    private static partial nint GetWindowDC(nint hWnd);

    [LibraryImport("user32.dll")]
    private static partial int ReleaseDC(nint hWnd, nint hDC);

    [LibraryImport("gdi32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static partial bool BitBlt(nint hdc, int x, int y, int cx, int cy, nint hdcSrc, int x1, int y1, int rop);
}

/// <summary>Downscale, thumbnail hashing and JPEG encoding, all in memory.</summary>
public static class ScreenImageMath
{
    public const int ThumbWidth = 32;
    public const int ThumbHeight = 18;
    public const int MaxLongEdge = 1280;
    public const long JpegQuality = 70;

    public static Size FitWithin(int width, int height, int maxLongEdge = MaxLongEdge)
    {
        if (width <= 0 || height <= 0) return Size.Empty;
        var longEdge = Math.Max(width, height);
        if (longEdge <= maxLongEdge) return new Size(width, height);
        var scale = maxLongEdge / (double)longEdge;
        return new Size(Math.Max(1, (int)Math.Round(width * scale)), Math.Max(1, (int)Math.Round(height * scale)));
    }

    /// <summary>A 32×18 grayscale thumbnail (row-major luminance bytes).</summary>
    public static byte[] GrayThumbnail(Bitmap source)
    {
        using var thumb = new Bitmap(ThumbWidth, ThumbHeight, PixelFormat.Format32bppRgb);
        using (var graphics = Graphics.FromImage(thumb))
        {
            graphics.InterpolationMode = InterpolationMode.HighQualityBilinear;
            graphics.PixelOffsetMode = PixelOffsetMode.Half;
            graphics.DrawImage(source, new Rectangle(0, 0, ThumbWidth, ThumbHeight));
        }
        var gray = new byte[ThumbWidth * ThumbHeight];
        for (var y = 0; y < ThumbHeight; y++)
        for (var x = 0; x < ThumbWidth; x++)
        {
            var c = thumb.GetPixel(x, y);
            gray[y * ThumbWidth + x] = (byte)Math.Clamp((int)Math.Round(0.299 * c.R + 0.587 * c.G + 0.114 * c.B), 0, 255);
        }
        return gray;
    }

    /// <summary>Average hash: one bit per thumbnail pixel, set when brighter than the mean.</summary>
    public static ulong[] Hash(ReadOnlySpan<byte> gray)
    {
        var bits = new ulong[(gray.Length + 63) / 64];
        if (gray.IsEmpty) return bits;
        long sum = 0;
        foreach (var value in gray) sum += value;
        var mean = sum / (double)gray.Length;
        for (var i = 0; i < gray.Length; i++)
            if (gray[i] > mean) bits[i / 64] |= 1UL << (i % 64);
        return bits;
    }

    public static int Distance(ulong[] a, ulong[] b)
    {
        if (a.Length != b.Length) return int.MaxValue;
        var distance = 0;
        for (var i = 0; i < a.Length; i++) distance += BitOperations.PopCount(a[i] ^ b[i]);
        return distance;
    }

    /// <summary>A uniform frame (black capture, blank screen) carries nothing worth a vision call.</summary>
    public static bool IsBlank(ReadOnlySpan<byte> gray, int threshold = 8)
    {
        if (gray.IsEmpty) return true;
        byte min = 255, max = 0;
        foreach (var value in gray) { if (value < min) min = value; if (value > max) max = value; }
        return max - min < threshold;
    }

    public static byte[] EncodeJpeg(Bitmap source, int maxLongEdge = MaxLongEdge, long quality = JpegQuality)
    {
        var size = FitWithin(source.Width, source.Height, maxLongEdge);
        using var scaled = new Bitmap(size.Width, size.Height, PixelFormat.Format24bppRgb);
        using (var graphics = Graphics.FromImage(scaled))
        {
            graphics.InterpolationMode = InterpolationMode.HighQualityBicubic;
            graphics.PixelOffsetMode = PixelOffsetMode.HighQuality;
            graphics.DrawImage(source, new Rectangle(0, 0, size.Width, size.Height));
        }
        var codec = ImageCodecInfo.GetImageEncoders().First(c => c.FormatID == ImageFormat.Jpeg.Guid);
        using var parameters = new EncoderParameters(1);
        parameters.Param[0] = new EncoderParameter(System.Drawing.Imaging.Encoder.Quality, Math.Clamp(quality, 1, 100));
        using var stream = new MemoryStream();
        scaled.Save(stream, codec, parameters);
        return stream.ToArray();
    }
}

public enum ScreenTickResult { NotRecording, Disabled, Halted, SkippedInFlight, NoWindow, NotCaptured, Blank, Duplicate, TooLarge, Sent, Unchanged, Failed, Cancelled }

/// <summary>
/// While recording with both live board and screen watch on, periodically captures only the
/// meeting window, skips frames that look like the last one sent, and posts a JPEG built in
/// memory. Nothing is written to disk; only counts and status codes are logged.
/// </summary>
public sealed class ScreenWatcher : IDisposable
{
    public const int MaxUploadBytes = 8 * 1024 * 1024;
    public const int DuplicateDistance = 8;
    private readonly ILiveBoardClient _client;
    private readonly AppSettings _settings;
    private readonly IMeetingWindowLocator _locator;
    private readonly IWindowImageSource _images;
    private readonly IAppLogger _logger;
    private readonly Func<DateTimeOffset> _now;
    private readonly bool _timerEnabled;
    private volatile Session? _session;

    private sealed class Session(string stem, DetectedMeeting meeting, DateTimeOffset started)
    {
        public string Stem { get; } = stem;
        public DetectedMeeting Meeting { get; } = meeting;
        public DateTimeOffset Started { get; } = started;
        public CancellationTokenSource Cts { get; } = new();
        public ulong[]? LastSentHash;
        public int InFlight;
        public volatile bool Halted;
    }

    public ScreenWatcher(
        ILiveBoardClient client, AppSettings settings, IMeetingWindowLocator locator, IWindowImageSource images,
        IAppLogger? logger = null, Func<DateTimeOffset>? now = null, bool timerEnabled = true)
    {
        _client = client;
        _settings = settings;
        _locator = locator;
        _images = images;
        _logger = logger ?? new NullLogger();
        _now = now ?? (() => DateTimeOffset.Now);
        _timerEnabled = timerEnabled;
    }

    public bool Active => _session is not null;
    public int Sent;
    public int Duplicates;
    public int Failures;
    public int SkippedInFlight;
    public int DisabledResponses;

    public void Start(string stem, DetectedMeeting meeting, DateTimeOffset startedAt)
    {
        Stop();
        if (!_settings.ScreenWatchEffective) return;
        if (!LiveBoardUploader.StemPattern.IsMatch(stem)) return;
        var session = new Session(stem, meeting, startedAt);
        _session = session;
        _logger.Info("Screen watch started.");
        if (_timerEnabled) _ = Task.Run(() => LoopAsync(session));
    }

    public void Stop()
    {
        var session = Interlocked.Exchange(ref _session, null);
        if (session is null) return;
        session.Cts.Cancel();
        _logger.Info($"Screen watch stopped. sent={Sent} duplicates={Duplicates} failures={Failures} skipped={SkippedInFlight} disabled={DisabledResponses}");
    }

    private async Task LoopAsync(Session session)
    {
        try
        {
            // Capture an initial slide shortly after recording starts instead of waiting a full interval.
            await Task.Delay(TimeSpan.FromSeconds(5), session.Cts.Token).ConfigureAwait(false);
            _ = TickAsync();
            using var timer = new PeriodicTimer(TimeSpan.FromSeconds(Math.Clamp(_settings.ScreenWatchIntervalSeconds, 15, 600)));
            while (await timer.WaitForNextTickAsync(session.Cts.Token).ConfigureAwait(false))
                _ = TickAsync();
        }
        catch (OperationCanceledException) { }
    }

    public async Task<ScreenTickResult> TickAsync()
    {
        var session = _session;
        if (session is null) return ScreenTickResult.NotRecording;
        if (!_settings.ScreenWatchEffective) return ScreenTickResult.Disabled;
        if (session.Halted) return ScreenTickResult.Halted;
        if (Interlocked.CompareExchange(ref session.InFlight, 1, 0) != 0)
        {
            Interlocked.Increment(ref SkippedInFlight);
            return ScreenTickResult.SkippedInFlight;
        }
        try
        {
            var window = _locator.Find(session.Meeting);
            if (window == nint.Zero) return ScreenTickResult.NoWindow;
            byte[] jpeg;
            ulong[] hash;
            var bitmap = _images.Capture(window);
            if (bitmap is null) return ScreenTickResult.NotCaptured;
            try
            {
                var gray = ScreenImageMath.GrayThumbnail(bitmap);
                if (ScreenImageMath.IsBlank(gray)) return ScreenTickResult.Blank;
                hash = ScreenImageMath.Hash(gray);
                if (session.LastSentHash is { } last && ScreenImageMath.Distance(last, hash) <= DuplicateDistance)
                {
                    Interlocked.Increment(ref Duplicates);
                    return ScreenTickResult.Duplicate;
                }
                jpeg = ScreenImageMath.EncodeJpeg(bitmap);
            }
            finally { bitmap.Dispose(); }
            if (jpeg.Length > MaxUploadBytes) return ScreenTickResult.TooLarge;

            var at = Math.Max(0, (_now() - session.Started).TotalSeconds);
            var response = await _client.PostScreenAsync(session.Stem, at, jpeg, "image/jpeg", session.Cts.Token).ConfigureAwait(false);
            if (response.Ok)
            {
                session.LastSentHash = hash;
                Interlocked.Increment(ref Sent);
                _logger.Verbose($"Screen watch upload: status=200 result={LiveBoardUploader.Safe(response.Status)}");
                return response.Status == "unchanged" ? ScreenTickResult.Unchanged : ScreenTickResult.Sent;
            }
            Interlocked.Increment(ref Failures);
            if (response.Disabled)
            {
                session.Halted = true;
                Interlocked.Increment(ref DisabledResponses);
                _logger.Info("Screen watch upload: status=409 disabled by runtime; stopped for this recording.");
                return ScreenTickResult.Halted;
            }
            _logger.Info($"Screen watch upload: status={response.StatusCode} error={LiveBoardUploader.Safe(response.Error)}");
            return ScreenTickResult.Failed;
        }
        catch (OperationCanceledException) when (session.Cts.IsCancellationRequested) { return ScreenTickResult.Cancelled; }
        catch (Exception ex)
        {
            Interlocked.Increment(ref Failures);
            _logger.Info("Screen watch tick failed: " + ex.GetType().Name);
            return ScreenTickResult.Failed;
        }
        finally { Interlocked.Exchange(ref session.InFlight, 0); }
    }

    public void Dispose() => Stop();
}
