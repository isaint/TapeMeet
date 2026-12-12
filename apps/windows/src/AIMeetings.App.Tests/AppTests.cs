using System.Net;
using System.Net.Sockets;
using AIMeetings.App;
using AIMeetings.Audio;
using AIMeetings.Detection;
using static AIMeetings.App.Tests.TestHelpers;

namespace AIMeetings.App.Tests;

public sealed class AppPathsTests
{
    [Fact] public void AppPaths_uses_expected_names() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); Assert.EndsWith("config\\settings.json", p.SettingsPath); Assert.EndsWith("state\\control-api.token", p.QueueTokenPath); }
    [Fact] public void AppPaths_creates_config() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); p.EnsureDirectories(); Assert.True(Directory.Exists(p.ConfigDirectory)); }
    [Fact] public void AppPaths_creates_state() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); p.EnsureDirectories(); Assert.True(Directory.Exists(p.StateDirectory)); }
    [Fact] public void AppPaths_creates_recordings() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); p.EnsureDirectories(); Assert.True(Directory.Exists(p.RecordingsDirectory)); }
    [Fact] public void AppPaths_creates_logs() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); p.EnsureDirectories(); Assert.True(Directory.Exists(p.LogsDirectory)); }
    [Fact] public void AppPaths_exposes_runtime_files() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); Assert.EndsWith("config\\queue.json", p.QueueConfigPath); Assert.EndsWith("logs\\transcription-engine.stderr.log", p.RuntimeStderrLogPath); }
}

public sealed class AppSettingsTests
{
    [Fact] public void Missing_settings_loads_defaults_and_saves() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Load(p); Assert.True(s.AutoRecord); Assert.True(File.Exists(p.SettingsPath)); }
    [Fact] public void Defaults_use_default_watched_apps() { using var d = TestDir.Create(); var s = AppSettings.Defaults(new AppPaths(d.Path)); Assert.Equal(MeetingPatterns.Defaults.Select(x => x.AppName), s.WatchedApps); }
    [Fact] public void Save_load_round_trips_auto_record() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Defaults(p); s.AutoRecord = false; s.Save(p); Assert.False(AppSettings.Load(p).AutoRecord); }
    [Fact] public void Legacy_settings_without_vault_leave_engine_config_authoritative() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); p.EnsureDirectories(); File.WriteAllText(p.SettingsPath, "{}"); Assert.Equal(string.Empty, AppSettings.Load(p).VaultRoot); }
    [Fact] public void Save_load_round_trips_vault() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Defaults(p); s.VaultRoot = Path.Combine(d.Path, "vault"); s.Save(p); Assert.Equal(s.VaultRoot, AppSettings.Load(p).VaultRoot); }
    [Fact] public void Save_load_round_trips_queue_port() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Defaults(p); s.QueueControlPort = 1234; s.Save(p); Assert.Equal(1234, AppSettings.Load(p).QueueControlPort); }
    [Fact] public void Save_load_round_trips_device_ids() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Defaults(p); s.PreferredRenderDeviceId = "r"; s.PreferredCaptureDeviceId = "c"; s.Save(p); var l = AppSettings.Load(p); Assert.Equal("r", l.PreferredRenderDeviceId); Assert.Equal("c", l.PreferredCaptureDeviceId); }
    [Fact] public void Save_load_round_trips_ffmpeg_path() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Defaults(p); s.FfmpegPath = "ffmpeg.exe"; s.Save(p); Assert.Equal("ffmpeg.exe", AppSettings.Load(p).FfmpegPath); }
    [Fact] public void Save_raises_changed() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Defaults(p); var changed = false; s.Changed += (_, _) => changed = true; s.Save(p); Assert.True(changed); }
    [Fact] public void Corrupt_json_recovers_defaults() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); Directory.CreateDirectory(p.ConfigDirectory); File.WriteAllText(p.SettingsPath, "{bad"); var s = AppSettings.Load(p); Assert.True(s.AutoRecord); Assert.NotEmpty(Directory.GetFiles(p.ConfigDirectory, "*.corrupt-*")); }
    [Fact] public void Unknown_apps_are_dropped() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Defaults(p); s.WatchedApps = ["Zoom", "NoSuchApp"]; s.Save(p); Assert.DoesNotContain("NoSuchApp", AppSettings.Load(p).WatchedApps); }
    [Fact] public void Empty_apps_reset_to_defaults() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Defaults(p); s.WatchedApps = ["NoSuchApp"]; s.Save(p); Assert.NotEmpty(AppSettings.Load(p).WatchedApps); }
    [Fact] public void Minimum_duration_clamps_low() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Defaults(p); s.MinimumRecordingSeconds = -1; s.Save(p); Assert.Equal(0, AppSettings.Load(p).MinimumRecordingSeconds); }
    [Fact] public void Minimum_duration_clamps_high() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Defaults(p); s.MinimumRecordingSeconds = 9999; s.Save(p); Assert.Equal(3600, AppSettings.Load(p).MinimumRecordingSeconds); }
    [Fact] public void Port_clamps_low() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Defaults(p); s.QueueControlPort = -1; s.Save(p); Assert.Equal(1, AppSettings.Load(p).QueueControlPort); }
    [Fact] public void Port_clamps_high() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Defaults(p); s.QueueControlPort = 99999; s.Save(p); Assert.Equal(65535, AppSettings.Load(p).QueueControlPort); }
    [Fact] public void Blank_recordings_dir_uses_default() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Defaults(p); s.RecordingsDirectory = ""; s.Save(p); Assert.Equal(p.RecordingsDirectory, AppSettings.Load(p).RecordingsDirectory); }
    [Fact] public void Consume_note_returns_value() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Defaults(p); s.PendingNoteRelativePath = "a.md"; Assert.Equal("a.md", s.ConsumePendingNoteRelativePath(p)); }
    [Fact] public void Consume_note_clears_value() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Defaults(p); s.PendingNoteRelativePath = "a.md"; s.ConsumePendingNoteRelativePath(p); Assert.Null(AppSettings.Load(p).PendingNoteRelativePath); }
    [Fact] public void Selected_patterns_follows_watched_apps() { using var d = TestDir.Create(); var s = AppSettings.Defaults(new AppPaths(d.Path)); s.WatchedApps = ["Zoom"]; Assert.All(s.SelectedPatterns(), p => Assert.Equal("Zoom", p.AppName)); }
}

public sealed class RecordingCoordinatorTests
{
    [Fact] public async Task Auto_start_records_on_meeting_started() { using var f = Fixture.Create(); f.Detector.RaiseStarted(Meeting()); await Eventually(() => f.Coordinator.State == RecordingCoordinatorState.Recording); Assert.Single(f.Sessions); }
    [Fact] public async Task Auto_off_does_not_record() { using var f = Fixture.Create(); f.Settings.AutoRecord = false; f.Detector.RaiseStarted(Meeting()); await Task.Delay(100); Assert.Empty(f.Sessions); }
    [Fact] public async Task Meeting_ended_stops_recording() { using var f = Fixture.Create(); f.Detector.RaiseStarted(Meeting()); await Eventually(() => f.Sessions.Count == 1); f.Clock.Advance(20); f.Detector.RaiseEnded(Meeting()); await Eventually(() => f.Completed == 1); }
    [Fact] public async Task Completed_event_has_metadata_title() { using var f = Fixture.Create(); f.Detector.RaiseStarted(Meeting("中文会议")); await Eventually(() => f.Sessions.Count == 1); f.Clock.Advance(20); f.Detector.RaiseEnded(Meeting("中文会议")); await Eventually(() => f.LastCompleted is not null); Assert.Equal("中文会议", f.LastCompleted!.Metadata.Title); }
    [Fact] public async Task Too_short_recording_is_discarded() { using var f = Fixture.Create(); f.Detector.RaiseStarted(Meeting()); await Eventually(() => f.Sessions.Count == 1); f.Clock.Advance(2); f.Detector.RaiseEnded(Meeting()); await Eventually(() => f.Discarded == 1); Assert.Equal(0, f.Completed); }
    [Fact] public async Task Too_short_files_are_deleted() { using var f = Fixture.Create(); f.Detector.RaiseStarted(Meeting()); await Eventually(() => f.Sessions.Count == 1); f.Clock.Advance(2); f.Detector.RaiseEnded(Meeting()); await Eventually(() => f.LastDiscarded is not null); Assert.False(File.Exists(f.LastDiscarded!.Result.MixPath)); }
    [Fact] public async Task Manual_start_works_when_auto_off() { using var f = Fixture.Create(); f.Settings.AutoRecord = false; await f.Coordinator.StartManualAsync(); Assert.Equal(RecordingCoordinatorState.Recording, f.Coordinator.State); }
    [Fact] public async Task Manual_stop_completes() { using var f = Fixture.Create(); await f.Coordinator.StartManualAsync(); f.Clock.Advance(20); await f.Coordinator.StopManualAsync(); Assert.Equal(1, f.Completed); }
    [Fact] public async Task Manual_stop_resets_detector() { using var f = Fixture.Create(); await f.Coordinator.StartManualAsync(); f.Clock.Advance(20); await f.Coordinator.StopManualAsync(); Assert.True(f.Detector.ResetCalled); }
    [Fact] public async Task Manual_stop_suppresses_immediate_autostart() { using var f = Fixture.Create(); await f.Coordinator.StartManualAsync(); f.Clock.Advance(20); await f.Coordinator.StopManualAsync(); f.Detector.RaiseStarted(Meeting()); await Task.Delay(100); Assert.Single(f.Sessions); }
    [Fact] public async Task Suppression_clears_after_idle_poll() { using var f = Fixture.Create(); await f.Coordinator.StartManualAsync(); f.Clock.Advance(20); await f.Coordinator.StopManualAsync(); await f.Coordinator.PollOnceAsync(); f.Detector.RaiseStarted(Meeting()); await Eventually(() => f.Sessions.Count == 2); }
    [Fact] public async Task Start_failure_raises_failed() { using var f = Fixture.Create(); f.StartThrows = true; f.Detector.RaiseStarted(Meeting()); await Eventually(() => f.Failures == 1); Assert.Equal(RecordingCoordinatorState.Idle, f.Coordinator.State); }
    [Fact] public async Task Stop_failure_raises_failed() { using var f = Fixture.Create(); f.Detector.RaiseStarted(Meeting()); await Eventually(() => f.Sessions.Count == 1); f.Sessions[0].StopThrows = true; f.Clock.Advance(20); f.Detector.RaiseEnded(Meeting()); await Eventually(() => f.Failures == 1); }
    [Fact] public async Task Poll_failure_raises_failed() { using var f = Fixture.Create(); f.Detector.PollThrows = true; await f.Coordinator.PollOnceAsync(); Assert.Equal(1, f.Failures); }
    [Fact] public async Task Note_path_consumed_once() { using var f = Fixture.Create(); f.Settings.PendingNoteRelativePath = "note.md"; await f.Coordinator.StartManualAsync(); f.Clock.Advance(20); await f.Coordinator.StopManualAsync(); await f.Coordinator.StartManualAsync(); f.Clock.Advance(20); await f.Coordinator.StopManualAsync(); Assert.Equal("note.md", f.Metadatas[0].NoteRelativePath); Assert.Null(f.Metadatas[1].NoteRelativePath); }
    [Fact] public async Task Manual_recording_warns_when_microphone_is_silent() { using var f = Fixture.Create(); await f.Coordinator.StartManualAsync(); f.Sessions[0].RaiseSilence(new SilenceState(true, false, false)); Assert.True(f.Coordinator.SilenceWarningActive); }
    [Fact] public async Task Manual_recording_accepts_microphone_only_room_audio() { using var f = Fixture.Create(); await f.Coordinator.StartManualAsync(); f.Sessions[0].RaiseSilence(new SilenceState(false, true, false)); Assert.False(f.Coordinator.SilenceWarningActive); }
    [Fact] public async Task Automatic_recording_warns_when_app_audio_is_silent() { using var f = Fixture.Create(); f.Detector.RaiseStarted(Meeting()); await Eventually(() => f.Sessions.Count == 1); f.Sessions[0].RaiseSilence(new SilenceState(false, true, false)); Assert.True(f.Coordinator.SilenceWarningActive); }
    [Fact] public async Task Toggle_starts_and_stops() { using var f = Fixture.Create(); await f.Coordinator.ToggleManualAsync(); Assert.Equal(RecordingCoordinatorState.Recording, f.Coordinator.State); f.Clock.Advance(20); await f.Coordinator.ToggleManualAsync(); Assert.Equal(RecordingCoordinatorState.Idle, f.Coordinator.State); }
    [Fact] public async Task Poll_sets_meeting_detected() { using var f = Fixture.Create(); f.Detector.CurrentMeeting = Meeting(); await f.Coordinator.PollOnceAsync(); Assert.Equal(RecordingCoordinatorState.MeetingDetected, f.Coordinator.State); }

    [Fact]
    public async Task Adaptive_poll_interval_scales_on_battery_and_lock_screen()
    {
        using var d = TestDir.Create();
        var paths = new AppPaths(d.Path);
        var settings = AppSettings.Defaults(paths);
        var det = new FakeDetector();
        var onBattery = false;
        var locked = false;
        await using var coord = new RecordingCoordinator(
            paths, settings, det, new FakeClock(),
            o => new FakeSession(o, []),
            pollInterval: TimeSpan.FromSeconds(3),
            isOnBattery: () => onBattery,
            isSessionLocked: () => locked);

        Assert.Equal(TimeSpan.FromSeconds(3), coord.EffectivePollInterval());
        onBattery = true;
        Assert.Equal(TimeSpan.FromSeconds(8), coord.EffectivePollInterval());
        locked = true;
        Assert.Equal(TimeSpan.FromSeconds(15), coord.EffectivePollInterval());

        // While actively recording, always restore responsive base interval
        await coord.StartManualAsync();
        Assert.Equal(TimeSpan.FromSeconds(3), coord.EffectivePollInterval());
        await coord.FlushForSystemSuspendAsync();
        Assert.Equal(RecordingCoordinatorState.Idle, coord.State);
    }

    [Fact]
    public void Active_session_breadcrumb_round_trips_and_deletes_cleanly()
    {
        using var d = TestDir.Create();
        var stem = "20261212_153000";
        var started = new DateTimeOffset(2026, 12, 12, 15, 30, 0, TimeSpan.FromHours(8));
        ActiveSessionBreadcrumb.Write(d.Path, new ActiveSessionBreadcrumb(stem, "飞书语音沟通", "Feishu", started));
        var read = ActiveSessionBreadcrumb.TryRead(d.Path, stem);
        Assert.NotNull(read);
        Assert.Equal("飞书语音沟通", read!.Title);
        Assert.Equal("Feishu", read.AppName);
        ActiveSessionBreadcrumb.Delete(d.Path, stem);
        Assert.Null(ActiveSessionBreadcrumb.TryRead(d.Path, stem));
    }
}

public sealed class QueueControlClientTests
{
    [Fact] public async Task Probe_200_means_running() { using var s = await TestServer.Start(HttpStatusCode.OK); var c = Client(s.Port); var r = await c.ProbeAsync(); Assert.Equal(QueueControlState.Running, r.State); }
    [Fact] public async Task Probe_401_means_running() { using var s = await TestServer.Start(HttpStatusCode.Unauthorized); var c = Client(s.Port); var r = await c.ProbeAsync(); Assert.Equal(QueueControlState.Running, r.State); }
    [Fact] public async Task Probe_records_status_code() { using var s = await TestServer.Start(HttpStatusCode.Unauthorized); var c = Client(s.Port); var r = await c.ProbeAsync(); Assert.Equal(HttpStatusCode.Unauthorized, r.StatusCode); }
    [Fact] public async Task Probe_unreachable_maps_unreachable() { var port = FreePort(); var c = Client(port); var r = await c.ProbeAsync(); Assert.Equal(QueueControlState.Unreachable, r.State); }
    [Fact] public async Task Probe_sends_bearer_token() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); p.EnsureDirectories(); File.WriteAllText(p.QueueTokenPath, "abc"); using var s = await TestServer.Start(HttpStatusCode.OK); using var c = new QueueControlClient(p, new AppSettings { QueueControlPort = s.Port }); await c.ProbeAsync(); Assert.Equal("Bearer abc", s.LastAuthorization); }
    [Fact] public async Task Status_changed_fires() { using var s = await TestServer.Start(HttpStatusCode.OK); var c = Client(s.Port); var fired = false; c.StatusChanged += (_, _) => fired = true; await c.ProbeAsync(); Assert.True(fired); }
    [Fact] public void Base_uri_uses_port() { var c = Client(4321); Assert.Equal("http://127.0.0.1:4321/", c.BaseUri.ToString()); }
    [Fact] public void Initial_state_unknown() { var c = Client(4321); Assert.Equal(QueueControlState.Unknown, c.Current.State); }

    private static QueueControlClient Client(int port) { var d = TestDir.Create(); var p = new AppPaths(d.Path); p.EnsureDirectories(); return new QueueControlClient(p, new AppSettings { QueueControlPort = port }); }
    private static int FreePort() { var l = new TcpListener(IPAddress.Loopback, 0); l.Start(); var p = ((IPEndPoint)l.LocalEndpoint).Port; l.Stop(); return p; }
}

internal sealed class Fixture : IDisposable
{
    public TestDir Dir { get; } = TestDir.Create();
    public AppPaths Paths { get; }
    public AppSettings Settings { get; }
    public FakeDetector Detector { get; } = new();
    public FakeClock Clock { get; } = new();
    public RecordingCoordinator Coordinator { get; }
    public List<FakeSession> Sessions { get; } = [];
    public List<RecordingMetadata> Metadatas { get; } = [];
    public bool StartThrows { get; set; }
    public int Completed { get; private set; }
    public int Discarded { get; private set; }
    public int Failures { get; private set; }
    public RecordingCompletedEventArgs? LastCompleted { get; private set; }
    public RecordingDiscardedEventArgs? LastDiscarded { get; private set; }
    private Fixture()
    {
        Paths = new AppPaths(Dir.Path);
        Paths.EnsureDirectories();
        Settings = AppSettings.Defaults(Paths);
        Settings.MinimumRecordingSeconds = 10;
        Coordinator = new RecordingCoordinator(Paths, Settings, Detector, Clock, o =>
        {
            if (StartThrows) return new FakeSession(o, Metadatas) { StartThrows = true };
            var s = new FakeSession(o, Metadatas);
            Sessions.Add(s);
            return s;
        });
        Coordinator.RecordingCompleted += (_, e) => { Completed++; LastCompleted = e; };
        Coordinator.RecordingDiscarded += (_, e) => { Discarded++; LastDiscarded = e; };
        Coordinator.Failed += (_, _) => Failures++;
    }
    public static Fixture Create() => new();
    public void Dispose() { Coordinator.DisposeAsync().AsTask().GetAwaiter().GetResult(); Dir.Dispose(); }
}

internal sealed class FakeDetector : IMeetingDetector
{
    public event EventHandler<DetectedMeeting>? MeetingStarted;
    public event EventHandler<DetectedMeeting>? MeetingEnded;
    public DetectedMeeting? CurrentMeeting { get; set; }
    public bool ResetCalled { get; private set; }
    public bool PollThrows { get; set; }
    public DetectedMeeting? Current => CurrentMeeting;
    public DetectedMeeting? Poll() { if (PollThrows) throw new InvalidOperationException("poll"); return CurrentMeeting; }
    public void Reset() { ResetCalled = true; CurrentMeeting = null; }
    public void RaiseStarted(DetectedMeeting m) { CurrentMeeting = m; MeetingStarted?.Invoke(this, m); }
    public void RaiseEnded(DetectedMeeting m) { CurrentMeeting = null; MeetingEnded?.Invoke(this, m); }
}

internal sealed class FakeSession(RecordingSessionOptions options, List<RecordingMetadata> metadatas) : IRecordingSession
{
    public event EventHandler<AudioLevelEvent>? LevelUpdated { add { } remove { } }
    public event EventHandler<SilenceWarning>? SilenceWarning;
    public event EventHandler<AudioFrameEvent>? FrameCaptured;
    public bool StartThrows { get; init; }
    public bool StopThrows { get; set; }
    public Task StartAsync(CancellationToken cancellationToken = default) { if (StartThrows) throw new InvalidOperationException("start"); return Task.CompletedTask; }
    public Task<RecordingResult> StopAsync(RecordingMetadata metadata, CancellationToken cancellationToken = default)
    {
        if (StopThrows) throw new InvalidOperationException("stop");
        metadatas.Add(metadata);
        Directory.CreateDirectory(options.OutputDirectory);
        var stem = options.Stem ?? "fake";
        var mix = Path.Combine(options.OutputDirectory, stem + "_mix.flac");
        var app = Path.Combine(options.OutputDirectory, stem + "_app.flac");
        var mic = Path.Combine(options.OutputDirectory, stem + "_mic.flac");
        var side = Path.Combine(options.OutputDirectory, stem + "_meta.json");
        File.WriteAllText(mix, "mix"); File.WriteAllText(app, "app"); File.WriteAllText(mic, "mic"); File.WriteAllText(side, "{}");
        var duration = metadata.StoppedAt - metadata.StartedAt;
        return Task.FromResult(new RecordingResult(mix, app, mic, duration, duration, duration, 0, side));
    }
    public void RaiseSilence(SilenceState state) => SilenceWarning?.Invoke(this, new SilenceWarning(state, DateTimeOffset.Now));
    public bool PublishesFrames => FrameCaptured is not null;
    public void RaiseFrame(RecordingRole role = RecordingRole.Mic) => FrameCaptured?.Invoke(this, new AudioFrameEvent(role, new float[160], 16_000, DateTimeOffset.Now));
    public ValueTask DisposeAsync() => ValueTask.CompletedTask;
}

internal sealed class FakeClock : IClock
{
    public DateTimeOffset Now { get; private set; } = new(2026, 8, 9, 12, 0, 0, TimeSpan.Zero);
    public void Advance(double seconds) => Now = Now.AddSeconds(seconds);
}

internal sealed class TestServer : IDisposable
{
    private readonly HttpListener _listener = new();
    private readonly Task _task;
    private readonly HttpStatusCode _code;
    public int Port { get; }
    public string? LastAuthorization { get; private set; }
    private TestServer(int port, HttpStatusCode code)
    {
        Port = port;
        _code = code;
        _listener.Prefixes.Add($"http://127.0.0.1:{port}/");
        _listener.Start();
        _task = Task.Run(Loop);
    }
    public static Task<TestServer> Start(HttpStatusCode code) => Task.FromResult(new TestServer(FreePort(), code));
    private async Task Loop()
    {
        while (_listener.IsListening)
        {
            try
            {
                var ctx = await _listener.GetContextAsync();
                LastAuthorization = ctx.Request.Headers["Authorization"];
                ctx.Response.StatusCode = (int)_code;
                ctx.Response.Close();
            }
            catch (HttpListenerException) { break; }
            catch (ObjectDisposedException) { break; }
        }
    }
    public void Dispose() { _listener.Close(); try { _task.Wait(1000); } catch (AggregateException) { } }
    private static int FreePort() { var l = new TcpListener(IPAddress.Loopback, 0); l.Start(); var p = ((IPEndPoint)l.LocalEndpoint).Port; l.Stop(); return p; }
}

internal sealed class TestDir : IDisposable
{
    public string Path { get; }
    private TestDir(string path) { Path = path; Directory.CreateDirectory(path); }
    public static TestDir Create() => new(System.IO.Path.Combine(AppContext.BaseDirectory, "TestRuns", Guid.NewGuid().ToString("N")));
    public void Dispose() { try { Directory.Delete(Path, recursive: true); } catch (IOException) { } catch (UnauthorizedAccessException) { } }
}

internal static class TestHelpers
{
    public static DetectedMeeting Meeting(string title = "Weekly") => new("Zoom", title, 42, DetectionSource.WindowTitle);
    public static async Task Eventually(Func<bool> condition)
    {
        for (var i = 0; i < 50; i++)
        {
            if (condition()) return;
            await Task.Delay(20);
        }
        Assert.True(condition());
    }
}
