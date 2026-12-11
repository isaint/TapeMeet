using System.Diagnostics;
using System.Text.Json.Nodes;
using AIMeetings.App;

namespace AIMeetings.App.Tests;

public sealed class RuntimeBundleLocatorTests
{
    [Fact]
    public void Installed_layout_resolves_from_app_subdirectory()
    {
        var result = RuntimeBundleLocator.Locate(
            @"C:\Program Files\AIMeetings\app", _ => true, _ => true);
        Assert.True(result.IsAvailable);
        Assert.Equal(
            Path.GetFullPath(@"C:\Program Files\AIMeetings\runtime"),
            result.Bundle!.RuntimeDirectory);
        Assert.EndsWith(@"python\python.exe", result.Bundle.PythonExecutable);
        Assert.EndsWith(@"runtime\bin\ffmpeg.exe", result.Bundle.FfmpegExecutable);
    }

    [Fact]
    public void Incomplete_bundle_returns_explicit_error()
    {
        var result = RuntimeBundleLocator.Locate("C:\\app", _ => false, _ => false);
        Assert.False(result.IsAvailable);
        Assert.Contains("python.exe", result.Error!);
        Assert.Contains("ffmpeg.exe", result.Error!);
        Assert.Contains("transcription_queue", result.Error!);
    }

    [Fact]
    public void Process_start_info_never_uses_a_shell_and_keeps_arguments_separate()
    {
        var spec = new RuntimeStartSpec(
            @"C:\Program Files\AIMeetings\python\python.exe",
            ["-m", "transcription_queue", "--config", @"C:\Users\A B\queue.json", "daemon"],
            @"C:\Program Files\AIMeetings\runtime",
            new Dictionary<string, string> { ["PYTHONPATH"] = @"C:\Program Files\AIMeetings\runtime" },
            "stdout.log", "stderr.log", "stop");
        var info = RuntimeProcessLauncher.BuildStartInfo(spec);
        Assert.False(info.UseShellExecute);
        Assert.True(info.CreateNoWindow);
        Assert.True(info.RedirectStandardOutput);
        Assert.True(info.RedirectStandardError);
        Assert.Equal(ProcessWindowStyle.Hidden, info.WindowStyle);
        Assert.Equal(spec.Arguments, info.ArgumentList);
        Assert.Equal(spec.WorkingDirectory, info.WorkingDirectory);
    }
}

public sealed class RuntimeConfigurationTests
{
    [Fact]
    public void Prepare_creates_managed_paths_and_preserves_provider_settings()
    {
        using var dir = TestDir.Create();
        var paths = new AppPaths(Path.Combine(dir.Path, "user"));
        var runtime = Path.Combine(dir.Path, "install", "runtime");
        Directory.CreateDirectory(runtime);
        var template = Path.Combine(runtime, "config.windows.example.json");
        File.WriteAllText(template, """
        {
          "provider": "litellm_speech",
          "litellm_speech": { "endpoint": "https://example.invalid", "model": "m" },
          "intake": {}, "tools": {}, "control_api": {}
        }
        """);
        var bundle = Bundle(runtime, template);
        var recordings = Path.Combine(dir.Path, "recordings");

        new RuntimeConfigPreparer(() => Path.Combine(dir.Path, "vault")).Prepare(
            bundle, paths, new RuntimeContext(recordings, ControlPort: 12345));

        var root = JsonNode.Parse(File.ReadAllText(paths.QueueConfigPath))!.AsObject();
        Assert.Equal("litellm_speech", root["provider"]!.GetValue<string>());
        Assert.Equal(paths.StateDirectory, root["state_dir"]!.GetValue<string>());
        Assert.Equal(Path.Combine(dir.Path, "vault"), root["vault_root"]!.GetValue<string>());
        Assert.Equal(recordings, root["intake"]!["local"]!.GetValue<string>());
        Assert.Equal(paths.MobileIntakeDirectory, root["intake"]!["mobile"]!.GetValue<string>());
        Assert.Equal(bundle.FfmpegExecutable, root["tools"]!["ffmpeg"]!.GetValue<string>());
        Assert.Equal(12345, root["control_api"]!["port"]!.GetValue<int>());
        Assert.Equal("control-api.token", root["control_api"]!["token_file"]!.GetValue<string>());
        Assert.True(Directory.Exists(paths.StateDirectory));
        Assert.True(Directory.Exists(recordings));
    }

    [Fact]
    public void Existing_config_is_updated_atomically_without_losing_credentials()
    {
        using var dir = TestDir.Create();
        var paths = new AppPaths(Path.Combine(dir.Path, "user"));
        paths.EnsureDirectories();
        File.WriteAllText(paths.QueueConfigPath, """
        { "provider": "azure_speech", "vault_root": "D:\\Notes", "azure_speech": { "key_service": "keep-me" } }
        """);
        var runtime = Path.Combine(dir.Path, "runtime");
        Directory.CreateDirectory(runtime);
        var template = Path.Combine(runtime, "config.windows.example.json");
        File.WriteAllText(template, "{}");

        new RuntimeConfigPreparer(() => "vault").Prepare(
            Bundle(runtime, template), paths, new RuntimeContext(paths.RecordingsDirectory));

        var root = JsonNode.Parse(File.ReadAllText(paths.QueueConfigPath))!.AsObject();
        Assert.Equal("keep-me", root["azure_speech"]!["key_service"]!.GetValue<string>());
        Assert.Equal("D:\\Notes", root["vault_root"]!.GetValue<string>());
        Assert.False(File.Exists(paths.QueueConfigPath + ".partial"));
    }

    [Fact]
    public void Prepare_sets_absolute_overview_renderer_and_keeps_provider_configuration()
    {
        using var dir = TestDir.Create();
        var paths = new AppPaths(Path.Combine(dir.Path, "user"));
        var runtime = Path.Combine(dir.Path, "runtime");
        Directory.CreateDirectory(runtime);
        var template = Path.Combine(runtime, "config.windows.example.json");
        File.WriteAllText(template, """
        { "provider": "azure_speech", "azure_speech": { "endpoint": "https://your-gateway.example.com", "key_service": "synthetic-service" }, "tools": { "custom": "keep" } }
        """);
        var executable = Path.Combine(dir.Path, "app", "TapeMeet.exe");
        new RuntimeConfigPreparer(() => Path.Combine(dir.Path, "vault"), () => executable).Prepare(
            Bundle(runtime, template), paths, new RuntimeContext(Path.Combine(dir.Path, "recordings")));
        var root = JsonNode.Parse(File.ReadAllText(paths.QueueConfigPath))!;
        Assert.Equal(Path.GetFullPath(executable), root["tools"]!["overview_renderer"]!.GetValue<string>());
        Assert.True(Path.IsPathFullyQualified(root["tools"]!["overview_renderer"]!.GetValue<string>()));
        Assert.Equal("keep", root["tools"]!["custom"]!.GetValue<string>());
        Assert.Equal("azure_speech", root["provider"]!.GetValue<string>());
        Assert.Equal("synthetic-service", root["azure_speech"]!["key_service"]!.GetValue<string>());
        Assert.Equal("https://your-gateway.example.com", root["azure_speech"]!["endpoint"]!.GetValue<string>());
    }

    [Fact]
    public void Prepare_turns_on_local_summary_and_board_but_keeps_a_users_choice()
    {
        using var dir = TestDir.Create();
        var paths = new AppPaths(Path.Combine(dir.Path, "user"));
        var runtime = Path.Combine(dir.Path, "runtime");
        Directory.CreateDirectory(runtime);
        var template = Path.Combine(runtime, "config.windows.example.json");
        // A template (or an older queue.json) that says "live" must not win over the app's switches.
        File.WriteAllText(template, """{ "companion": { "enabled": false, "live_enabled": true, "screen_watch": true } }""");
        new RuntimeConfigPreparer(() => Path.Combine(dir.Path, "vault"), () => Path.Combine(dir.Path, "app.exe")).Prepare(
            Bundle(runtime, template), paths, RuntimeContext.FromSettings(AppSettings.Defaults(paths)));
        var root = JsonNode.Parse(File.ReadAllText(paths.QueueConfigPath))!;
        Assert.True(root["local_summary"]!["enabled"]!.GetValue<bool>());
        Assert.False(root["companion"]!["enabled"]!.GetValue<bool>());
        Assert.False(root["companion"]!["live_enabled"]!.GetValue<bool>());
        Assert.False(root["companion"]!["screen_watch"]!.GetValue<bool>());
        Assert.Equal(4, root["companion"]!["live_interval_minutes"]!.GetValue<double>());
        Assert.Equal(60, root["companion"]!["screen_interval_seconds"]!.GetValue<int>());
    }

    [Theory]
    [InlineData(true, true, true, true)]
    [InlineData(true, false, true, false)]
    [InlineData(false, true, false, false)]
    public void Prepare_always_writes_the_live_board_switches(bool live, bool screen, bool expectLive, bool expectScreen)
    {
        using var dir = TestDir.Create();
        var paths = new AppPaths(Path.Combine(dir.Path, "user"));
        var runtime = Path.Combine(dir.Path, "runtime");
        Directory.CreateDirectory(runtime);
        var template = Path.Combine(runtime, "config.windows.example.json");
        File.WriteAllText(template, "{}");
        var settings = AppSettings.Defaults(paths);
        settings.LiveBoardEnabled = live;
        settings.ScreenWatchEnabled = screen;
        settings.LiveBoardIntervalMinutes = 99;
        settings.ScreenWatchIntervalSeconds = 1;
        new RuntimeConfigPreparer(() => Path.Combine(dir.Path, "vault"), () => Path.Combine(dir.Path, "app.exe")).Prepare(
            Bundle(runtime, template), paths, RuntimeContext.FromSettings(settings));
        var companion = JsonNode.Parse(File.ReadAllText(paths.QueueConfigPath))!["companion"]!;
        Assert.Equal(expectLive, companion["live_enabled"]!.GetValue<bool>());
        Assert.Equal(expectScreen, companion["screen_watch"]!.GetValue<bool>());
        Assert.Equal(30, companion["live_interval_minutes"]!.GetValue<double>());
        Assert.Equal(15, companion["screen_interval_seconds"]!.GetValue<int>());
    }

    [Fact]
    public void Prepare_upgrades_unconfigured_legacy_placeholders_without_touching_real_config()
    {
        using var dir = TestDir.Create();
        var paths = new AppPaths(Path.Combine(dir.Path, "user"));
        paths.EnsureDirectories();
        var runtime = Path.Combine(dir.Path, "runtime");
        Directory.CreateDirectory(runtime);
        var template = Path.Combine(runtime, "config.windows.example.json");
        File.WriteAllText(template, """
        {
          "azure_speech": { "endpoint": "https://YOUR-GATEWAY.example.com", "model": "mai-transcribe-2.5", "auth_mode": "api_key", "locales": ["zh-CN"] },
          "ai_draft": { "enabled": false, "endpoint": "https://YOUR-LITELLM.example/v1/chat/completions", "model": "gpt-5.6" }
        }
        """);
        File.WriteAllText(paths.QueueConfigPath, """
        {
          "azure_speech": { "endpoint": "https://YOUR-RESOURCE-NAME.cognitiveservices.azure.com", "auth_mode": "aad", "locales": ["zh-CN", "en-US"] },
          "ai_draft": { "enabled": false, "endpoint": "https://YOUR-LITELLM.example/v1/chat/completions", "model": "YOUR-SUMMARY-MODEL" }
        }
        """);
        new RuntimeConfigPreparer(() => Path.Combine(dir.Path, "vault"), () => Path.Combine(dir.Path, "app.exe")).Prepare(
            Bundle(runtime, template), paths, RuntimeContext.FromSettings(AppSettings.Defaults(paths)));
        var root = JsonNode.Parse(File.ReadAllText(paths.QueueConfigPath))!;
        Assert.Equal("mai-transcribe-2.5", root["azure_speech"]!["model"]!.GetValue<string>());
        Assert.Equal("api_key", root["azure_speech"]!["auth_mode"]!.GetValue<string>());
        Assert.Equal("gpt-5.6", root["ai_draft"]!["model"]!.GetValue<string>());
    }

    [Fact]
    public void Flipping_a_live_switch_changes_the_runtime_context_so_the_runtime_is_reconfigured()
    {
        var settings = new AppSettings { RecordingsDirectory = "r" };
        var before = RuntimeContext.FromSettings(settings);
        Assert.Equal(before, RuntimeContext.FromSettings(settings));
        settings.LiveBoardEnabled = true;
        var live = RuntimeContext.FromSettings(settings);
        Assert.NotEqual(before, live);
        settings.ScreenWatchIntervalSeconds = 120;
        Assert.Equal(live, RuntimeContext.FromSettings(settings) with { ScreenIntervalSeconds = 60 });
        Assert.NotEqual(live, RuntimeContext.FromSettings(settings));
    }

    private static RuntimeBundle Bundle(string runtime, string template) => new(
        Path.GetDirectoryName(runtime)!,
        Path.Combine(Path.GetDirectoryName(runtime)!, "python", "python.exe"),
        runtime,
        template,
        Path.Combine(runtime, "bin", "ffmpeg.exe"),
        Path.Combine(runtime, "bin", "ffprobe.exe"));
}

public sealed class RuntimeSupervisorStateTests
{
    [Fact]
    public async Task Ensure_is_idempotent_and_builds_safe_command()
    {
        using var fixture = new RuntimeFixture();
        await fixture.Supervisor.EnsureRunningAsync();
        await fixture.Supervisor.EnsureRunningAsync();
        Assert.Single(fixture.Launcher.Specs);
        var spec = fixture.Launcher.Specs[0];
        Assert.Equal(new[] { "-m", "transcription_queue", "--config", fixture.Paths.QueueConfigPath, "daemon" }, spec.Arguments);
        Assert.Equal(fixture.Paths.RuntimeStdoutLogPath, spec.StandardOutputPath);
        Assert.Equal(fixture.Paths.RuntimeStderrLogPath, spec.StandardErrorPath);
        Assert.Equal("1", spec.Environment["PYTHONDONTWRITEBYTECODE"]);
        Assert.Equal(fixture.Paths.RuntimeStopFilePath, spec.Environment["AIMEETINGS_STOP_FILE"]);
        Assert.True(long.Parse(spec.Environment["AIMEETINGS_PARENT_START_TIME"],
            System.Globalization.CultureInfo.InvariantCulture) > 0);
        Assert.Equal(1, fixture.Preparer.Calls);
        Assert.Equal(1, fixture.Legacy.Calls);
        Assert.Single(fixture.Jobs.Jobs);
        Assert.Equal(100, fixture.Jobs.Jobs[0].AssignedProcessId);
        Assert.False(fixture.Jobs.Jobs[0].Closed);
    }

    [Fact]
    public async Task Closing_job_handle_simulates_app_crash_and_terminates_assigned_tree()
    {
        var delay = new ManualRuntimeDelay();
        using var fixture = new RuntimeFixture(delay: delay);
        await fixture.Supervisor.EnsureRunningAsync();
        var process = fixture.Launcher.Processes[0];
        fixture.Jobs.Jobs[0].Dispose();
        Assert.True(process.HasExited);
        Assert.True(fixture.Jobs.Jobs[0].Closed);
        await EventuallyAsync(() => fixture.Supervisor.Current.Kind == RuntimeSupervisorStateKind.BackingOff);
    }

    [Fact]
    public async Task Job_assignment_failure_kills_child_and_fails_strictly()
    {
        using var fixture = new RuntimeFixture(jobAssignFails: true);
        var state = await fixture.Supervisor.EnsureRunningAsync();
        Assert.Equal(RuntimeSupervisorStateKind.Failed, state.Kind);
        Assert.Contains("Job Object setup failed", state.Message!);
        Assert.Equal(1, fixture.Launcher.Processes[0].KillCalls);
        Assert.True(fixture.Jobs.Jobs[0].Closed);
        Assert.Single(fixture.Launcher.Processes);
    }

    [Fact]
    public async Task Ownership_denial_cannot_fake_success_when_control_is_down()
    {
        using var fixture = new RuntimeFixture(ownsRuntime: false);
        var state = await fixture.Supervisor.EnsureRunningAsync();
        Assert.Equal(RuntimeSupervisorStateKind.Failed, state.Kind);
        Assert.Contains("unreachable", state.Message!, StringComparison.OrdinalIgnoreCase);
        Assert.Empty(fixture.Launcher.Specs);
    }

    [Fact]
    public async Task Persistently_occupied_port_prevents_duplicate_worker()
    {
        using var fixture = new RuntimeFixture(controlFallback: true);
        var state = await fixture.Supervisor.EnsureRunningAsync();
        Assert.Equal(RuntimeSupervisorStateKind.Failed, state.Kind);
        Assert.Contains("occupied", state.Message!, StringComparison.OrdinalIgnoreCase);
        Assert.Empty(fixture.Launcher.Specs);
    }

    [Fact]
    public async Task Reconfigure_restarts_owned_child_and_prepares_new_paths()
    {
        using var fixture = new RuntimeFixture();
        await fixture.Supervisor.EnsureRunningAsync();
        var first = fixture.Launcher.Processes[0];
        var state = await fixture.Supervisor.ReconfigureAsync(
            new RuntimeContext(Path.Combine(fixture.Paths.Root, "other-recordings"), "D:\\Vault"));
        Assert.Equal(RuntimeSupervisorStateKind.Running, state.Kind);
        Assert.Equal(1, first.StopCalls);
        Assert.Equal(2, fixture.Launcher.Processes.Count);
        Assert.Equal(2, fixture.Preparer.Calls);
    }

    [Fact]
    public async Task Unexpected_exit_backs_off_then_restarts()
    {
        var delay = new ManualRuntimeDelay();
        using var fixture = new RuntimeFixture(delay: delay);
        await fixture.Supervisor.EnsureRunningAsync();
        fixture.Launcher.Processes[0].Complete(7);
        await EventuallyAsync(() => fixture.Supervisor.Current.Kind == RuntimeSupervisorStateKind.BackingOff);
        await EventuallyAsync(() => fixture.Jobs.Jobs[0].Closed);
        Assert.True(fixture.Jobs.Jobs[0].KillOnClose);
        Assert.Equal(TimeSpan.FromSeconds(1), delay.Delays.Single());
        delay.ReleaseNext();
        await fixture.Launcher.WaitForProcessCountAsync(2);
        await EventuallyAsync(() => fixture.Supervisor.Current.Kind == RuntimeSupervisorStateKind.Running);
        Assert.Equal(RuntimeSupervisorStateKind.Running, fixture.Supervisor.Current.Kind);
    }

    [Fact]
    public async Task Repeated_crashes_stop_at_bounded_restart_budget()
    {
        var delay = new ManualRuntimeDelay();
        using var fixture = new RuntimeFixture(delay: delay);
        await fixture.Supervisor.EnsureRunningAsync();
        for (var attempt = 1; attempt <= RuntimeSupervisor.MaximumRestartAttempts; attempt++)
        {
            fixture.Launcher.Processes[attempt - 1].Complete(1);
            await EventuallyAsync(() => delay.Delays.Count == attempt);
            delay.ReleaseNext();
            await fixture.Launcher.WaitForProcessCountAsync(attempt + 1);
        }
        fixture.Launcher.Processes[RuntimeSupervisor.MaximumRestartAttempts].Complete(1);
        await EventuallyAsync(() => fixture.Supervisor.Current.Kind == RuntimeSupervisorStateKind.Failed);
        Assert.Equal(RuntimeSupervisor.MaximumRestartAttempts + 1, fixture.Launcher.Processes.Count);
        Assert.Contains("repeatedly exited", fixture.Supervisor.Current.Message!);
    }

    [Fact]
    public async Task Graceful_stop_requests_stop_file_without_kill()
    {
        using var fixture = new RuntimeFixture();
        await fixture.Supervisor.EnsureRunningAsync();
        var process = fixture.Launcher.Processes[0];
        await fixture.Supervisor.StopAsync();
        Assert.Equal(1, process.StopCalls);
        Assert.Equal(0, process.KillCalls);
        Assert.True(fixture.Jobs.Jobs[0].Closed);
        Assert.Equal(RuntimeSupervisorStateKind.Stopped, fixture.Supervisor.Current.Kind);
    }

    [Fact]
    public async Task Stop_timeout_kills_only_held_process_tree()
    {
        using var fixture = new RuntimeFixture(exitOnStop: false);
        await fixture.Supervisor.EnsureRunningAsync();
        var process = fixture.Launcher.Processes[0];
        await fixture.Supervisor.StopAsync();
        Assert.Equal(1, process.StopCalls);
        Assert.Equal(1, process.KillCalls);
        Assert.Equal(100, process.Id);
        Assert.True(fixture.Jobs.Jobs[0].Closed);
    }

    [Fact]
    public void Restart_delay_is_exponential_and_capped()
    {
        Assert.Equal(
            new double[] { 0, 1, 2, 4, 8, 16, 30, 30 },
            Enumerable.Range(0, 8).Select(i => RuntimeSupervisor.RestartDelay(i).TotalSeconds));
    }

    private static async Task EventuallyAsync(Func<bool> condition)
    {
        var timeout = Stopwatch.StartNew();
        while (timeout.Elapsed < TimeSpan.FromSeconds(5))
        {
            if (condition()) return;
            await Task.Delay(10).ConfigureAwait(false);
        }
        Assert.Fail("Condition did not become true.");
    }
}

public sealed class LegacyRuntimeMigrationTests
{
    [Fact]
    public async Task Migration_ends_and_deletes_exact_task_once_and_removes_run_value()
    {
        using var dir = TestDir.Create();
        var paths = new AppPaths(dir.Path);
        paths.EnsureDirectories();
        var runner = new FakeCommandRunner();
        var runKey = new FakeRunKeyStore();
        var migration = new LegacyWindowsRuntimeMigrator(paths, runner, runKey);

        await migration.MigrateOnceAsync(CancellationToken.None);
        await migration.MigrateOnceAsync(CancellationToken.None);

        Assert.Equal(2, runner.Calls.Count);
        Assert.Equal(new[] { "/End", "/TN", LegacyWindowsRuntimeMigrator.TaskName }, runner.Calls[0].Arguments);
        Assert.Equal(new[] { "/Delete", "/TN", LegacyWindowsRuntimeMigrator.TaskName, "/F" }, runner.Calls[1].Arguments);
        Assert.Equal(new[] { LegacyWindowsRuntimeMigrator.RunValueName }, runKey.Deleted);
        Assert.True(File.Exists(paths.LegacyRuntimeMigrationMarkerPath));
    }
}

public sealed class QueueControlSupervisorTests
{
    [Fact]
    public async Task Child_start_without_reachable_api_throws_instead_of_faking_running()
    {
        using var dir = TestDir.Create();
        var paths = new AppPaths(dir.Path);
        paths.EnsureDirectories();
        var runtime = new StubRuntimeSupervisor(new RuntimeSupervisorState(RuntimeSupervisorStateKind.Running, 10));
        using var client = new QueueControlClient(
            paths,
            new AppSettings { QueueControlPort = FreePort() },
            runtimeSupervisor: runtime,
            delay: (_, _) => Task.CompletedTask);
        await Assert.ThrowsAsync<RuntimeSupervisorException>(() => client.EnsureRunningAsync());
        Assert.Equal(QueueControlState.Unreachable, client.Current.State);
        Assert.Equal(1, runtime.EnsureCalls);
    }

    [Fact]
    public async Task Disabled_runtime_error_is_propagated()
    {
        using var dir = TestDir.Create();
        var paths = new AppPaths(dir.Path);
        paths.EnsureDirectories();
        var runtime = new StubRuntimeSupervisor(new RuntimeSupervisorState(
            RuntimeSupervisorStateKind.Disabled, Message: "bundle missing"));
        using var client = new QueueControlClient(
            paths,
            new AppSettings { QueueControlPort = FreePort() },
            runtimeSupervisor: runtime,
            delay: (_, _) => Task.CompletedTask);
        var error = await Assert.ThrowsAsync<RuntimeSupervisorException>(() => client.EnsureRunningAsync());
        Assert.Contains("bundle missing", error.Message);
        Assert.Equal(QueueControlState.Disabled, client.Current.State);
    }

    private static int FreePort()
    {
        var listener = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
        listener.Start();
        var port = ((System.Net.IPEndPoint)listener.LocalEndpoint).Port;
        listener.Stop();
        return port;
    }
}

internal sealed class RuntimeFixture : IDisposable
{
    private readonly TestDir _dir = TestDir.Create();
    public AppPaths Paths { get; }
    public FakeRuntimeLauncher Launcher { get; }
    public FakeJobFactory Jobs { get; }
    public FakeRuntimePreparer Preparer { get; } = new();
    public FakeLegacyMigrator Legacy { get; } = new();
    public RuntimeSupervisor Supervisor { get; }

    public RuntimeFixture(
        IRuntimeDelay? delay = null,
        bool ownsRuntime = true,
        bool controlFallback = false,
        bool exitOnStop = true,
        bool jobAssignFails = false)
    {
        Paths = new AppPaths(Path.Combine(_dir.Path, "user"));
        Paths.EnsureDirectories();
        var runtime = Path.Combine(_dir.Path, "install", "runtime");
        Directory.CreateDirectory(runtime);
        var bundle = new RuntimeBundle(
            Path.GetDirectoryName(runtime)!,
            Path.Combine(_dir.Path, "install", "python", "python.exe"),
            runtime,
            Path.Combine(runtime, "config.windows.example.json"),
            Path.Combine(runtime, "bin", "ffmpeg.exe"),
            Path.Combine(runtime, "bin", "ffprobe.exe"));
        Launcher = new FakeRuntimeLauncher(exitOnStop);
        Jobs = new FakeJobFactory(
            jobAssignFails,
            processId => Launcher.Processes.FirstOrDefault(process => process.Id == processId));
        Supervisor = new RuntimeSupervisor(
            new RuntimeBundleAvailability(bundle, null),
            Paths,
            new RuntimeContext(Paths.RecordingsDirectory),
            Launcher,
            Jobs,
            new FakeRuntimeControl([], controlFallback),
            delay ?? new ImmediateRuntimeDelay(),
            Preparer,
            Legacy,
            new FakeOwnershipLock(ownsRuntime));
    }

    public void Dispose()
    {
        Supervisor.DisposeAsync().AsTask().GetAwaiter().GetResult();
        _dir.Dispose();
    }
}

internal sealed class FakeRuntimeProcess(int id, bool exitOnStop) : IRuntimeProcess
{
    private readonly TaskCompletionSource<int> _exit = new(TaskCreationOptions.RunContinuationsAsynchronously);
    public int Id { get; } = id;
    public bool HasExited => _exit.Task.IsCompleted;
    public int StopCalls { get; private set; }
    public int KillCalls { get; private set; }
    public int DisposeCalls { get; private set; }

    public Task<int> WaitForExitAsync(CancellationToken cancellationToken = default) => _exit.Task.WaitAsync(cancellationToken);
    public void RequestStop() { StopCalls++; if (exitOnStop) Complete(0); }
    public void KillTree() { KillCalls++; Complete(9); }
    public void AssignToJob(IWindowsJob job) => job.Assign((nint)Id, Id);
    public void Complete(int status) => _exit.TrySetResult(status);
    public ValueTask DisposeAsync() { DisposeCalls++; return ValueTask.CompletedTask; }
}

internal sealed class FakeJobFactory(
    bool assignFails, Func<int, FakeRuntimeProcess?> processLookup) : IWindowsJobFactory
{
    public List<FakeWindowsJob> Jobs { get; } = [];
    public IWindowsJob CreateKillOnCloseJob()
    {
        var job = new FakeWindowsJob(assignFails, processLookup);
        Jobs.Add(job);
        return job;
    }
}

internal sealed class FakeWindowsJob(
    bool assignFails, Func<int, FakeRuntimeProcess?> processLookup) : IWindowsJob
{
    public bool KillOnClose => true;
    public bool Closed { get; private set; }
    public int? AssignedProcessId { get; private set; }
    public void Assign(nint processHandle, int processId)
    {
        if (assignFails) throw new RuntimeJobException("injected AssignProcessToJobObject failure");
        Assert.NotEqual(nint.Zero, processHandle);
        AssignedProcessId = processId;
    }
    public void Dispose()
    {
        if (Closed) return;
        Closed = true;
        if (AssignedProcessId is { } processId) processLookup(processId)?.Complete(9);
    }
}

internal sealed class FakeRuntimeLauncher(bool exitOnStop) : IRuntimeProcessLauncher
{
    private readonly object _gate = new();
    private readonly List<RuntimeStartSpec> _specs = [];
    private readonly List<FakeRuntimeProcess> _processes = [];
    private TaskCompletionSource _changed = NewSignal();
    public IReadOnlyList<RuntimeStartSpec> Specs { get { lock (_gate) return _specs.ToArray(); } }
    public IReadOnlyList<FakeRuntimeProcess> Processes { get { lock (_gate) return _processes.ToArray(); } }
    public IRuntimeProcess Start(RuntimeStartSpec spec)
    {
        TaskCompletionSource changed;
        lock (_gate)
        {
            _specs.Add(spec);
            var process = new FakeRuntimeProcess(100 + _processes.Count, exitOnStop);
            _processes.Add(process);
            changed = _changed;
            _changed = NewSignal();
            changed.TrySetResult();
            return process;
        }
    }

    /// Deterministic synchronization for restart tests. The old tests polled
    /// `Processes.Count` through 200 `Task.Yield()` calls. A loaded Windows
    /// runner could burn all 200 before the restart continuation was scheduled,
    /// failing in ~25 ms even though the production restart was correct.
    public async Task WaitForProcessCountAsync(int expected)
    {
        while (true)
        {
            Task changed;
            lock (_gate)
            {
                if (_processes.Count >= expected) return;
                changed = _changed.Task;
            }
            await changed.WaitAsync(TimeSpan.FromSeconds(5));
        }
    }

    private static TaskCompletionSource NewSignal() =>
        new(TaskCreationOptions.RunContinuationsAsynchronously);
}

internal sealed class FakeRuntimeControl(IEnumerable<bool> answers, bool fallback) : IRuntimeControlProbe
{
    private readonly Queue<bool> _answers = new(answers);
    public Task<bool> IsReachableAsync(CancellationToken cancellationToken) =>
        Task.FromResult(_answers.Count > 0 ? _answers.Dequeue() : fallback);
}

internal sealed class FakeRuntimePreparer : IRuntimeConfigPreparer
{
    public int Calls { get; private set; }
    public void Prepare(RuntimeBundle bundle, AppPaths paths, RuntimeContext context) => Calls++;
}

internal sealed class FakeLegacyMigrator : ILegacyRuntimeMigrator
{
    public int Calls { get; private set; }
    public Task MigrateOnceAsync(CancellationToken cancellationToken) { Calls++; return Task.CompletedTask; }
}

internal sealed class FakeOwnershipLock(bool acquire) : IRuntimeOwnershipLock
{
    public bool IsOwned { get; private set; }
    public bool TryAcquire() => IsOwned = acquire;
    public void Dispose() { IsOwned = false; }
}

internal sealed class ImmediateRuntimeDelay : IRuntimeDelay
{
    public Task DelayAsync(TimeSpan delay, CancellationToken cancellationToken) => Task.CompletedTask;
}

internal sealed class ManualRuntimeDelay : IRuntimeDelay
{
    private readonly object _gate = new();
    private readonly Queue<TaskCompletionSource> _waiters = new();
    private readonly List<TimeSpan> _delays = [];
    public IReadOnlyList<TimeSpan> Delays { get { lock (_gate) return _delays.ToArray(); } }
    public Task DelayAsync(TimeSpan delay, CancellationToken cancellationToken)
    {
        lock (_gate)
        {
            _delays.Add(delay);
            var waiter = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            _waiters.Enqueue(waiter);
            return waiter.Task.WaitAsync(cancellationToken);
        }
    }
    public void ReleaseNext()
    {
        TaskCompletionSource waiter;
        lock (_gate) waiter = _waiters.Dequeue();
        waiter.TrySetResult();
    }
}

internal sealed class FakeCommandRunner : IRuntimeCommandRunner
{
    public List<(string FileName, IReadOnlyList<string> Arguments)> Calls { get; } = [];
    public Task<int> RunAsync(string fileName, IReadOnlyList<string> arguments, CancellationToken cancellationToken)
    {
        Calls.Add((fileName, arguments));
        return Task.FromResult(0);
    }
}

internal sealed class FakeRunKeyStore : ILegacyRunKeyStore
{
    public List<string> Deleted { get; } = [];
    public void DeleteValue(string name) => Deleted.Add(name);
}

internal sealed class StubRuntimeSupervisor(RuntimeSupervisorState result) : IRuntimeSupervisor
{
    public RuntimeSupervisorState Current { get; private set; } = new(RuntimeSupervisorStateKind.Idle);
    public int EnsureCalls { get; private set; }
    public Task<RuntimeSupervisorState> EnsureRunningAsync(CancellationToken cancellationToken = default)
    {
        EnsureCalls++;
        Current = result;
        return Task.FromResult(result);
    }
    public Task<RuntimeSupervisorState> ReconfigureAsync(RuntimeContext context, CancellationToken cancellationToken = default) => Task.FromResult(result);
    public Task MarkHealthyAsync(CancellationToken cancellationToken = default) => Task.CompletedTask;
    public Task StopAsync(CancellationToken cancellationToken = default) => Task.CompletedTask;
    public ValueTask DisposeAsync() => ValueTask.CompletedTask;
}
