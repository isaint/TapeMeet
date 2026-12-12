using System.Buffers.Binary;
using System.Collections.Concurrent;
using System.Diagnostics;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Text;
using NAudio.CoreAudioApi;
using NAudio.Wave;

namespace AIMeetings.Audio;

public static class AudioConstants
{
    public const int TargetSampleRate = 16_000;
    public const int BytesPerFloat = 4;
}

public enum RecordingRole { Mix, App, Mic }

public enum RecordingContainer { Flac, Wav }

public sealed record RecordingFileInfo(string Stem, RecordingRole Role, RecordingContainer Container);

public static class RecordingFileSuffix
{
    public const string MixRole = "_mix";
    public const string AppRole = "_app";
    public const string MicRole = "_mic";
    public const string ArchiveExtension = "flac";
    public const string LiveExtension = "wav";
    public const string AppRaw = "_app16k_raw.tmp";
    public const string LegacyAppRaw = "_app_raw.tmp";
    public const string SidecarSuffix = "_meta.json";
    public static readonly string[] Extensions = [ArchiveExtension, LiveExtension];

    public static string CreateStem(DateTimeOffset localTime) =>
        localTime.ToLocalTime().ToString("yyyyMMdd_HHmmss", CultureInfo.InvariantCulture);

    public static string Build(string stem, RecordingRole role, RecordingContainer container = RecordingContainer.Flac) =>
        $"{stem}{RoleSuffix(role)}.{Extension(container)}";

    public static string BuildSidecar(string stem) => $"{stem}{SidecarSuffix}";

    public static string RoleSuffix(RecordingRole role) => role switch
    {
        RecordingRole.Mix => MixRole,
        RecordingRole.App => AppRole,
        RecordingRole.Mic => MicRole,
        _ => throw new ArgumentOutOfRangeException(nameof(role))
    };

    public static string Extension(RecordingContainer container) => container switch
    {
        RecordingContainer.Flac => ArchiveExtension,
        RecordingContainer.Wav => LiveExtension,
        _ => throw new ArgumentOutOfRangeException(nameof(container))
    };

    public static RecordingFileInfo? Parse(string fileName)
    {
        foreach (RecordingContainer container in Enum.GetValues<RecordingContainer>())
        {
            var ext = Extension(container);
            foreach (RecordingRole role in Enum.GetValues<RecordingRole>())
            {
                var suffix = $"{RoleSuffix(role)}.{ext}";
                if (fileName.EndsWith(suffix, StringComparison.OrdinalIgnoreCase))
                    return new RecordingFileInfo(fileName[..^suffix.Length], role, container);
            }
        }
        return null;
    }

    public static string? StripAppRaw(string fileName)
    {
        foreach (var suffix in new[] { AppRaw, LegacyAppRaw })
            if (fileName.EndsWith(suffix, StringComparison.OrdinalIgnoreCase))
                return fileName[..^suffix.Length];
        return null;
    }

    public static string? Resolve(string directory, string stem, RecordingRole role)
    {
        foreach (var ext in Extensions)
        {
            var path = Path.Combine(directory, $"{stem}{RoleSuffix(role)}.{ext}");
            if (File.Exists(path)) return path;
        }
        return null;
    }
}

public sealed record RecordingMetadata(
    string Title,
    string AppName,
    DateTimeOffset StartedAt,
    DateTimeOffset StoppedAt,
    IReadOnlyList<string>? Participants = null,
    string? NoteRelativePath = null);

public sealed record RecordingResult(
    string MixPath,
    string? AppPath,
    string? MicPath,
    TimeSpan MixDuration,
    TimeSpan AppDuration,
    TimeSpan MicDuration,
    double MicDelaySeconds,
    string SidecarPath);

public static class RecordingSidecar
{
    public const int CurrentVersion = 2;

    public static string Write(
        string directory,
        string stem,
        RecordingMetadata metadata,
        double micDelaySeconds,
        string mixFile,
        string? appFile,
        string? micFile)
    {
        Directory.CreateDirectory(directory);
        var path = Path.Combine(directory, RecordingFileSuffix.BuildSidecar(stem));
        File.WriteAllText(path, Serialize(metadata, micDelaySeconds, mixFile, appFile, micFile), new UTF8Encoding(false));
        return path;
    }

    public static string Serialize(RecordingMetadata metadata, double micDelaySeconds, string mixFile, string? appFile, string? micFile)
    {
        const string nl = "\n";
        static string S(string s) => System.Text.Json.JsonSerializer.Serialize(s);
        static string D(DateTimeOffset d) => S(d.ToUniversalTime().ToString("yyyy-MM-dd'T'HH:mm:ss'Z'", CultureInfo.InvariantCulture));
        var participants = metadata.Participants is { Count: > 0 }
            ? string.Join($",{nl}    ", metadata.Participants.Select(S))
            : string.Empty;
        var note = metadata.NoteRelativePath is null ? "null" : S(metadata.NoteRelativePath);
        return "{" + nl +
               $"  \"appName\": {S(metadata.AppName)},{nl}" +
               $"  \"files\": {{{nl}" +
               $"    \"app\": {(appFile is null ? "null" : S(appFile))},{nl}" +
               $"    \"mic\": {(micFile is null ? "null" : S(micFile))},{nl}" +
               $"    \"mix\": {S(mixFile)}{nl}" +
               $"  }},{nl}" +
               $"  \"micDelaySeconds\": {FormatDelay(micDelaySeconds)},{nl}" +
               $"  \"noteRelativePath\": {note},{nl}" +
               (participants.Length == 0 ? $"  \"participants\": [],{nl}" : $"  \"participants\": [{nl}    {participants}{nl}  ],{nl}") +
               $"  \"startedAt\": {D(metadata.StartedAt)},{nl}" +
               $"  \"stoppedAt\": {D(metadata.StoppedAt)},{nl}" +
               $"  \"title\": {S(metadata.Title)},{nl}" +
               $"  \"version\": {CurrentVersion}{nl}" +
               "}";
    }

    /// <summary>
    /// Renders the mic delay as a JSON number.
    ///
    /// JSON has no way to express NaN or infinity, and .NET renders them as bare
    /// <c>NaN</c>/<c>Infinity</c> tokens, which would make the whole sidecar
    /// unparseable — the queue would then reject the recording permanently rather
    /// than merely misalign it. A non-finite delay is reachable in practice: it
    /// falls out of the timestamp arithmetic when a capture endpoint never
    /// delivers a first buffer. Degrading to 0 costs at most some track alignment
    /// and keeps the recording processable.
    /// </summary>
    internal static string FormatDelay(double micDelaySeconds)
    {
        if (double.IsNaN(micDelaySeconds) || double.IsInfinity(micDelaySeconds))
        {
            return "0";
        }

        return micDelaySeconds.ToString("0.###", CultureInfo.InvariantCulture);
    }
}

public static class AudioMath
{
    public static float[] DownmixToMono(ReadOnlySpan<float> interleaved, int channels)
    {
        if (channels <= 0) throw new ArgumentOutOfRangeException(nameof(channels));
        if (channels == 1) return interleaved.ToArray();
        var frames = interleaved.Length / channels;
        var mono = new float[frames];
        for (var frame = 0; frame < frames; frame++)
        {
            double sum = 0;
            for (var ch = 0; ch < channels; ch++) sum += interleaved[(frame * channels) + ch];
            mono[frame] = (float)(sum / channels);
        }
        return mono;
    }

    public static float[] ResampleLinear(ReadOnlySpan<float> samples, int sourceRate, int targetRate)
    {
        if (sourceRate <= 0 || targetRate <= 0) throw new ArgumentOutOfRangeException(nameof(sourceRate));
        if (sourceRate == targetRate) return samples.ToArray();
        if (samples.IsEmpty) return [];
        var outputCount = Math.Max(1, (int)Math.Round(samples.Length * (double)targetRate / sourceRate));
        var output = new float[outputCount];
        var ratio = (double)sourceRate / targetRate;
        for (var i = 0; i < output.Length; i++)
        {
            var src = i * ratio;
            var lo = Math.Min((int)src, samples.Length - 1);
            var hi = Math.Min(lo + 1, samples.Length - 1);
            var frac = (float)(src - lo);
            output[i] = (samples[lo] * (1 - frac)) + (samples[hi] * frac);
        }
        return output;
    }

    public static float[] MixAligned(ReadOnlySpan<float> app, ReadOnlySpan<float> mic, double micDelaySeconds, int sampleRate)
    {
        var delaySamples = (int)Math.Round(micDelaySeconds * sampleRate);
        var appOffset = delaySamples < 0 ? -delaySamples : 0;
        var micOffset = delaySamples > 0 ? delaySamples : 0;
        var len = Math.Max(appOffset + app.Length, micOffset + mic.Length);
        var mixed = new float[len];
        for (var i = 0; i < len; i++)
        {
            var hasA = i >= appOffset && i - appOffset < app.Length;
            var hasM = i >= micOffset && i - micOffset < mic.Length;
            var value = 0f;
            if (hasA && hasM) value = (app[i - appOffset] + mic[i - micOffset]) / 2f;
            else if (hasA) value = app[i - appOffset];
            else if (hasM) value = mic[i - micOffset];
            mixed[i] = Math.Clamp(value, -1f, 1f);
        }
        return mixed;
    }

    public static double RmsDbfs(ReadOnlySpan<float> samples)
    {
        if (samples.IsEmpty) return double.NegativeInfinity;
        double sum = 0;
        foreach (var sample in samples)
        {
            var clamped = Math.Clamp(sample, -1f, 1f);
            sum += clamped * clamped;
        }
        var rms = Math.Sqrt(sum / samples.Length);
        return 20 * Math.Log10(Math.Max(rms, 1e-10));
    }

    public static float[] BytesToMonoFloat(byte[] buffer, int count, WaveFormat format)
    {
        var channels = format.Channels;
        var bits = format.BitsPerSample;
        var bytesPerSample = bits / 8;
        var totalSamples = count / bytesPerSample;
        var floats = new float[totalSamples];
        for (var i = 0; i < totalSamples; i++)
        {
            var offset = i * bytesPerSample;
            floats[i] = format.Encoding switch
            {
                WaveFormatEncoding.IeeeFloat when bits == 32 => BitConverter.ToSingle(buffer, offset),
                WaveFormatEncoding.Extensible when bits == 32 => BitConverter.ToSingle(buffer, offset),
                WaveFormatEncoding.Extensible when bits == 16 => BinaryPrimitives.ReadInt16LittleEndian(buffer.AsSpan(offset, 2)) / 32768f,
                WaveFormatEncoding.Extensible when bits == 24 => ReadInt24(buffer.AsSpan(offset, 3)) / 8388608f,
                WaveFormatEncoding.Pcm when bits == 16 => BinaryPrimitives.ReadInt16LittleEndian(buffer.AsSpan(offset, 2)) / 32768f,
                WaveFormatEncoding.Pcm when bits == 24 => ReadInt24(buffer.AsSpan(offset, 3)) / 8388608f,
                WaveFormatEncoding.Pcm when bits == 32 => BinaryPrimitives.ReadInt32LittleEndian(buffer.AsSpan(offset, 4)) / 2147483648f,
                _ => throw new NotSupportedException($"Unsupported WASAPI format: {format.Encoding} {bits}-bit")
            };
        }
        return DownmixToMono(floats, channels);
    }

    private static int ReadInt24(ReadOnlySpan<byte> bytes)
    {
        var value = bytes[0] | (bytes[1] << 8) | (bytes[2] << 16);
        return (value & 0x800000) != 0 ? value | unchecked((int)0xFF000000) : value;
    }
}

public sealed record SilenceState(bool MicSilentWhileAppHasAudio, bool AppSilentWhileMicHasAudio, bool BothSilent);
public sealed record SilenceWarning(SilenceState State, DateTimeOffset Since);
public sealed record AudioLevelEvent(RecordingRole Role, double Dbfs, DateTimeOffset Timestamp);

/// <summary>
/// A window of capture audio, already normalized to 16 kHz mono.
///
/// Published so live consumers — captions above all — can ride the recording's own capture
/// devices instead of opening a second WASAPI client per channel. Two clients on one
/// endpoint drift apart and double the device's exclusive-mode failure surface, and a
/// caption transcribed from audio the recording never saw cannot be reconciled with the
/// transcript afterwards.
/// </summary>
public sealed record AudioFrameEvent(RecordingRole Role, float[] Samples, int SampleRate, DateTimeOffset Timestamp);

public sealed class SilentRecordingMonitor
{
    private readonly double _silenceThreshold;
    private readonly double _speechThreshold;
    private readonly TimeSpan _window;
    private DateTimeOffset? _micSilentSince;
    private DateTimeOffset? _appSilentSince;
    private DateTimeOffset? _bothSilentSince;
    private SilenceState _latched = new(false, false, false);

    public SilentRecordingMonitor(double silenceThresholdDbfs = -60, double speechThresholdDbfs = -50, TimeSpan? warningWindow = null)
    {
        _silenceThreshold = silenceThresholdDbfs;
        _speechThreshold = speechThresholdDbfs;
        _window = warningWindow ?? TimeSpan.FromSeconds(90);
    }

    public SilenceWarning? Update(double micDbfs, double appDbfs, DateTimeOffset now)
    {
        var micSilent = micDbfs <= _silenceThreshold;
        var appSilent = appDbfs <= _silenceThreshold;
        var micSpeech = micDbfs >= _speechThreshold;
        var appSpeech = appDbfs >= _speechThreshold;
        var micAsym = micSilent && appSpeech;
        var appAsym = appSilent && micSpeech;
        var both = micSilent && appSilent;
        UpdateSince(ref _micSilentSince, micAsym, now);
        UpdateSince(ref _appSilentSince, appAsym, now);
        UpdateSince(ref _bothSilentSince, both, now);
        var next = new SilenceState(
            _micSilentSince is { } ms && now - ms >= _window,
            _appSilentSince is { } ass && now - ass >= _window,
            _bothSilentSince is { } bs && now - bs >= _window);
        var changed = next != _latched;
        _latched = next;
        if (!changed || (!next.MicSilentWhileAppHasAudio && !next.AppSilentWhileMicHasAudio && !next.BothSilent)) return null;
        var since = next.BothSilent ? _bothSilentSince!.Value : next.MicSilentWhileAppHasAudio ? _micSilentSince!.Value : _appSilentSince!.Value;
        return new SilenceWarning(next, since);
    }

    private static void UpdateSince(ref DateTimeOffset? since, bool active, DateTimeOffset now) => since = active ? since ?? now : null;
}

public sealed record AudioDeviceInfo(string Id, string Name, bool IsDefault, DataFlow Flow, int SampleRate, int Channels);

public sealed class AudioDeviceEnumerator
{
    public IReadOnlyList<AudioDeviceInfo> ListRenderEndpoints() => List(DataFlow.Render);
    public IReadOnlyList<AudioDeviceInfo> ListCaptureEndpoints() => List(DataFlow.Capture);

    /// <summary>
    /// Lists active endpoints for a direction.
    ///
    /// Every step here can fail on a machine whose audio stack is in an unusual
    /// state — no default endpoint at all (RDP without audio redirection), or a
    /// device disappearing between enumeration and interrogation. This feeds the
    /// Settings device pickers, so an exception would make Settings unopenable
    /// rather than merely showing an empty list.
    /// </summary>
    private static IReadOnlyList<AudioDeviceInfo> List(DataFlow flow)
    {
        try
        {
            using var enumerator = new MMDeviceEnumerator();
            string? defaultId = null;
            try
            {
                if (enumerator.HasDefaultAudioEndpoint(flow, Role.Multimedia))
                {
                    using var defaultDevice = enumerator.GetDefaultAudioEndpoint(flow, Role.Multimedia);
                    defaultId = defaultDevice.ID;
                }
            }
            catch (Exception ex) when (ex is NAudio.MmException or COMException)
            {
                // No default endpoint; every device is simply reported as non-default.
            }

            var results = new List<AudioDeviceInfo>();
            foreach (var device in enumerator.EnumerateAudioEndPoints(flow, DeviceState.Active))
            {
                try
                {
                    var format = device.AudioClient.MixFormat;
                    results.Add(new AudioDeviceInfo(
                        device.ID, device.FriendlyName, device.ID == defaultId, flow,
                        format.SampleRate, format.Channels));
                }
                catch (Exception ex) when (ex is NAudio.MmException or COMException)
                {
                    // Skip a device that vanished or refuses to describe itself.
                }
            }

            return results;
        }
        catch (Exception ex) when (ex is NAudio.MmException or COMException)
        {
            return [];
        }
    }
}

public interface IAudioCaptureSource : IDisposable
{
    event EventHandler<AudioCapturedEventArgs>? DataAvailable;
    WaveFormat WaveFormat { get; }
    void Start();
    void Stop();
}

public sealed class AudioCapturedEventArgs : EventArgs
{
    public AudioCapturedEventArgs(byte[] buffer, int bytesRecorded, DateTimeOffset timestamp)
    {
        Buffer = buffer;
        BytesRecorded = bytesRecorded;
        Timestamp = timestamp;
    }
    public byte[] Buffer { get; }
    public int BytesRecorded { get; }
    public DateTimeOffset Timestamp { get; }
}

public sealed class WasapiCaptureSource : IAudioCaptureSource
{
    private readonly WasapiCapture _capture;
    public event EventHandler<AudioCapturedEventArgs>? DataAvailable;
    public WaveFormat WaveFormat => _capture.WaveFormat;
    public WasapiCaptureSource(MMDevice device)
    {
        _capture = new WasapiCapture(device);
        _capture.DataAvailable += (_, e) =>
        {
            var copy = new byte[e.BytesRecorded];
            Buffer.BlockCopy(e.Buffer, 0, copy, 0, e.BytesRecorded);
            DataAvailable?.Invoke(this, new AudioCapturedEventArgs(copy, e.BytesRecorded, DateTimeOffset.UtcNow));
        };
        _capture.RecordingStopped += (_, _) => Stop();
    }
    public void Start() => _capture.StartRecording();
    public void Stop()
    {
        try { _capture.StopRecording(); } catch (InvalidOperationException) { }
    }
    public void Dispose() => _capture.Dispose();
}

public sealed class WasapiLoopbackCaptureSource : IAudioCaptureSource
{
    private readonly WasapiLoopbackCapture _capture;
    public event EventHandler<AudioCapturedEventArgs>? DataAvailable;
    public WaveFormat WaveFormat => _capture.WaveFormat;
    public WasapiLoopbackCaptureSource(MMDevice device)
    {
        _capture = new WasapiLoopbackCapture(device);
        _capture.DataAvailable += (_, e) =>
        {
            var copy = new byte[e.BytesRecorded];
            Buffer.BlockCopy(e.Buffer, 0, copy, 0, e.BytesRecorded);
            DataAvailable?.Invoke(this, new AudioCapturedEventArgs(copy, e.BytesRecorded, DateTimeOffset.UtcNow));
        };
        _capture.RecordingStopped += (_, _) => Stop();
    }
    public void Start() => _capture.StartRecording();
    public void Stop()
    {
        try { _capture.StopRecording(); } catch (InvalidOperationException) { }
    }
    public void Dispose() => _capture.Dispose();
}

public interface IRecordingSession : IAsyncDisposable
{
    event EventHandler<AudioLevelEvent>? LevelUpdated;
    event EventHandler<SilenceWarning>? SilenceWarning;

    /// <summary>
    /// Raised for every capture buffer, resampled to 16 kHz mono. Resampling only happens
    /// when something is subscribed, so an idle feature costs nothing.
    /// </summary>
    event EventHandler<AudioFrameEvent>? FrameCaptured;

    Task StartAsync(CancellationToken cancellationToken = default);
    Task<RecordingResult> StopAsync(RecordingMetadata metadata, CancellationToken cancellationToken = default);
}

public sealed class RecordingSessionOptions
{
    public required string OutputDirectory { get; init; }
    public string? Stem { get; init; }
    public string? FfmpegPath { get; init; }
    public IAudioCaptureSource? AppSource { get; init; }
    public IAudioCaptureSource? MicSource { get; init; }
}

public sealed class RecordingSession : IRecordingSession
{
    private readonly RecordingSessionOptions _options;
    private readonly object _sync = new();
    private readonly SilentRecordingMonitor _silence = new();
    private readonly FlacArchiver _archiver;
    private IAudioCaptureSource? _app;
    private IAudioCaptureSource? _mic;
    private FileStream? _appRaw;
    private WaveFileWriter? _micWriter;
    private DateTimeOffset? _firstApp;
    private DateTimeOffset? _firstMic;
    private DateTimeOffset _lastFlushUtc = DateTimeOffset.MinValue;
    private DateTimeOffset _lastFsyncUtc = DateTimeOffset.MinValue;
    private string _stem = string.Empty;
    private bool _recording;
    private double _lastAppDbfs = double.NegativeInfinity;
    private double _lastMicDbfs = double.NegativeInfinity;

    public event EventHandler<AudioLevelEvent>? LevelUpdated;
    public event EventHandler<SilenceWarning>? SilenceWarning;
    public event EventHandler<AudioFrameEvent>? FrameCaptured;

    public RecordingSession(RecordingSessionOptions options)
    {
        _options = options;
        _archiver = new FlacArchiver(options.FfmpegPath);
    }

    public Task StartAsync(CancellationToken cancellationToken = default)
    {
        cancellationToken.ThrowIfCancellationRequested();
        Directory.CreateDirectory(_options.OutputDirectory);
        _stem = _options.Stem ?? RecordingFileSuffix.CreateStem(DateTimeOffset.Now);
        _app = _options.AppSource ?? CreateDefaultLoopback();
        _mic = _options.MicSource ?? CreateDefaultMic();
        _appRaw = new FileStream(
            Path.Combine(_options.OutputDirectory, $"{_stem}{RecordingFileSuffix.AppRaw}"),
            FileMode.Create, FileAccess.Write, FileShare.Read, bufferSize: 16384);
        _micWriter = new WaveFileWriter(Path.Combine(_options.OutputDirectory, RecordingFileSuffix.Build(_stem, RecordingRole.Mic, RecordingContainer.Wav)), _mic.WaveFormat);
        _lastFlushUtc = DateTimeOffset.UtcNow;
        _lastFsyncUtc = DateTimeOffset.UtcNow;
        _app.DataAvailable += OnAppData;
        _mic.DataAvailable += OnMicData;
        _recording = true;
        _app.Start();
        _mic.Start();
        return Task.CompletedTask;
    }

    public async Task<RecordingResult> StopAsync(RecordingMetadata metadata, CancellationToken cancellationToken = default)
    {
        cancellationToken.ThrowIfCancellationRequested();
        if (!_recording) throw new InvalidOperationException("Not recording.");
        _recording = false;
        _app?.Stop();
        _mic?.Stop();
        _app?.Dispose();
        _mic?.Dispose();
        _appRaw?.Dispose();
        _micWriter?.Dispose();
        var micDelay = ((_firstMic ?? metadata.StartedAt) - (_firstApp ?? metadata.StartedAt)).TotalSeconds;
        if (double.IsNaN(micDelay) || double.IsInfinity(micDelay))
        {
            micDelay = 0;
        }
        return await BuildRecordingAsync(_options.OutputDirectory, _stem, micDelay, metadata, _archiver, cancellationToken).ConfigureAwait(false);
    }

    public async ValueTask DisposeAsync()
    {
        if (_recording)
        {
            try
            {
                var now = DateTimeOffset.UtcNow;
                await StopAsync(new RecordingMetadata("Interrupted", "", now, now)).ConfigureAwait(false);
            }
            catch (InvalidOperationException) { }
        }
        _app?.Dispose();
        _mic?.Dispose();
        _appRaw?.Dispose();
        _micWriter?.Dispose();
    }

    public static async Task<RecordingResult> BuildRecordingAsync(string directory, string stem, double micDelaySeconds, RecordingMetadata metadata, FlacArchiver archiver, CancellationToken cancellationToken)
    {
        var appRaw = Path.Combine(directory, $"{stem}{RecordingFileSuffix.AppRaw}");
        var appWav = Path.Combine(directory, RecordingFileSuffix.Build(stem, RecordingRole.App, RecordingContainer.Wav));
        var micWav = RecordingFileSuffix.Resolve(directory, stem, RecordingRole.Mic) ?? Path.Combine(directory, RecordingFileSuffix.Build(stem, RecordingRole.Mic, RecordingContainer.Wav));
        var appSamples = File.Exists(appRaw) ? ReadRawFloatFile(appRaw) : [];
        if (appSamples.Length > 0) WavPcm.WriteMono16(appWav, appSamples, AudioConstants.TargetSampleRate);
        var micSamples = File.Exists(micWav) && new FileInfo(micWav).Length > 44
            ? AudioMath.ResampleLinear(await archiver.LoadAsMonoFloatAsync(micWav, AudioConstants.TargetSampleRate, cancellationToken).ConfigureAwait(false), AudioConstants.TargetSampleRate, AudioConstants.TargetSampleRate)
            : [];
        var mix = AudioMath.MixAligned(appSamples, micSamples, micDelaySeconds, AudioConstants.TargetSampleRate);
        if (mix.Length == 0) throw new InvalidOperationException("No audio data recorded.");
        var mixWav = Path.Combine(directory, RecordingFileSuffix.Build(stem, RecordingRole.Mix, RecordingContainer.Wav));
        WavPcm.WriteMono16(mixWav, mix, AudioConstants.TargetSampleRate);
        var mixFlac = await archiver.EncodeToFlacAsync(mixWav, cancellationToken).ConfigureAwait(false);
        var appFlac = File.Exists(appWav) ? await archiver.EncodeToFlacAsync(appWav, cancellationToken).ConfigureAwait(false) : null;
        var micFlac = File.Exists(micWav) ? await archiver.EncodeToFlacAsync(micWav, cancellationToken).ConfigureAwait(false) : null;
        if (File.Exists(appRaw)) File.Delete(appRaw);
        var sidecar = RecordingSidecar.Write(directory, stem, metadata, micDelaySeconds, Path.GetFileName(mixFlac), appFlac is null ? null : Path.GetFileName(appFlac), micFlac is null ? null : Path.GetFileName(micFlac));
        return new RecordingResult(mixFlac, appFlac, micFlac, Duration(mix.Length), Duration(appSamples.Length), Duration(micSamples.Length), micDelaySeconds, sidecar);
    }

    private void OnAppData(object? sender, AudioCapturedEventArgs e)
    {
        lock (_sync)
        {
            _firstApp ??= e.Timestamp;
            var mono = AudioMath.BytesToMonoFloat(e.Buffer, e.BytesRecorded, _app!.WaveFormat);
            var resampled = AudioMath.ResampleLinear(mono, _app.WaveFormat.SampleRate, AudioConstants.TargetSampleRate);
            var bytes = new byte[resampled.Length * AudioConstants.BytesPerFloat];
            Buffer.BlockCopy(resampled, 0, bytes, 0, bytes.Length);
            _appRaw!.Write(bytes, 0, bytes.Length);
            MaybeFlushDurable(e.Timestamp);
            PublishLevel(RecordingRole.App, resampled, e.Timestamp);
            PublishFrame(RecordingRole.App, resampled, e.Timestamp);
        }
    }

    private void OnMicData(object? sender, AudioCapturedEventArgs e)
    {
        lock (_sync)
        {
            _firstMic ??= e.Timestamp;
            _micWriter!.Write(e.Buffer, 0, e.BytesRecorded);
            MaybeFlushDurable(e.Timestamp);
            var mono = AudioMath.BytesToMonoFloat(e.Buffer, e.BytesRecorded, _mic!.WaveFormat);
            PublishLevel(RecordingRole.Mic, mono, e.Timestamp);
            // The mic track is archived at its native rate and resampled once at the end,
            // so the 16 kHz conversion live consumers need does not exist yet here.
            if (FrameCaptured is not null)
            {
                PublishFrame(RecordingRole.Mic, AudioMath.ResampleLinear(mono, _mic.WaveFormat.SampleRate, AudioConstants.TargetSampleRate), e.Timestamp);
            }
        }
    }

    /// <summary>
    /// Durable periodic flush (~1 s to OS page cache) + fsync (~10 s to disk) so sudden power loss,
    /// BSOD, or process kill loses at most a few seconds of meeting audio (S1 06 §3.1 pattern).
    /// </summary>
    private void MaybeFlushDurable(DateTimeOffset now)
    {
        try
        {
            if ((now - _lastFsyncUtc).TotalSeconds >= 10.0)
            {
                _appRaw?.Flush(flushToDisk: true);
                _micWriter?.Flush();
                _lastFsyncUtc = now;
                _lastFlushUtc = now;
            }
            else if ((now - _lastFlushUtc).TotalSeconds >= 1.0)
            {
                _appRaw?.Flush(flushToDisk: false);
                _micWriter?.Flush();
                _lastFlushUtc = now;
            }
        }
        catch (IOException)
        {
            // Data remains in OS page cache; never abort a live recording on a transient fsync error.
        }
    }

    private void PublishFrame(RecordingRole role, float[] samples, DateTimeOffset timestamp)
    {
        if (samples.Length == 0) return;
        FrameCaptured?.Invoke(this, new AudioFrameEvent(role, samples, AudioConstants.TargetSampleRate, timestamp));
    }

    private void PublishLevel(RecordingRole role, ReadOnlySpan<float> samples, DateTimeOffset timestamp)
    {
        var dbfs = AudioMath.RmsDbfs(samples);
        if (role == RecordingRole.App) _lastAppDbfs = dbfs; else _lastMicDbfs = dbfs;
        LevelUpdated?.Invoke(this, new AudioLevelEvent(role, dbfs, timestamp));
        var warning = _silence.Update(_lastMicDbfs, _lastAppDbfs, timestamp);
        if (warning is not null) SilenceWarning?.Invoke(this, warning);
    }

    /// <summary>
    /// Opens the default render endpoint for loopback capture.
    ///
    /// A machine can legitimately have no default render endpoint — an RDP session
    /// without audio redirection, a desktop with every output unplugged, or a
    /// device removed mid-meeting. WASAPI reports that as a bare COMException
    /// ("Element not found"), which would otherwise abort the whole recording and
    /// lose the microphone side too. Capturing one side of a meeting is far better
    /// than capturing neither, so a missing endpoint degrades to a silent track.
    /// </summary>
    private static IAudioCaptureSource CreateDefaultLoopback()
    {
        var device = TryGetDefaultEndpoint(DataFlow.Render);
        return device is null
            ? new SilentCaptureSource(WaveFormat.CreateIeeeFloatWaveFormat(AudioConstants.TargetSampleRate, 1))
            : new WasapiLoopbackCaptureSource(device);
    }

    /// <summary>
    /// Opens the default capture endpoint. As with the render endpoint, a machine
    /// with no microphone must still be able to record what the meeting app plays.
    /// </summary>
    private static IAudioCaptureSource CreateDefaultMic()
    {
        var device = TryGetDefaultEndpoint(DataFlow.Capture);
        return device is null
            ? new SilentCaptureSource(WaveFormat.CreateIeeeFloatWaveFormat(AudioConstants.TargetSampleRate, 1))
            : new WasapiCaptureSource(device);
    }

    /// <summary>Returns the default endpoint for a direction, or null when there is none.</summary>
    public static MMDevice? TryGetDefaultEndpoint(DataFlow flow)
    {
        try
        {
            using var enumerator = new MMDeviceEnumerator();
            if (!enumerator.HasDefaultAudioEndpoint(flow, Role.Multimedia))
            {
                return null;
            }

            return enumerator.GetDefaultAudioEndpoint(flow, Role.Multimedia);
        }
        catch (COMException)
        {
            return null;
        }
    }

    private static float[] ReadRawFloatFile(string path)
    {
        var bytes = File.ReadAllBytes(path);
        var samples = new float[bytes.Length / AudioConstants.BytesPerFloat];
        Buffer.BlockCopy(bytes, 0, samples, 0, samples.Length * AudioConstants.BytesPerFloat);
        return samples;
    }

    private static TimeSpan Duration(int samples) => TimeSpan.FromSeconds(samples / (double)AudioConstants.TargetSampleRate);
}

public sealed class FlacArchiver
{
    private readonly string _ffmpegPath;
    private readonly string _ffprobePath;
    public FlacArchiver(string? ffmpegPath = null)
    {
        _ffmpegPath = ffmpegPath ?? FindOnPath("ffmpeg") ?? throw new FileNotFoundException("ffmpeg was not found on PATH. Install ffmpeg or pass an explicit path.");
        _ffprobePath = FindOnPath("ffprobe") ?? "ffprobe";
    }

    public async Task<string> EncodeToFlacAsync(string sourcePath, CancellationToken cancellationToken = default)
    {
        if (Path.GetExtension(sourcePath).Equals(".flac", StringComparison.OrdinalIgnoreCase)) return sourcePath;
        var dest = Path.ChangeExtension(sourcePath, ".flac");
        if (File.Exists(dest)) File.Delete(dest);
        await RunAsync(_ffmpegPath, ["-y", "-hide_banner", "-loglevel", "error", "-i", sourcePath, "-ac", "1", "-ar", AudioConstants.TargetSampleRate.ToString(CultureInfo.InvariantCulture), dest], cancellationToken).ConfigureAwait(false);
        if (new FileInfo(dest).Length <= 0) throw new InvalidOperationException($"ffmpeg produced an empty FLAC: {dest}");
        File.Delete(sourcePath);
        return dest;
    }

    public async Task<float[]> LoadAsMonoFloatAsync(string sourcePath, int sampleRate = AudioConstants.TargetSampleRate, CancellationToken cancellationToken = default)
    {
        var psi = CreateStartInfo(_ffmpegPath, ["-hide_banner", "-loglevel", "error", "-i", sourcePath, "-f", "f32le", "-ac", "1", "-ar", sampleRate.ToString(CultureInfo.InvariantCulture), "pipe:1"]);
        psi.RedirectStandardOutput = true;
        using var process = Process.Start(psi) ?? throw new InvalidOperationException("Could not start ffmpeg.");
        using var ms = new MemoryStream();
        await process.StandardOutput.BaseStream.CopyToAsync(ms, cancellationToken).ConfigureAwait(false);
        await process.WaitForExitAsync(cancellationToken).ConfigureAwait(false);
        if (process.ExitCode != 0) throw new InvalidOperationException($"ffmpeg failed to decode {sourcePath}.");
        var bytes = ms.ToArray();
        var samples = new float[bytes.Length / AudioConstants.BytesPerFloat];
        Buffer.BlockCopy(bytes, 0, samples, 0, samples.Length * AudioConstants.BytesPerFloat);
        return samples;
    }

    public async Task<string> ProbeAsync(string sourcePath, CancellationToken cancellationToken = default) =>
        await RunAsync(_ffprobePath, ["-v", "error", "-select_streams", "a:0", "-show_entries", "stream=sample_rate,channels,duration", "-of", "default=noprint_wrappers=1", sourcePath], cancellationToken).ConfigureAwait(false);

    private static async Task<string> RunAsync(string file, IReadOnlyList<string> args, CancellationToken cancellationToken)
    {
        var psi = CreateStartInfo(file, args);
        using var process = Process.Start(psi) ?? throw new InvalidOperationException($"Could not start {file}.");
        var stdout = await process.StandardOutput.ReadToEndAsync(cancellationToken).ConfigureAwait(false);
        var stderr = await process.StandardError.ReadToEndAsync(cancellationToken).ConfigureAwait(false);
        await process.WaitForExitAsync(cancellationToken).ConfigureAwait(false);
        if (process.ExitCode != 0) throw new InvalidOperationException($"{Path.GetFileName(file)} failed: {stderr}");
        return stdout.Length > 0 ? stdout : stderr;
    }

    private static ProcessStartInfo CreateStartInfo(string file, IReadOnlyList<string> args)
    {
        var psi = new ProcessStartInfo(file) { RedirectStandardError = true, RedirectStandardOutput = true, UseShellExecute = false };
        foreach (var arg in args) psi.ArgumentList.Add(arg);
        return psi;
    }

    private static string? FindOnPath(string executable)
    {
        var path = Environment.GetEnvironmentVariable("PATH") ?? string.Empty;
        var candidates = path.Split(Path.PathSeparator).Select(p => Path.Combine(p, executable + ".exe")).Concat(path.Split(Path.PathSeparator).Select(p => Path.Combine(p, executable)));
        return candidates.FirstOrDefault(File.Exists);
    }
}

public static class WavPcm
{
    public static void WriteMono16(string path, ReadOnlySpan<float> samples, int sampleRate)
    {
        using var writer = new WaveFileWriter(path, new WaveFormat(sampleRate, 16, 1));
        foreach (var sample in samples)
        {
            var value = (short)Math.Round(Math.Clamp(sample, -1f, 1f) * short.MaxValue);
            writer.WriteByte((byte)(value & 0xff));
            writer.WriteByte((byte)((value >> 8) & 0xff));
        }
    }
}

public static class WavHeaderRepair
{
    public static bool RepairIfNeeded(string path)
    {
        using var fs = new FileStream(path, FileMode.Open, FileAccess.ReadWrite, FileShare.Read);
        if (fs.Length < 44) return false;
        Span<byte> header = stackalloc byte[12];
        fs.ReadExactly(header);
        if (Encoding.ASCII.GetString(header[..4]) != "RIFF" || Encoding.ASCII.GetString(header[8..12]) != "WAVE") return false;
        long offset = 12;
        Span<byte> chunk = stackalloc byte[8];
        while (offset + 8 <= fs.Length)
        {
            fs.Position = offset;
            fs.ReadExactly(chunk);
            var id = Encoding.ASCII.GetString(chunk[..4]);
            var declared = BinaryPrimitives.ReadUInt32LittleEndian(chunk[4..8]);
            if (id == "data")
            {
                if (declared != 0) return false;
                var actual = checked((uint)(fs.Length - offset - 8));
                fs.Position = offset + 4;
                Span<byte> sizeBytes = stackalloc byte[4];
                BinaryPrimitives.WriteUInt32LittleEndian(sizeBytes, actual);
                fs.Write(sizeBytes);
                fs.Position = 4;
                BinaryPrimitives.WriteUInt32LittleEndian(sizeBytes, checked((uint)(fs.Length - 8)));
                fs.Write(sizeBytes);
                return true;
            }
            offset += 8 + declared + (declared & 1);
        }
        return false;
    }
}

public sealed record CrashRecoveryResult(string Stem, string MixPath, bool WavHeaderRepaired);

/// <summary>
/// Atomic live session breadcrumb (`&lt;stem&gt;_active.json`) written when recording starts and deleted
/// on clean stop. If Windows crashes, reboots, or loses power mid-meeting, <see cref="CrashRecovery"/>
/// restores the original meeting title, app name, and start timestamp instead of blank metadata.
/// </summary>
public sealed record ActiveSessionBreadcrumb(string Stem, string Title, string AppName, DateTimeOffset StartedAt)
{
    public const string Suffix = "_active.json";
    public static string PathFor(string directory, string stem) => Path.Combine(directory, $"{stem}{Suffix}");

    public static void Write(string directory, ActiveSessionBreadcrumb breadcrumb)
    {
        try
        {
            Directory.CreateDirectory(directory);
            var target = PathFor(directory, breadcrumb.Stem);
            var tmp = target + ".tmp";
            File.WriteAllText(tmp, System.Text.Json.JsonSerializer.Serialize(breadcrumb), new UTF8Encoding(false));
            File.Move(tmp, target, overwrite: true);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { }
    }

    public static ActiveSessionBreadcrumb? TryRead(string directory, string stem)
    {
        try
        {
            var path = PathFor(directory, stem);
            if (!File.Exists(path)) return null;
            return System.Text.Json.JsonSerializer.Deserialize<ActiveSessionBreadcrumb>(File.ReadAllText(path, Encoding.UTF8));
        }
        catch (Exception) { return null; }
    }

    public static void Delete(string directory, string stem)
    {
        try { File.Delete(PathFor(directory, stem)); } catch (Exception) { }
    }
}

public sealed class CrashRecovery
{
    private readonly FlacArchiver _archiver;
    public CrashRecovery(FlacArchiver? archiver = null) => _archiver = archiver ?? new FlacArchiver();

    public async Task<IReadOnlyList<CrashRecoveryResult>> RecoverOrphansAsync(string directory, CancellationToken cancellationToken = default)
    {
        var names = Directory.Exists(directory) ? Directory.GetFileSystemEntries(directory).Select(Path.GetFileName).OfType<string>().ToArray() : [];
        var mixStems = names.Select(RecordingFileSuffix.Parse).Where(p => p?.Role == RecordingRole.Mix).Select(p => p!.Stem).ToHashSet(StringComparer.OrdinalIgnoreCase);

        // Recover both app-raw orphans AND mic-only WAV orphans (e.g. when loopback failed or app was killed early)
        var rawStems = names.Select(RecordingFileSuffix.StripAppRaw).OfType<string>();
        var micOnlyStems = names.Select(RecordingFileSuffix.Parse)
            .Where(p => p is { Role: RecordingRole.Mic, Container: RecordingContainer.Wav })
            .Select(p => p!.Stem);
        var candidateStems = rawStems.Concat(micOnlyStems).Distinct(StringComparer.OrdinalIgnoreCase);

        var results = new List<CrashRecoveryResult>();
        foreach (var stem in candidateStems)
        {
            if (mixStems.Contains(stem)) continue;
            var micWav = Path.Combine(directory, RecordingFileSuffix.Build(stem, RecordingRole.Mic, RecordingContainer.Wav));
            var appRaw = Path.Combine(directory, $"{stem}{RecordingFileSuffix.AppRaw}");
            var hasMic = File.Exists(micWav) && new FileInfo(micWav).Length > 44;
            var hasApp = File.Exists(appRaw) && new FileInfo(appRaw).Length > 0;
            if (!hasMic && !hasApp)
            {
                ActiveSessionBreadcrumb.Delete(directory, stem);
                continue;
            }
            var repaired = File.Exists(micWav) && WavHeaderRepair.RepairIfNeeded(micWav);
            var breadcrumb = ActiveSessionBreadcrumb.TryRead(directory, stem);
            var now = DateTimeOffset.UtcNow;
            var meta = breadcrumb is not null
                ? new RecordingMetadata($"{breadcrumb.Title}（崩溃恢复）", breadcrumb.AppName, breadcrumb.StartedAt, now)
                : new RecordingMetadata("崩溃恢复录音", "", now, now);
            var result = await RecordingSession.BuildRecordingAsync(directory, stem, 0, meta, _archiver, cancellationToken).ConfigureAwait(false);
            ActiveSessionBreadcrumb.Delete(directory, stem);
            results.Add(new CrashRecoveryResult(stem, result.MixPath, repaired));
        }
        return results;
    }

    public static IReadOnlyList<CrashRecoveryResult> RecoverOrphans(string directory) =>
        new CrashRecovery().RecoverOrphansAsync(directory).GetAwaiter().GetResult();
}

/// <summary>
/// Stands in for an audio endpoint that does not exist, emitting real-time silence.
///
/// It produces buffers on the wall clock rather than nothing at all, so the track
/// keeps the same duration as the one that is recording and the two stay aligned
/// through mixing. The silence monitor then reports the channel as silent, which is
/// exactly the signal the user should see.
/// </summary>
/// <summary>
/// Emits digital silence at a steady cadence so a track whose device is missing
/// still advances in step with the tracks that are recording.
///
/// This runs on a thread of its own rather than a <see cref="System.Timers.Timer"/>,
/// which schedules its callbacks on the thread pool. A saturated pool does not
/// slow those callbacks down, it stops them: with every worker blocked, a 20 ms
/// timer produced zero buffers in 300 ms on a ten-core machine. The pool is
/// saturated exactly when a meeting is being recorded and transcribed at once,
/// so the one moment this class exists for is the moment it would have gone
/// quiet — and a silent track that stops advancing is the track misalignment
/// this class is here to prevent.
/// </summary>
public sealed class SilentCaptureSource : IAudioCaptureSource
{
    private readonly int _intervalMilliseconds;
    private readonly int _bytesPerTick;
    private readonly object _gate = new();
    private Thread? _pump;
    private CancellationTokenSource? _cancellation;
    private bool _disposed;

    public SilentCaptureSource(WaveFormat waveFormat, int intervalMilliseconds = 100)
    {
        WaveFormat = waveFormat;
        _intervalMilliseconds = Math.Max(1, intervalMilliseconds);
        _bytesPerTick = waveFormat.AverageBytesPerSecond * _intervalMilliseconds / 1000;
    }

    public WaveFormat WaveFormat { get; }

    public event EventHandler<AudioCapturedEventArgs>? DataAvailable;

    public void Start()
    {
        lock (_gate)
        {
            if (_disposed || _pump is not null) return;
            var cancellation = new CancellationTokenSource();
            _cancellation = cancellation;
            _pump = new Thread(() => Pump(cancellation.Token))
            {
                IsBackground = true,
                Name = "silent-capture",
            };
            _pump.Start();
        }
    }

    /// <summary>
    /// Stops delivery and does not return until the pump has actually finished,
    /// so a caller that tears down its own state after <c>Stop()</c> cannot be
    /// handed one last buffer afterwards.
    /// </summary>
    public void Stop()
    {
        Thread? pump;
        CancellationTokenSource? cancellation;
        lock (_gate)
        {
            pump = _pump;
            cancellation = _cancellation;
            _pump = null;
            _cancellation = null;
        }

        if (cancellation is null) return;
        cancellation.Cancel();
        if (pump is not null && pump != Thread.CurrentThread) pump.Join();
        cancellation.Dispose();
    }

    private void Pump(CancellationToken token)
    {
        var clock = Stopwatch.StartNew();
        long dueAt = _intervalMilliseconds;
        while (!token.IsCancellationRequested)
        {
            var wait = dueAt - clock.ElapsedMilliseconds;
            // Waiting on the token rather than sleeping means Stop() is observed
            // immediately instead of after the rest of the current interval.
            if (wait > 0 && token.WaitHandle.WaitOne((int)wait)) return;
            if (token.IsCancellationRequested) return;

            DataAvailable?.Invoke(
                this, new AudioCapturedEventArgs(new byte[_bytesPerTick], _bytesPerTick, DateTimeOffset.Now));

            dueAt += _intervalMilliseconds;
            // Deadlines are absolute so small overruns do not accumulate into
            // drift, but after a real stall (a sleeping machine) catching up
            // tick by tick would spend that whole stall emitting a burst. Give
            // up on the missed intervals instead and pace from now.
            var behind = clock.ElapsedMilliseconds - dueAt;
            if (behind > _intervalMilliseconds) dueAt = clock.ElapsedMilliseconds + _intervalMilliseconds;
        }
    }

    public void Dispose()
    {
        lock (_gate)
        {
            if (_disposed) return;
            _disposed = true;
        }
        Stop();
    }
}

public sealed class SyntheticCaptureSource : IAudioCaptureSource
{    private readonly ConcurrentQueue<byte[]> _buffers = new();
    public event EventHandler<AudioCapturedEventArgs>? DataAvailable;
    public WaveFormat WaveFormat { get; }
    public SyntheticCaptureSource(WaveFormat waveFormat) => WaveFormat = waveFormat;
    public void AddFloatMonoBuffer(IEnumerable<float> samples)
    {
        var array = samples.ToArray();
        var bytes = new byte[array.Length * AudioConstants.BytesPerFloat];
        Buffer.BlockCopy(array, 0, bytes, 0, bytes.Length);
        _buffers.Enqueue(bytes);
    }
    public void Start()
    {
        while (_buffers.TryDequeue(out var bytes))
            DataAvailable?.Invoke(this, new AudioCapturedEventArgs(bytes, bytes.Length, DateTimeOffset.UtcNow));
    }
    public void Stop() { }
    public void Dispose() { }
}
