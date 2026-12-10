using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading.Channels;
using AIMeetings.App;
using AIMeetings.Audio;
using AIMeetings.Captions;
using AIMeetings.Detection;
using static AIMeetings.App.Tests.TestHelpers;

namespace AIMeetings.App.Tests;

public sealed class CaptionSettingsTests
{
    [Fact] public void Captions_are_off_by_default() { using var d = TestDir.Create(); Assert.False(AppSettings.Defaults(new AppPaths(d.Path)).LiveCaptions); }
    [Fact] public void Save_load_round_trips_captions() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Defaults(p); s.LiveCaptions = true; s.Save(p); Assert.True(AppSettings.Load(p).LiveCaptions); }
    [Fact] public void Save_load_round_trips_locale() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Defaults(p); s.CaptionLocale = "zh-CN"; s.Save(p); Assert.Equal("zh-CN", AppSettings.Load(p).CaptionLocale); }
    [Fact] public void Blank_locale_becomes_null() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Defaults(p); s.CaptionLocale = "  "; s.Save(p); Assert.Null(AppSettings.Load(p).CaptionLocale); }
    [Fact] public void History_lines_clamp_low() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Defaults(p); s.CaptionHistoryLines = 0; s.Save(p); Assert.Equal(1, AppSettings.Load(p).CaptionHistoryLines); }
    [Fact] public void History_lines_clamp_high() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Defaults(p); s.CaptionHistoryLines = 99; s.Save(p); Assert.Equal(8, AppSettings.Load(p).CaptionHistoryLines); }
    [Fact] public void Opacity_clamps_low() { using var d = TestDir.Create(); var p = new AppPaths(d.Path); var s = AppSettings.Defaults(p); s.CaptionOpacityPercent = 1; s.Save(p); Assert.Equal(30, AppSettings.Load(p).CaptionOpacityPercent); }

    // Captions with neither channel on would open no sockets and show an empty bar, which
    // reads as a broken feature rather than a disabled one.
    [Fact]
    public void Captions_without_a_channel_restore_both()
    {
        using var d = TestDir.Create();
        var p = new AppPaths(d.Path);
        var s = AppSettings.Defaults(p);
        s.LiveCaptions = true;
        s.CaptionMicrophoneChannel = false;
        s.CaptionMeetingAudioChannel = false;
        s.Save(p);
        var loaded = AppSettings.Load(p);
        Assert.True(loaded.CaptionMicrophoneChannel && loaded.CaptionMeetingAudioChannel);
    }

    [Fact]
    public void Disabled_captions_keep_a_single_channel_choice()
    {
        using var d = TestDir.Create();
        var p = new AppPaths(d.Path);
        var s = AppSettings.Defaults(p);
        s.CaptionMeetingAudioChannel = false;
        s.Save(p);
        Assert.False(AppSettings.Load(p).CaptionMeetingAudioChannel);
    }
}

public sealed class CaptionBoardTests
{
    [Fact] public void Empty_board_has_no_lines() => Assert.Empty(new CaptionBoard(3).Lines);

    [Fact]
    public void Final_caption_becomes_a_line()
    {
        var board = new CaptionBoard(3);
        board.Apply(Caption("hello", final: true));
        Assert.Equal(["我: hello"], board.Lines);
    }

    [Fact]
    public void Anonymous_speaker_gets_a_neutral_person_label()
    {
        var board = new CaptionBoard(3);
        board.Apply(Caption("hello", final: true, speaker: "Guest-2"));
        Assert.Equal(["说话人1: hello"], board.Lines);
    }

    // The service revises the same utterance, so stacking partials would show the sentence
    // twice, half-written.
    [Fact]
    public void Partial_replaces_the_previous_partial()
    {
        var board = new CaptionBoard(3);
        board.Apply(Caption("he", final: false));
        board.Apply(Caption("hello", final: false));
        Assert.Equal(["我: hello"], board.Lines);
    }

    [Fact]
    public void Final_clears_its_channel_partial()
    {
        var board = new CaptionBoard(3);
        board.Apply(Caption("hel", final: false));
        board.Apply(Caption("hello", final: true));
        Assert.Equal(["我: hello"], board.Lines);
    }

    [Fact]
    public void Partials_from_two_channels_coexist()
    {
        var board = new CaptionBoard(3);
        board.Apply(Caption("mine", final: false));
        board.Apply(Caption("theirs", final: false, channel: CaptionChannels.MeetingAudio));
        Assert.Equal(2, board.Lines.Count);
    }

    [Fact]
    public void History_is_bounded()
    {
        var board = new CaptionBoard(2);
        foreach (var word in new[] { "one", "two", "three" }) board.Apply(Caption(word, final: true));
        Assert.Equal(["我: two", "我: three"], board.Lines);
    }

    [Fact]
    public void Partials_follow_settled_lines()
    {
        var board = new CaptionBoard(3);
        board.Apply(Caption("settled", final: true));
        board.Apply(Caption("live", final: false));
        Assert.Equal("我: live", board.Lines[^1]);
    }

    // A no-match phrase arrives as empty text; finalizing on it would push a blank line
    // through the history and evict a real one.
    [Fact]
    public void Empty_final_is_ignored()
    {
        var board = new CaptionBoard(3);
        board.Apply(Caption("kept", final: true));
        board.Apply(Caption("   ", final: true));
        Assert.Equal(["我: kept"], board.Lines);
    }

    [Fact]
    public void Empty_partial_clears_the_partial()
    {
        var board = new CaptionBoard(3);
        board.Apply(Caption("live", final: false));
        board.Apply(Caption("", final: false));
        Assert.Empty(board.Lines);
    }

    [Fact]
    public void Clear_empties_everything()
    {
        var board = new CaptionBoard(3);
        board.Apply(Caption("settled", final: true));
        board.Apply(Caption("live", final: false));
        board.Clear();
        Assert.Empty(board.Lines);
    }

    // The following pin the identity guarantees from issue #8 (repeating the same short
    // utterance must not collide) on the Windows side, and check the issue #6-adjacent
    // "two sources share a label" shape too. `CaptionBoard.Lines` is a plain
    // `List<string>` rendered into a single WinForms `Label.Text` (see
    // `CaptionsOverlayForm.Show`), not an identity-keyed collection like SwiftUI's
    // `ForEach` — so, unlike the macOS overlay, duplicate content here was never able to
    // collide two rows into one. These tests exist to keep that guarantee explicit and
    // regression-proof rather than an accidental side effect of the current rendering
    // choice.

    [Fact]
    public void Repeated_identical_final_utterance_is_not_deduplicated()
    {
        // The exact repro from issue #8 translated to this platform: saying "测试。" twice
        // must produce two lines, not one collapsed line.
        var board = new CaptionBoard(3);
        board.Apply(Caption("测试。", final: true));
        board.Apply(Caption("测试。", final: true));
        Assert.Equal(["我: 测试。", "我: 测试。"], board.Lines);
    }

    [Fact]
    public void Same_anonymous_speaker_id_across_channels_gets_two_distinct_person_labels()
    {
        // Azure numbers speakers per socket. Treating the raw label as global would make
        // Guest-1 on the microphone and Guest-1 on app audio collapse into one person; using
        // the mic display word would produce the issue #14 shape, "Me N", for a remote voice
        // that came through speakers and was recaptured by the microphone.
        var board = new CaptionBoard(3);
        board.Apply(Caption("ok", final: true, speaker: "Guest-1", channel: CaptionChannels.Microphone));
        board.Apply(Caption("ok", final: true, speaker: "Guest-1", channel: CaptionChannels.MeetingAudio));
        Assert.Equal(["说话人1: ok", "说话人2: ok"], board.Lines);
        Assert.DoesNotContain(CaptionSpeakerDisplay.LocalUser, board.Lines[0], StringComparison.Ordinal);
    }

    [Fact]
    public void Anonymous_speaker_numbers_reset_between_recordings()
    {
        var board = new CaptionBoard(3);
        board.Apply(Caption("first", final: true, speaker: "Guest-7", channel: CaptionChannels.MeetingAudio));
        Assert.Equal(["说话人1: first"], board.Lines);

        board.Clear();
        board.Apply(Caption("next meeting", final: true, speaker: "Guest-7", channel: CaptionChannels.MeetingAudio));
        Assert.Equal(["说话人1: next meeting"], board.Lines);
    }

    [Fact]
    public void Partial_then_final_then_a_new_partial_with_the_same_text_does_not_duplicate_the_settled_line()
    {
        // Simulates a turn rollover / reconnect on the same channel: the socket finalizes
        // an utterance, then a fresh turn's partial revises with the very same text before
        // it, in turn, finalizes. The already-settled line must survive untouched and the
        // new partial must not be folded into it.
        var board = new CaptionBoard(3);
        board.Apply(Caption("hello", final: false));
        board.Apply(Caption("hello", final: true));
        Assert.Equal(["我: hello"], board.Lines);

        board.Apply(Caption("hello", final: false)); // next turn re-arms with an identical hypothesis
        Assert.Equal(["我: hello", "我: hello"], board.Lines);

        board.Apply(Caption("hello", final: true));
        Assert.Equal(["我: hello", "我: hello"], board.Lines);
    }

    [Fact]
    public void Contract_channel_tokens_render_as_local_display_labels()
    {
        var board = new CaptionBoard(3);
        board.Apply(Caption("local", final: false, channel: CaptionChannels.Microphone));
        board.Apply(Caption("remote", final: false, channel: CaptionChannels.MeetingAudio));
        Assert.Equal(["对方: remote", "我: local"], board.Lines);
    }

    private static CaptionEvent Caption(string text, bool final, string? speaker = null, string channel = CaptionChannels.Microphone) =>
        new(channel, text, final, speaker, DateTimeOffset.Now);
}

public sealed class CoordinatorFrameTests
{
    // The microphone track is archived at its native rate, so publishing 16 kHz frames
    // costs a resample per buffer. Nothing consumes it unless captions are on.
    [Fact]
    public async Task Frames_are_not_published_when_captions_are_off()
    {
        using var f = Fixture.Create();
        await f.Coordinator.StartManualAsync();
        Assert.False(f.Sessions[0].PublishesFrames);
    }

    [Fact]
    public async Task Frames_are_published_when_captions_are_on()
    {
        using var f = Fixture.Create();
        f.Settings.LiveCaptions = true;
        await f.Coordinator.StartManualAsync();
        Assert.True(f.Sessions[0].PublishesFrames);
    }

    [Fact]
    public async Task Published_frames_reach_subscribers()
    {
        using var f = Fixture.Create();
        f.Settings.LiveCaptions = true;
        AudioFrameEvent? seen = null;
        f.Coordinator.FrameCaptured += (_, frame) => seen = frame;
        await f.Coordinator.StartManualAsync();
        f.Sessions[0].RaiseFrame();
        Assert.NotNull(seen);
    }

    [Fact]
    public async Task Frames_stop_when_the_recording_stops()
    {
        using var f = Fixture.Create();
        f.Settings.LiveCaptions = true;
        var count = 0;
        f.Coordinator.FrameCaptured += (_, _) => count++;
        await f.Coordinator.StartManualAsync();
        var session = f.Sessions[0];
        f.Clock.Advance(20);
        await f.Coordinator.StopManualAsync();
        session.RaiseFrame();
        Assert.Equal(0, count);
    }
}

public sealed class QueueProviderApiTests
{
    private const string Providers = """
        {"providers":[
          {"name":"azure_speech","kind":"transcription","active":true,"endpoint":"https://speech.example","model":"","auth":"aad","aad":{"configured":true,"tokenCommand":["az"]}},
          {"name":"litellm_speech","kind":"transcription","active":false,"endpoint":"https://gw.example/v1","model":"whisper-1","auth":"keychain","key":{"configured":true,"present":false,"detail":null}}
        ]}
        """;

    [Fact]
    public async Task Providers_are_listed()
    {
        using var s = StubQueueServer.Start(("GET /v1/providers", (200, Providers)));
        using var c = Client(s.Port);
        Assert.Equal(2, (await c.ListProvidersAsync()).Count);
    }

    [Fact]
    public async Task Aad_provider_reports_its_token_command()
    {
        using var s = StubQueueServer.Start(("GET /v1/providers", (200, Providers)));
        using var c = Client(s.Port);
        var provider = (await c.ListProvidersAsync())[0];
        Assert.True(provider.AadConfigured);
        Assert.Equal(ProviderAuth.Aad, provider.Auth);
    }

    [Fact]
    public async Task Key_provider_reports_a_missing_key()
    {
        using var s = StubQueueServer.Start(("GET /v1/providers", (200, Providers)));
        using var c = Client(s.Port);
        var provider = (await c.ListProvidersAsync())[1];
        Assert.True(provider.UsesKey);
        Assert.Equal("No key stored", provider.CredentialSummary);
    }

    // "No key stored" and "no token command" are fixed in different places; collapsing them
    // into one message sends people to the wrong one.
    [Fact]
    public async Task Missing_aad_command_reads_differently_from_a_missing_key()
    {
        using var s = StubQueueServer.Start(("GET /v1/providers", (200, """
            {"providers":[{"name":"azure_speech","kind":"transcription","active":true,"endpoint":"","model":"","auth":"aad","aad":{"configured":false,"tokenCommand":[]}}]}
            """)));
        using var c = Client(s.Port);
        Assert.Equal("No Azure AD token command configured", (await c.ListProvidersAsync())[0].CredentialSummary);
    }

    [Fact]
    public async Task Provider_list_without_providers_is_an_error()
    {
        using var s = StubQueueServer.Start(("GET /v1/providers", (200, "{}")));
        using var c = Client(s.Port);
        await Assert.ThrowsAsync<QueueApiException>(() => c.ListProvidersAsync());
    }

    [Fact]
    public async Task Key_write_sends_the_secret_in_the_body()
    {
        using var s = StubQueueServer.Start(("POST /v1/providers/litellm_speech/key", (200, "{\"written\":true}")));
        using var c = Client(s.Port);
        await c.WriteProviderKeyAsync("litellm_speech", "sk-test");
        Assert.Contains("sk-test", s.LastBody, StringComparison.Ordinal);
    }

    [Fact]
    public async Task Key_write_is_authorized()
    {
        using var d = TestDir.Create();
        var p = new AppPaths(d.Path);
        p.EnsureDirectories();
        File.WriteAllText(p.QueueTokenPath, "tok");
        using var s = StubQueueServer.Start(("POST /v1/providers/litellm_speech/key", (200, "{}")));
        using var c = new QueueControlClient(p, new AppSettings { QueueControlPort = s.Port });
        await c.WriteProviderKeyAsync("litellm_speech", "sk-test");
        Assert.Equal("Bearer tok", s.LastAuthorization);
    }

    [Fact]
    public async Task Blank_key_is_rejected_before_the_request()
    {
        using var s = StubQueueServer.Start();
        using var c = Client(s.Port);
        await Assert.ThrowsAsync<ArgumentException>(() => c.WriteProviderKeyAsync("litellm_speech", "  "));
    }

    [Fact]
    public async Task Key_delete_reports_removal()
    {
        using var s = StubQueueServer.Start(("DELETE /v1/providers/litellm_speech/key", (200, "{\"deleted\":true}")));
        using var c = Client(s.Port);
        Assert.True(await c.DeleteProviderKeyAsync("litellm_speech"));
    }

    // 404 here means "there was no key", which is a normal outcome of pressing Remove
    // twice — not an error worth an exception.
    [Fact]
    public async Task Key_delete_of_a_missing_key_is_not_an_error()
    {
        using var s = StubQueueServer.Start(("DELETE /v1/providers/litellm_speech/key", (404, "{\"error\":\"key_not_found\"}")));
        using var c = Client(s.Port);
        Assert.False(await c.DeleteProviderKeyAsync("litellm_speech"));
    }

    [Fact]
    public async Task Connection_test_reports_success()
    {
        using var s = StubQueueServer.Start(("POST /v1/providers/litellm_speech/test-connection",
            (200, "{\"ok\":true,\"credential\":\"ok\",\"endpoint\":\"HTTP 200\"}")));
        using var c = Client(s.Port);
        Assert.True((await c.TestProviderAsync("litellm_speech")).Ok);
    }

    [Fact]
    public async Task Connection_test_separates_credential_from_endpoint()
    {
        using var s = StubQueueServer.Start(("POST /v1/providers/litellm_speech/test-connection",
            (200, "{\"ok\":false,\"credential\":\"missing\",\"endpoint\":\"HTTP 200\",\"detail\":\"no key\"}")));
        using var c = Client(s.Port);
        var result = await c.TestProviderAsync("litellm_speech");
        Assert.Contains("credential missing", result.Summary, StringComparison.Ordinal);
        Assert.Contains("endpoint HTTP 200", result.Summary, StringComparison.Ordinal);
    }

    [Fact]
    public async Task Models_are_split_into_buckets()
    {
        using var s = StubQueueServer.Start(("GET /v1/models",
            (200, "{\"all\":[\"a\",\"b\"],\"transcription\":[\"a\"],\"text\":[\"b\"]}")));
        using var c = Client(s.Port);
        var models = await c.ListModelsAsync();
        Assert.Equal(["a"], models.Transcription);
        Assert.Equal(["b"], models.Text);
    }

    [Fact]
    public async Task Config_update_sends_the_section()
    {
        using var s = StubQueueServer.Start(("PUT /v1/config", (200, "{\"updated\":true}")));
        using var c = Client(s.Port);
        await c.UpdateConfigAsync(new Dictionary<string, object?> { ["litellm_speech"] = new Dictionary<string, object?> { ["model"] = "whisper-1" } });
        Assert.Contains("whisper-1", s.LastBody, StringComparison.Ordinal);
    }

    [Fact]
    public async Task Realtime_token_is_parsed()
    {
        using var s = StubQueueServer.Start(("POST /v1/providers/azure_speech/realtime-token",
            (200, "{\"token\":\"t\",\"region\":\"westus2\",\"locales\":[\"zh-CN\"]}")));
        using var c = Client(s.Port);
        var token = await c.IssueRealtimeTokenAsync();
        Assert.Equal("westus2", token.Region);
        Assert.Equal("zh-CN", token.Locale(null));
    }

    [Fact]
    public async Task Preferred_locale_wins_over_the_queue_default()
    {
        using var s = StubQueueServer.Start(("POST /v1/providers/azure_speech/realtime-token",
            (200, "{\"token\":\"t\",\"region\":\"westus2\",\"locales\":[\"zh-CN\"]}")));
        using var c = Client(s.Port);
        Assert.Equal("en-US", (await c.IssueRealtimeTokenAsync()).Locale("en-US"));
    }

    [Fact]
    public async Task Realtime_token_without_a_region_is_an_error()
    {
        using var s = StubQueueServer.Start(("POST /v1/providers/azure_speech/realtime-token", (200, "{\"token\":\"t\"}")));
        using var c = Client(s.Port);
        await Assert.ThrowsAsync<QueueApiException>(() => c.IssueRealtimeTokenAsync());
    }

    // The queue's own `detail` is the only text that distinguishes "no key stored" from
    // "Credential Manager refused the write"; swallowing it leaves an unactionable error.
    [Fact]
    public async Task Queue_error_detail_reaches_the_caller()
    {
        using var s = StubQueueServer.Start(("POST /v1/providers/azure_speech/realtime-token",
            (502, "{\"error\":\"issue_token_failed\",\"detail\":\"endpoint is not configured\"}")));
        using var c = Client(s.Port);
        var ex = await Assert.ThrowsAsync<QueueApiException>(() => c.IssueRealtimeTokenAsync());
        Assert.Equal("endpoint is not configured", ex.Message);
    }

    [Fact]
    public async Task Azure_cli_status_and_verify_parse_response()
    {
        using var s = StubQueueServer.Start(
            ("GET /v1/auth/azure-cli/status", (200, "{\"installed\":true,\"loggedIn\":true,\"account\":\"davidzhang@contoso.com\",\"subscription\":\"Contoso Dev\",\"detail\":\"ok\"}")),
            ("POST /v1/auth/azure-cli/verify", (200, "{\"installed\":true,\"loggedIn\":true,\"account\":\"davidzhang@contoso.com\",\"tokenReady\":true}")),
            ("POST /v1/auth/azure-cli/login", (200, "{\"installed\":true,\"loggedIn\":true,\"account\":\"davidzhang@contoso.com\",\"tokenReady\":true}")));
        using var c = Client(s.Port);
        var status = await c.GetAzureCliStatusAsync();
        Assert.True(status.Installed);
        Assert.True(status.LoggedIn);
        Assert.Equal("davidzhang@contoso.com", status.Account);
        var verified = await c.VerifyAzureCliAsync();
        Assert.True(verified.TokenReady);
        var logged = await c.LoginAzureCliAsync();
        Assert.True(logged.TokenReady);
    }

    [Fact]
    public async Task Connection_discovery_parses_subscriptions_buckets_and_apply()
    {
        const string option = "{\"id\":\"aiText|https://contoso-ai.cognitiveservices.azure.com|claude-sonnet-5|anthropic\",\"bucket\":\"aiText\",\"displayName\":\"claude-sonnet-5（contoso-ai · eastus2）\",\"detail\":\"AIServices\",\"endpoint\":\"https://contoso-ai.cognitiveservices.azure.com\",\"model\":\"claude-sonnet-5\",\"wireFormat\":\"anthropic\",\"location\":\"eastus2\",\"priority\":10,\"visionCapable\":true,\"supportedOnWindows\":true}";
        const string streaming = "{\"id\":\"s1\",\"bucket\":\"speechStreaming\",\"displayName\":\"mai\",\"endpoint\":\"https://gw.contoso.example\",\"model\":\"mai-transcribe-2.5-streaming\",\"wireFormat\":\"maiRealtime\",\"supportedOnWindows\":false}";
        using var s = StubQueueServer.Start(
            ("GET /v1/azure/subscriptions", (200, "{\"installed\":true,\"loggedIn\":true,\"current\":{\"id\":\"sub-1\",\"name\":\"Contoso Dev\",\"user\":\"user@contoso.example\",\"isDefault\":true},\"subscriptions\":[{\"id\":\"sub-1\",\"name\":\"Contoso Dev\",\"isDefault\":true},{\"id\":\"sub-2\",\"name\":\"Contoso Prod\"}]}")),
            ("POST /v1/azure/discover", (200, "{\"accountCount\":1,\"deploymentCount\":3,\"aiText\":[" + option + "],\"aiVision\":[" + option + "],\"speechStreaming\":[" + streaming + "],\"fastTranscription\":[],\"recommended\":{\"aiText\":\"aiText|https://contoso-ai.cognitiveservices.azure.com|claude-sonnet-5|anthropic\",\"speechStreaming\":null}}")),
            ("POST /v1/connection/apply", (200, "{\"updated\":true,\"keysWritten\":[]}")));
        using var c = Client(s.Port);

        var subs = await c.GetAzureSubscriptionsAsync();
        Assert.True(subs.LoggedIn);
        Assert.Equal(2, subs.Subscriptions.Count);
        Assert.Equal("Contoso Dev（默认）", subs.Subscriptions[0].ToString());
        Assert.Equal("user@contoso.example", subs.Current?.User);

        var catalog = await c.DiscoverAzureAsync("sub-1");
        Assert.Equal(1, catalog.AccountCount);
        var text = Assert.Single(catalog.Options(CapabilityBuckets.AiText));
        Assert.Same(text, catalog.RecommendedFor(CapabilityBuckets.AiText));
        Assert.True(text.VisionCapable);
        Assert.Contains("可看屏幕", text.ToString(), StringComparison.Ordinal);
        Assert.Null(catalog.RecommendedFor(CapabilityBuckets.SpeechStreaming));
        Assert.Contains("Windows 暂不支持", catalog.Options(CapabilityBuckets.SpeechStreaming)[0].ToString(), StringComparison.Ordinal);
        Assert.Empty(catalog.Options(CapabilityBuckets.FastTranscription));

        var written = await c.ApplyConnectionAsync("azure", new Dictionary<string, DiscoveredOption> { [CapabilityBuckets.AiText] = text }, null);
        Assert.Empty(written);
        // The engine's http.server reads only Content-Length bodies: a chunked request arrives empty.
        Assert.True(s.LastContentLength > 0, $"body was sent chunked ({s.LastContentLength})");
        Assert.Contains("\"scope\":\"azure\"", s.LastBody, StringComparison.Ordinal);
        Assert.Contains("claude-sonnet-5", s.LastBody, StringComparison.Ordinal);
    }

    [Theory]
    [InlineData("https://gw.contoso.example/v1/chat/completions", "https://gw.contoso.example")]
    [InlineData("https://YOUR-LITELLM.example/v1/chat/completions", "")]
    [InlineData("", "")]
    public void Gateway_base_strips_path_and_placeholders(string endpoint, string expected) =>
        Assert.Equal(expected, ConnectionPage.GatewayBase(endpoint));

    [Fact]
    public void Product_is_named_TapeMeet()
    {
        Assert.Equal("TapeMeet", Brand.ProductName);
        Assert.EndsWith("TapeMeet.exe", typeof(Brand).Assembly.Location.Replace(".dll", ".exe"), StringComparison.Ordinal);
    }

    [Fact]
    public async Task Unreachable_queue_says_so()
    {
        using var d = TestDir.Create();
        var p = new AppPaths(d.Path);
        p.EnsureDirectories();
        using var c = new QueueControlClient(p, new AppSettings { QueueControlPort = StubQueueServer.FreePort() });
        var ex = await Assert.ThrowsAsync<QueueApiException>(() => c.ListProvidersAsync());
        Assert.Contains("not responding", ex.Message, StringComparison.Ordinal);
    }

    private static QueueControlClient Client(int port)
    {
        var d = TestDir.Create();
        var p = new AppPaths(d.Path);
        p.EnsureDirectories();
        return new QueueControlClient(p, new AppSettings { QueueControlPort = port });
    }
}

public sealed class LiveCaptionsControllerTests
{
    [Fact]
    public async Task Disabled_captions_never_open_a_socket()
    {
        await using var f = Fixture.Create(captions: false);
        Assert.False(await f.Controller.StartAsync());
        Assert.Empty(f.Transports);
    }

    [Fact]
    public async Task Both_channels_open_by_default()
    {
        await using var f = Fixture.Create();
        Assert.True(await f.Controller.StartAsync());
        Assert.Equal(2, f.Transports.Count);
    }

    [Fact]
    public async Task A_disabled_channel_is_not_opened()
    {
        await using var f = Fixture.Create();
        f.Settings.CaptionMeetingAudioChannel = false;
        await f.Controller.StartAsync();
        Assert.Single(f.Transports);
    }

    [Fact]
    public async Task Channels_are_labelled_for_the_viewer()
    {
        await using var f = Fixture.Create();
        await f.Controller.StartAsync();
        Assert.Equal([LiveCaptionsController.MicrophoneChannel, LiveCaptionsController.MeetingChannel], f.Channels);
    }

    // Captions and the final transcript have to agree on the language, so the queue's
    // configured locale is the default rather than a hard-coded one.
    [Fact]
    public async Task Locale_follows_the_queue_when_unset()
    {
        await using var f = Fixture.Create();
        await f.Controller.StartAsync();
        Assert.All(f.Locales, locale => Assert.Equal("zh-CN", locale));
    }

    [Fact]
    public async Task Configured_locale_overrides_the_queue()
    {
        await using var f = Fixture.Create();
        f.Settings.CaptionLocale = "en-US";
        await f.Controller.StartAsync();
        Assert.All(f.Locales, locale => Assert.Equal("en-US", locale));
    }

    [Fact]
    public async Task Audio_reaches_the_channel_that_captured_it()
    {
        await using var f = Fixture.Create();
        await f.Controller.StartAsync();
        f.Controller.Ingest(new AudioFrameEvent(RecordingRole.Mic, new float[160], 16_000, DateTimeOffset.Now));
        await Eventually(() => f.Transports[0].AudioFrames > 0);
        Assert.Equal(0, f.Transports[1].AudioFrames);
    }

    [Fact]
    public async Task Audio_before_start_is_dropped()
    {
        await using var f = Fixture.Create();
        f.Controller.Ingest(new AudioFrameEvent(RecordingRole.Mic, new float[160], 16_000, DateTimeOffset.Now));
        await f.Controller.StartAsync();
        await Task.Delay(50);
        Assert.Equal(0, f.Transports[0].AudioFrames);
    }

    [Fact]
    public async Task Recognized_text_is_surfaced_as_a_caption()
    {
        await using var f = Fixture.Create();
        await f.Controller.StartAsync();
        CaptionEvent? seen = null;
        f.Controller.CaptionReceived += (_, caption) => seen = caption;
        f.Transports[0].Deliver("Path:speech.hypothesis\r\n\r\n{\"Text\":\"hello\"}");
        await Eventually(() => seen is not null);
        Assert.Equal("hello", seen!.Text);
    }

    // Recording carries on when captions fail, but an empty caption bar is
    // indistinguishable from a quiet meeting — so the failure is always announced.
    [Fact]
    public async Task A_queue_without_credentials_reports_instead_of_throwing()
    {
        await using var f = Fixture.Create(tokenFails: true);
        var reported = new List<string>();
        f.Controller.Unavailable += (_, message) => reported.Add(message);
        Assert.False(await f.Controller.StartAsync());
        Assert.Single(reported);
    }

    [Fact]
    public async Task A_channel_that_will_not_connect_reports()
    {
        await using var f = Fixture.Create(connectFails: true);
        var reported = new List<string>();
        f.Controller.Unavailable += (_, message) => reported.Add(message);
        await f.Controller.StartAsync();
        Assert.Equal(2, reported.Count);
    }

    [Fact]
    public async Task A_controller_with_no_working_channel_is_inactive()
    {
        await using var f = Fixture.Create(connectFails: true);
        Assert.False(await f.Controller.StartAsync());
        Assert.False(f.Controller.Active);
    }

    [Fact]
    public async Task Stop_closes_every_channel()
    {
        await using var f = Fixture.Create();
        await f.Controller.StartAsync();
        foreach (var transport in f.Transports) transport.EndOfStream();
        await f.Controller.StopAsync();
        Assert.All(f.Transports, transport => Assert.True(transport.Closed));
    }

    [Fact]
    public async Task Stop_makes_the_controller_inactive()
    {
        await using var f = Fixture.Create();
        await f.Controller.StartAsync();
        foreach (var transport in f.Transports) transport.EndOfStream();
        await f.Controller.StopAsync();
        Assert.False(f.Controller.Active);
    }

    private sealed class Fixture : IAsyncDisposable
    {
        private readonly TestDir _dir = TestDir.Create();
        private readonly StubQueueServer _server;

        public AppSettings Settings { get; }
        public QueueControlClient Queue { get; }
        public LiveCaptionsController Controller { get; }
        public List<FakeTransport> Transports { get; } = [];
        public List<string> Channels { get; } = [];
        public List<string> Locales { get; } = [];

        private Fixture(bool captions, bool tokenFails, bool connectFails)
        {
            var paths = new AppPaths(_dir.Path);
            paths.EnsureDirectories();
            _server = tokenFails
                ? StubQueueServer.Start(("POST /v1/providers/azure_speech/realtime-token", (502, "{\"detail\":\"endpoint is not configured\"}")))
                : StubQueueServer.Start(("POST /v1/providers/azure_speech/realtime-token", (200, "{\"token\":\"t\",\"region\":\"westus2\",\"locales\":[\"zh-CN\"]}")));
            Settings = AppSettings.Defaults(paths);
            Settings.LiveCaptions = captions;
            Settings.QueueControlPort = _server.Port;
            Queue = new QueueControlClient(paths, Settings);
            Controller = new LiveCaptionsController(Settings, Queue, null, (_, channel, locale, _) =>
            {
                Channels.Add(channel);
                Locales.Add(locale);
                if (connectFails) throw new IOException("could not connect");
                var transport = new FakeTransport();
                Transports.Add(transport);
                return Task.FromResult<IRealtimeTransport>(transport);
            });
        }

        public static Fixture Create(bool captions = true, bool tokenFails = false, bool connectFails = false) =>
            new(captions, tokenFails, connectFails);

        public async ValueTask DisposeAsync()
        {
            foreach (var transport in Transports) transport.EndOfStream();
            await Controller.DisposeAsync();
            Queue.Dispose();
            _server.Dispose();
            _dir.Dispose();
        }
    }

    private sealed class FakeTransport : IRealtimeTransport
    {
        private readonly Channel<string?> _incoming = Channel.CreateUnbounded<string?>();
        private int _audioFrames;

        public int AudioFrames => Volatile.Read(ref _audioFrames);
        public bool Closed { get; private set; }

        public void Deliver(string message) => _incoming.Writer.TryWrite(message);
        public void EndOfStream() => _incoming.Writer.TryWrite(null);

        public Task SendAsync(ReadOnlyMemory<byte> frame, CancellationToken cancellationToken)
        {
            var length = (frame.Span[0] << 8) | frame.Span[1];
            var headers = Encoding.UTF8.GetString(frame.Span[2..(2 + length)]);
            // Only counts frames that carry samples: the end-of-stream marker is an audio
            // frame too, and counting it would make "no audio was streamed" look like one.
            if (headers.Contains("Path:audio", StringComparison.Ordinal) && frame.Length > 2 + length)
            {
                Interlocked.Increment(ref _audioFrames);
            }
            return Task.CompletedTask;
        }

        public Task<string?> ReceiveAsync(CancellationToken cancellationToken) => _incoming.Reader.ReadAsync(cancellationToken).AsTask();
        public void Close() => Closed = true;
        public void Dispose() { }
    }
}

/// <summary>
/// A control API stand-in that answers a fixed body per "METHOD /path". Routing matters
/// here in a way it does not for the status probe: these tests exist to check that each
/// call reaches the endpoint it claims to, and a server that answers everything identically
/// would pass even if every URL were wrong.
/// </summary>
internal sealed class StubQueueServer : IDisposable
{
    private readonly HttpListener _listener = new();
    private readonly Dictionary<string, (int Status, string Body)> _routes;
    private readonly Task _task;

    public int Port { get; }
    public string? LastAuthorization { get; private set; }
    public string LastBody { get; private set; } = "";
    /// <summary>-1 when the body arrived chunked; the Python engine only reads Content-Length bodies.</summary>
    public long LastContentLength { get; private set; }

    private StubQueueServer(int port, Dictionary<string, (int, string)> routes)
    {
        Port = port;
        _routes = routes;
        _listener.Prefixes.Add($"http://127.0.0.1:{port}/");
        _listener.Start();
        _task = Task.Run(LoopAsync);
    }

    public static StubQueueServer Start(params (string Route, (int Status, string Body) Response)[] routes) =>
        new(FreePort(), routes.ToDictionary(r => r.Route, r => r.Response, StringComparer.Ordinal));

    public static int FreePort()
    {
        var listener = new TcpListener(IPAddress.Loopback, 0);
        listener.Start();
        var port = ((IPEndPoint)listener.LocalEndpoint).Port;
        listener.Stop();
        return port;
    }

    private async Task LoopAsync()
    {
        while (_listener.IsListening)
        {
            HttpListenerContext context;
            try { context = await _listener.GetContextAsync(); }
            catch (HttpListenerException) { break; }
            catch (ObjectDisposedException) { break; }
            LastAuthorization = context.Request.Headers["Authorization"];
            LastContentLength = context.Request.ContentLength64;
            using (var reader = new StreamReader(context.Request.InputStream, Encoding.UTF8))
            {
                LastBody = await reader.ReadToEndAsync();
            }
            var route = $"{context.Request.HttpMethod} {context.Request.Url?.AbsolutePath}";
            var (status, body) = _routes.TryGetValue(route, out var response) ? response : (404, "{\"error\":\"no_such_route\"}");
            var bytes = Encoding.UTF8.GetBytes(body);
            context.Response.StatusCode = status;
            context.Response.ContentType = "application/json";
            context.Response.ContentLength64 = bytes.Length;
            await context.Response.OutputStream.WriteAsync(bytes);
            context.Response.Close();
        }
    }

    public void Dispose()
    {
        _listener.Close();
        try { _task.Wait(1000); } catch (AggregateException) { }
    }
}
