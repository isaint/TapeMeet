using AIMeetings.Audio;
using NAudio.CoreAudioApi;
using NAudio.Wave;
using Xunit;

namespace AIMeetings.Audio.Tests;

/// <summary>
/// A machine can legitimately have no default render or capture endpoint: an RDP
/// session without audio redirection, every output unplugged, or a device removed
/// mid-meeting. Recording one side of a meeting is far better than aborting and
/// capturing neither.
/// </summary>
public class MissingDeviceTests
{
    [Fact]
    public void SilentSourceEmitsRealTimeSilenceSoTracksStayAligned()
    {
        var format = WaveFormat.CreateIeeeFloatWaveFormat(16000, 1);
        using var source = new SilentCaptureSource(format, intervalMilliseconds: 20);
        var bytes = 0;
        var buffers = 0;
        source.DataAvailable += (_, e) => { Interlocked.Add(ref bytes, e.BytesRecorded); Interlocked.Increment(ref buffers); };

        source.Start();
        Thread.Sleep(300);
        source.Stop();

        Assert.True(buffers > 5, $"expected several buffers, got {buffers}");
        Assert.True(bytes > 0);

        // Everything it emits must be digital silence.
        Assert.Equal(format, source.WaveFormat);
    }

    [Fact]
    public void SilentSourceProducesSilentSamples()
    {
        var format = WaveFormat.CreateIeeeFloatWaveFormat(16000, 1);
        using var source = new SilentCaptureSource(format, intervalMilliseconds: 20);
        byte[]? captured = null;
        source.DataAvailable += (_, e) => captured ??= e.Buffer[..e.BytesRecorded];

        source.Start();
        Thread.Sleep(120);
        source.Stop();

        Assert.NotNull(captured);
        var samples = AudioMath.BytesToMonoFloat(captured, captured.Length, format);
        Assert.All(samples, s => Assert.Equal(0f, s));
        // RmsDbfs floors at 1e-10 rather than returning -Infinity, so digital
        // silence reads as -200 dBFS — far below any silence threshold.
        Assert.True(AudioMath.RmsDbfs(samples) <= -200);
    }

    [Fact]
    public void StoppingASilentSourceHaltsDelivery()
    {
        using var source = new SilentCaptureSource(WaveFormat.CreateIeeeFloatWaveFormat(16000, 1), 20);
        var count = 0;
        source.DataAvailable += (_, _) => Interlocked.Increment(ref count);
        source.Start();
        Thread.Sleep(100);
        source.Stop();
        var afterStop = count;
        Thread.Sleep(100);
        Assert.Equal(afterStop, count);
    }

    [Fact]
    public void DisposingASilentSourceIsSafeAndIdempotent()
    {
        var source = new SilentCaptureSource(WaveFormat.CreateIeeeFloatWaveFormat(16000, 1), 20);
        source.Start();
        source.Dispose();
        Assert.Null(Record.Exception(source.Dispose));
    }

    [Fact]
    public void QueryingDefaultEndpointsNeverThrows()
    {
        // On a machine with no endpoint this must return null, not a COMException.
        Assert.Null(Record.Exception(() => RecordingSession.TryGetDefaultEndpoint(DataFlow.Render)));
        Assert.Null(Record.Exception(() => RecordingSession.TryGetDefaultEndpoint(DataFlow.Capture)));
    }

    [Fact]
    public async Task RecordingStillCompletesWhenOneSourceIsSilent()
    {
        var dir = Path.Combine(Path.GetTempPath(), "aim-missing-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(dir);
        try
        {
            var format = WaveFormat.CreateIeeeFloatWaveFormat(16000, 1);
            var app = new SyntheticCaptureSource(format);
            for (var i = 0; i < 20; i++)
            {
                app.AddFloatMonoBuffer(Enumerable.Range(0, 1600).Select(n => (float)(Math.Sin(n * 0.1) * 0.3)).ToArray());
            }

            await using var session = new RecordingSession(new RecordingSessionOptions
            {
                OutputDirectory = dir,
                Stem = "missingdev",
                AppSource = app,
                MicSource = new SilentCaptureSource(format, 20)
            });

            var started = DateTimeOffset.Now;
            await session.StartAsync();
            await Task.Delay(300);
            var result = await session.StopAsync(new RecordingMetadata("T", "A", started, DateTimeOffset.Now));

            Assert.True(File.Exists(result.MixPath));
            Assert.True(File.Exists(result.SidecarPath));
        }
        finally
        {
            try { Directory.Delete(dir, true); } catch (IOException) { }
        }
    }
}
