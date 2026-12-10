using System.Threading.Channels;
using AIMeetings.Audio;
using AIMeetings.Captions;

namespace AIMeetings.App;

/// <summary>
/// What the caption overlay should currently show.
///
/// Kept apart from the window so the rules that decide what a viewer reads — how many
/// settled lines survive, how a partial replaces itself, how a diarization label is folded
/// into the channel name — are testable without creating a form.
/// </summary>
public sealed class CaptionBoard
{
    private readonly int _historyLines;
    private readonly List<string> _settled = [];
    private readonly Dictionary<string, string> _partials = new(StringComparer.Ordinal);
    private readonly Dictionary<(string Channel, string SpeakerId), string> _anonymousSpeakers = [];
    private readonly object _sync = new();
    private int _nextAnonymousSpeaker = 1;

    public CaptionBoard(int historyLines) => _historyLines = Math.Max(1, historyLines);

    public void Apply(CaptionEvent caption)
    {
        var text = caption.Text.Trim();
        lock (_sync)
        {
            if (!caption.IsFinal)
            {
                // A partial replaces the previous one for its channel rather than stacking:
                // the service revises the same utterance, so keeping both would show the
                // sentence twice, half-written.
                if (text.Length == 0) _partials.Remove(caption.Channel);
                else _partials[caption.Channel] = Prefix(caption) + text;
                return;
            }
            _partials.Remove(caption.Channel);
            if (text.Length == 0) return;
            _settled.Add(Prefix(caption) + text);
            if (_settled.Count > _historyLines) _settled.RemoveRange(0, _settled.Count - _historyLines);
        }
    }

    /// <summary>
    /// Settled lines oldest-first, then whatever is still being revised. Partials come
    /// last because that is where the eye already is once a line settles above it.
    /// </summary>
    public IReadOnlyList<string> Lines
    {
        get
        {
            lock (_sync) return [.. _settled, .. _partials.OrderBy(p => p.Key, StringComparer.Ordinal).Select(p => p.Value)];
        }
    }

    public void Clear()
    {
        lock (_sync)
        {
            _settled.Clear();
            _partials.Clear();
            _anonymousSpeakers.Clear();
            _nextAnonymousSpeaker = 1;
        }
    }

    /// <summary>
    /// The speaker prefix. The channel is a stable source token, not the text a viewer
    /// should read. Anonymous diarization labels are also source-scoped: Azure numbers each
    /// socket independently, so <c>Guest-1</c> on <c>mic</c> and <c>Guest-1</c> on
    /// <c>app</c> are two possible people and must never collapse into one visible name.
    /// </summary>
    private string Prefix(CaptionEvent caption) => $"{DisplaySpeaker(caption)}: ";

    private string DisplaySpeaker(CaptionEvent caption)
    {
        var speaker = caption.SpeakerId?.Trim();
        if (string.IsNullOrEmpty(speaker)) return CaptionSpeakerDisplay.ChannelLabel(caption.Channel);
        if (!CaptionSpeakerDisplay.IsAnonymous(speaker)) return speaker;

        var key = (caption.Channel, speaker);
        if (_anonymousSpeakers.TryGetValue(key, out var existing)) return existing;
        var assigned = CaptionSpeakerDisplay.AnonymousSpeaker(_nextAnonymousSpeaker++);
        _anonymousSpeakers[key] = assigned;
        return assigned;
    }
}

/// <summary>
/// Drives realtime captions for a recording: mints a token from the queue, opens one
/// socket per enabled channel, and pumps the recording's own 16 kHz audio into them.
/// </summary>
public sealed class LiveCaptionsController : IAsyncDisposable
{
    /// <summary>
    /// CaptionChannel v1 tokens sent to the realtime caption path. These are source
    /// identities, not the labels shown in front of a caption line.
    /// </summary>
    public const string MicrophoneChannel = CaptionChannels.Microphone;
    public const string MeetingChannel = CaptionChannels.MeetingAudio;

    /// <summary>
    /// Roughly twenty seconds of capture buffers. Bounded, and the oldest is dropped when
    /// full: a stalled socket must not grow memory for the length of a meeting, and stale
    /// audio is worthless to a caption anyway — the words it carries are already on the
    /// far side of the pause the viewer is looking at.
    /// </summary>
    private const int PendingBufferLimit = 200;

    private readonly AppSettings _settings;
    private readonly QueueControlClient _queue;
    private readonly IAppLogger _logger;
    private readonly Func<RealtimeToken, string, string, CancellationToken, Task<IRealtimeTransport>> _transportFactory;
    private readonly Dictionary<RecordingRole, ChannelPump> _pumps = [];
    private readonly SemaphoreSlim _gate = new(1, 1);

    public LiveCaptionsController(
        AppSettings settings,
        QueueControlClient queue,
        IAppLogger? logger = null,
        Func<RealtimeToken, string, string, CancellationToken, Task<IRealtimeTransport>>? transportFactory = null)
    {
        _settings = settings;
        _queue = queue;
        _logger = logger ?? new NullLogger();
        _transportFactory = transportFactory ?? DefaultTransportAsync;
    }

    public event EventHandler<CaptionEvent>? CaptionReceived;

    /// <summary>
    /// Raised when captions could not start, or stopped working mid-recording. Recording
    /// itself is unaffected — but a caption bar that silently never fills is
    /// indistinguishable from a quiet meeting, so the failure is always announced.
    /// </summary>
    public event EventHandler<string>? Unavailable;

    public bool Active { get; private set; }

    /// <summary>
    /// Open the caption sockets. Returns false when captions are switched off or could not
    /// be started; the caller carries on recording either way.
    /// </summary>
    public async Task<bool> StartAsync(CancellationToken cancellationToken = default)
    {
        if (!_settings.LiveCaptions) return false;
        await _gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            if (Active) return true;
            RealtimeToken token;
            try
            {
                token = await _queue.IssueRealtimeTokenAsync(cancellationToken).ConfigureAwait(false);
            }
            catch (QueueApiException ex)
            {
                Fail("Live captions unavailable: " + ex.Message, ex);
                return false;
            }
            var locale = token.Locale(_settings.CaptionLocale);
            foreach (var (role, label) in EnabledChannels())
            {
                await OpenAsync(role, label, token, locale, cancellationToken).ConfigureAwait(false);
            }
            Active = _pumps.Count > 0;
            if (Active) _logger.Info($"Live captions started on {_pumps.Count} channel(s), locale {locale}.");
            return Active;
        }
        finally
        {
            _gate.Release();
        }
    }

    /// <summary>Hand a capture buffer to whichever caption channel it belongs to.</summary>
    public void Ingest(AudioFrameEvent frame)
    {
        if (!Active) return;
        ChannelPump? pump;
        lock (_pumps)
        {
            if (!_pumps.TryGetValue(frame.Role, out pump)) return;
        }
        pump.Enqueue(frame);
    }

    /// <summary>Finalize the last utterance on each channel and close the sockets.</summary>
    public async Task StopAsync()
    {
        await _gate.WaitAsync().ConfigureAwait(false);
        try
        {
            Active = false;
            List<ChannelPump> pumps;
            lock (_pumps)
            {
                pumps = [.. _pumps.Values];
                _pumps.Clear();
            }
            foreach (var pump in pumps)
            {
                try { await pump.DisposeAsync().ConfigureAwait(false); }
                catch (Exception ex) when (ex is IOException or InvalidOperationException or ObjectDisposedException)
                {
                    _logger.Error("Closing a caption channel failed.", ex);
                }
            }
        }
        finally
        {
            _gate.Release();
        }
    }

    private IEnumerable<(RecordingRole Role, string Label)> EnabledChannels()
    {
        if (_settings.CaptionMicrophoneChannel) yield return (RecordingRole.Mic, MicrophoneChannel);
        if (_settings.CaptionMeetingAudioChannel) yield return (RecordingRole.App, MeetingChannel);
    }

    private async Task<bool> OpenAsync(RecordingRole role, string label, RealtimeToken token, string locale, CancellationToken cancellationToken)
    {
        try
        {
            var transport = await _transportFactory(token, label, locale, cancellationToken).ConfigureAwait(false);
            var session = new RealtimeCaptionSession(
                transport,
                label,
                caption => CaptionReceived?.Invoke(this, caption),
                (message, ex) => Fail("Live captions degraded: " + message, ex));
            await session.PrepareAsync(cancellationToken).ConfigureAwait(false);
            lock (_pumps) _pumps[role] = new ChannelPump(session);
            return true;
        }
        catch (Exception ex) when (ex is QueueApiException or IOException or InvalidOperationException or ObjectDisposedException or System.Net.WebSockets.WebSocketException or OperationCanceledException)
        {
            Fail($"Live captions unavailable on the {label} channel: {ex.Message}", ex);
            return false;
        }
    }

    private async Task<IRealtimeTransport> DefaultTransportAsync(RealtimeToken token, string channel, string locale, CancellationToken cancellationToken)
    {
        var transport = new WebSocketRealtimeTransport();
        try
        {
            await transport.ConnectAsync(token.Token, token.Region, locale, AzureSpeechUsp.RequestId(), cancellationToken).ConfigureAwait(false);
        }
        catch (Exception)
        {
            transport.Dispose();
            // Name the host that was dialled. A wrong region produces a hostname that does
            // not resolve, and the socket exception for that says only "could not
            // connect" — true, but it cannot tell a bad region from an outage.
            throw new IOException($"could not connect to {WebSocketRealtimeTransport.Host(token.Region)} for {channel} ({locale})");
        }
        return transport;
    }

    private void Fail(string message, Exception? ex)
    {
        if (ex is null) _logger.Info(message); else _logger.Error(message, ex);
        Unavailable?.Invoke(this, message);
    }

    public async ValueTask DisposeAsync()
    {
        await StopAsync().ConfigureAwait(false);
        _gate.Dispose();
    }

    /// <summary>
    /// One caption socket plus the queue feeding it.
    ///
    /// The pump exists because audio arrives on the WASAPI callback thread, which must
    /// never wait on a network send, and because frames have to reach the service in the
    /// order they were captured — awaiting each send from the callback would block capture,
    /// and firing them off unawaited would let them overtake each other.
    /// </summary>
    private sealed class ChannelPump : IAsyncDisposable
    {
        private readonly RealtimeCaptionSession _session;
        private readonly Channel<AudioFrameEvent> _queue = Channel.CreateBounded<AudioFrameEvent>(
            new BoundedChannelOptions(PendingBufferLimit) { FullMode = BoundedChannelFullMode.DropOldest, SingleReader = true });
        private readonly Task _pump;

        public ChannelPump(RealtimeCaptionSession session)
        {
            _session = session;
            _pump = Task.Run(PumpAsync);
        }

        public void Enqueue(AudioFrameEvent frame) => _queue.Writer.TryWrite(frame);

        private async Task PumpAsync()
        {
            await foreach (var frame in _queue.Reader.ReadAllAsync().ConfigureAwait(false))
            {
                await _session.IngestAsync(frame.Samples, frame.SampleRate).ConfigureAwait(false);
            }
        }

        public async ValueTask DisposeAsync()
        {
            _queue.Writer.TryComplete();
            try { await _pump.WaitAsync(TimeSpan.FromSeconds(5)).ConfigureAwait(false); }
            catch (TimeoutException) { }
            await _session.DisposeAsync().ConfigureAwait(false);
        }
    }
}
