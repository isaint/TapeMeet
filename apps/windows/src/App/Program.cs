using System.Diagnostics;
using System.Globalization;
using AIMeetings.Audio;
using NAudio.Wave;

namespace AIMeetings.App;

internal static class Program
{
    private const string MutexName = "AIMeetings.Windows.Tray.Singleton";
    internal const string ActivateEventName = "AIMeetings.Windows.Tray.Activate";

    [STAThread]
    private static async Task<int> Main(string[] args)
    {
        if (OverviewRenderCommand.IsRequested(args))
            return OverviewRenderCommand.Handle(args, Console.Error);

        var paths = AppPaths.Default();
        paths.EnsureDirectories();
        var settings = AppSettings.Load(paths);
        var runtimeBundle = RuntimeBundleLocator.Locate(AppContext.BaseDirectory);
        if (runtimeBundle.Bundle is { } bundle) settings.FfmpegPath = bundle.FfmpegExecutable;
        using var logger = new FileAppLogger(paths, () => settings.VerboseDiagnostics);

        if (args.Contains("--selftest", StringComparer.OrdinalIgnoreCase) ||
            args.Contains("--selftest-live", StringComparer.OrdinalIgnoreCase))
        {
            var live = args.Contains("--selftest-live", StringComparer.OrdinalIgnoreCase);
            return await SelfTest.RunAsync(paths, settings, logger, live).ConfigureAwait(false);
        }

        using var mutex = new Mutex(initiallyOwned: true, MutexName, out var created);
        if (!created)
        {
            if (TrySignalRunningInstance())
                return 0;
            MessageBox.Show($"{Brand.ProductName} 已经在运行（可在任务栏右下角托盘图标打开）。", Brand.ProductName, MessageBoxButtons.OK, MessageBoxIcon.Information);
            return 0;
        }

        var startMinimized = args.Contains("--minimized", StringComparer.OrdinalIgnoreCase);
        ApplicationConfiguration.Initialize();
        await using var runtime = RuntimeSupervisor.CreateProduction(runtimeBundle, paths, settings, logger);
        Application.Run(new TrayApplicationContext(paths, settings, logger, runtime, showMainWindowOnStart: !startMinimized));
        return 0;
    }

    private static bool TrySignalRunningInstance()
    {
        try
        {
            using var wake = EventWaitHandle.OpenExisting(ActivateEventName);
            return wake.Set();
        }
        catch (WaitHandleCannotBeOpenedException) { return false; }
        catch (UnauthorizedAccessException) { return false; }
    }
}

/// <summary>
/// Scripted end-to-end recording used to smoke-test an installation.
///
/// Two modes, and the distinction matters:
/// <list type="bullet">
/// <item>synthetic (<c>--selftest</c>) feeds generated buffers through the real
/// mixing, FLAC and sidecar path. Deterministic, works headless and on machines
/// with no audio hardware, so it is what the installer runs.</item>
/// <item>live (<c>--selftest-live</c>) opens the actual WASAPI loopback and
/// microphone endpoints and asserts the loopback genuinely captured the tone it
/// played. Synthetic mode cannot catch a broken or muted audio endpoint, missing
/// device permissions, or an "exclusive mode" render device — which are precisely
/// the failures that occur on a fresh machine — so this is the mode to run when
/// diagnosing "my recordings are silent".</item>
/// </list>
/// </summary>
internal static class SelfTest
{
    /// <summary>Loudness the app track must exceed in live mode for the capture to count as real.</summary>
    private const double LiveCaptureFloorDbfs = -55.0;

    public static async Task<int> RunAsync(AppPaths paths, AppSettings settings, IAppLogger logger, bool live = false)
    {
        try
        {
            paths.EnsureDirectories();
            settings.MinimumRecordingSeconds = 0;
            Directory.CreateDirectory(settings.RecordingsDirectory);
            var stem = "selftest_" + RecordingFileSuffix.CreateStem(DateTimeOffset.Now);
            logger.Info($"Selftest recording starting (mode={(live ? "live" : "synthetic")}).");
            var format = WaveFormat.CreateIeeeFloatWaveFormat(16000, 1);

            SyntheticCaptureSource? appSource = null;
            SyntheticCaptureSource? micSource = null;
            if (!live)
            {
                appSource = new SyntheticCaptureSource(format);
                micSource = new SyntheticCaptureSource(format);
                foreach (var chunk in SineChunks(880, 3, 16000, 800))
                {
                    appSource.AddFloatMonoBuffer(chunk);
                    micSource.AddFloatMonoBuffer(chunk.Select(s => s * 0.2f));
                }
            }

            await using var session = new RecordingSession(new RecordingSessionOptions
            {
                OutputDirectory = settings.RecordingsDirectory,
                Stem = stem,
                FfmpegPath = settings.FfmpegPath,
                // Null sources make RecordingSession open the real default endpoints.
                AppSource = appSource,
                MicSource = micSource
            });
            var started = DateTimeOffset.Now;
            await session.StartAsync().ConfigureAwait(false);
            var tone = Path.Combine(settings.RecordingsDirectory, stem + "_tone.wav");
            var ffmpeg = settings.FfmpegPath ?? "ffmpeg";
            await RunProcessAsync(ffmpeg, ["-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=880:duration=3", "-ac", "2", "-ar", "48000", tone]).ConfigureAwait(false);
            var ffplayPath = Path.Combine(Path.GetDirectoryName(ffmpeg) ?? string.Empty, "ffplay.exe");
            if (!File.Exists(ffplayPath)) ffplayPath = "ffplay";
            var ffplay = await TryRunProcessAsync(ffplayPath, ["-nodisp", "-autoexit", "-loglevel", "error", tone]).ConfigureAwait(false);
            if (!ffplay)
            {
                using var player = new System.Media.SoundPlayer(tone);
                player.PlaySync();
            }
            var stopped = DateTimeOffset.Now;
            var result = await session.StopAsync(new RecordingMetadata("Selftest", Brand.ProductName, started, stopped)).ConfigureAwait(false);
            File.Delete(tone);
            logger.Info("Selftest recording completed.");
            Console.WriteLine("MODE=" + (live ? "live" : "synthetic"));
            Console.WriteLine("MIX=" + result.MixPath);
            Console.WriteLine("SIDECAR=" + result.SidecarPath);
            Console.WriteLine("MIC_DELAY_SECONDS=" + result.MicDelaySeconds.ToString("0.###", CultureInfo.InvariantCulture));
            Console.WriteLine(File.ReadAllText(result.SidecarPath));

            if (!File.Exists(result.MixPath) || !File.Exists(result.SidecarPath))
            {
                Console.Error.WriteLine("Selftest failed: expected output files are missing.");
                return 2;
            }

            if (live)
            {
                var archiver = new FlacArchiver(settings.FfmpegPath);
                var appTrack = result.AppPath ?? result.MixPath;
                var samples = await archiver.LoadAsMonoFloatAsync(appTrack).ConfigureAwait(false);
                var dbfs = AudioMath.RmsDbfs(samples);
                Console.WriteLine("APP_RMS_DBFS=" + dbfs.ToString("0.00", CultureInfo.InvariantCulture));
                if (double.IsNegativeInfinity(dbfs) || dbfs < LiveCaptureFloorDbfs)
                {
                    Console.Error.WriteLine(
                        $"Selftest failed: loopback captured silence ({dbfs:0.00} dBFS < {LiveCaptureFloorDbfs:0.00} dBFS). " +
                        "The default playback device may be muted, set to exclusive mode, or have no active endpoint.");
                    return 3;
                }
            }

            return 0;
        }
        catch (Exception ex)
        {
            logger.Error("Selftest failed.", ex);
            Console.Error.WriteLine(ex);
            return 1;
        }
    }

    private static async Task<bool> TryRunProcessAsync(string file, IReadOnlyList<string> args)
    {
        try { await RunProcessAsync(file, args).ConfigureAwait(false); return true; }
        catch (Exception) { return false; }
    }

    private static async Task RunProcessAsync(string file, IReadOnlyList<string> args)
    {
        using var process = Process.Start(new ProcessStartInfo(file)
        {
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardError = true,
            RedirectStandardOutput = true
        }.WithArgs(args)) ?? throw new InvalidOperationException($"Could not start {file}.");
        var output = await process.StandardOutput.ReadToEndAsync().ConfigureAwait(false);
        var error = await process.StandardError.ReadToEndAsync().ConfigureAwait(false);
        await process.WaitForExitAsync().ConfigureAwait(false);
        if (process.ExitCode != 0) throw new InvalidOperationException($"{file} failed: {output}{error}");
    }

    private static ProcessStartInfo WithArgs(this ProcessStartInfo info, IReadOnlyList<string> args)
    {
        foreach (var arg in args) info.ArgumentList.Add(arg);
        return info;
    }

    private static IEnumerable<float[]> SineChunks(double frequency, int seconds, int sampleRate, int chunkSize)
    {
        var total = seconds * sampleRate;
        for (var offset = 0; offset < total; offset += chunkSize)
        {
            var count = Math.Min(chunkSize, total - offset);
            var chunk = new float[count];
            for (var i = 0; i < count; i++)
            {
                chunk[i] = (float)(Math.Sin((offset + i) * frequency * Math.Tau / sampleRate) * 0.25);
            }
            yield return chunk;
        }
    }
}
