using System.Diagnostics;
using System.Net;
using System.Net.Http.Headers;

namespace AIMeetings.App;

public enum QueueControlState { Unknown, Starting, Running, Unreachable, Disabled }

public sealed record QueueStatus(QueueControlState State, HttpStatusCode? StatusCode = null, string? Message = null);

public sealed partial class QueueControlClient : IDisposable
{
    private readonly AppPaths _paths;
    private readonly AppSettings _settings;
    private readonly HttpClient _http;
    private readonly HttpClient _adminHttp;
    private readonly bool _ownsHttp;
    private readonly IAppLogger _logger;
    private readonly IRuntimeSupervisor? _runtimeSupervisor;
    private readonly Func<TimeSpan, CancellationToken, Task> _delay;
    private CancellationTokenSource? _pollCts;
    private Task? _pollTask;

    public QueueControlClient(
        AppPaths paths,
        AppSettings settings,
        HttpClient? http = null,
        IAppLogger? logger = null,
        IRuntimeSupervisor? runtimeSupervisor = null,
        Func<TimeSpan, CancellationToken, Task>? delay = null)
    {
        _paths = paths;
        _settings = settings;
        _http = http ?? new HttpClient { Timeout = TimeSpan.FromSeconds(2) };
        // Admin calls get their own budget. The status probe is deliberately impatient —
        // it runs every ten seconds and only answers "is the transcription engine up" — but a connection
        // test mints a credential and dials a remote endpoint with retries, and a two
        // second ceiling reports every healthy provider as broken.
        _adminHttp = http ?? new HttpClient { Timeout = TimeSpan.FromSeconds(60) };
        _ownsHttp = http is null;
        _logger = logger ?? new NullLogger();
        _runtimeSupervisor = runtimeSupervisor;
        _delay = delay ?? Task.Delay;
    }

    public QueueStatus Current { get; private set; } = new(QueueControlState.Unknown);
    public Uri BaseUri => new($"http://127.0.0.1:{_settings.QueueControlPort}/");
    public event EventHandler<QueueStatus>? StatusChanged;

    public async Task<QueueStatus> ProbeAsync(CancellationToken cancellationToken = default)
    {
        using var request = Authorized(HttpMethod.Get, "v1/status");
        try
        {
            using var response = await _http.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, cancellationToken).ConfigureAwait(false);
            return SetStatus(new QueueStatus(QueueControlState.Running, response.StatusCode));
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
        {
            throw;
        }
        catch (Exception ex) when (ex is HttpRequestException or TaskCanceledException)
        {
            return SetStatus(new QueueStatus(QueueControlState.Unreachable, Message: ex.Message));
        }
    }

    public async Task EnsureRunningAsync(CancellationToken cancellationToken = default)
    {
        var status = await ProbeAsync(cancellationToken).ConfigureAwait(false);
        if (status.State == QueueControlState.Running)
        {
            if (_runtimeSupervisor is not null)
                await _runtimeSupervisor.MarkHealthyAsync(cancellationToken).ConfigureAwait(false);
            return;
        }
        if (_runtimeSupervisor is null)
        {
            var message = "The built-in transcription engine supervisor is unavailable.";
            SetStatus(new QueueStatus(QueueControlState.Disabled, Message: message));
            throw new RuntimeSupervisorException(message);
        }

        SetStatus(new QueueStatus(QueueControlState.Starting));
        var runtime = await _runtimeSupervisor.EnsureRunningAsync(cancellationToken).ConfigureAwait(false);
        if (runtime.Kind is RuntimeSupervisorStateKind.Disabled or RuntimeSupervisorStateKind.Failed)
        {
            var message = runtime.Message ?? "The built-in transcription engine could not start.";
            SetStatus(new QueueStatus(
                runtime.Kind == RuntimeSupervisorStateKind.Disabled ? QueueControlState.Disabled : QueueControlState.Unreachable,
                Message: message));
            throw new RuntimeSupervisorException(message);
        }

        var delays = new[] { 500, 1000, 2000, 4000 };
        foreach (var milliseconds in delays)
        {
            await _delay(TimeSpan.FromMilliseconds(milliseconds), cancellationToken).ConfigureAwait(false);
            status = await ProbeAsync(cancellationToken).ConfigureAwait(false);
            if (status.State == QueueControlState.Running)
            {
                await _runtimeSupervisor.MarkHealthyAsync(cancellationToken).ConfigureAwait(false);
                return;
            }
        }
        var detail = "The transcription engine child started, but its loopback API did not become reachable.";
        SetStatus(new QueueStatus(QueueControlState.Unreachable, Message: detail));
        throw new RuntimeSupervisorException(detail);
    }

    public void OpenControlPanel()
    {
        Process.Start(new ProcessStartInfo(BaseUri.ToString()) { UseShellExecute = true });
    }

    public void StartPolling(TimeSpan? interval = null)
    {
        if (_pollTask is not null) return;
        _pollCts = new CancellationTokenSource();
        _pollTask = Task.Run(() => PollLoopAsync(interval ?? TimeSpan.FromSeconds(10), _pollCts.Token));
    }

    private async Task PollLoopAsync(TimeSpan interval, CancellationToken cancellationToken)
    {
        using var timer = new PeriodicTimer(interval);
        while (!cancellationToken.IsCancellationRequested)
        {
            try { await EnsureRunningAsync(cancellationToken).ConfigureAwait(false); }
            catch (Exception ex) when (ex is not OperationCanceledException)
            {
                _logger.Error("Transcription engine poll failed.", ex);
                if (Current.State != QueueControlState.Disabled)
                    SetStatus(new QueueStatus(QueueControlState.Unreachable, Message: ex.Message));
            }
            try { if (!await timer.WaitForNextTickAsync(cancellationToken).ConfigureAwait(false)) break; }
            catch (OperationCanceledException) { break; }
        }
    }

    private string? ReadToken()
    {
        try { return File.Exists(_paths.QueueTokenPath) ? File.ReadAllText(_paths.QueueTokenPath).Trim() : null; }
        catch (IOException) { return null; }
        catch (UnauthorizedAccessException) { return null; }
    }

    /// <summary>
    /// Build a request already carrying the queue's bearer token. Every admin call needs
    /// it, and a call that quietly omits it comes back 401 — indistinguishable from a
    /// credential the *provider* rejected, which is the thing those screens exist to
    /// diagnose.
    /// </summary>
    private HttpRequestMessage Authorized(HttpMethod method, string path)
    {
        var request = new HttpRequestMessage(method, new Uri(BaseUri, path));
        var token = ReadToken();
        if (!string.IsNullOrWhiteSpace(token))
        {
            request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", token);
        }
        return request;
    }

    private QueueStatus SetStatus(QueueStatus status)
    {
        if (Current != status)
        {
            Current = status;
            StatusChanged?.Invoke(this, status);
        }
        return status;
    }

    public void Dispose()
    {
        _pollCts?.Cancel();
        try { _pollTask?.Wait(TimeSpan.FromSeconds(2)); } catch (AggregateException) { }
        _pollCts?.Dispose();
        if (_ownsHttp)
        {
            _http.Dispose();
            _adminHttp.Dispose();
        }
    }
}
