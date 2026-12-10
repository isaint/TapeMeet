"""Deterministic provider-neutral transcription lifecycle primitives.

The components in this module perform no network or SDK work. They are
intentionally not thread-safe: one session owner must serialize transitions and
feed them monotonic time through the injected clock.
"""

from __future__ import annotations

import math
import re
import uuid
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable


AZURE_SPEECH_FAST_MAX_DURATION_MS = 2 * 60 * 60 * 1000
AZURE_SPEECH_FAST_MAX_BYTES = 250 * 1024 * 1024

_UUID4_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)
_PROVIDER_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class RuntimeInvariantError(ValueError):
    """A caller requested an invalid or unsafe state transition."""


def _require_uuid4(value: str, field_name: str) -> None:
    if not isinstance(value, str) or not _UUID4_RE.fullmatch(value):
        raise RuntimeInvariantError(f"{field_name} must be a canonical UUIDv4")
    try:
        if str(uuid.UUID(value)) != value:
            raise RuntimeInvariantError(f"{field_name} must be a canonical UUIDv4")
    except ValueError as exc:
        raise RuntimeInvariantError(
            f"{field_name} must be a canonical UUIDv4"
        ) from exc


def _require_int(
    value: int,
    field_name: str,
    *,
    minimum: int = 0,
    maximum: int = 2**53 - 1,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise RuntimeInvariantError(f"{field_name} must be an integer")
    if not minimum <= value <= maximum:
        raise RuntimeInvariantError(f"{field_name} is outside its bounds")
    return value


def _require_finite(
    value: float,
    field_name: str,
    *,
    minimum: float = 0,
    maximum: float = 86_400,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RuntimeInvariantError(f"{field_name} must be numeric")
    numeric = float(value)
    if not math.isfinite(numeric) or not minimum <= numeric <= maximum:
        raise RuntimeInvariantError(f"{field_name} is outside its bounds")
    return numeric


class LaneKind(str, Enum):
    REALTIME = "realtime"
    FAST = "fast"


class ProviderKind(str, Enum):
    AZURE_SPEECH_REALTIME = "azure_speech_realtime"
    AZURE_SPEECH_FAST = "azure_speech_fast"
    AZURE_OPENAI_AUDIO_TRANSCRIPTION = "azure_openai_audio_transcription"
    AZURE_OPENAI_REALTIME = "azure_openai_realtime"

    @property
    def lane(self) -> LaneKind:
        if self in {
            ProviderKind.AZURE_SPEECH_REALTIME,
            ProviderKind.AZURE_OPENAI_REALTIME,
        }:
            return LaneKind.REALTIME
        return LaneKind.FAST


ProviderID = ProviderKind | str


def _provider_for_lane(provider: ProviderID, lane: LaneKind) -> ProviderID:
    if not isinstance(lane, LaneKind):
        raise RuntimeInvariantError("provider lane is invalid")
    if isinstance(provider, ProviderKind):
        value = provider.value
    elif isinstance(provider, str) and _PROVIDER_ID_RE.fullmatch(provider):
        value = provider
    else:
        raise RuntimeInvariantError("provider ID is invalid")
    try:
        known = ProviderKind(value)
    except ValueError:
        return value
    if known.lane is not lane:
        raise RuntimeInvariantError("reserved provider cannot cross lanes")
    return known


class ProviderChangeReason(str, Enum):
    USER_SELECTED = "user_selected"
    CONFIGURATION_CHANGED = "configuration_changed"
    CREDENTIAL_SCOPE_CHANGED = "credential_scope_changed"


@dataclass(frozen=True)
class ProviderChangeCommand:
    lane: LaneKind
    provider: ProviderID
    reason: ProviderChangeReason

    def __post_init__(self) -> None:
        if not isinstance(self.lane, LaneKind):
            raise RuntimeInvariantError("provider change lane is invalid")
        if not isinstance(self.reason, ProviderChangeReason):
            raise RuntimeInvariantError("provider change reason is invalid")
        object.__setattr__(
            self,
            "provider",
            _provider_for_lane(self.provider, self.lane),
        )


class ErrorCategory(str, Enum):
    AUTHENTICATION = "authentication"
    BACKPRESSURE = "backpressure"
    MEDIA = "media"
    NETWORK = "network"
    RATE_LIMITED = "rate_limited"
    UPSTREAM_5XX = "upstream_5xx"


class ErrorCode(str, Enum):
    REALTIME_DISCONNECTED = "realtime_disconnected"
    RECONNECT_EXHAUSTED = "reconnect_exhausted"
    TOKEN_REFRESH_FAILED = "token_refresh_failed"
    FAST_RATE_LIMITED = "fast_rate_limited"
    FAST_RATE_LIMIT_EXHAUSTED = "fast_rate_limit_exhausted"
    FAST_UPSTREAM_5XX = "fast_upstream_5xx"
    FAST_RETRY_EXHAUSTED = "fast_retry_exhausted"
    INVALID_MEDIA = "invalid_media"
    BACKPRESSURE_DROP = "backpressure_drop"


_ERROR_SPECS: dict[ErrorCode, tuple[ErrorCategory, bool, str]] = {
    ErrorCode.REALTIME_DISCONNECTED: (
        ErrorCategory.NETWORK,
        True,
        "Realtime transcription disconnected.",
    ),
    ErrorCode.RECONNECT_EXHAUSTED: (
        ErrorCategory.NETWORK,
        False,
        "Realtime transcription reconnect limit was reached.",
    ),
    ErrorCode.TOKEN_REFRESH_FAILED: (
        ErrorCategory.AUTHENTICATION,
        True,
        "Realtime transcription authorization could not be refreshed.",
    ),
    ErrorCode.FAST_RATE_LIMITED: (
        ErrorCategory.RATE_LIMITED,
        True,
        "Fast transcription was rate limited.",
    ),
    ErrorCode.FAST_RATE_LIMIT_EXHAUSTED: (
        ErrorCategory.RATE_LIMITED,
        False,
        "Fast transcription rate limit retry budget was reached.",
    ),
    ErrorCode.FAST_UPSTREAM_5XX: (
        ErrorCategory.UPSTREAM_5XX,
        True,
        "Fast transcription service was unavailable.",
    ),
    ErrorCode.FAST_RETRY_EXHAUSTED: (
        ErrorCategory.UPSTREAM_5XX,
        False,
        "Fast transcription retry limit was reached.",
    ),
    ErrorCode.INVALID_MEDIA: (
        ErrorCategory.MEDIA,
        False,
        "Transcription media is invalid.",
    ),
    ErrorCode.BACKPRESSURE_DROP: (
        ErrorCategory.BACKPRESSURE,
        True,
        "Realtime transcription buffer rejected a frame.",
    ),
}

_REALTIME_TERMINAL_ERROR_CODES = {
    ErrorCode.RECONNECT_EXHAUSTED,
}
_FAST_TERMINAL_ERROR_CODES = {
    ErrorCode.FAST_RATE_LIMIT_EXHAUSTED,
    ErrorCode.FAST_RETRY_EXHAUSTED,
    ErrorCode.INVALID_MEDIA,
}


@dataclass(frozen=True, init=False)
class TranscriptionError:
    code: ErrorCode
    category: ErrorCategory
    retryable: bool
    public_message: str

    def __init__(self, code: ErrorCode):
        if not isinstance(code, ErrorCode):
            raise RuntimeInvariantError("transcription error code is invalid")
        category, retryable, public_message = _ERROR_SPECS[code]
        object.__setattr__(self, "code", code)
        object.__setattr__(self, "category", category)
        object.__setattr__(self, "retryable", retryable)
        object.__setattr__(self, "public_message", public_message)

    @classmethod
    def for_code(cls, code: ErrorCode) -> TranscriptionError:
        return cls(code)


@dataclass(frozen=True)
class BackoffPolicy:
    max_attempts: int = 5
    base_delay_seconds: float = 1
    max_delay_seconds: float = 30

    def __post_init__(self) -> None:
        _require_int(self.max_attempts, "max_attempts", minimum=1, maximum=20)
        base = _require_finite(
            self.base_delay_seconds,
            "base_delay_seconds",
            minimum=0.001,
            maximum=3600,
        )
        maximum = _require_finite(
            self.max_delay_seconds,
            "max_delay_seconds",
            minimum=0.001,
            maximum=3600,
        )
        if maximum < base:
            raise RuntimeInvariantError("max_delay_seconds must be at least base delay")

    def delay_for_attempt(self, attempt: int) -> float:
        _require_int(
            attempt,
            "attempt",
            minimum=1,
            maximum=self.max_attempts,
        )
        scaled = math.ldexp(float(self.base_delay_seconds), attempt - 1)
        if not math.isfinite(scaled):
            raise RuntimeInvariantError("backoff delay is not finite")
        return min(float(self.max_delay_seconds), scaled)


class FrameDropReason(str, Enum):
    NOT_STREAMING = "not_streaming"
    EMPTY_FRAME = "empty_frame"
    FRAME_CAPACITY = "frame_capacity"
    BYTE_CAPACITY = "byte_capacity"


@dataclass(frozen=True)
class FrameDisposition:
    accepted: bool
    reason: FrameDropReason | None
    frame_bytes: int


@dataclass(frozen=True)
class FrameMetrics:
    frames_accepted: int
    frames_dropped: int
    bytes_accepted: int
    bytes_dropped: int
    queued_frames: int
    queued_bytes: int


class FrameBuffer:
    """Bounded reject-new frame queue; callers must inspect every disposition."""

    def __init__(self, capacity_frames: int, capacity_bytes: int):
        self.capacity_frames = _require_int(
            capacity_frames,
            "capacity_frames",
            minimum=1,
            maximum=10_000,
        )
        self.capacity_bytes = _require_int(
            capacity_bytes,
            "capacity_bytes",
            minimum=1,
            maximum=100 * 1024 * 1024,
        )
        self._frames: deque[bytes] = deque()
        self._queued_bytes = 0
        self._frames_accepted = 0
        self._frames_dropped = 0
        self._bytes_accepted = 0
        self._bytes_dropped = 0

    def push(self, frame: bytes | bytearray | memoryview) -> FrameDisposition:
        size = _frame_nbytes(frame)
        if size == 0:
            return self.reject(size, FrameDropReason.EMPTY_FRAME)
        if len(self._frames) >= self.capacity_frames:
            return self.reject(size, FrameDropReason.FRAME_CAPACITY)
        if self._queued_bytes + size > self.capacity_bytes:
            return self.reject(size, FrameDropReason.BYTE_CAPACITY)
        data = _immutable_frame(frame)
        self._frames.append(data)
        self._queued_bytes += size
        self._frames_accepted += 1
        self._bytes_accepted += size
        return FrameDisposition(True, None, size)

    def reject(self, frame_bytes: int, reason: FrameDropReason) -> FrameDisposition:
        size = _require_int(
            frame_bytes,
            "frame_bytes",
        )
        if not isinstance(reason, FrameDropReason):
            raise RuntimeInvariantError("frame drop reason is invalid")
        self._frames_dropped += 1
        self._bytes_dropped += size
        return FrameDisposition(False, reason, size)

    def pop(self) -> bytes | None:
        if not self._frames:
            return None
        frame = self._frames.popleft()
        self._queued_bytes -= len(frame)
        return frame

    def reset(self) -> None:
        if self._frames:
            raise RuntimeInvariantError("frame buffer must be drained before reset")
        self._frames.clear()
        self._queued_bytes = 0
        self._frames_accepted = 0
        self._frames_dropped = 0
        self._bytes_accepted = 0
        self._bytes_dropped = 0

    def metrics(self) -> FrameMetrics:
        return FrameMetrics(
            frames_accepted=self._frames_accepted,
            frames_dropped=self._frames_dropped,
            bytes_accepted=self._bytes_accepted,
            bytes_dropped=self._bytes_dropped,
            queued_frames=len(self._frames),
            queued_bytes=self._queued_bytes,
        )


def _frame_nbytes(frame: bytes | bytearray | memoryview) -> int:
    if isinstance(frame, (bytes, bytearray)):
        return len(frame)
    if not isinstance(frame, memoryview):
        raise RuntimeInvariantError("frame must be bytes, bytearray, or memoryview")
    try:
        if frame.ndim != 1:
            raise RuntimeInvariantError("memoryview frame must be one-dimensional")
        if not frame.c_contiguous:
            raise RuntimeInvariantError("memoryview frame must be C-contiguous")
        return frame.nbytes
    except (BufferError, ValueError) as exc:
        raise RuntimeInvariantError("memoryview frame is unavailable") from exc


def _immutable_frame(frame: bytes | bytearray | memoryview) -> bytes:
    if isinstance(frame, bytes):
        return frame
    if isinstance(frame, bytearray):
        return bytes(frame)
    try:
        return frame.tobytes(order="C")
    except (BufferError, ValueError) as exc:
        raise RuntimeInvariantError("memoryview frame is unavailable") from exc


class CaptionStatus(str, Enum):
    PARTIAL = "partial"
    FINAL = "final"


@dataclass(frozen=True)
class LiveCaptionEvent:
    meeting_id: str
    session_id: str
    segment_id: str
    provider: ProviderID
    channel: str
    revision: int
    status: CaptionStatus
    text: str
    media_start_ms: int
    media_end_ms: int
    authority: str = field(default="provisional", init=False)

    def __post_init__(self) -> None:
        _require_uuid4(self.meeting_id, "meeting_id")
        _require_uuid4(self.session_id, "session_id")
        _require_uuid4(self.segment_id, "segment_id")
        object.__setattr__(
            self,
            "provider",
            _provider_for_lane(self.provider, LaneKind.REALTIME),
        )
        if self.channel not in {"meeting_audio", "microphone"}:
            raise RuntimeInvariantError("live caption channel is invalid")
        _require_int(self.revision, "revision", maximum=1_000_000)
        if not isinstance(self.status, CaptionStatus):
            raise RuntimeInvariantError("live caption status is invalid")
        if not isinstance(self.text, str) or not 1 <= len(self.text) <= 8192:
            raise RuntimeInvariantError("live caption text is outside its bounds")
        start = _require_int(self.media_start_ms, "media_start_ms")
        end = _require_int(self.media_end_ms, "media_end_ms")
        if end < start:
            raise RuntimeInvariantError(
                "media_end_ms must not precede media_start_ms"
            )


class RealtimeState(str, Enum):
    IDLE = "idle"
    CONNECTING = "connecting"
    STREAMING = "streaming"
    REFRESHING_TOKEN = "refreshing_token"
    RECONNECT_WAIT = "reconnecting"
    FAILED = "failed"
    COMPLETED = "completed"


@dataclass(frozen=True)
class TokenSnapshot:
    generation: int
    refresh_at: float
    expires_at: float


@dataclass(frozen=True)
class RealtimeMetrics:
    first_caption_latency_ms: float | None
    final_caption_latency_ms: float | None
    reconnect_attempts: int
    reconnect_successes: int
    frames_accepted: int
    frames_dropped: int
    bytes_accepted: int
    bytes_dropped: int
    turn_rollovers: int
    token_refreshes: int


@dataclass(frozen=True)
class ReconnectDirective:
    attempt: int
    rebuild_transport: bool = field(default=True, init=False)


@dataclass(frozen=True)
class RealtimeSnapshot:
    state: RealtimeState
    provider: ProviderID
    last_error: TranscriptionError | None
    next_reconnect_at: float | None
    metrics: RealtimeMetrics
    token: TokenSnapshot | None


class RealtimeLane:
    """Pure realtime lifecycle, revision tracker, and bounded frame owner."""

    def __init__(
        self,
        meeting_id: str,
        session_id: str,
        provider: ProviderID,
        clock: Callable[[], float],
        *,
        reconnect_policy: BackoffPolicy | None = None,
        frame_buffer: FrameBuffer | None = None,
        max_tracked_segments: int = 100_000,
    ):
        _require_uuid4(meeting_id, "meeting_id")
        _require_uuid4(session_id, "session_id")
        if not callable(clock):
            raise RuntimeInvariantError("clock must be callable")
        self.meeting_id = meeting_id
        self.session_id = session_id
        self._provider = _provider_for_lane(provider, LaneKind.REALTIME)
        self._clock = clock
        self._last_now = -math.inf
        self.reconnect_policy = reconnect_policy or BackoffPolicy()
        if self.reconnect_policy.max_delay_seconds > 300:
            raise RuntimeInvariantError(
                "realtime reconnect delay cannot exceed 300 seconds"
            )
        self.frame_buffer = frame_buffer or FrameBuffer(256, 4 * 1024 * 1024)
        self.max_tracked_segments = _require_int(
            max_tracked_segments,
            "max_tracked_segments",
            minimum=1,
            maximum=100_000,
        )
        self._reset()

    @property
    def provider(self) -> ProviderID:
        return self._provider

    def _now(self) -> float:
        now = _require_finite(
            self._clock(),
            "monotonic clock",
            maximum=1_000_000_000_000_000,
        )
        if now < self._last_now:
            raise RuntimeInvariantError("monotonic clock moved backwards")
        self._last_now = now
        return now

    def _reset(self) -> None:
        self.state = RealtimeState.IDLE
        self.last_error: TranscriptionError | None = None
        self.next_reconnect_at: float | None = None
        self._started_at: float | None = None
        self._token: TokenSnapshot | None = None
        self._segments: dict[str, LiveCaptionEvent] = {}
        self._first_caption_latency_ms: float | None = None
        self._final_caption_latency_ms: float | None = None
        self._reconnect_attempts = 0
        self._consecutive_reconnect_attempts = 0
        self._reconnect_successes = 0
        self._turn_rollovers = 0
        self._token_refreshes = 0
        self.frame_buffer.reset()

    def start(self) -> None:
        if self.state is not RealtimeState.IDLE:
            raise RuntimeInvariantError("realtime lane can only start from idle")
        self._started_at = self._now()
        self.state = RealtimeState.CONNECTING

    def connected(self) -> None:
        if self.state is not RealtimeState.CONNECTING:
            raise RuntimeInvariantError("realtime lane is not connecting")
        if self._consecutive_reconnect_attempts > 0:
            self._reconnect_successes += 1
            self._consecutive_reconnect_attempts = 0
        self.state = RealtimeState.STREAMING
        self.next_reconnect_at = None
        self.last_error = None

    def disconnected(self) -> None:
        if self.state not in {
            RealtimeState.CONNECTING,
            RealtimeState.STREAMING,
            RealtimeState.REFRESHING_TOKEN,
        }:
            raise RuntimeInvariantError("realtime lane cannot disconnect from this state")
        self._schedule_reconnect(ErrorCode.REALTIME_DISCONNECTED)

    def _schedule_reconnect(self, code: ErrorCode) -> None:
        if (
            self._consecutive_reconnect_attempts
            >= self.reconnect_policy.max_attempts
        ):
            self.fail(ErrorCode.RECONNECT_EXHAUSTED)
            return
        self._consecutive_reconnect_attempts += 1
        self._reconnect_attempts += 1
        self.next_reconnect_at = (
            self._now()
            + self.reconnect_policy.delay_for_attempt(
                self._consecutive_reconnect_attempts
            )
        )
        self.state = RealtimeState.RECONNECT_WAIT
        self.last_error = TranscriptionError.for_code(code)

    def begin_reconnect(self) -> ReconnectDirective:
        if self.state is not RealtimeState.RECONNECT_WAIT:
            raise RuntimeInvariantError("realtime lane is not waiting to reconnect")
        now = self._now()
        if self.next_reconnect_at is None or now < self.next_reconnect_at:
            raise RuntimeInvariantError("realtime reconnect is not due")
        self.state = RealtimeState.CONNECTING
        self.next_reconnect_at = None
        return ReconnectDirective(attempt=self._consecutive_reconnect_attempts)

    def fail(self, code: ErrorCode) -> None:
        if code not in _REALTIME_TERMINAL_ERROR_CODES:
            raise RuntimeInvariantError("error code is not terminal for realtime lane")
        error = TranscriptionError.for_code(code)
        self.state = RealtimeState.FAILED
        self.next_reconnect_at = None
        self.last_error = error

    def roll_turn(self) -> None:
        if self.state is not RealtimeState.STREAMING:
            raise RuntimeInvariantError("turn rollover requires streaming state")
        self._turn_rollovers += 1

    def complete(self) -> None:
        if self.state is not RealtimeState.STREAMING:
            raise RuntimeInvariantError("realtime completion requires streaming state")
        self.state = RealtimeState.COMPLETED
        self.last_error = None
        self.next_reconnect_at = None

    def accept_caption(self, event: LiveCaptionEvent) -> bool:
        if self.state is not RealtimeState.STREAMING:
            raise RuntimeInvariantError("caption arrived while realtime was not streaming")
        if (
            event.meeting_id != self.meeting_id
            or event.session_id != self.session_id
            or event.provider != self.provider
        ):
            raise RuntimeInvariantError("caption provenance does not match realtime lane")
        previous = self._segments.get(event.segment_id)
        if previous is None:
            if len(self._segments) >= self.max_tracked_segments:
                raise RuntimeInvariantError("live segment tracking capacity was reached")
        else:
            if event.channel != previous.channel:
                raise RuntimeInvariantError("live caption segment channel changed")
            if event.revision < previous.revision:
                raise RuntimeInvariantError("live caption revision regressed")
            if event.revision == previous.revision:
                if event == previous:
                    return False
                raise RuntimeInvariantError("live caption revision conflicts")
            if previous.status is CaptionStatus.FINAL:
                raise RuntimeInvariantError("live caption revision follows final")
        self._segments[event.segment_id] = event
        elapsed_ms = (self._now() - self._started_time()) * 1000
        if self._first_caption_latency_ms is None:
            self._first_caption_latency_ms = elapsed_ms
        if (
            event.status is CaptionStatus.FINAL
            and self._final_caption_latency_ms is None
        ):
            self._final_caption_latency_ms = elapsed_ms
        return True

    def _started_time(self) -> float:
        if self._started_at is None:
            raise RuntimeInvariantError("realtime lane has not started")
        return self._started_at

    def install_token(
        self,
        expires_in_seconds: float,
        refresh_margin_seconds: float,
    ) -> None:
        if self.state not in {
            RealtimeState.CONNECTING,
            RealtimeState.STREAMING,
            RealtimeState.REFRESHING_TOKEN,
        }:
            raise RuntimeInvariantError("token schedule requires an active session")
        ttl = _require_finite(
            expires_in_seconds,
            "expires_in_seconds",
            minimum=1,
            maximum=86_400,
        )
        margin = _require_finite(
            refresh_margin_seconds,
            "refresh_margin_seconds",
            maximum=3600,
        )
        if margin >= ttl:
            raise RuntimeInvariantError("token refresh margin must be less than TTL")
        now = self._now()
        generation = 1 if self._token is None else self._token.generation + 1
        self._token = TokenSnapshot(
            generation=generation,
            refresh_at=now + ttl - margin,
            expires_at=now + ttl,
        )

    def token_refresh_due(self) -> bool:
        return self._token is not None and self._now() >= self._token.refresh_at

    def begin_token_refresh(self) -> None:
        if self.state is not RealtimeState.STREAMING or not self.token_refresh_due():
            raise RuntimeInvariantError("token refresh is not due")
        self.state = RealtimeState.REFRESHING_TOKEN

    def complete_token_refresh(
        self,
        expires_in_seconds: float,
        refresh_margin_seconds: float,
    ) -> None:
        if self.state is not RealtimeState.REFRESHING_TOKEN:
            raise RuntimeInvariantError("token refresh is not active")
        self.install_token(expires_in_seconds, refresh_margin_seconds)
        self._token_refreshes += 1
        self.state = RealtimeState.STREAMING

    def token_refresh_failed(self) -> None:
        if self.state is not RealtimeState.REFRESHING_TOKEN:
            raise RuntimeInvariantError("token refresh is not active")
        self._schedule_reconnect(ErrorCode.TOKEN_REFRESH_FAILED)

    def token_snapshot(self) -> TokenSnapshot:
        if self._token is None:
            raise RuntimeInvariantError("token schedule is unavailable")
        return self._token

    @property
    def next_reconnect_at(self) -> float | None:
        return self._next_reconnect_at

    @next_reconnect_at.setter
    def next_reconnect_at(self, value: float | None) -> None:
        self._next_reconnect_at = value

    def accept_frame(
        self,
        frame: bytes | bytearray | memoryview,
    ) -> FrameDisposition:
        if self.state is not RealtimeState.STREAMING:
            return self.frame_buffer.reject(
                _frame_nbytes(frame),
                FrameDropReason.NOT_STREAMING,
            )
        return self.frame_buffer.push(frame)

    def metrics(self) -> RealtimeMetrics:
        frame_metrics = self.frame_buffer.metrics()
        return RealtimeMetrics(
            first_caption_latency_ms=self._first_caption_latency_ms,
            final_caption_latency_ms=self._final_caption_latency_ms,
            reconnect_attempts=self._reconnect_attempts,
            reconnect_successes=self._reconnect_successes,
            frames_accepted=frame_metrics.frames_accepted,
            frames_dropped=frame_metrics.frames_dropped,
            bytes_accepted=frame_metrics.bytes_accepted,
            bytes_dropped=frame_metrics.bytes_dropped,
            turn_rollovers=self._turn_rollovers,
            token_refreshes=self._token_refreshes,
        )

    def snapshot(self) -> RealtimeSnapshot:
        return RealtimeSnapshot(
            state=self.state,
            provider=self.provider,
            last_error=self.last_error,
            next_reconnect_at=self.next_reconnect_at,
            metrics=self.metrics(),
            token=self._token,
        )

    def _apply_provider_change(self, provider: ProviderID) -> None:
        normalized = _provider_for_lane(provider, LaneKind.REALTIME)
        if self.state not in {
            RealtimeState.IDLE,
            RealtimeState.FAILED,
            RealtimeState.COMPLETED,
        }:
            raise RuntimeInvariantError("active realtime provider cannot change")
        self._reset()
        self._provider = normalized


@dataclass(frozen=True)
class FinalTranscriptSegment:
    meeting_id: str
    session_id: str
    segment_id: str
    segment_index: int
    provider: ProviderID
    text: str
    media_start_ms: int | None
    media_end_ms: int | None
    authority: str = field(default="authoritative", init=False)

    def __post_init__(self) -> None:
        _require_uuid4(self.meeting_id, "meeting_id")
        _require_uuid4(self.session_id, "session_id")
        _require_uuid4(self.segment_id, "segment_id")
        _require_int(self.segment_index, "segment_index", maximum=1_000_000)
        object.__setattr__(
            self,
            "provider",
            _provider_for_lane(self.provider, LaneKind.FAST),
        )
        if not isinstance(self.text, str) or not 1 <= len(self.text) <= 65_536:
            raise RuntimeInvariantError("final segment text is outside its bounds")
        for field_name, value in (
            ("media_start_ms", self.media_start_ms),
            ("media_end_ms", self.media_end_ms),
        ):
            if value is not None:
                _require_int(value, field_name)


class FastState(str, Enum):
    PENDING = "pending"
    RUNNING = "transcribing"
    RETRY_WAIT = "retry_wait"
    FAILED = "failed"
    COMPLETED = "completed"


@dataclass(frozen=True)
class FastMetrics:
    duration_ms: float | None
    successes: int
    failures: int
    retries_429: int
    retries_5xx: int
    timestamp_complete_segments: int
    timestamp_incomplete_segments: int


@dataclass(frozen=True)
class FastSnapshot:
    state: FastState
    provider: ProviderID
    last_error: TranscriptionError | None
    next_retry_at: float | None
    metrics: FastMetrics


class FastLane:
    """Pure authoritative post-meeting lifecycle and segment validator."""

    def __init__(
        self,
        meeting_id: str,
        session_id: str,
        provider: ProviderID,
        clock: Callable[[], float],
        *,
        retry_policy: BackoffPolicy | None = None,
        max_segments: int = 100_000,
    ):
        _require_uuid4(meeting_id, "meeting_id")
        _require_uuid4(session_id, "session_id")
        if not callable(clock):
            raise RuntimeInvariantError("clock must be callable")
        self.meeting_id = meeting_id
        self.session_id = session_id
        self._provider = _provider_for_lane(provider, LaneKind.FAST)
        self._clock = clock
        self._last_now = -math.inf
        self.retry_policy = retry_policy or BackoffPolicy()
        self.max_segments = _require_int(
            max_segments,
            "max_segments",
            minimum=1,
            maximum=100_000,
        )
        self._reset()

    @property
    def provider(self) -> ProviderID:
        return self._provider

    def _now(self) -> float:
        now = _require_finite(
            self._clock(),
            "monotonic clock",
            maximum=1_000_000_000_000_000,
        )
        if now < self._last_now:
            raise RuntimeInvariantError("monotonic clock moved backwards")
        self._last_now = now
        return now

    def _reset(self) -> None:
        self.state = FastState.PENDING
        self.last_error: TranscriptionError | None = None
        self.next_retry_at: float | None = None
        self._started_at: float | None = None
        self._retry_attempts = 0
        self._duration_ms: float | None = None
        self._successes = 0
        self._failures = 0
        self._retries_429 = 0
        self._retries_5xx = 0
        self._timestamp_complete_segments = 0
        self._timestamp_incomplete_segments = 0
        self._segments: dict[str, FinalTranscriptSegment] = {}
        self._segment_indexes: dict[int, str] = {}

    def start(self, media_duration_ms: int, media_bytes: int) -> None:
        if self.state is not FastState.PENDING:
            raise RuntimeInvariantError("Fast lane can only start from pending")
        _require_int(
            media_duration_ms,
            "media_duration_ms",
            minimum=1,
            maximum=AZURE_SPEECH_FAST_MAX_DURATION_MS,
        )
        _require_int(
            media_bytes,
            "media_bytes",
            minimum=1,
            maximum=AZURE_SPEECH_FAST_MAX_BYTES,
        )
        self._started_at = self._now()
        self.state = FastState.RUNNING

    def accept_segment(self, segment: FinalTranscriptSegment) -> bool:
        if self.state is not FastState.RUNNING:
            raise RuntimeInvariantError("final segment arrived while Fast was not running")
        if (
            segment.meeting_id != self.meeting_id
            or segment.session_id != self.session_id
            or segment.provider != self.provider
        ):
            raise RuntimeInvariantError("final segment provenance does not match Fast lane")
        if (
            segment.media_start_ms is None
            or segment.media_end_ms is None
            or segment.media_end_ms < segment.media_start_ms
        ):
            self._timestamp_incomplete_segments += 1
            raise RuntimeInvariantError(
                "final segment requires complete ordered timestamps"
            )
        previous = self._segments.get(segment.segment_id)
        if previous is not None:
            if previous == segment:
                return False
            raise RuntimeInvariantError("final segment identity conflicts")
        indexed_segment = self._segment_indexes.get(segment.segment_index)
        if indexed_segment is not None and indexed_segment != segment.segment_id:
            raise RuntimeInvariantError("final segment index conflicts")
        if len(self._segments) >= self.max_segments:
            raise RuntimeInvariantError("final segment tracking capacity was reached")
        self._segments[segment.segment_id] = segment
        self._segment_indexes[segment.segment_index] = segment.segment_id
        self._timestamp_complete_segments += 1
        return True

    def http_failure(self, status: int) -> None:
        if self.state is not FastState.RUNNING:
            raise RuntimeInvariantError("Fast HTTP failure requires running state")
        _require_int(status, "HTTP status", minimum=100, maximum=599)
        if status == 429:
            code = ErrorCode.FAST_RATE_LIMITED
        elif 500 <= status <= 599:
            code = ErrorCode.FAST_UPSTREAM_5XX
        else:
            raise RuntimeInvariantError("Fast HTTP status is not retryable")
        self._failures += 1
        if self._retry_attempts >= self.retry_policy.max_attempts:
            exhausted = (
                ErrorCode.FAST_RATE_LIMIT_EXHAUSTED
                if status == 429
                else ErrorCode.FAST_RETRY_EXHAUSTED
            )
            self.fail(exhausted, count_failure=False)
            return
        if status == 429:
            self._retries_429 += 1
        else:
            self._retries_5xx += 1
        self._retry_attempts += 1
        self.next_retry_at = (
            self._now()
            + self.retry_policy.delay_for_attempt(self._retry_attempts)
        )
        self.last_error = TranscriptionError.for_code(code)
        self.state = FastState.RETRY_WAIT

    def begin_retry(self) -> None:
        if self.state is not FastState.RETRY_WAIT:
            raise RuntimeInvariantError("Fast lane is not waiting to retry")
        now = self._now()
        if self.next_retry_at is None or now < self.next_retry_at:
            raise RuntimeInvariantError("Fast retry is not due")
        self.next_retry_at = None
        self.state = FastState.RUNNING

    def succeed(self) -> None:
        if self.state is not FastState.RUNNING:
            raise RuntimeInvariantError("Fast success requires running state")
        if self._started_at is None:
            raise RuntimeInvariantError("Fast lane has not started")
        self._duration_ms = (self._now() - self._started_at) * 1000
        self._successes += 1
        self.last_error = None
        self.state = FastState.COMPLETED

    def fail(self, code: ErrorCode, *, count_failure: bool = True) -> None:
        if code not in _FAST_TERMINAL_ERROR_CODES:
            raise RuntimeInvariantError("error code is not terminal for Fast lane")
        if count_failure:
            self._failures += 1
        self.last_error = TranscriptionError.for_code(code)
        self.next_retry_at = None
        self.state = FastState.FAILED

    def metrics(self) -> FastMetrics:
        return FastMetrics(
            duration_ms=self._duration_ms,
            successes=self._successes,
            failures=self._failures,
            retries_429=self._retries_429,
            retries_5xx=self._retries_5xx,
            timestamp_complete_segments=self._timestamp_complete_segments,
            timestamp_incomplete_segments=self._timestamp_incomplete_segments,
        )

    def snapshot(self) -> FastSnapshot:
        return FastSnapshot(
            state=self.state,
            provider=self.provider,
            last_error=self.last_error,
            next_retry_at=self.next_retry_at,
            metrics=self.metrics(),
        )

    def _apply_provider_change(self, provider: ProviderID) -> None:
        normalized = _provider_for_lane(provider, LaneKind.FAST)
        if self.state not in {
            FastState.PENDING,
            FastState.FAILED,
            FastState.COMPLETED,
        }:
            raise RuntimeInvariantError("active Fast provider cannot change")
        self._provider = normalized
        self._reset()


class TranscriptionRuntime:
    """Owns independent lanes and the sole explicit provider-change operation."""

    def __init__(self, realtime: RealtimeLane, fast: FastLane):
        if not isinstance(realtime, RealtimeLane) or not isinstance(fast, FastLane):
            raise RuntimeInvariantError("transcription runtime requires both lanes")
        if realtime.meeting_id != fast.meeting_id:
            raise RuntimeInvariantError("transcription lanes must share a meeting")
        if realtime.provider == fast.provider:
            raise RuntimeInvariantError(
                "realtime and Fast provider identities must differ"
            )
        self.realtime = realtime
        self.fast = fast

    def apply_provider_change(self, command: ProviderChangeCommand) -> None:
        if not isinstance(command, ProviderChangeCommand):
            raise RuntimeInvariantError("explicit provider change command is required")
        if command.lane is LaneKind.REALTIME:
            if command.provider == self.fast.provider:
                raise RuntimeInvariantError(
                    "realtime and Fast provider identities must differ"
                )
            self.realtime._apply_provider_change(command.provider)
        else:
            if command.provider == self.realtime.provider:
                raise RuntimeInvariantError(
                    "realtime and Fast provider identities must differ"
                )
            self.fast._apply_provider_change(command.provider)


__all__ = [
    "AZURE_SPEECH_FAST_MAX_BYTES",
    "AZURE_SPEECH_FAST_MAX_DURATION_MS",
    "BackoffPolicy",
    "CaptionStatus",
    "ErrorCategory",
    "ErrorCode",
    "FastLane",
    "FastMetrics",
    "FastSnapshot",
    "FastState",
    "FinalTranscriptSegment",
    "FrameBuffer",
    "FrameDisposition",
    "FrameDropReason",
    "FrameMetrics",
    "LaneKind",
    "LiveCaptionEvent",
    "ProviderChangeCommand",
    "ProviderChangeReason",
    "ProviderKind",
    "ProviderID",
    "RealtimeLane",
    "RealtimeMetrics",
    "ReconnectDirective",
    "RealtimeSnapshot",
    "RealtimeState",
    "RuntimeInvariantError",
    "TokenSnapshot",
    "TranscriptionError",
    "TranscriptionRuntime",
]
