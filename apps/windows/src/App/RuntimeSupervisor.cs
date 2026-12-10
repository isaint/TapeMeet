using System.ComponentModel;
using System.Diagnostics;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.Win32;

namespace AIMeetings.App;

public sealed record RuntimeBundle(
    string InstallRoot,
    string PythonExecutable,
    string RuntimeDirectory,
    string ConfigTemplatePath,
    string FfmpegExecutable,
    string FfprobeExecutable);

public sealed record RuntimeBundleAvailability(RuntimeBundle? Bundle, string? Error)
{
    public bool IsAvailable => Bundle is not null;
}

public static class RuntimeBundleLocator
{
    public static RuntimeBundleAvailability Locate(
        string appBaseDirectory,
        Func<string, bool>? fileExists = null,
        Func<string, bool>? directoryExists = null)
    {
        fileExists ??= File.Exists;
        directoryExists ??= Directory.Exists;
        var installRoot = Path.GetFullPath(Path.Combine(appBaseDirectory, ".."));
        var runtime = Path.Combine(installRoot, "runtime");
        var bundle = new RuntimeBundle(
            installRoot,
            Path.Combine(installRoot, "python", "python.exe"),
            runtime,
            Path.Combine(runtime, "config.windows.example.json"),
            Path.Combine(runtime, "bin", "ffmpeg.exe"),
            Path.Combine(runtime, "bin", "ffprobe.exe"));
        var missing = new List<string>();
        if (!fileExists(bundle.PythonExecutable)) missing.Add("python.exe");
        if (!directoryExists(Path.Combine(runtime, "transcription_queue"))) missing.Add("transcription_queue");
        if (!fileExists(bundle.ConfigTemplatePath)) missing.Add("config.windows.example.json");
        if (!fileExists(bundle.FfmpegExecutable)) missing.Add("ffmpeg.exe");
        if (!fileExists(bundle.FfprobeExecutable)) missing.Add("ffprobe.exe");
        return missing.Count == 0
            ? new RuntimeBundleAvailability(bundle, null)
            : new RuntimeBundleAvailability(null, "Bundled transcription engine is incomplete: " + string.Join(", ", missing));
    }
}

public sealed record RuntimeContext(
    string RecordingsDirectory,
    string? VaultRoot = null,
    int ControlPort = 9877,
    bool LiveBoardEnabled = false,
    bool ScreenWatchEnabled = false,
    double LiveIntervalMinutes = 4,
    int ScreenIntervalSeconds = 60)
{
    /// <summary>
    /// The one place app settings become runtime config inputs. Value equality means a
    /// settings save that changes any of these restarts the runtime with a fresh config.
    /// </summary>
    public static RuntimeContext FromSettings(AppSettings settings) => new(
        settings.RecordingsDirectory,
        string.IsNullOrWhiteSpace(settings.VaultRoot) ? null : settings.VaultRoot,
        settings.QueueControlPort,
        settings.LiveBoardEnabled,
        settings.ScreenWatchEffective,
        settings.LiveBoardIntervalMinutes,
        settings.ScreenWatchIntervalSeconds);
}

public sealed record RuntimeStartSpec(
    string FileName,
    IReadOnlyList<string> Arguments,
    string WorkingDirectory,
    IReadOnlyDictionary<string, string> Environment,
    string StandardOutputPath,
    string StandardErrorPath,
    string StopFilePath);

public interface IRuntimeProcess : IAsyncDisposable
{
    int Id { get; }
    bool HasExited { get; }
    Task<int> WaitForExitAsync(CancellationToken cancellationToken = default);
    void RequestStop();
    void KillTree();
    void AssignToJob(IWindowsJob job);
}

public interface IWindowsJob : IDisposable
{
    void Assign(nint processHandle, int processId);
}

public interface IWindowsJobFactory
{
    IWindowsJob CreateKillOnCloseJob();
}

public interface IRuntimeProcessLauncher
{
    IRuntimeProcess Start(RuntimeStartSpec spec);
}

public interface IRuntimeDelay
{
    Task DelayAsync(TimeSpan delay, CancellationToken cancellationToken);
}

public interface IRuntimeControlProbe
{
    Task<bool> IsReachableAsync(CancellationToken cancellationToken);
}

public interface IRuntimeConfigPreparer
{
    void Prepare(RuntimeBundle bundle, AppPaths paths, RuntimeContext context);
}

public interface ILegacyRuntimeMigrator
{
    Task MigrateOnceAsync(CancellationToken cancellationToken);
}

public interface IRuntimeOwnershipLock : IDisposable
{
    bool IsOwned { get; }
    bool TryAcquire();
}

public enum RuntimeSupervisorStateKind
{
    Idle,
    Preparing,
    Starting,
    Running,
    BackingOff,
    Stopped,
    Disabled,
    Failed
}

public sealed record RuntimeSupervisorState(
    RuntimeSupervisorStateKind Kind,
    int? ProcessId = null,
    string? Message = null,
    int RestartAttempt = 0,
    TimeSpan? RestartDelay = null);

public interface IRuntimeSupervisor : IAsyncDisposable
{
    RuntimeSupervisorState Current { get; }
    Task<RuntimeSupervisorState> EnsureRunningAsync(CancellationToken cancellationToken = default);
    Task<RuntimeSupervisorState> ReconfigureAsync(RuntimeContext context, CancellationToken cancellationToken = default);
    Task MarkHealthyAsync(CancellationToken cancellationToken = default);
    Task StopAsync(CancellationToken cancellationToken = default);
}

public sealed class RuntimeSupervisorException : Exception
{
    public RuntimeSupervisorException(string message) : base(message) { }
}

public sealed class SystemRuntimeDelay : IRuntimeDelay
{
    public Task DelayAsync(TimeSpan delay, CancellationToken cancellationToken) => Task.Delay(delay, cancellationToken);
}

public sealed class LoopbackRuntimeControlProbe : IRuntimeControlProbe, IDisposable
{
    private readonly HttpClient _http;
    private readonly Uri _statusUri;

    public LoopbackRuntimeControlProbe(int port)
    {
        _http = new HttpClient { Timeout = TimeSpan.FromSeconds(1) };
        _statusUri = new Uri($"http://127.0.0.1:{port}/v1/status");
    }

    public async Task<bool> IsReachableAsync(CancellationToken cancellationToken)
    {
        try
        {
            using var request = new HttpRequestMessage(HttpMethod.Get, _statusUri);
            using var response = await _http.SendAsync(
                request, HttpCompletionOption.ResponseHeadersRead, cancellationToken).ConfigureAwait(false);
            return true;
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
        {
            throw;
        }
        catch (Exception ex) when (ex is HttpRequestException or TaskCanceledException)
        {
            return false;
        }
    }

    public void Dispose() => _http.Dispose();
}

public sealed class RuntimeConfigPreparer : IRuntimeConfigPreparer
{
    private readonly Func<string> _defaultVault;
    private readonly Func<string> _appExecutable;

    public RuntimeConfigPreparer(Func<string>? defaultVault = null, Func<string>? appExecutable = null)
    {
        _defaultVault = defaultVault ?? Brand.DefaultOutputFolder;
        _appExecutable = appExecutable ?? (() => Environment.ProcessPath
            ?? throw new InvalidOperationException("The app executable path is unavailable."));
    }

    public void Prepare(RuntimeBundle bundle, AppPaths paths, RuntimeContext context)
    {
        paths.EnsureDirectories();
        Directory.CreateDirectory(context.RecordingsDirectory);
        var existing = ReadObject(paths.QueueConfigPath);
        var root = existing ?? ReadObject(bundle.ConfigTemplatePath)
            ?? throw new InvalidOperationException($"Runtime config template is unreadable: {bundle.ConfigTemplatePath}");
        root["state_dir"] = paths.StateDirectory;
        var configuredVault = root["vault_root"]?.GetValue<string>();
        if (!string.IsNullOrWhiteSpace(context.VaultRoot)) root["vault_root"] = context.VaultRoot;
        else if (existing is null || string.IsNullOrWhiteSpace(configuredVault)) root["vault_root"] = _defaultVault();

        if (root["intake"] is not JsonObject intake)
        {
            intake = new JsonObject();
            root["intake"] = intake;
        }
        intake["local"] = context.RecordingsDirectory;
        intake["mobile"] = paths.MobileIntakeDirectory;

        if (root["tools"] is not JsonObject tools)
        {
            tools = new JsonObject();
            root["tools"] = tools;
        }
        tools["ffmpeg"] = bundle.FfmpegExecutable;
        tools["ffprobe"] = bundle.FfprobeExecutable;
        tools["overview_renderer"] = Path.GetFullPath(_appExecutable());

        // 1.4.0: if an older pre-1.4 config still carries unconfigured template placeholders,
        // upgrade those placeholder fields to the 1.4 gateway defaults without touching any
        // real user configuration.
        if (existing is not null && ReadObject(bundle.ConfigTemplatePath) is { } template)
        {
            if (root["azure_speech"] is JsonObject azure && template["azure_speech"] is JsonObject azureTpl)
            {
                var ep = azure["endpoint"]?.GetValue<string>() ?? "";
                if (ep.Contains("YOUR-RESOURCE-NAME", StringComparison.OrdinalIgnoreCase))
                    root["azure_speech"] = azureTpl.DeepClone();
            }
            if (root["ai_draft"] is JsonObject ai && template["ai_draft"] is JsonObject aiTpl)
            {
                var ep = ai["endpoint"]?.GetValue<string>() ?? "";
                var model = ai["model"]?.GetValue<string>() ?? "";
                if (ep.Contains("YOUR-LITELLM", StringComparison.OrdinalIgnoreCase) &&
                    model.Contains("YOUR-SUMMARY-MODEL", StringComparison.OrdinalIgnoreCase))
                {
                    root["ai_draft"] = aiTpl.DeepClone();
                }
            }
        }

        // 1.4.0: the local summary and the post-meeting board are on unless the user turned them off.
        if (root["local_summary"] is not JsonObject localSummary)
        {
            localSummary = new JsonObject();
            root["local_summary"] = localSummary;
        }
        if (localSummary["enabled"] is null) localSummary["enabled"] = true;
        if (root["companion"] is not JsonObject companion)
        {
            companion = new JsonObject();
            root["companion"] = companion;
        }
        if (companion["enabled"] is null) companion["enabled"] = true;
        // The in-meeting switches belong to the app settings, so they are always rewritten.
        companion["live_enabled"] = context.LiveBoardEnabled;
        companion["screen_watch"] = context.LiveBoardEnabled && context.ScreenWatchEnabled;
        companion["live_interval_minutes"] = Math.Clamp(double.IsFinite(context.LiveIntervalMinutes) ? context.LiveIntervalMinutes : 4, 1, 30);
        companion["screen_interval_seconds"] = Math.Clamp(context.ScreenIntervalSeconds, 15, 600);

        if (root["control_api"] is not JsonObject control)
        {
            control = new JsonObject();
            root["control_api"] = control;
        }
        control["enabled"] = true;
        control["host"] = "127.0.0.1";
        control["port"] = context.ControlPort;
        control["token_file"] = Path.GetFileName(paths.QueueTokenPath);

        var partial = paths.QueueConfigPath + ".partial";
        File.WriteAllText(partial, root.ToJsonString(new JsonSerializerOptions { WriteIndented = true, Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping }) + Environment.NewLine, new UTF8Encoding(false));
        File.Move(partial, paths.QueueConfigPath, true);
    }

    private static JsonObject? ReadObject(string path)
    {
        try
        {
            return File.Exists(path) ? JsonNode.Parse(File.ReadAllText(path)) as JsonObject : null;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException)
        {
            return null;
        }
    }
}

public sealed class NamedRuntimeOwnershipLock : IRuntimeOwnershipLock
{
    public const string Name = @"Local\AIMeetings.TranscriptionRuntime.Supervisor";
    // A named semaphore is process-wide like a mutex but is not thread-affine,
    // which is required because async continuations may resume on another thread.
    private readonly Semaphore _semaphore = new(1, 1, Name);
    public bool IsOwned { get; private set; }

    public bool TryAcquire()
    {
        if (IsOwned) return true;
        IsOwned = _semaphore.WaitOne(0);
        return IsOwned;
    }

    public void Dispose()
    {
        if (IsOwned)
        {
            _semaphore.Release();
            IsOwned = false;
        }
        _semaphore.Dispose();
    }
}

public sealed class RuntimeJobException : Exception
{
    public RuntimeJobException(string message, Exception? inner = null) : base(message, inner) { }
}

/// <summary>
/// Owns a Win32 Job Object configured with JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE.
/// The SafeFileHandle is intentionally held for the app-supervised child lifetime;
/// Windows closes it if the app crashes, atomically terminating the assigned tree.
/// </summary>
public sealed class WindowsKillOnCloseJob : IWindowsJob
{
    private const uint JobObjectExtendedLimitInformation = 9;
    private const uint JobObjectLimitKillOnJobClose = 0x00002000;
    private readonly SafeFileHandle _handle;

    public WindowsKillOnCloseJob()
    {
        _handle = CreateJobObjectW(nint.Zero, null);
        if (_handle.IsInvalid) throw NativeFailure("CreateJobObjectW");
        var information = new JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        {
            BasicLimitInformation = new JOBOBJECT_BASIC_LIMIT_INFORMATION
            {
                LimitFlags = JobObjectLimitKillOnJobClose
            }
        };
        var size = Marshal.SizeOf<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>();
        var pointer = Marshal.AllocHGlobal(size);
        try
        {
            Marshal.StructureToPtr(information, pointer, fDeleteOld: false);
            if (!SetInformationJobObject(
                    _handle, JobObjectExtendedLimitInformation, pointer, (uint)size))
                throw NativeFailure("SetInformationJobObject(KILL_ON_JOB_CLOSE)");
        }
        catch
        {
            _handle.Dispose();
            throw;
        }
        finally { Marshal.FreeHGlobal(pointer); }
    }

    public void Assign(nint processHandle, int processId)
    {
        if (_handle.IsClosed || _handle.IsInvalid)
            throw new RuntimeJobException("Cannot assign a process to a closed Windows Job Object.");
        if (!AssignProcessToJobObject(_handle, processHandle))
            throw NativeFailure($"AssignProcessToJobObject(pid={processId})");
    }

    public void Dispose() => _handle.Dispose();

    private static RuntimeJobException NativeFailure(string operation)
    {
        var code = Marshal.GetLastWin32Error();
        return new RuntimeJobException(
            $"{operation} failed with Win32 error {code}.", new Win32Exception(code));
    }

#pragma warning disable SYSLIB1054 // Explicit SafeHandle P/Invoke keeps Job Object lifetime auditable.
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern SafeFileHandle CreateJobObjectW(nint jobAttributes, string? name);

    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool SetInformationJobObject(
        SafeFileHandle job, uint informationClass, nint information, uint informationLength);

    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool AssignProcessToJobObject(SafeFileHandle job, nint process);

#pragma warning restore SYSLIB1054
#pragma warning disable CS0649 // Native output/layout fields are populated by the Windows kernel.
    [StructLayout(LayoutKind.Sequential)]
    private struct JOBOBJECT_BASIC_LIMIT_INFORMATION
    {
        public long PerProcessUserTimeLimit;
        public long PerJobUserTimeLimit;
        public uint LimitFlags;
        public nuint MinimumWorkingSetSize;
        public nuint MaximumWorkingSetSize;
        public uint ActiveProcessLimit;
        public nuint Affinity;
        public uint PriorityClass;
        public uint SchedulingClass;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct IO_COUNTERS
    {
        public ulong ReadOperationCount;
        public ulong WriteOperationCount;
        public ulong OtherOperationCount;
        public ulong ReadTransferCount;
        public ulong WriteTransferCount;
        public ulong OtherTransferCount;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    {
        public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation;
        public IO_COUNTERS IoInfo;
        public nuint ProcessMemoryLimit;
        public nuint JobMemoryLimit;
        public nuint PeakProcessMemoryUsed;
        public nuint PeakJobMemoryUsed;
    }
#pragma warning restore CS0649
}

public sealed class WindowsJobFactory : IWindowsJobFactory
{
    public IWindowsJob CreateKillOnCloseJob() => new WindowsKillOnCloseJob();
}

public sealed class RuntimeProcessLauncher : IRuntimeProcessLauncher
{
    public IRuntimeProcess Start(RuntimeStartSpec spec)
    {
        var info = BuildStartInfo(spec);
        var process = new Process { StartInfo = info, EnableRaisingEvents = true };
        if (!process.Start())
        {
            process.Dispose();
            throw new InvalidOperationException("Could not start the bundled transcription engine.");
        }
        return new RuntimeProcessHandle(process, spec);
    }

    public static ProcessStartInfo BuildStartInfo(RuntimeStartSpec spec)
    {
        var info = new ProcessStartInfo(spec.FileName)
        {
            UseShellExecute = false,
            CreateNoWindow = true,
            WindowStyle = ProcessWindowStyle.Hidden,
            WorkingDirectory = spec.WorkingDirectory,
            RedirectStandardOutput = true,
            RedirectStandardError = true
        };
        foreach (var argument in spec.Arguments) info.ArgumentList.Add(argument);
        foreach (var pair in spec.Environment) info.Environment[pair.Key] = pair.Value;
        return info;
    }
}

internal sealed class RuntimeProcessHandle : IRuntimeProcess
{
    private readonly Process _process;
    private readonly RuntimeStartSpec _spec;
    private readonly Task _stdoutPump;
    private readonly Task _stderrPump;
    private readonly Task<int> _exitTask;

    public RuntimeProcessHandle(Process process, RuntimeStartSpec spec)
    {
        _process = process;
        _spec = spec;
        _stdoutPump = PumpAsync(process.StandardOutput, spec.StandardOutputPath);
        _stderrPump = PumpAsync(process.StandardError, spec.StandardErrorPath);
        _exitTask = WaitCoreAsync();
    }

    public int Id => _process.Id;
    public bool HasExited
    {
        get
        {
            try { return _process.HasExited; }
            catch (InvalidOperationException) { return true; }
        }
    }

    public Task<int> WaitForExitAsync(CancellationToken cancellationToken = default) =>
        _exitTask.WaitAsync(cancellationToken);

    public void RequestStop()
    {
        Directory.CreateDirectory(Path.GetDirectoryName(_spec.StopFilePath)!);
        File.WriteAllText(_spec.StopFilePath, "stop" + Environment.NewLine, new UTF8Encoding(false));
    }

    public void KillTree()
    {
        if (!HasExited) _process.Kill(entireProcessTree: true);
    }

    public void AssignToJob(IWindowsJob job) => job.Assign(_process.Handle, _process.Id);

    private async Task<int> WaitCoreAsync()
    {
        await _process.WaitForExitAsync().ConfigureAwait(false);
        await Task.WhenAll(_stdoutPump, _stderrPump).ConfigureAwait(false);
        return _process.ExitCode;
    }

    private static async Task PumpAsync(StreamReader reader, string path)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        await using var stream = new FileStream(path, FileMode.Append, FileAccess.Write, FileShare.ReadWrite, 4096, useAsync: true);
        await using var writer = new StreamWriter(stream, new UTF8Encoding(false)) { AutoFlush = true };
        var buffer = new char[4096];
        while (true)
        {
            var count = await reader.ReadAsync(buffer.AsMemory()).ConfigureAwait(false);
            if (count == 0) break;
            await writer.WriteAsync(buffer.AsMemory(0, count)).ConfigureAwait(false);
        }
    }

    public ValueTask DisposeAsync()
    {
        _process.Dispose();
        return ValueTask.CompletedTask;
    }
}

public interface IRuntimeCommandRunner
{
    Task<int> RunAsync(string fileName, IReadOnlyList<string> arguments, CancellationToken cancellationToken);
}

public sealed class RuntimeCommandRunner : IRuntimeCommandRunner
{
    public async Task<int> RunAsync(string fileName, IReadOnlyList<string> arguments, CancellationToken cancellationToken)
    {
        var info = new ProcessStartInfo(fileName)
        {
            UseShellExecute = false,
            CreateNoWindow = true,
            WindowStyle = ProcessWindowStyle.Hidden
        };
        foreach (var argument in arguments) info.ArgumentList.Add(argument);
        try
        {
            using var process = Process.Start(info);
            if (process is null) return -1;
            await process.WaitForExitAsync(cancellationToken).ConfigureAwait(false);
            return process.ExitCode;
        }
        catch (Exception ex) when (ex is System.ComponentModel.Win32Exception or InvalidOperationException)
        {
            return -1;
        }
    }
}

public interface ILegacyRunKeyStore
{
    void DeleteValue(string name);
}

public sealed class LegacyRunKeyStore : ILegacyRunKeyStore
{
    private const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";

    public void DeleteValue(string name)
    {
        using var key = Registry.CurrentUser.OpenSubKey(RunKey, writable: true);
        key?.DeleteValue(name, throwOnMissingValue: false);
    }
}

public sealed class LegacyWindowsRuntimeMigrator : ILegacyRuntimeMigrator
{
    public const string TaskName = @"\AIMeetings\Transcription Queue";
    public const string RunValueName = "AIMeetingsTranscriptionQueue";
    private readonly AppPaths _paths;
    private readonly IRuntimeCommandRunner _runner;
    private readonly ILegacyRunKeyStore _runKey;

    public LegacyWindowsRuntimeMigrator(AppPaths paths, IRuntimeCommandRunner runner, ILegacyRunKeyStore runKey)
    {
        _paths = paths;
        _runner = runner;
        _runKey = runKey;
    }

    public async Task MigrateOnceAsync(CancellationToken cancellationToken)
    {
        if (File.Exists(_paths.LegacyRuntimeMigrationMarkerPath)) return;
        var schtasks = Path.Combine(Environment.SystemDirectory, "schtasks.exe");
        _ = await _runner.RunAsync(schtasks, ["/End", "/TN", TaskName], cancellationToken).ConfigureAwait(false);
        _ = await _runner.RunAsync(schtasks, ["/Delete", "/TN", TaskName, "/F"], cancellationToken).ConfigureAwait(false);
        _runKey.DeleteValue(RunValueName);
        Directory.CreateDirectory(Path.GetDirectoryName(_paths.LegacyRuntimeMigrationMarkerPath)!);
        File.WriteAllText(_paths.LegacyRuntimeMigrationMarkerPath, TaskName + Environment.NewLine, new UTF8Encoding(false));
    }
}

public sealed class RuntimeSupervisor : IRuntimeSupervisor
{
    public const int MaximumRestartAttempts = 6;
    private readonly RuntimeBundleAvailability _availability;
    private readonly AppPaths _paths;
    private RuntimeContext _context;
    private readonly IRuntimeProcessLauncher _launcher;
    private readonly IWindowsJobFactory _jobFactory;
    private readonly IRuntimeControlProbe _control;
    private readonly IRuntimeDelay _delay;
    private readonly IRuntimeConfigPreparer _preparer;
    private readonly ILegacyRuntimeMigrator _legacyMigrator;
    private readonly IRuntimeOwnershipLock _ownership;
    private readonly IAppLogger _logger;
    private readonly SemaphoreSlim _gate = new(1, 1);
    private IRuntimeProcess? _process;
    private IWindowsJob? _processJob;
    private Task? _monitorTask;
    private Task? _restartTask;
    private CancellationTokenSource _restartCts = new();
    private int _processGeneration;
    private int _restartGeneration;
    private int _restartAttempts;
    private bool _prepared;
    private bool _migrationComplete;
    private bool _stopping;
    private RuntimeSupervisorState _current = new(RuntimeSupervisorStateKind.Idle);

    public RuntimeSupervisorState Current => _current;

    public RuntimeSupervisor(
        RuntimeBundleAvailability availability,
        AppPaths paths,
        RuntimeContext context,
        IRuntimeProcessLauncher launcher,
        IWindowsJobFactory jobFactory,
        IRuntimeControlProbe control,
        IRuntimeDelay delay,
        IRuntimeConfigPreparer preparer,
        ILegacyRuntimeMigrator legacyMigrator,
        IRuntimeOwnershipLock ownership,
        IAppLogger? logger = null)
    {
        _availability = availability;
        _paths = paths;
        _context = context;
        _launcher = launcher;
        _jobFactory = jobFactory;
        _control = control;
        _delay = delay;
        _preparer = preparer;
        _legacyMigrator = legacyMigrator;
        _ownership = ownership;
        _logger = logger ?? new NullLogger();
    }

    public static RuntimeSupervisor CreateProduction(
        RuntimeBundleAvailability availability,
        AppPaths paths,
        AppSettings settings,
        IAppLogger logger) =>
        new(
            availability,
            paths,
            RuntimeContext.FromSettings(settings),
            new RuntimeProcessLauncher(),
            new WindowsJobFactory(),
            new LoopbackRuntimeControlProbe(settings.QueueControlPort),
            new SystemRuntimeDelay(),
            new RuntimeConfigPreparer(),
            new LegacyWindowsRuntimeMigrator(paths, new RuntimeCommandRunner(), new LegacyRunKeyStore()),
            new NamedRuntimeOwnershipLock(),
            logger);

    public async Task<RuntimeSupervisorState> EnsureRunningAsync(CancellationToken cancellationToken = default)
    {
        await _gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            if (_stopping) return _current;
            if (_availability.Bundle is not { } bundle)
                return SetState(new RuntimeSupervisorState(RuntimeSupervisorStateKind.Disabled, Message: _availability.Error));
            if (_current.Kind == RuntimeSupervisorStateKind.BackingOff) return _current;
            if (_process is { HasExited: false } running)
                return SetState(new RuntimeSupervisorState(RuntimeSupervisorStateKind.Running, running.Id));

            if (!_migrationComplete)
            {
                await _legacyMigrator.MigrateOnceAsync(cancellationToken).ConfigureAwait(false);
                _migrationComplete = true;
            }
            if (!_prepared)
            {
                SetState(new RuntimeSupervisorState(RuntimeSupervisorStateKind.Preparing));
                try { _preparer.Prepare(bundle, _paths, _context); }
                catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException or InvalidOperationException)
                {
                    return SetState(new RuntimeSupervisorState(RuntimeSupervisorStateKind.Failed, Message: "Transcription engine configuration failed: " + ex.Message));
                }
                _prepared = true;
            }

            if (!_ownership.IsOwned && !_ownership.TryAcquire())
            {
                if (await _control.IsReachableAsync(cancellationToken).ConfigureAwait(false))
                    return SetState(new RuntimeSupervisorState(RuntimeSupervisorStateKind.Running));
                return SetState(new RuntimeSupervisorState(RuntimeSupervisorStateKind.Failed, Message: "Another TapeMeet instance owns the transcription engine, but its API is unreachable."));
            }

            if (await _control.IsReachableAsync(cancellationToken).ConfigureAwait(false))
            {
                SetState(new RuntimeSupervisorState(RuntimeSupervisorStateKind.Starting));
                for (var attempt = 0; attempt < 4; attempt++)
                {
                    await _delay.DelayAsync(TimeSpan.FromMilliseconds(250), cancellationToken).ConfigureAwait(false);
                    if (!await _control.IsReachableAsync(cancellationToken).ConfigureAwait(false))
                        return LaunchLocked(bundle);
                }
                return SetState(new RuntimeSupervisorState(RuntimeSupervisorStateKind.Failed, Message: $"Loopback port {_context.ControlPort} is occupied by an unowned process."));
            }
            return LaunchLocked(bundle);
        }
        finally { _gate.Release(); }
    }

    public async Task<RuntimeSupervisorState> ReconfigureAsync(
        RuntimeContext context, CancellationToken cancellationToken = default)
    {
        if (_context == context) return await EnsureRunningAsync(cancellationToken).ConfigureAwait(false);
        await StopAsync(cancellationToken).ConfigureAwait(false);
        await _gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            _context = context;
            _prepared = false;
            _stopping = false;
            _restartAttempts = 0;
            SetState(new RuntimeSupervisorState(RuntimeSupervisorStateKind.Idle));
        }
        finally { _gate.Release(); }
        return await EnsureRunningAsync(cancellationToken).ConfigureAwait(false);
    }

    public async Task MarkHealthyAsync(CancellationToken cancellationToken = default)
    {
        await _gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            _restartAttempts = 0;
            if (_process is { HasExited: false } process)
                SetState(new RuntimeSupervisorState(RuntimeSupervisorStateKind.Running, process.Id));
        }
        finally { _gate.Release(); }
    }

    public async Task StopAsync(CancellationToken cancellationToken = default)
    {
        IRuntimeProcess? held;
        IWindowsJob? heldJob;
        int heldGeneration;
        await _gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            _stopping = true;
            _restartGeneration++;
            _restartCts.Cancel();
            held = _process;
            heldJob = _processJob;
            heldGeneration = ++_processGeneration;
            if (held is null)
            {
                SetState(new RuntimeSupervisorState(RuntimeSupervisorStateKind.Stopped));
                return;
            }
        }
        finally { _gate.Release(); }

        held.RequestStop();
        var exit = held.WaitForExitAsync(cancellationToken);
        var timeout = _delay.DelayAsync(TimeSpan.FromSeconds(3), cancellationToken);
        if (await Task.WhenAny(exit, timeout).ConfigureAwait(false) != exit)
        {
            await _gate.WaitAsync(cancellationToken).ConfigureAwait(false);
            try
            {
                if (ReferenceEquals(_process, held) && _processGeneration == heldGeneration && !held.HasExited)
                    held.KillTree();
            }
            finally { _gate.Release(); }
        }
        try { await exit.ConfigureAwait(false); }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested) { throw; }

        await _gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            if (ReferenceEquals(_process, held))
            {
                _process = null;
                _processJob = null;
            }
            SetState(new RuntimeSupervisorState(RuntimeSupervisorStateKind.Stopped));
        }
        finally { _gate.Release(); }
        await held.DisposeAsync().ConfigureAwait(false);
        heldJob?.Dispose();
        TryDeleteStopFile();
    }

    public static TimeSpan RestartDelay(int attempt) =>
        attempt <= 0 ? TimeSpan.Zero : TimeSpan.FromSeconds(Math.Min(Math.Pow(2, attempt - 1), 30));

    private RuntimeSupervisorState LaunchLocked(RuntimeBundle bundle)
    {
        TryDeleteStopFile();
        SetState(new RuntimeSupervisorState(RuntimeSupervisorStateKind.Starting));
        using var appProcess = Process.GetCurrentProcess();
        var parentStartFileTime = appProcess.StartTime.ToUniversalTime().ToFileTimeUtc()
            .ToString(System.Globalization.CultureInfo.InvariantCulture);
        var environment = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase)
        {
            ["PYTHONPATH"] = bundle.RuntimeDirectory,
            ["PYTHONDONTWRITEBYTECODE"] = "1",
            ["PYTHONUNBUFFERED"] = "1",
            ["AIMEETINGS_PARENT_PID"] = Environment.ProcessId.ToString(System.Globalization.CultureInfo.InvariantCulture),
            ["AIMEETINGS_PARENT_START_TIME"] = parentStartFileTime,
            ["AIMEETINGS_STOP_FILE"] = _paths.RuntimeStopFilePath,
            ["PATH"] = Path.Combine(bundle.RuntimeDirectory, "bin") + Path.PathSeparator
                + Path.GetDirectoryName(bundle.PythonExecutable) + Path.PathSeparator
                + (Environment.GetEnvironmentVariable("PATH") ?? string.Empty)
        };
        var spec = new RuntimeStartSpec(
            bundle.PythonExecutable,
            ["-m", "transcription_queue", "--config", _paths.QueueConfigPath, "daemon"],
            bundle.RuntimeDirectory,
            environment,
            _paths.RuntimeStdoutLogPath,
            _paths.RuntimeStderrLogPath,
            _paths.RuntimeStopFilePath);
        IWindowsJob? job = null;
        IRuntimeProcess? process = null;
        try
        {
            job = _jobFactory.CreateKillOnCloseJob();
            process = _launcher.Start(spec);
            process.AssignToJob(job);
            _process = process;
            _processJob = job;
            var generation = ++_processGeneration;
            SetState(new RuntimeSupervisorState(RuntimeSupervisorStateKind.Running, process.Id));
            _logger.Info($"Transcription engine child started in kill-on-close Job Object. pid={process.Id}");
            _monitorTask = Task.Run(() => MonitorProcessAsync(process, job, generation));
            return _current;
        }
        catch (RuntimeJobException ex)
        {
            if (process is not null)
            {
                try
                {
                    process.KillTree();
                    process.WaitForExitAsync().WaitAsync(TimeSpan.FromSeconds(5))
                        .GetAwaiter().GetResult();
                }
                catch (Exception cleanupError) when (cleanupError is InvalidOperationException or TimeoutException)
                {
                    _logger.Error("Failed to reap child after Job Object assignment failure.", cleanupError);
                }
                process.DisposeAsync().AsTask().GetAwaiter().GetResult();
            }
            job?.Dispose();
            _process = null;
            _processJob = null;
            var message = "Transcription engine Job Object setup failed: " + ex.Message;
            _logger.Error(message, ex);
            return SetState(new RuntimeSupervisorState(RuntimeSupervisorStateKind.Failed, Message: message));
        }
        catch (Exception ex) when (ex is Win32Exception or InvalidOperationException or IOException)
        {
            job?.Dispose();
            _process = null;
            _processJob = null;
            ScheduleRestartLocked("Process start failed: " + ex.Message);
            return _current;
        }
    }

    private async Task MonitorProcessAsync(
        IRuntimeProcess process, IWindowsJob job, int generation)
    {
        int exitCode;
        try { exitCode = await process.WaitForExitAsync().ConfigureAwait(false); }
        catch (Exception ex) when (ex is not OperationCanceledException)
        {
            exitCode = -1;
            _logger.Error("Transcription engine process monitor failed.", ex);
        }

        var shouldDispose = false;
        await _gate.WaitAsync().ConfigureAwait(false);
        try
        {
            if (!_stopping && generation == _processGeneration && ReferenceEquals(_process, process))
            {
                shouldDispose = true;
                _process = null;
                _processJob = null;
                var occupied = await _control.IsReachableAsync(CancellationToken.None).ConfigureAwait(false);
                if (occupied)
                {
                    await _delay.DelayAsync(TimeSpan.FromMilliseconds(500), CancellationToken.None).ConfigureAwait(false);
                    occupied = await _control.IsReachableAsync(CancellationToken.None).ConfigureAwait(false);
                }
                if (occupied)
                    SetState(new RuntimeSupervisorState(RuntimeSupervisorStateKind.Failed, Message: $"The child exited but loopback port {_context.ControlPort} is still occupied."));
                else
                    ScheduleRestartLocked($"Process exited with code {exitCode}.");
            }
        }
        finally { _gate.Release(); }
        if (shouldDispose)
        {
            await process.DisposeAsync().ConfigureAwait(false);
            job.Dispose();
        }
    }

    private void ScheduleRestartLocked(string reason)
    {
        _restartAttempts++;
        if (_restartAttempts > MaximumRestartAttempts)
        {
            var message = "Transcription engine repeatedly exited: " + reason;
            SetState(new RuntimeSupervisorState(RuntimeSupervisorStateKind.Failed, Message: message));
            _logger.Error(message, new RuntimeSupervisorException(reason));
            return;
        }
        var delay = RestartDelay(_restartAttempts);
        var generation = ++_restartGeneration;
        SetState(new RuntimeSupervisorState(RuntimeSupervisorStateKind.BackingOff, Message: reason, RestartAttempt: _restartAttempts, RestartDelay: delay));
        _logger.Info($"Transcription engine restart attempt {_restartAttempts} in {delay.TotalSeconds:0.#}s. {reason}");
        _restartCts.Cancel();
        _restartCts.Dispose();
        _restartCts = new CancellationTokenSource();
        _restartTask = RestartAfterDelayAsync(generation, delay, _restartCts.Token);
    }

    private async Task RestartAfterDelayAsync(
        int generation, TimeSpan delay, CancellationToken cancellationToken)
    {
        try { await _delay.DelayAsync(delay, cancellationToken).ConfigureAwait(false); }
        catch (OperationCanceledException) { return; }
        await _gate.WaitAsync().ConfigureAwait(false);
        try
        {
            if (_stopping || generation != _restartGeneration) return;
            SetState(new RuntimeSupervisorState(RuntimeSupervisorStateKind.Idle));
        }
        finally { _gate.Release(); }
        _ = await EnsureRunningAsync().ConfigureAwait(false);
    }

    private RuntimeSupervisorState SetState(RuntimeSupervisorState state)
    {
        _current = state;
        return state;
    }

    private void TryDeleteStopFile()
    {
        try { File.Delete(_paths.RuntimeStopFilePath); }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { _logger.Error("Could not clear the transcription engine stop file.", ex); }
    }

    public async ValueTask DisposeAsync()
    {
        await StopAsync().ConfigureAwait(false);
        if (_monitorTask is not null)
        {
            try { await _monitorTask.WaitAsync(TimeSpan.FromSeconds(1)).ConfigureAwait(false); }
            catch (TimeoutException) { }
        }
        if (_restartTask is not null)
        {
            try { await _restartTask.ConfigureAwait(false); }
            catch (OperationCanceledException) { }
        }
        _restartCts.Dispose();
        _ownership.Dispose();
        _gate.Dispose();
        if (_control is IDisposable disposable) disposable.Dispose();
    }
}
