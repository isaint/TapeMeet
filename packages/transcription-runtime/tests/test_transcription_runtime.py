import dataclasses
import math
import unittest
from array import array

from transcription_queue import (
    FastLane as ExportedFastLane,
    RealtimeLane as ExportedRealtimeLane,
    TranscriptionRuntime as ExportedTranscriptionRuntime,
)
from transcription_queue.transcription_runtime import (
    AZURE_SPEECH_FAST_MAX_BYTES,
    AZURE_SPEECH_FAST_MAX_DURATION_MS,
    BackoffPolicy,
    CaptionStatus,
    ErrorCode,
    FastLane,
    FastState,
    FinalTranscriptSegment,
    FrameBuffer,
    FrameDropReason,
    LaneKind,
    LiveCaptionEvent,
    ProviderChangeCommand,
    ProviderChangeReason,
    ProviderKind,
    RealtimeLane,
    RealtimeState,
    RuntimeInvariantError,
    TranscriptionError,
    TranscriptionRuntime,
)


MEETING_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
REALTIME_SESSION_ID = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
FAST_SESSION_ID = "77777777-7777-4777-8777-777777777777"
LIVE_SEGMENT_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
FINAL_SEGMENT_ID = "22222222-2222-4222-8222-222222222222"


class FakeClock:
    def __init__(self, now: float = 100.0):
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def live_event(
    revision: int,
    text: str = "hello",
    status: CaptionStatus = CaptionStatus.PARTIAL,
    *,
    segment_id: str = LIVE_SEGMENT_ID,
    provider: ProviderKind = ProviderKind.AZURE_SPEECH_REALTIME,
    channel: str = "meeting_audio",
) -> LiveCaptionEvent:
    return LiveCaptionEvent(
        meeting_id=MEETING_ID,
        session_id=REALTIME_SESSION_ID,
        segment_id=segment_id,
        provider=provider,
        channel=channel,
        revision=revision,
        status=status,
        text=text,
        media_start_ms=100,
        media_end_ms=200 + revision,
    )


def final_segment(
    *,
    start: int | None = 100,
    end: int | None = 200,
    text: str = "settled",
    provider: ProviderKind = ProviderKind.AZURE_SPEECH_FAST,
    segment_id: str = FINAL_SEGMENT_ID,
    segment_index: int = 0,
) -> FinalTranscriptSegment:
    return FinalTranscriptSegment(
        meeting_id=MEETING_ID,
        session_id=FAST_SESSION_ID,
        segment_id=segment_id,
        segment_index=segment_index,
        provider=provider,
        text=text,
        media_start_ms=start,
        media_end_ms=end,
    )


class ProviderNeutralRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.realtime = RealtimeLane(
            meeting_id=MEETING_ID,
            session_id=REALTIME_SESSION_ID,
            provider=ProviderKind.AZURE_SPEECH_REALTIME,
            clock=self.clock,
            reconnect_policy=BackoffPolicy(
                max_attempts=3,
                base_delay_seconds=1,
                max_delay_seconds=4,
            ),
            frame_buffer=FrameBuffer(capacity_frames=2, capacity_bytes=8),
        )
        self.fast = FastLane(
            meeting_id=MEETING_ID,
            session_id=FAST_SESSION_ID,
            provider=ProviderKind.AZURE_SPEECH_FAST,
            clock=self.clock,
            retry_policy=BackoffPolicy(
                max_attempts=2,
                base_delay_seconds=2,
                max_delay_seconds=8,
            ),
        )
        self.runtime = TranscriptionRuntime(self.realtime, self.fast)

    def start_realtime(self):
        self.realtime.start()
        self.realtime.connected()

    def test_primary_runtime_types_are_exported_by_package(self):
        self.assertIs(ExportedRealtimeLane, RealtimeLane)
        self.assertIs(ExportedFastLane, FastLane)
        self.assertIs(ExportedTranscriptionRuntime, TranscriptionRuntime)

    def test_provider_kinds_are_lane_specific_and_distinct(self):
        self.assertEqual(
            {
                ProviderKind.AZURE_SPEECH_REALTIME,
                ProviderKind.AZURE_OPENAI_REALTIME,
                ProviderKind.AZURE_SPEECH_FAST,
                ProviderKind.AZURE_OPENAI_AUDIO_TRANSCRIPTION,
            },
            set(ProviderKind),
        )
        self.assertEqual(ProviderKind.AZURE_SPEECH_REALTIME.lane, LaneKind.REALTIME)
        self.assertEqual(ProviderKind.AZURE_SPEECH_FAST.lane, LaneKind.FAST)
        self.assertEqual(RealtimeState.RECONNECT_WAIT.value, "reconnecting")
        self.assertEqual(FastState.RUNNING.value, "transcribing")
        with self.assertRaises(RuntimeInvariantError):
            RealtimeLane(
                meeting_id=MEETING_ID,
                session_id=REALTIME_SESSION_ID,
                provider=ProviderKind.AZURE_SPEECH_FAST,
                clock=self.clock,
            )
        with self.assertRaises(RuntimeInvariantError):
            FastLane(
                meeting_id=MEETING_ID,
                session_id=FAST_SESSION_ID,
                provider=ProviderKind.AZURE_OPENAI_REALTIME,
                clock=self.clock,
            )

    def test_future_provider_ids_are_extensible_but_lane_scoped(self):
        realtime = RealtimeLane(
            meeting_id=MEETING_ID,
            session_id=REALTIME_SESSION_ID,
            provider="future_provider",
            clock=self.clock,
        )
        realtime.start()
        realtime.connected()
        event = dataclasses.replace(live_event(0), provider="future_provider")
        self.assertTrue(realtime.accept_caption(event))
        with self.assertRaises(RuntimeInvariantError):
            realtime.accept_caption(
                dataclasses.replace(
                    live_event(0, segment_id="24242424-2424-4242-8242-242424242424"),
                    provider="other_provider",
                )
            )

        fast = FastLane(
            meeting_id=MEETING_ID,
            session_id=FAST_SESSION_ID,
            provider="future_provider",
            clock=self.clock,
        )
        fast.start(1000, 100)
        self.assertTrue(
            fast.accept_segment(
                dataclasses.replace(final_segment(), provider="future_provider")
            )
        )
        with self.assertRaises(RuntimeInvariantError):
            TranscriptionRuntime(realtime, fast)

        for provider in ("Azure_provider", "_provider", "a" * 65):
            with self.subTest(provider=provider):
                with self.assertRaises(RuntimeInvariantError):
                    RealtimeLane(
                        meeting_id=MEETING_ID,
                        session_id=REALTIME_SESSION_ID,
                        provider=provider,
                        clock=self.clock,
                    )

    def test_lane_failures_never_transition_or_fallback_the_other_lane(self):
        self.start_realtime()
        self.fast.start(AZURE_SPEECH_FAST_MAX_DURATION_MS, AZURE_SPEECH_FAST_MAX_BYTES)
        fast_before = self.fast.snapshot()
        self.realtime.fail(ErrorCode.RECONNECT_EXHAUSTED)
        self.assertEqual(self.realtime.state, RealtimeState.FAILED)
        self.assertEqual(self.fast.snapshot(), fast_before)
        self.assertEqual(self.fast.provider, ProviderKind.AZURE_SPEECH_FAST)

        realtime_before = self.realtime.snapshot()
        self.fast.fail(ErrorCode.FAST_RETRY_EXHAUSTED)
        self.assertEqual(self.fast.state, FastState.FAILED)
        self.assertEqual(self.realtime.snapshot(), realtime_before)
        self.assertEqual(self.realtime.provider, ProviderKind.AZURE_SPEECH_REALTIME)

    def test_provider_change_requires_explicit_lane_scoped_command(self):
        self.assertFalse(hasattr(self.realtime, "change_provider"))
        with self.assertRaises(AttributeError):
            self.realtime.provider = ProviderKind.AZURE_OPENAI_REALTIME
        self.realtime.fail(ErrorCode.RECONNECT_EXHAUSTED)
        self.runtime.apply_provider_change(
            ProviderChangeCommand(
                lane=LaneKind.REALTIME,
                provider=ProviderKind.AZURE_OPENAI_REALTIME,
                reason=ProviderChangeReason.USER_SELECTED,
            )
        )
        self.assertEqual(self.realtime.provider, ProviderKind.AZURE_OPENAI_REALTIME)
        self.assertEqual(self.realtime.state, RealtimeState.IDLE)
        self.assertEqual(self.fast.provider, ProviderKind.AZURE_SPEECH_FAST)
        self.runtime.apply_provider_change(
            ProviderChangeCommand(
                lane=LaneKind.FAST,
                provider=ProviderKind.AZURE_OPENAI_AUDIO_TRANSCRIPTION,
                reason=ProviderChangeReason.CONFIGURATION_CHANGED,
            )
        )
        self.assertEqual(
            self.fast.provider,
            ProviderKind.AZURE_OPENAI_AUDIO_TRANSCRIPTION,
        )
        self.assertEqual(self.realtime.provider, ProviderKind.AZURE_OPENAI_REALTIME)

        with self.assertRaises(RuntimeInvariantError):
            self.runtime.apply_provider_change(
                ProviderChangeCommand(
                    lane=LaneKind.REALTIME,
                    provider=ProviderKind.AZURE_SPEECH_FAST,
                    reason=ProviderChangeReason.CONFIGURATION_CHANGED,
                )
            )

        self.start_realtime()
        with self.assertRaises(RuntimeInvariantError):
            self.runtime.apply_provider_change(
                ProviderChangeCommand(
                    lane=LaneKind.REALTIME,
                    provider=ProviderKind.AZURE_SPEECH_REALTIME,
                    reason=ProviderChangeReason.USER_SELECTED,
                )
            )

    def test_live_revisions_are_monotonic_idempotent_and_always_provisional(self):
        self.start_realtime()
        self.clock.advance(0.25)
        first = live_event(0)
        self.assertTrue(self.realtime.accept_caption(first))
        self.assertEqual(first.authority, "provisional")
        self.assertEqual(self.realtime.metrics().first_caption_latency_ms, 250)

        self.assertFalse(self.realtime.accept_caption(first))
        with self.assertRaises(RuntimeInvariantError):
            self.realtime.accept_caption(live_event(0, text="conflict"))
        with self.assertRaises(RuntimeInvariantError):
            self.realtime.accept_caption(
                live_event(1, channel="microphone")
            )

        self.clock.advance(0.25)
        final = live_event(1, "hello.", CaptionStatus.FINAL)
        self.assertTrue(self.realtime.accept_caption(final))
        self.assertEqual(final.authority, "provisional")
        self.assertEqual(self.realtime.metrics().final_caption_latency_ms, 500)
        with self.assertRaises(RuntimeInvariantError):
            self.realtime.accept_caption(live_event(2, "late"))
        with self.assertRaises(RuntimeInvariantError):
            self.realtime.accept_caption(live_event(0))

    def test_live_caption_rejects_wrong_provider_and_invalid_values(self):
        self.start_realtime()
        with self.assertRaises(RuntimeInvariantError):
            self.realtime.accept_caption(
                live_event(0, provider=ProviderKind.AZURE_OPENAI_REALTIME)
            )
        with self.assertRaises(RuntimeInvariantError):
            live_event(True)
        with self.assertRaises(RuntimeInvariantError):
            LiveCaptionEvent(
                meeting_id=MEETING_ID,
                session_id=REALTIME_SESSION_ID,
                segment_id=LIVE_SEGMENT_ID,
                provider=ProviderKind.AZURE_SPEECH_REALTIME,
                channel="meeting_audio",
                revision=0,
                status=CaptionStatus.PARTIAL,
                text="x",
                media_start_ms=2,
                media_end_ms=1,
            )

    def test_turn_rollover_is_explicit_and_preserves_segment_revision_state(self):
        self.start_realtime()
        self.realtime.accept_caption(live_event(0))
        self.realtime.roll_turn()
        self.assertEqual(self.realtime.state, RealtimeState.STREAMING)
        self.assertEqual(self.realtime.metrics().turn_rollovers, 1)
        self.assertTrue(self.realtime.accept_caption(live_event(1, "hello again")))

    def test_realtime_completion_is_explicit_and_does_not_complete_fast(self):
        self.start_realtime()
        fast_before = self.fast.snapshot()
        self.realtime.complete()
        self.assertEqual(self.realtime.state, RealtimeState.COMPLETED)
        self.assertEqual(self.fast.snapshot(), fast_before)

    def test_token_refresh_schedule_uses_only_injected_monotonic_time(self):
        self.start_realtime()
        self.realtime.install_token(expires_in_seconds=100, refresh_margin_seconds=10)
        token = self.realtime.token_snapshot()
        self.assertEqual(token.refresh_at, 190)
        self.assertEqual(token.expires_at, 200)
        self.assertFalse(self.realtime.token_refresh_due())
        self.clock.advance(90)
        self.assertTrue(self.realtime.token_refresh_due())
        self.realtime.begin_token_refresh()
        self.assertEqual(self.realtime.state, RealtimeState.REFRESHING_TOKEN)
        self.realtime.complete_token_refresh(
            expires_in_seconds=120,
            refresh_margin_seconds=20,
        )
        self.assertEqual(self.realtime.state, RealtimeState.STREAMING)
        self.assertEqual(self.realtime.metrics().token_refreshes, 1)
        self.assertEqual(set(dataclasses.asdict(self.realtime.token_snapshot())), {
            "generation", "refresh_at", "expires_at"
        })

    def test_token_schedule_cannot_be_installed_outside_an_active_session(self):
        with self.assertRaises(RuntimeInvariantError):
            self.realtime.install_token(100, 10)

    def test_token_refresh_failure_rebuilds_with_fixed_error_only(self):
        self.start_realtime()
        self.realtime.install_token(10, 2)
        self.clock.advance(8)
        self.realtime.begin_token_refresh()
        fast_before = self.fast.snapshot()
        self.realtime.token_refresh_failed()
        self.assertEqual(self.realtime.state, RealtimeState.RECONNECT_WAIT)
        self.assertEqual(
            self.realtime.last_error,
            TranscriptionError.for_code(ErrorCode.TOKEN_REFRESH_FAILED),
        )
        self.assertEqual(self.realtime.metrics().reconnect_attempts, 1)
        self.assertEqual(self.fast.snapshot(), fast_before)

    def test_disconnect_reconnect_backoff_is_bounded_and_deterministic(self):
        self.start_realtime()
        self.realtime.disconnected()
        self.assertEqual(self.realtime.state, RealtimeState.RECONNECT_WAIT)
        self.assertEqual(self.realtime.next_reconnect_at, 101)
        self.assertEqual(self.realtime.metrics().reconnect_attempts, 1)
        with self.assertRaises(RuntimeInvariantError):
            self.realtime.begin_reconnect()
        self.clock.advance(1)
        directive = self.realtime.begin_reconnect()
        self.assertEqual(directive.attempt, 1)
        self.assertTrue(directive.rebuild_transport)
        self.realtime.connected()
        self.assertEqual(self.realtime.metrics().reconnect_successes, 1)

        self.realtime.disconnected()
        self.assertEqual(self.realtime.next_reconnect_at, 102)
        self.clock.advance(1)
        directive = self.realtime.begin_reconnect()
        self.assertEqual(directive.attempt, 1)
        self.realtime.connected()
        self.assertEqual(self.realtime.metrics().reconnect_attempts, 2)
        self.assertEqual(self.realtime.metrics().reconnect_successes, 2)

        self.realtime.disconnected()
        self.assertEqual(self.realtime.next_reconnect_at, 103)
        self.clock.advance(1)
        self.realtime.begin_reconnect()
        self.realtime.disconnected()
        self.assertEqual(self.realtime.next_reconnect_at, 105)
        self.clock.advance(2)
        self.realtime.begin_reconnect()
        self.realtime.disconnected()
        self.assertEqual(self.realtime.next_reconnect_at, 109)
        self.clock.advance(4)
        self.realtime.begin_reconnect()
        self.realtime.disconnected()
        self.assertEqual(self.realtime.state, RealtimeState.FAILED)
        self.assertEqual(self.realtime.metrics().reconnect_attempts, 5)
        self.assertEqual(self.realtime.metrics().reconnect_successes, 2)
        self.assertEqual(
            self.realtime.last_error,
            TranscriptionError.for_code(ErrorCode.RECONNECT_EXHAUSTED),
        )

    def test_realtime_reconnect_delay_is_capped_at_five_minutes(self):
        for maximum in (300, 300.0):
            lane = RealtimeLane(
                meeting_id=MEETING_ID,
                session_id=REALTIME_SESSION_ID,
                provider=ProviderKind.AZURE_SPEECH_REALTIME,
                clock=self.clock,
                reconnect_policy=BackoffPolicy(
                    base_delay_seconds=1,
                    max_delay_seconds=maximum,
                ),
            )
            self.assertEqual(lane.reconnect_policy.max_delay_seconds, maximum)
        for maximum in (300.001, 301, math.inf, math.nan):
            with self.subTest(maximum=maximum):
                with self.assertRaises(RuntimeInvariantError):
                    RealtimeLane(
                        meeting_id=MEETING_ID,
                        session_id=REALTIME_SESSION_ID,
                        provider=ProviderKind.AZURE_SPEECH_REALTIME,
                        clock=self.clock,
                        reconnect_policy=BackoffPolicy(
                            base_delay_seconds=1,
                            max_delay_seconds=maximum,
                        ),
                    )

        policy = BackoffPolicy(
            max_attempts=20,
            base_delay_seconds=300,
            max_delay_seconds=300,
        )
        self.assertEqual(policy.delay_for_attempt(20), 300)

    def test_frame_buffer_reports_every_drop_without_content_in_metrics(self):
        buffer = FrameBuffer(capacity_frames=2, capacity_bytes=5)
        self.assertTrue(buffer.push(b"aa").accepted)
        self.assertTrue(buffer.push(b"bbb").accepted)
        dropped = buffer.push(b"x")
        self.assertFalse(dropped.accepted)
        self.assertEqual(dropped.reason, FrameDropReason.FRAME_CAPACITY)
        self.assertEqual(buffer.pop(), b"aa")
        dropped = buffer.push(b"xxxx")
        self.assertEqual(dropped.reason, FrameDropReason.BYTE_CAPACITY)
        metrics = buffer.metrics()
        self.assertEqual(metrics.frames_accepted, 2)
        self.assertEqual(metrics.frames_dropped, 2)
        self.assertEqual(metrics.bytes_accepted, 5)
        self.assertEqual(metrics.bytes_dropped, 5)
        self.assertNotIn("aa", repr(metrics))
        self.assertNotIn("bbb", repr(metrics))
        with self.assertRaises(RuntimeInvariantError):
            buffer.reset()
        self.assertEqual(buffer.pop(), b"bbb")
        buffer.reset()
        self.assertEqual(buffer.metrics().frames_accepted, 0)

    def test_oversized_frame_is_explicitly_rejected_before_storage(self):
        buffer = FrameBuffer(capacity_frames=2, capacity_bytes=2)
        result = buffer.push(memoryview(b"three"))
        self.assertFalse(result.accepted)
        self.assertEqual(result.reason, FrameDropReason.BYTE_CAPACITY)
        self.assertIsNone(buffer.pop())

    def test_memoryview_capacity_and_counters_use_bytes_not_elements(self):
        values = array("I", [1, 2])
        view = memoryview(values)
        expected = view.tobytes()
        self.assertEqual(len(view), 2)
        self.assertEqual(view.nbytes, 2 * values.itemsize)

        exact = FrameBuffer(capacity_frames=1, capacity_bytes=view.nbytes)
        result = exact.push(view)
        self.assertTrue(result.accepted)
        self.assertEqual(result.frame_bytes, view.nbytes)
        self.assertEqual(exact.metrics().bytes_accepted, view.nbytes)
        values[0] = 99
        self.assertEqual(exact.pop(), expected)

        too_small = FrameBuffer(capacity_frames=1, capacity_bytes=view.nbytes - 1)
        result = too_small.push(view)
        self.assertFalse(result.accepted)
        self.assertEqual(result.reason, FrameDropReason.BYTE_CAPACITY)
        self.assertEqual(too_small.metrics().bytes_dropped, view.nbytes)
        self.assertTrue(
            FrameBuffer(capacity_frames=1, capacity_bytes=3).push(
                bytearray(b"abc")
            ).accepted
        )

    def test_multidimensional_and_noncontiguous_memoryviews_are_rejected(self):
        multidimensional = memoryview(bytearray(4)).cast("B", shape=[2, 2])
        noncontiguous = memoryview(b"abcd")[::2]
        released = memoryview(b"x")
        released.release()
        buffer = FrameBuffer(capacity_frames=2, capacity_bytes=16)
        for frame in (multidimensional, noncontiguous, released, [1, 2]):
            with self.subTest(frame=type(frame).__name__):
                with self.assertRaises(RuntimeInvariantError):
                    buffer.push(frame)
        self.assertEqual(buffer.metrics().frames_accepted, 0)
        self.assertEqual(buffer.metrics().frames_dropped, 0)

    def test_lane_reports_frames_dropped_while_not_streaming(self):
        result = self.realtime.accept_frame(b"private audio")
        self.assertFalse(result.accepted)
        self.assertEqual(result.reason, FrameDropReason.NOT_STREAMING)
        metrics = self.realtime.metrics()
        self.assertEqual(metrics.frames_dropped, 1)
        self.assertEqual(metrics.bytes_dropped, len(b"private audio"))
        self.assertNotIn("private", repr(metrics))

    def test_fast_limits_accept_boundaries_and_reject_any_larger_value(self):
        self.fast.start(AZURE_SPEECH_FAST_MAX_DURATION_MS, AZURE_SPEECH_FAST_MAX_BYTES)
        self.assertEqual(self.fast.state, FastState.RUNNING)
        for duration, size in (
            (AZURE_SPEECH_FAST_MAX_DURATION_MS + 1, 1),
            (1, AZURE_SPEECH_FAST_MAX_BYTES + 1),
            (True, 1),
        ):
            lane = FastLane(
                meeting_id=MEETING_ID,
                session_id=FAST_SESSION_ID,
                provider=ProviderKind.AZURE_SPEECH_FAST,
                clock=self.clock,
            )
            with self.subTest(duration=duration, size=size):
                with self.assertRaises(RuntimeInvariantError):
                    lane.start(duration, size)

    def test_final_segments_require_authoritative_fast_provenance_and_timestamps(self):
        self.fast.start(1000, 100)
        segment = final_segment()
        self.assertTrue(self.fast.accept_segment(segment))
        self.assertEqual(segment.authority, "authoritative")
        self.assertFalse(self.fast.accept_segment(segment))
        self.assertEqual(self.fast.metrics().timestamp_complete_segments, 1)

        with self.assertRaises(RuntimeInvariantError):
            self.fast.accept_segment(final_segment(text="conflict"))
        with self.assertRaises(RuntimeInvariantError):
            self.fast.accept_segment(
                final_segment(
                    segment_id="23232323-2323-4232-8232-232323232323",
                    segment_index=0,
                )
            )
        for start, end in ((None, 2), (1, None), (2, 1)):
            with self.subTest(start=start, end=end):
                with self.assertRaises(RuntimeInvariantError):
                    self.fast.accept_segment(final_segment(start=start, end=end))
        self.assertEqual(self.fast.metrics().timestamp_incomplete_segments, 3)
        with self.assertRaises(RuntimeInvariantError):
            self.fast.accept_segment(
                final_segment(provider=ProviderKind.AZURE_OPENAI_AUDIO_TRANSCRIPTION)
            )
        with self.assertRaises(RuntimeInvariantError):
            self.fast.accept_segment(
                dataclasses.replace(segment, session_id=REALTIME_SESSION_ID)
            )

    def test_fast_success_and_http_retries_have_independent_metrics(self):
        self.fast.start(1000, 100)
        self.fast.http_failure(429)
        self.assertEqual(self.fast.state, FastState.RETRY_WAIT)
        self.assertEqual(self.fast.next_retry_at, 102)
        self.assertEqual(self.fast.metrics().retries_429, 1)
        with self.assertRaises(RuntimeInvariantError):
            self.fast.begin_retry()
        self.clock.advance(2)
        self.fast.begin_retry()
        self.fast.http_failure(503)
        self.assertEqual(self.fast.next_retry_at, 106)
        self.assertEqual(self.fast.metrics().retries_5xx, 1)
        self.clock.advance(4)
        self.fast.begin_retry()
        self.clock.advance(3)
        self.fast.succeed()
        metrics = self.fast.metrics()
        self.assertEqual(metrics.duration_ms, 9000)
        self.assertEqual(metrics.successes, 1)
        self.assertEqual(metrics.failures, 2)
        self.assertEqual(self.realtime.state, RealtimeState.IDLE)

    def test_retry_exhaustion_uses_fixed_public_error(self):
        self.fast.start(1000, 100)
        self.fast.http_failure(503)
        self.clock.advance(2)
        self.fast.begin_retry()
        self.fast.http_failure(503)
        self.clock.advance(4)
        self.fast.begin_retry()
        self.fast.http_failure(503)
        self.assertEqual(self.fast.state, FastState.FAILED)
        self.assertEqual(self.fast.metrics().retries_5xx, 2)
        self.assertEqual(self.fast.metrics().failures, 3)
        self.assertEqual(
            self.fast.last_error,
            TranscriptionError.for_code(ErrorCode.FAST_RETRY_EXHAUSTED),
        )

    def test_rate_limit_exhaustion_preserves_rate_limit_category(self):
        self.fast.start(1000, 100)
        self.fast.http_failure(429)
        self.clock.advance(2)
        self.fast.begin_retry()
        self.fast.http_failure(429)
        self.clock.advance(4)
        self.fast.begin_retry()
        self.fast.http_failure(429)
        self.assertEqual(self.fast.state, FastState.FAILED)
        self.assertEqual(
            self.fast.last_error,
            TranscriptionError.for_code(ErrorCode.FAST_RATE_LIMIT_EXHAUSTED),
        )
        self.assertEqual(self.fast.last_error.category.value, "rate_limited")
        self.assertEqual(self.fast.metrics().retries_429, 2)
        self.assertEqual(self.fast.metrics().retries_5xx, 0)

    def test_mixed_fast_failures_use_terminal_failure_category(self):
        self.fast.start(1000, 100)
        self.fast.http_failure(429)
        self.clock.advance(2)
        self.fast.begin_retry()
        self.fast.http_failure(503)
        self.clock.advance(4)
        self.fast.begin_retry()
        self.fast.http_failure(429)
        self.assertEqual(
            self.fast.last_error.code,
            ErrorCode.FAST_RATE_LIMIT_EXHAUSTED,
        )
        self.assertEqual(self.fast.metrics().retries_429, 1)
        self.assertEqual(self.fast.metrics().retries_5xx, 1)

    def test_public_errors_have_only_fixed_non_sensitive_fields(self):
        error = TranscriptionError.for_code(ErrorCode.REALTIME_DISCONNECTED)
        self.assertEqual(set(dataclasses.asdict(error)), {
            "code", "category", "retryable", "public_message"
        })
        self.assertEqual(error.public_message, "Realtime transcription disconnected.")
        rendered = repr(error).lower()
        for forbidden in ("http", "/", "\\", "token", "payload", "speaker"):
            self.assertNotIn(forbidden, rendered)

    def test_non_finite_clock_and_policy_values_are_rejected(self):
        with self.assertRaises(RuntimeInvariantError):
            BackoffPolicy(max_attempts=3, base_delay_seconds=math.nan)
        bad_clock = FakeClock(math.inf)
        lane = RealtimeLane(
            meeting_id=MEETING_ID,
            session_id=REALTIME_SESSION_ID,
            provider=ProviderKind.AZURE_SPEECH_REALTIME,
            clock=bad_clock,
        )
        with self.assertRaises(RuntimeInvariantError):
            lane.start()
        self.start_realtime()
        with self.assertRaises(RuntimeInvariantError):
            self.realtime.install_token(math.inf, 10)

    def test_large_monotonic_values_are_valid_but_regression_is_rejected(self):
        clock = FakeClock(1_000_000)
        lane = RealtimeLane(
            meeting_id=MEETING_ID,
            session_id=REALTIME_SESSION_ID,
            provider=ProviderKind.AZURE_SPEECH_REALTIME,
            clock=clock,
        )
        lane.start()
        lane.connected()
        lane.install_token(100, 10)
        clock.now -= 1
        with self.assertRaises(RuntimeInvariantError):
            lane.token_refresh_due()

    def test_error_codes_cannot_cross_lane_boundaries(self):
        with self.assertRaises(RuntimeInvariantError):
            self.realtime.fail(ErrorCode.FAST_UPSTREAM_5XX)
        with self.assertRaises(RuntimeInvariantError):
            self.fast.fail(ErrorCode.REALTIME_DISCONNECTED)
        self.realtime.fail(ErrorCode.RECONNECT_EXHAUSTED)
        self.fast.fail(ErrorCode.INVALID_MEDIA)
        self.assertFalse(self.realtime.last_error.retryable)
        self.assertFalse(self.fast.last_error.retryable)


if __name__ == "__main__":
    unittest.main()
