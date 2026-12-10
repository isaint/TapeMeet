using System.Net.WebSockets;
using System.Text;

namespace AIMeetings.Captions;

/// <summary>
/// Transport seam so the session's logic can be driven in tests without a socket.
/// <see cref="WebSocketRealtimeTransport"/> satisfies this in production.
/// </summary>
public interface IRealtimeTransport : IDisposable
{
    Task SendAsync(ReadOnlyMemory<byte> frame, CancellationToken cancellationToken);

    /// <summary>Next message from the service as text, or null once the socket closes.</summary>
    Task<string?> ReceiveAsync(CancellationToken cancellationToken);

    void Close();
}

/// <summary>One caption line, either still being revised or settled.</summary>
/// <param name="Channel">
/// CaptionChannel v1 token for which side of the meeting produced it (<c>mic</c> or
/// <c>app</c>). This is never a localized display label.
/// </param>
/// <param name="SpeakerId">
/// The service's diarization label on a settled phrase, or null when it could not
/// attribute the utterance. Always null on a partial.
/// </param>
public sealed record CaptionEvent(string Channel, string Text, bool IsFinal, string? SpeakerId, DateTimeOffset At);

/// <summary>
/// Live captions produced by Azure Speech's realtime endpoint.
///
/// Holds no model and needs no download, so it works the moment the transcription engine has
/// Azure credentials — including while the post-recording pipeline is still running.
/// </summary>
public sealed class RealtimeCaptionSession : IAsyncDisposable
{
    private readonly IRealtimeTransport _transport;
    private readonly string _channel;
    private readonly Action<CaptionEvent> _onCaption;
    private readonly Action<string, Exception?>? _onProblem;

    /// <summary>
    /// Serializes sends. A WebSocket permits one outstanding send at a time, and audio
    /// frames arrive from the capture callback while the drain loop may be re-arming a
    /// turn — two writers on the same socket without this.
    /// </summary>
    private readonly SemaphoreSlim _sendGate = new(1, 1);

    /// <summary>
    /// Scopes the service's voice clustering to this socket. Generated per session so one
    /// meeting's speakers never merge with another's.
    ///
    /// Deliberately fixed while <see cref="_requestId"/> moves: the service accumulates
    /// acoustic context under this id across turns, so minting a fresh one per turn would
    /// throw that away and renumber speakers after every pause.
    /// </summary>
    private readonly string _audioSessionId;

    /// <summary>
    /// Rolled on every <c>turn.end</c>. The service scopes a turn to one request id and
    /// ignores audio that arrives under a retired one, so this has to move forward with
    /// the turns.
    /// </summary>
    private string _requestId;

    private Task? _receiveLoop;
    private bool _started;

    /// <summary>
    /// Set by <see cref="FlushAsync"/> before the end-of-stream frame goes out so the
    /// drain loop can tell the <em>last</em> <c>turn.end</c> (stop draining) from every
    /// earlier one (start a new turn). Without it flushing would await a loop that keeps
    /// re-arming itself and never returns.
    /// </summary>
    private bool _closing;

    private int _turnsRolled;

    public RealtimeCaptionSession(
        IRealtimeTransport transport,
        string channel,
        Action<CaptionEvent> onCaption,
        Action<string, Exception?>? onProblem = null,
        string? requestId = null,
        string? audioSessionId = null)
    {
        _transport = transport;
        _channel = CaptionChannels.RequireKnown(channel);
        _onCaption = onCaption;
        _onProblem = onProblem;
        _requestId = requestId ?? AzureSpeechUsp.RequestId();
        _audioSessionId = audioSessionId ?? AzureSpeechUsp.RequestId();
    }

    /// <summary>Turns re-armed since <see cref="PrepareAsync"/>. Exposed for diagnostics.</summary>
    public int TurnsRolled => _turnsRolled;

    /// <summary>
    /// Send the mandatory preamble and start draining responses. Throws so the caller can
    /// report the failure rather than leave a caption bar that silently never fills.
    /// </summary>
    public async Task PrepareAsync(CancellationToken cancellationToken = default)
    {
        if (_started) return;
        await SendPreambleAsync(cancellationToken).ConfigureAwait(false);
        _started = true;
        _receiveLoop = Task.Run(DrainAsync, CancellationToken.None);
    }

    /// <summary>
    /// Stream 16 kHz mono samples. Buffers of any other shape are dropped rather than
    /// garbled: the service would transcribe them at the wrong speed.
    /// </summary>
    public async Task IngestAsync(ReadOnlyMemory<float> samples, int sampleRate, CancellationToken cancellationToken = default)
    {
        if (!_started || sampleRate != AzureSpeechUsp.SampleRate || samples.Length == 0) return;
        var frame = AzureSpeechUsp.AudioFrame(_requestId, AzureSpeechUsp.Pcm16(samples.Span));
        try
        {
            await SendAsync(frame, cancellationToken).ConfigureAwait(false);
        }
        catch (Exception ex) when (ex is WebSocketException or OperationCanceledException or ObjectDisposedException or InvalidOperationException or IOException)
        {
            _onProblem?.Invoke($"{_channel}: audio send failed", ex);
        }
    }

    /// <summary>
    /// Finalize the current utterance, wait for the service's last phrase, and close.
    /// </summary>
    public async Task FlushAsync(CancellationToken cancellationToken = default)
    {
        if (!_started) return;
        // Set before the marker goes out: once the drain loop sees turn.end it has to know
        // this one ends the session rather than opening the next turn.
        _closing = true;
        try
        {
            // An empty audio frame is the documented end-of-stream marker; the service
            // answers with the final speech.phrase before closing.
            await SendAsync(AzureSpeechUsp.AudioFrame(_requestId, ReadOnlySpan<byte>.Empty), cancellationToken).ConfigureAwait(false);
        }
        catch (Exception ex) when (ex is WebSocketException or OperationCanceledException or ObjectDisposedException or InvalidOperationException or IOException)
        {
            _onProblem?.Invoke($"{_channel}: end-of-stream marker failed", ex);
        }
        if (_receiveLoop is not null)
        {
            try { await _receiveLoop.WaitAsync(TimeSpan.FromSeconds(5), cancellationToken).ConfigureAwait(false); }
            catch (TimeoutException) { _onProblem?.Invoke($"{_channel}: service did not close the turn", null); }
            catch (OperationCanceledException) { }
        }
        _receiveLoop = null;
        _started = false;
        _closing = false;
        _transport.Close();
    }

    /// <summary>
    /// Send the two frames that open a turn: <c>speech.config</c>, then the
    /// <c>speech.context</c> that switches diarization on. Used for the first turn and
    /// re-used verbatim for every turn re-armed after <c>turn.end</c>.
    /// </summary>
    private async Task SendPreambleAsync(CancellationToken cancellationToken)
    {
        await SendAsync(AzureSpeechUsp.SpeechConfigFrame(_requestId), cancellationToken).ConfigureAwait(false);
        await SendAsync(AzureSpeechUsp.SpeechContextFrame(_requestId, _audioSessionId), cancellationToken).ConfigureAwait(false);
    }

    /// <summary>
    /// Re-arm after <c>turn.end</c>. Mints a fresh request id (the service ignores audio
    /// sent under a closed turn) and replays the preamble on the <em>same</em> socket:
    /// <c>turn.end</c> leaves it open, so reconnecting would only cost the seconds of
    /// speech spent on a new handshake and token fetch.
    /// </summary>
    private async Task RollTurnAsync()
    {
        _requestId = AzureSpeechUsp.RequestId();
        await SendPreambleAsync(CancellationToken.None).ConfigureAwait(false);
        _turnsRolled++;
    }

    /// <summary>Read until the socket closes, turning each recognized message into a caption.</summary>
    private async Task DrainAsync()
    {
        while (true)
        {
            string? text;
            try
            {
                text = await _transport.ReceiveAsync(CancellationToken.None).ConfigureAwait(false);
            }
            catch (Exception ex) when (ex is WebSocketException or OperationCanceledException or ObjectDisposedException or InvalidOperationException or IOException)
            {
                _onProblem?.Invoke($"{_channel}: receive failed", ex);
                return;
            }
            if (text is null) return;
            switch (AzureSpeechUsp.Parse(text))
            {
                case SpeechMessage.Hypothesis partial:
                    _onCaption(new CaptionEvent(_channel, partial.Text, IsFinal: false, SpeakerId: null, DateTimeOffset.Now));
                    break;

                case SpeechMessage.Phrase phrase:
                    _onCaption(new CaptionEvent(_channel, phrase.Text, IsFinal: true, phrase.SpeakerId, DateTimeOffset.Now));
                    break;

                case SpeechMessage.TurnEnd:
                    // turn.end closes an *utterance*, not the session. Returning here would
                    // kill the only receive loop the first time the speaker paused, and
                    // nothing re-creates it: captions would die silently seconds into a
                    // recording with no error and no disconnect.
                    if (_closing) return;
                    try
                    {
                        await RollTurnAsync().ConfigureAwait(false);
                    }
                    catch (Exception ex) when (ex is WebSocketException or OperationCanceledException or ObjectDisposedException or InvalidOperationException or IOException)
                    {
                        // The socket is the only thing that can fail here, and without it
                        // there is no next turn to read.
                        _onProblem?.Invoke($"{_channel}: could not re-arm after turn.end", ex);
                        return;
                    }
                    break;
            }
        }
    }

    private async Task SendAsync(byte[] frame, CancellationToken cancellationToken)
    {
        await _sendGate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try { await _transport.SendAsync(frame, cancellationToken).ConfigureAwait(false); }
        finally { _sendGate.Release(); }
    }

    public async ValueTask DisposeAsync()
    {
        if (_started)
        {
            try { await FlushAsync().ConfigureAwait(false); }
            catch (Exception ex) when (ex is WebSocketException or ObjectDisposedException or InvalidOperationException or IOException)
            {
                _onProblem?.Invoke($"{_channel}: flush on dispose failed", ex);
            }
        }
        _transport.Dispose();
        _sendGate.Dispose();
    }
}

/// <summary>
/// Production transport. Kept deliberately thin — everything it does beyond forwarding
/// bytes lives in <see cref="AzureSpeechUsp"/>, which is unit tested.
/// </summary>
public sealed class WebSocketRealtimeTransport : IRealtimeTransport
{
    private readonly ClientWebSocket _socket = new();
    private readonly byte[] _buffer = new byte[16 * 1024];

    /// <summary>
    /// The realtime STT host for a region slug.
    ///
    /// Exposed so failure messages can name the host that was actually dialled. A wrong
    /// region produces a hostname that does not resolve, and the socket exception for that
    /// names nothing — so it cannot distinguish a bad region from an outage or a dropped
    /// network. Naming the host is what turns a user screenshot into a diagnosis.
    /// </summary>
    public static string Host(string region) => $"{region}.stt.speech.microsoft.com";

    public static Uri Endpoint(string region, string locale) => new UriBuilder
    {
        Scheme = "wss",
        Host = Host(region),
        Path = "/speech/universal/v2",
        Query = "language=" + Uri.EscapeDataString(locale)
    }.Uri;

    /// <param name="token">Short-lived Speech token minted by the transcription engine.</param>
    /// <param name="region">Azure region slug, e.g. <c>westus2</c>.</param>
    /// <param name="locale">BCP-47 language for recognition, e.g. <c>zh-CN</c>.</param>
    public async Task ConnectAsync(string token, string region, string locale, string connectionId, CancellationToken cancellationToken = default)
    {
        _socket.Options.SetRequestHeader("Authorization", "Bearer " + token);
        _socket.Options.SetRequestHeader("X-ConnectionId", connectionId);
        await _socket.ConnectAsync(Endpoint(region, locale), cancellationToken).ConfigureAwait(false);
    }

    public Task SendAsync(ReadOnlyMemory<byte> frame, CancellationToken cancellationToken) =>
        _socket.SendAsync(frame, WebSocketMessageType.Binary, endOfMessage: true, cancellationToken).AsTask();

    public async Task<string?> ReceiveAsync(CancellationToken cancellationToken)
    {
        var message = new MemoryStream();
        while (true)
        {
            var result = await _socket.ReceiveAsync(_buffer, cancellationToken).ConfigureAwait(false);
            if (result.MessageType == WebSocketMessageType.Close) return null;
            message.Write(_buffer, 0, result.Count);
            if (result.EndOfMessage) break;
        }
        return Encoding.UTF8.GetString(message.ToArray());
    }

    public void Close()
    {
        try { _socket.Abort(); }
        catch (ObjectDisposedException) { }
    }

    public void Dispose() => _socket.Dispose();
}
