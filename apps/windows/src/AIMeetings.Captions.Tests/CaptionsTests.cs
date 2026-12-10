using System.Text;
using System.Threading.Channels;
using AIMeetings.Captions;

namespace AIMeetings.Captions.Tests;

public sealed class AzureSpeechUspTests
{
    [Fact] public void Request_id_has_no_dashes() => Assert.DoesNotContain('-', AzureSpeechUsp.RequestId(Guid.NewGuid()));
    [Fact] public void Request_id_is_lowercase() { var id = AzureSpeechUsp.RequestId(Guid.NewGuid()); Assert.Equal(id.ToLowerInvariant(), id); }
    [Fact] public void Request_id_is_32_characters() => Assert.Equal(32, AzureSpeechUsp.RequestId(Guid.NewGuid()).Length);

    [Fact]
    public void Text_frame_prefixes_big_endian_header_length()
    {
        var frame = AzureSpeechUsp.TextFrame([new("Path", "a")], "{}");
        Assert.Equal(0, frame[0]);
        Assert.Equal("Path:a\r\n".Length, frame[1]);
    }

    [Fact]
    public void Text_frame_keeps_header_order()
    {
        var frame = AzureSpeechUsp.TextFrame([new("Path", "a"), new("X-RequestId", "b")], "");
        Assert.StartsWith("Path:a\r\nX-RequestId:b\r\n", Encoding.UTF8.GetString(frame, 2, frame.Length - 2), StringComparison.Ordinal);
    }

    [Fact]
    public void Text_frame_appends_body_after_headers()
    {
        var frame = AzureSpeechUsp.TextFrame([new("Path", "a")], "{\"k\":1}");
        Assert.EndsWith("{\"k\":1}", Encoding.UTF8.GetString(frame), StringComparison.Ordinal);
    }

    [Fact]
    public void Header_length_counts_utf8_bytes_not_characters()
    {
        var frame = AzureSpeechUsp.TextFrame([new("Path", "版")], "");
        var declared = (frame[0] << 8) | frame[1];
        Assert.Equal(frame.Length - 2, declared);
    }

    [Fact] public void Speech_config_declares_the_app() => Assert.Contains("AIMeetings", Encoding.UTF8.GetString(AzureSpeechUsp.SpeechConfigFrame("r")), StringComparison.Ordinal);
    [Fact] public void Speech_config_carries_request_id() => Assert.Contains("X-RequestId:r", Encoding.UTF8.GetString(AzureSpeechUsp.SpeechConfigFrame("r")), StringComparison.Ordinal);

    // The service closes the socket with 1007 when diarization is on and audioSessionId is
    // missing, and reports one speaker for everyone when phraseOutput.format is not
    // Detailed. Both fail in ways that look like working captions, so both are asserted.
    [Fact] public void Speech_context_requests_diarization() => Assert.Contains("speakerDiarization", Encoding.UTF8.GetString(AzureSpeechUsp.SpeechContextFrame("r", "s")), StringComparison.Ordinal);
    [Fact] public void Speech_context_carries_audio_session_id() => Assert.Contains("\"audioSessionId\":\"s\"", Encoding.UTF8.GetString(AzureSpeechUsp.SpeechContextFrame("r", "s")), StringComparison.Ordinal);
    [Fact] public void Speech_context_requests_detailed_output() => Assert.Contains("\"format\":\"Detailed\"", Encoding.UTF8.GetString(AzureSpeechUsp.SpeechContextFrame("r", "s")), StringComparison.Ordinal);

    [Fact] public void Audio_frame_declares_the_audio_path() => Assert.Contains("Path:audio", Encoding.UTF8.GetString(AzureSpeechUsp.AudioFrame("r", [1, 2])), StringComparison.Ordinal);
    [Fact] public void Audio_frame_appends_payload() { var frame = AzureSpeechUsp.AudioFrame("r", [7, 9]); Assert.Equal([7, 9], frame[^2..]); }
    [Fact] public void Empty_audio_frame_is_headers_only() { var frame = AzureSpeechUsp.AudioFrame("r", ReadOnlySpan<byte>.Empty); Assert.Equal(frame.Length - 2, (frame[0] << 8) | frame[1]); }

    [Fact] public void Pcm16_is_little_endian() { var bytes = AzureSpeechUsp.Pcm16([1f]); Assert.Equal([0xFF, 0x7F], bytes); }
    [Fact] public void Pcm16_emits_two_bytes_per_sample() => Assert.Equal(6, AzureSpeechUsp.Pcm16([0f, 0f, 0f]).Length);
    [Fact] public void Pcm16_clamps_above_one() => Assert.Equal(AzureSpeechUsp.Pcm16([1f]), AzureSpeechUsp.Pcm16([9f]));
    [Fact] public void Pcm16_clamps_below_minus_one() => Assert.Equal(AzureSpeechUsp.Pcm16([-1f]), AzureSpeechUsp.Pcm16([-9f]));

    [Fact] public void Hypothesis_parses_as_partial() => Assert.Equal(new SpeechMessage.Hypothesis("你好"), AzureSpeechUsp.Parse(Frame("speech.hypothesis", "{\"Text\":\"你好\"}")));
    [Fact] public void Phrase_parses_display_text() => Assert.Equal("Hello there", ((SpeechMessage.Phrase)AzureSpeechUsp.Parse(Frame("speech.phrase", "{\"DisplayText\":\"Hello there\"}"))!).Text);
    [Fact] public void Phrase_carries_speaker() => Assert.Equal("Guest-2", ((SpeechMessage.Phrase)AzureSpeechUsp.Parse(Frame("speech.phrase", "{\"DisplayText\":\"hi\",\"SpeakerId\":\"Guest-2\"}"))!).SpeakerId);

    // "Unknown" is the service saying it could not attribute the utterance. Surfacing it
    // as a speaker name would put the literal word on screen as if it were a person.
    [Fact] public void Unknown_speaker_becomes_no_speaker() => Assert.Null(((SpeechMessage.Phrase)AzureSpeechUsp.Parse(Frame("speech.phrase", "{\"DisplayText\":\"hi\",\"SpeakerId\":\"Unknown\"}"))!).SpeakerId);
    [Fact] public void Missing_speaker_becomes_no_speaker() => Assert.Null(((SpeechMessage.Phrase)AzureSpeechUsp.Parse(Frame("speech.phrase", "{\"DisplayText\":\"hi\"}"))!).SpeakerId);

    // A no-match phrase carries an empty DisplayText; finalizing on it would clear the
    // caption bar with a blank line.
    [Fact] public void Empty_display_text_is_not_a_phrase() => Assert.IsType<SpeechMessage.Other>(AzureSpeechUsp.Parse(Frame("speech.phrase", "{\"DisplayText\":\"\"}")));

    [Fact] public void Turn_end_parses() => Assert.IsType<SpeechMessage.TurnEnd>(AzureSpeechUsp.Parse(Frame("turn.end", "{}")));
    [Fact] public void Unhandled_path_is_kept_for_logging() => Assert.Equal("turn.start", ((SpeechMessage.Other)AzureSpeechUsp.Parse(Frame("turn.start", "{}"))!).Path);
    [Fact] public void Path_header_is_case_insensitive() => Assert.IsType<SpeechMessage.TurnEnd>(AzureSpeechUsp.Parse("path:turn.end\r\n\r\n{}"));
    [Fact] public void Frame_without_separator_is_rejected() => Assert.Null(AzureSpeechUsp.Parse("Path:turn.end"));
    [Fact] public void Frame_without_path_is_rejected() => Assert.Null(AzureSpeechUsp.Parse("X-RequestId:r\r\n\r\n{}"));
    [Fact] public void Malformed_body_does_not_throw() => Assert.Null(AzureSpeechUsp.Parse(Frame("speech.hypothesis", "not json")));

    [Fact] public void Diagnostic_reports_the_wire_speaker() => Assert.Equal("Unknown", AzureSpeechUsp.SpeakerIdDiagnostic(Frame("speech.phrase", "{\"SpeakerId\":\"Unknown\"}")));
    [Fact] public void Diagnostic_distinguishes_missing_speaker() => Assert.Equal("<none>", AzureSpeechUsp.SpeakerIdDiagnostic(Frame("speech.phrase", "{}")));
    [Fact] public void Diagnostic_distinguishes_empty_speaker() => Assert.Equal("<empty>", AzureSpeechUsp.SpeakerIdDiagnostic(Frame("speech.phrase", "{\"SpeakerId\":\"\"}")));
    [Fact] public void Diagnostic_distinguishes_unparsed_frame() => Assert.Equal("<unparsed>", AzureSpeechUsp.SpeakerIdDiagnostic("garbage"));

    internal static string Frame(string path, string body) => $"Path:{path}\r\nX-RequestId:r\r\n\r\n{body}";
}

public sealed class WebSocketRealtimeTransportTests
{
    [Fact] public void Host_follows_the_region_slug() => Assert.Equal("westus2.stt.speech.microsoft.com", WebSocketRealtimeTransport.Host("westus2"));
    [Fact] public void Endpoint_uses_the_universal_v2_path() => Assert.Equal("/speech/universal/v2", WebSocketRealtimeTransport.Endpoint("westus2", "zh-CN").AbsolutePath);
    [Fact] public void Endpoint_is_secure() => Assert.Equal("wss", WebSocketRealtimeTransport.Endpoint("westus2", "zh-CN").Scheme);
    [Fact] public void Endpoint_carries_the_locale() => Assert.Equal("?language=zh-CN", WebSocketRealtimeTransport.Endpoint("westus2", "zh-CN").Query);
}

public sealed class CaptionChannelContractTests
{
    [Fact]
    public void Channel_ids_are_contract_tokens_not_display_labels()
    {
        Assert.Equal("mic", CaptionChannels.Microphone);
        Assert.Equal("app", CaptionChannels.MeetingAudio);
        Assert.True(CaptionChannels.IsKnown(CaptionChannels.Microphone));
        Assert.True(CaptionChannels.IsKnown(CaptionChannels.MeetingAudio));
    }

    [Theory]
    [InlineData("Me")]
    [InlineData("Meeting")]
    [InlineData("我")]
    [InlineData("对方")]
    public void Display_labels_are_not_channel_ids(string label)
    {
        Assert.False(CaptionChannels.IsKnown(label));
        Assert.Throws<ArgumentException>(() => CaptionChannels.RequireKnown(label));
    }
}

public sealed class RealtimeCaptionSessionTests
{
    [Fact]
    public async Task Prepare_sends_config_before_context()
    {
        await using var f = await Fixture.Prepared();
        Assert.Equal(["speech.config", "speech.context"], f.Transport.SentPaths);
    }

    [Fact]
    public async Task Ingest_before_prepare_is_dropped()
    {
        await using var f = Fixture.Create();
        await f.Session.IngestAsync(new float[160], 16_000);
        Assert.Empty(f.Transport.Sent);
    }

    [Fact]
    public async Task Ingest_sends_audio()
    {
        await using var f = await Fixture.Prepared();
        await f.Session.IngestAsync(new float[160], 16_000);
        Assert.Equal("audio", f.Transport.SentPaths[^1]);
    }

    // The capture path normalizes both channels to 16 kHz mono. Anything else would be
    // transcribed at the wrong speed, which reads as a working but nonsensical caption.
    [Fact]
    public async Task Ingest_drops_wrong_sample_rate()
    {
        await using var f = await Fixture.Prepared();
        await f.Session.IngestAsync(new float[160], 48_000);
        Assert.DoesNotContain("audio", f.Transport.SentPaths);
    }

    [Fact]
    public async Task Ingest_drops_empty_buffer()
    {
        await using var f = await Fixture.Prepared();
        await f.Session.IngestAsync(ReadOnlyMemory<float>.Empty, 16_000);
        Assert.DoesNotContain("audio", f.Transport.SentPaths);
    }

    [Fact]
    public async Task Hypothesis_becomes_a_partial_caption()
    {
        await using var f = await Fixture.Prepared();
        f.Transport.Deliver(AzureSpeechUspTests.Frame("speech.hypothesis", "{\"Text\":\"partial\"}"));
        var caption = await f.NextCaption();
        Assert.False(caption.IsFinal);
        Assert.Equal("partial", caption.Text);
    }

    [Fact]
    public async Task Phrase_becomes_a_final_caption()
    {
        await using var f = await Fixture.Prepared();
        f.Transport.Deliver(AzureSpeechUspTests.Frame("speech.phrase", "{\"DisplayText\":\"settled\",\"SpeakerId\":\"Guest-1\"}"));
        var caption = await f.NextCaption();
        Assert.True(caption.IsFinal);
        Assert.Equal("Guest-1", caption.SpeakerId);
    }

    [Fact]
    public async Task Caption_carries_the_channel_token()
    {
        await using var f = await Fixture.Prepared();
        f.Transport.Deliver(AzureSpeechUspTests.Frame("speech.hypothesis", "{\"Text\":\"x\"}"));
        Assert.Equal(CaptionChannels.Microphone, (await f.NextCaption()).Channel);
    }

    // turn.end closes an utterance, not the session. Treating it as the end killed the
    // only receive loop the first time the speaker paused, and captions died silently
    // seconds into a recording with no error and no disconnect.
    [Fact]
    public async Task Turn_end_re_arms_instead_of_ending_the_session()
    {
        await using var f = await Fixture.Prepared();
        f.Transport.Deliver(AzureSpeechUspTests.Frame("turn.end", "{}"));
        await Eventually(() => f.Session.TurnsRolled == 1);
        Assert.Equal(["speech.config", "speech.context", "speech.config", "speech.context"], f.Transport.SentPaths);
    }

    [Fact]
    public async Task Captions_still_arrive_after_a_turn_rolls()
    {
        await using var f = await Fixture.Prepared();
        f.Transport.Deliver(AzureSpeechUspTests.Frame("turn.end", "{}"));
        await Eventually(() => f.Session.TurnsRolled == 1);
        f.Transport.Deliver(AzureSpeechUspTests.Frame("speech.hypothesis", "{\"Text\":\"after\"}"));
        Assert.Equal("after", (await f.NextCaption()).Text);
    }

    // The service ignores audio sent under a retired request id, so a rolled turn has to
    // move the id forward or every later frame is silently discarded.
    [Fact]
    public async Task Rolled_turn_uses_a_fresh_request_id()
    {
        await using var f = await Fixture.Prepared();
        var first = f.Transport.SentRequestIds[0];
        f.Transport.Deliver(AzureSpeechUspTests.Frame("turn.end", "{}"));
        await Eventually(() => f.Session.TurnsRolled == 1);
        Assert.NotEqual(first, f.Transport.SentRequestIds[^1]);
    }

    [Fact]
    public async Task Flush_sends_the_end_of_stream_marker()
    {
        var f = await Fixture.Prepared();
        var flush = f.Session.FlushAsync();
        f.Transport.Deliver(AzureSpeechUspTests.Frame("turn.end", "{}"));
        await flush;
        Assert.Equal("audio", f.Transport.SentPaths[^1]);
        await f.DisposeAsync();
    }

    [Fact]
    public async Task Flush_stops_draining_on_the_last_turn_end()
    {
        var f = await Fixture.Prepared();
        var flush = f.Session.FlushAsync();
        f.Transport.Deliver(AzureSpeechUspTests.Frame("turn.end", "{}"));
        await flush;
        Assert.Equal(0, f.Session.TurnsRolled);
        await f.DisposeAsync();
    }

    [Fact]
    public async Task Flush_closes_the_transport()
    {
        var f = await Fixture.Prepared();
        var flush = f.Session.FlushAsync();
        f.Transport.Deliver(AzureSpeechUspTests.Frame("turn.end", "{}"));
        await flush;
        Assert.True(f.Transport.Closed);
        await f.DisposeAsync();
    }

    [Fact]
    public async Task Flush_before_prepare_is_a_no_op()
    {
        await using var f = Fixture.Create();
        await f.Session.FlushAsync();
        Assert.False(f.Transport.Closed);
    }

    [Fact]
    public async Task Socket_close_ends_the_drain_loop()
    {
        await using var f = await Fixture.Prepared();
        f.Transport.EndOfStream();
        await Task.Delay(50);
        f.Transport.Deliver(AzureSpeechUspTests.Frame("speech.hypothesis", "{\"Text\":\"late\"}"));
        await Task.Delay(50);
        Assert.False(f.Captions.Reader.TryRead(out _));
    }

    [Fact]
    public async Task Send_failure_is_reported_not_thrown()
    {
        await using var f = await Fixture.Prepared();
        f.Transport.FailSends = true;
        await f.Session.IngestAsync(new float[160], 16_000);
        Assert.Contains(f.Problems, p => p.Contains("audio send failed", StringComparison.Ordinal));
    }

    [Fact]
    public async Task Receive_failure_is_reported()
    {
        await using var f = await Fixture.Prepared();
        f.Transport.FailReceive();
        await Eventually(() => f.Problems.Any(p => p.Contains("receive failed", StringComparison.Ordinal)));
        Assert.Contains(f.Problems, p => p.Contains("receive failed", StringComparison.Ordinal));
    }

    private static async Task Eventually(Func<bool> condition, int milliseconds = 2000)
    {
        var deadline = DateTime.UtcNow.AddMilliseconds(milliseconds);
        while (DateTime.UtcNow < deadline)
        {
            if (condition()) return;
            await Task.Delay(10);
        }
        Assert.True(condition());
    }

    private sealed class Fixture : IAsyncDisposable
    {
        public FakeTransport Transport { get; } = new();
        public RealtimeCaptionSession Session { get; }
        public Channel<CaptionEvent> Captions { get; } = Channel.CreateUnbounded<CaptionEvent>();
        public List<string> Problems { get; } = [];

        private Fixture()
        {
            Session = new RealtimeCaptionSession(
                Transport,
                CaptionChannels.Microphone,
                caption => Captions.Writer.TryWrite(caption),
                (message, _) => { lock (Problems) Problems.Add(message); });
        }

        public static Fixture Create() => new();

        public static async Task<Fixture> Prepared()
        {
            var fixture = new Fixture();
            await fixture.Session.PrepareAsync();
            return fixture;
        }

        public async Task<CaptionEvent> NextCaption()
        {
            using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(2));
            return await Captions.Reader.ReadAsync(cts.Token);
        }

        public async ValueTask DisposeAsync()
        {
            Transport.EndOfStream();
            await Session.DisposeAsync();
        }
    }

    private sealed class FakeTransport : IRealtimeTransport
    {
        private readonly Channel<string?> _incoming = Channel.CreateUnbounded<string?>();
        private readonly List<byte[]> _sent = [];
        private volatile bool _failReceive;

        public bool FailSends { get; set; }
        public bool Closed { get; private set; }

        public IReadOnlyList<byte[]> Sent { get { lock (_sent) return [.. _sent]; } }

        public IReadOnlyList<string> SentPaths => [.. Sent.Select(frame => Header(frame, "Path"))];
        public IReadOnlyList<string> SentRequestIds => [.. Sent.Select(frame => Header(frame, "X-RequestId"))];

        public void Deliver(string message) => _incoming.Writer.TryWrite(message);
        public void EndOfStream() => _incoming.Writer.TryWrite(null);
        public void FailReceive() { _failReceive = true; _incoming.Writer.TryWrite(""); }

        public Task SendAsync(ReadOnlyMemory<byte> frame, CancellationToken cancellationToken)
        {
            if (FailSends) throw new IOException("send failed");
            lock (_sent) _sent.Add(frame.ToArray());
            return Task.CompletedTask;
        }

        public async Task<string?> ReceiveAsync(CancellationToken cancellationToken)
        {
            var message = await _incoming.Reader.ReadAsync(cancellationToken);
            if (_failReceive) throw new IOException("receive failed");
            return message;
        }

        public void Close() => Closed = true;
        public void Dispose() { }

        private static string Header(byte[] frame, string name)
        {
            var length = (frame[0] << 8) | frame[1];
            var headers = Encoding.UTF8.GetString(frame, 2, length);
            foreach (var line in headers.Split("\r\n", StringSplitOptions.RemoveEmptyEntries))
            {
                var colon = line.IndexOf(':', StringComparison.Ordinal);
                if (colon > 0 && line[..colon].Equals(name, StringComparison.OrdinalIgnoreCase)) return line[(colon + 1)..];
            }
            return "";
        }
    }
}
