using System.Diagnostics;
using System.Globalization;
using System.Text;
using AIMeetings.Audio;
using NAudio.CoreAudioApi;
using NAudio.Wave;
using Xunit.Abstractions;

namespace AIMeetings.Audio.Tests;

public sealed class AudioCoreTests
{
    private readonly ITestOutputHelper _output;
    public AudioCoreTests(ITestOutputHelper output) => _output = output;

    public static IEnumerable<object[]> FileNameCases()
    {
        foreach (RecordingRole role in Enum.GetValues<RecordingRole>())
        foreach (RecordingContainer container in Enum.GetValues<RecordingContainer>())
            yield return [role, container];
    }

    [Theory]
    [MemberData(nameof(FileNameCases))]
    public void Filename_build_parse_roundtrips(RecordingRole role, RecordingContainer container)
    {
        var file = RecordingFileSuffix.Build("20260809_100000", role, container);
        var parsed = RecordingFileSuffix.Parse(file);
        Assert.NotNull(parsed);
        Assert.Equal("20260809_100000", parsed.Stem);
        Assert.Equal(role, parsed.Role);
        Assert.Equal(container, parsed.Container);
    }

    [Fact]
    public void Resolve_prefers_flac_over_wav()
    {
        using var dir = TestDirectory.Create();
        File.WriteAllText(Path.Combine(dir.Path, "s_app.wav"), "wav");
        File.WriteAllText(Path.Combine(dir.Path, "s_app.flac"), "flac");
        Assert.EndsWith("s_app.flac", RecordingFileSuffix.Resolve(dir.Path, "s", RecordingRole.App), StringComparison.OrdinalIgnoreCase);
    }

    [Theory]
    [InlineData("20260809_100000_app16k_raw.tmp", "20260809_100000")]
    [InlineData("20260809_100000_app_raw.tmp", "20260809_100000")]
    [InlineData("20260809_100000_app.flac", null)]
    public void Strip_raw_suffixes(string name, string? expected) => Assert.Equal(expected, RecordingFileSuffix.StripAppRaw(name));

    [Fact]
    public void Sidecar_json_matches_swift_sorted_iso8601_literal()
    {
        var json = RecordingSidecar.Serialize(
            new RecordingMetadata(
                "Weekly Sync",
                "Microsoft Teams",
                DateTimeOffset.Parse("2026-08-09T10:00:00Z", CultureInfo.InvariantCulture),
                DateTimeOffset.Parse("2026-08-09T10:03:00Z", CultureInfo.InvariantCulture),
                Array.Empty<string>(),
                null),
            0.123,
            "20260809_100000_mix.flac",
            "20260809_100000_app.flac",
            "20260809_100000_mic.flac");
        const string expected = "{\n  \"appName\": \"Microsoft Teams\",\n  \"files\": {\n    \"app\": \"20260809_100000_app.flac\",\n    \"mic\": \"20260809_100000_mic.flac\",\n    \"mix\": \"20260809_100000_mix.flac\"\n  },\n  \"micDelaySeconds\": 0.123,\n  \"noteRelativePath\": null,\n  \"participants\": [],\n  \"startedAt\": \"2026-08-09T10:00:00Z\",\n  \"stoppedAt\": \"2026-08-09T10:03:00Z\",\n  \"title\": \"Weekly Sync\",\n  \"version\": 2\n}";
        Assert.Equal(expected, json);
    }

    [Fact]
    public void Sidecar_writes_meta_filename_and_utf8()
    {
        using var dir = TestDirectory.Create();
        var path = RecordingSidecar.Write(dir.Path, "20260809_100000", new RecordingMetadata("t", "a", DateTimeOffset.UnixEpoch, DateTimeOffset.UnixEpoch), 0, "m.flac", null, null);
        Assert.Equal("20260809_100000_meta.json", Path.GetFileName(path));
        Assert.StartsWith("{\n  \"appName\"", File.ReadAllText(path, Encoding.UTF8), StringComparison.Ordinal);
    }

    [Fact]
    public void Downmix_stereo_averages_channels()
    {
        Assert.Equal([0.5f, 0f, -0.5f], AudioMath.DownmixToMono([1f, 0f, 0.5f, -0.5f, -1f, 0f], 2));
    }

    [Theory]
    [InlineData(1)]
    [InlineData(2)]
    [InlineData(6)]
    public void Downmix_constant_multichannel_remains_constant(int channels)
    {
        var interleaved = Enumerable.Repeat(0.25f, channels * 5).ToArray();
        Assert.All(AudioMath.DownmixToMono(interleaved, channels), v => Assert.Equal(0.25f, v, 5));
    }

    [Fact]
    public void Resample_downsamples_by_ratio()
    {
        var result = AudioMath.ResampleLinear([0f, 1f, 0f, -1f], 4, 2);
        Assert.Equal(2, result.Length);
        Assert.Equal(0f, result[0], 5);
        Assert.Equal(0f, result[1], 5);
    }

    [Fact]
    public void Resample_upsamples_by_ratio()
    {
        var result = AudioMath.ResampleLinear([0f, 1f], 2, 4);
        Assert.Equal(4, result.Length);
        Assert.Equal(0f, result[0], 5);
        Assert.Equal(0.5f, result[1], 5);
    }

    [Fact]
    public void Mix_averages_overlapping_samples()
    {
        Assert.Equal([0.5f, 0f], AudioMath.MixAligned([1f, -1f], [0f, 1f], 0, 16000));
    }

    [Fact]
    public void Mix_keeps_longer_tail()
    {
        Assert.Equal([0.5f, 1f, 1f], AudioMath.MixAligned([1f, 2f, 3f], [0f], 0, 16000));
    }

    [Fact]
    public void Mix_positive_delay_shifts_mic_later()
    {
        Assert.Equal([1f, 0.5f], AudioMath.MixAligned([1f, 0f], [1f], 1.0 / 16000, 16000));
    }

    [Fact]
    public void Mix_negative_delay_shifts_app_later()
    {
        Assert.Equal([1f, 0.5f], AudioMath.MixAligned([1f], [1f, 0f], -1.0 / 16000, 16000));
    }

    [Fact]
    public void Mix_clamps_samples()
    {
        Assert.Equal(1f, AudioMath.MixAligned([2f], [2f], 0, 16000)[0]);
    }

    [Theory]
    [InlineData(new float[] { 1f }, 0)]
    [InlineData(new float[] { 0.5f, -0.5f }, -6.0206)]
    [InlineData(new float[] { 0f, 0f }, -200)]
    public void Rms_dbfs_calculates_expected(float[] samples, double expected)
    {
        Assert.Equal(expected, AudioMath.RmsDbfs(samples), 3);
    }

    [Fact]
    public void Rms_empty_is_negative_infinity() => Assert.True(double.IsNegativeInfinity(AudioMath.RmsDbfs([])));

    [Fact]
    public void Silence_monitor_latches_both_silent_after_window()
    {
        var m = new SilentRecordingMonitor(warningWindow: TimeSpan.FromSeconds(1));
        var t = DateTimeOffset.UnixEpoch;
        Assert.Null(m.Update(-70, -70, t));
        var warning = m.Update(-70, -70, t.AddSeconds(1.1));
        Assert.NotNull(warning);
        Assert.True(warning.State.BothSilent);
    }

    [Fact]
    public void Silence_monitor_latches_mic_silent_while_app_has_audio()
    {
        var m = new SilentRecordingMonitor(warningWindow: TimeSpan.FromSeconds(1));
        var t = DateTimeOffset.UnixEpoch;
        m.Update(-70, -20, t);
        var warning = m.Update(-70, -20, t.AddSeconds(2));
        Assert.True(warning!.State.MicSilentWhileAppHasAudio);
    }

    [Fact]
    public void Silence_monitor_latches_app_silent_while_mic_has_audio()
    {
        var m = new SilentRecordingMonitor(warningWindow: TimeSpan.FromSeconds(1));
        var t = DateTimeOffset.UnixEpoch;
        m.Update(-20, -70, t);
        var warning = m.Update(-20, -70, t.AddSeconds(2));
        Assert.True(warning!.State.AppSilentWhileMicHasAudio);
    }

    [Fact]
    public void Silence_monitor_resets_before_window()
    {
        var m = new SilentRecordingMonitor(warningWindow: TimeSpan.FromSeconds(1));
        var t = DateTimeOffset.UnixEpoch;
        m.Update(-70, -70, t);
        Assert.Null(m.Update(-20, -20, t.AddMilliseconds(500)));
        Assert.Null(m.Update(-70, -70, t.AddSeconds(1.1)));
    }

    [Fact]
    public void Bytes_to_mono_float_reads_ieee_float()
    {
        var samples = new[] { 1f, -1f };
        var bytes = new byte[8];
        Buffer.BlockCopy(samples, 0, bytes, 0, bytes.Length);
        Assert.Equal(samples, AudioMath.BytesToMonoFloat(bytes, bytes.Length, WaveFormat.CreateIeeeFloatWaveFormat(16000, 1)));
    }

    [Fact]
    public void Bytes_to_mono_float_reads_pcm16()
    {
        var bytes = new byte[] { 0xff, 0x7f, 0x00, 0x80 };
        var result = AudioMath.BytesToMonoFloat(bytes, bytes.Length, new WaveFormat(16000, 16, 1));
        Assert.Equal(0.999969f, result[0], 5);
        Assert.Equal(-1f, result[1], 5);
    }

    [Fact]
    public void Wav_writer_creates_readable_file()
    {
        using var dir = TestDirectory.Create();
        var path = Path.Combine(dir.Path, "a.wav");
        WavPcm.WriteMono16(path, [0f, 0.5f, -0.5f], 16000);
        using var reader = new WaveFileReader(path);
        Assert.Equal(16000, reader.WaveFormat.SampleRate);
        Assert.Equal(1, reader.WaveFormat.Channels);
    }

    [Fact]
    public void Wav_header_repair_fixes_zero_data_chunk()
    {
        using var dir = TestDirectory.Create();
        var path = Path.Combine(dir.Path, "bad.wav");
        WavPcm.WriteMono16(path, Enumerable.Repeat(0.1f, 160).ToArray(), 16000);
        CorruptDataSize(path);
        Assert.True(WavHeaderRepair.RepairIfNeeded(path));
        using var reader = new WaveFileReader(path);
        Assert.True(reader.Length > 44);
    }

    [Fact]
    public void Wav_header_repair_ignores_finalized_file()
    {
        using var dir = TestDirectory.Create();
        var path = Path.Combine(dir.Path, "good.wav");
        WavPcm.WriteMono16(path, [0f, 0f], 16000);
        Assert.False(WavHeaderRepair.RepairIfNeeded(path));
    }

    [Fact]
    public async Task Flac_archiver_encodes_and_decodes()
    {
        using var dir = TestDirectory.Create();
        var wav = Path.Combine(dir.Path, "a.wav");
        WavPcm.WriteMono16(wav, Enumerable.Range(0, 1600).Select(i => (float)Math.Sin(i / 10.0) * 0.2f).ToArray(), 16000);
        var archiver = new FlacArchiver();
        var flac = await archiver.EncodeToFlacAsync(wav);
        Assert.EndsWith(".flac", flac, StringComparison.OrdinalIgnoreCase);
        Assert.True(new FileInfo(flac).Length > 100);
        var samples = await archiver.LoadAsMonoFloatAsync(flac);
        Assert.InRange(samples.Length, 1500, 1700);
    }

    [Fact]
    public async Task Crash_recovery_detects_orphan_and_builds_mix_flac()
    {
        using var dir = TestDirectory.Create();
        var stem = "20260809_100000";
        WriteRaw(Path.Combine(dir.Path, $"{stem}{RecordingFileSuffix.AppRaw}"), Enumerable.Repeat(0.2f, 1600).ToArray());
        var micWav = Path.Combine(dir.Path, RecordingFileSuffix.Build(stem, RecordingRole.Mic, RecordingContainer.Wav));
        WavPcm.WriteMono16(micWav, Enumerable.Repeat(0.2f, 1600).ToArray(), 16000);
        CorruptDataSize(micWav);
        var results = await new CrashRecovery().RecoverOrphansAsync(dir.Path);
        var result = Assert.Single(results);
        Assert.Equal(stem, result.Stem);
        Assert.True(result.WavHeaderRepaired);
        Assert.True(File.Exists(Path.Combine(dir.Path, $"{stem}_mix.flac")));
        Assert.False(File.Exists(Path.Combine(dir.Path, $"{stem}{RecordingFileSuffix.AppRaw}")));
    }

    [Fact]
    public async Task Crash_recovery_ignores_stem_with_existing_mix()
    {
        using var dir = TestDirectory.Create();
        var stem = "20260809_100001";
        WriteRaw(Path.Combine(dir.Path, $"{stem}{RecordingFileSuffix.AppRaw}"), [0.1f]);
        File.WriteAllText(Path.Combine(dir.Path, RecordingFileSuffix.Build(stem, RecordingRole.Mix)), "mix");
        var results = await new CrashRecovery().RecoverOrphansAsync(dir.Path);
        Assert.Empty(results);
    }

    [Fact]
    public async Task Build_recording_writes_sidecar_and_tracks()
    {
        using var dir = TestDirectory.Create();
        var stem = "20260809_100002";
        WriteRaw(Path.Combine(dir.Path, $"{stem}{RecordingFileSuffix.AppRaw}"), Enumerable.Repeat(0.2f, 1600).ToArray());
        WavPcm.WriteMono16(Path.Combine(dir.Path, RecordingFileSuffix.Build(stem, RecordingRole.Mic, RecordingContainer.Wav)), Enumerable.Repeat(0.1f, 1600).ToArray(), 16000);
        var meta = new RecordingMetadata("t", "a", DateTimeOffset.UnixEpoch, DateTimeOffset.UnixEpoch);
        var result = await RecordingSession.BuildRecordingAsync(dir.Path, stem, 0.01, meta, new FlacArchiver(), CancellationToken.None);
        Assert.True(File.Exists(result.MixPath));
        Assert.True(File.Exists(result.AppPath));
        Assert.True(File.Exists(result.MicPath));
        Assert.True(File.Exists(result.SidecarPath));
        Assert.Equal(0.01, result.MicDelaySeconds, 3);
    }

    [Fact]
    public void Device_enumerator_returns_lists_without_throwing()
    {
        var e = new AudioDeviceEnumerator();
        _ = e.ListRenderEndpoints();
        _ = e.ListCaptureEndpoints();
    }

    [Fact]
    public async Task HardwareSmokeRecordsDefaultWasapi()
    {
        using var dir = TestDirectory.Create();
        var devices = new AudioDeviceEnumerator();
        if (devices.ListRenderEndpoints().Count == 0)
        {
            _output.WriteLine("No active render endpoint; smoke test skipped gracefully.");
            return;
        }
        if (devices.ListCaptureEndpoints().Count == 0)
        {
            _output.WriteLine("No active microphone endpoint; smoke test skipped gracefully.");
            return;
        }

        var stem = "hardware_" + DateTimeOffset.Now.ToString("yyyyMMdd_HHmmss", CultureInfo.InvariantCulture);
        var session = new RecordingSession(new RecordingSessionOptions { OutputDirectory = dir.Path, Stem = stem });
        await session.StartAsync();
        var tone = Path.Combine(dir.Path, "tone.wav");
        await RunAsync("ffmpeg", ["-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=880:duration=8", "-ac", "2", "-ar", "48000", tone]);
        using (var player = new System.Media.SoundPlayer(tone))
        {
            player.PlaySync();
        }
        var now = DateTimeOffset.UtcNow;
        var result = await session.StopAsync(new RecordingMetadata("Hardware Smoke", "System", now.AddSeconds(-8), now));
        var archiver = new FlacArchiver();
        var appRms = AudioMath.RmsDbfs(await archiver.LoadAsMonoFloatAsync(result.AppPath!));
        var micRms = result.MicPath is null ? double.NegativeInfinity : AudioMath.RmsDbfs(await archiver.LoadAsMonoFloatAsync(result.MicPath));
        var mixProbe = await archiver.ProbeAsync(result.MixPath);
        var appProbe = await archiver.ProbeAsync(result.AppPath!);
        var micProbe = result.MicPath is null ? "mic missing" : await archiver.ProbeAsync(result.MicPath);
        _output.WriteLine("ffprobe mix:\n" + mixProbe);
        _output.WriteLine("ffprobe app:\n" + appProbe);
        _output.WriteLine("ffprobe mic:\n" + micProbe);
        _output.WriteLine($"RMS app={appRms:F2} dBFS, mic={micRms:F2} dBFS, micDelay={result.MicDelaySeconds:F3}s");
        Assert.True(File.Exists(result.MixPath));
        Assert.True(File.Exists(result.AppPath));
        Assert.True(new FileInfo(result.AppPath!).Length > 1000);
        Assert.True(appRms > -50, "Loopback app-track RMS should prove the generated tone was captured.");
        Assert.Contains("\"version\": 2", File.ReadAllText(result.SidecarPath, Encoding.UTF8), StringComparison.Ordinal);
    }

    private static void CorruptDataSize(string path)
    {
        var bytes = File.ReadAllBytes(path);
        var idx = Encoding.ASCII.GetString(bytes).IndexOf("data", StringComparison.Ordinal);
        using var fs = new FileStream(path, FileMode.Open, FileAccess.ReadWrite, FileShare.None);
        fs.Position = idx + 4;
        fs.Write(new byte[4]);
    }

    private static void WriteRaw(string path, float[] samples)
    {
        var bytes = new byte[samples.Length * sizeof(float)];
        Buffer.BlockCopy(samples, 0, bytes, 0, bytes.Length);
        File.WriteAllBytes(path, bytes);
    }

    private static async Task RunAsync(string file, IReadOnlyList<string> args)
    {
        var psi = new ProcessStartInfo(file) { RedirectStandardError = true, UseShellExecute = false };
        foreach (var arg in args) psi.ArgumentList.Add(arg);
        using var p = Process.Start(psi) ?? throw new InvalidOperationException("Could not start process.");
        var stderr = await p.StandardError.ReadToEndAsync();
        await p.WaitForExitAsync();
        if (p.ExitCode != 0) throw new InvalidOperationException(stderr);
    }

    private sealed class TestDirectory : IDisposable
    {
        public string Path { get; }
        private TestDirectory(string path) => Path = path;
        public static TestDirectory Create()
        {
            var root = System.IO.Path.Combine(AppContext.BaseDirectory, "TestWork");
            Directory.CreateDirectory(root);
            var path = System.IO.Path.Combine(root, Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(path);
            return new TestDirectory(path);
        }
        public void Dispose()
        {
            if (!Directory.Exists(Path)) return;
            try { Directory.Delete(Path, true); } catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
    }
}
