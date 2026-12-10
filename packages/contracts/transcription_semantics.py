"""Cross-field semantics for the provider-neutral transcription contracts.

Callers must validate structure against the matching JSON Schema first. These
validators cover relationships that Draft 2020-12 cannot express without
non-standard extensions.
"""

from collections.abc import Callable, Mapping, Sequence
from typing import Any


class SemanticValidationError(ValueError):
    """A structurally valid contract value violates a cross-field invariant."""


_RESERVED_PROVIDER_LANES = {
    "azure_speech_realtime": "realtime",
    "azure_openai_realtime": "realtime",
    "azure_speech_fast": "fast",
    "azure_openai_audio_transcription": "fast",
}


def _validate_provider_lane(provider_id: str, lane: str) -> None:
    reserved_lane = _RESERVED_PROVIDER_LANES.get(provider_id)
    if reserved_lane is not None and reserved_lane != lane:
        raise SemanticValidationError(
            "reserved provider_id does not match transcription lane"
        )


def validate_provider_capabilities_semantics(
    capabilities: Mapping[str, Any],
) -> None:
    """Validate reserved provider identities against their declared mode."""

    _validate_provider_lane(capabilities["provider_id"], capabilities["mode"])


def _validate_media_order(value: Mapping[str, Any]) -> None:
    if value["media_end_ms"] < value["media_start_ms"]:
        raise SemanticValidationError(
            "media_end_ms must not precede media_start_ms"
        )


def validate_live_caption_event_semantics(event: Mapping[str, Any]) -> None:
    """Validate cross-field semantics for one LiveCaptionEvent."""

    _validate_media_order(event)
    _validate_provider_lane(event["provider_id"], "realtime")


def validate_final_transcript_segment_semantics(
    segment: Mapping[str, Any],
    *,
    expected_fast_session_id: str | None = None,
) -> None:
    """Validate one final segment and, when supplied, its owning Fast run."""

    _validate_media_order(segment)
    _validate_provider_lane(segment["provider_id"], "fast")
    if (
        expected_fast_session_id is not None
        and segment["session_id"] != expected_fast_session_id
    ):
        raise SemanticValidationError(
            "final segment session_id does not match authoritative Fast run"
        )


def validate_meeting_context_event_semantics(event: Mapping[str, Any]) -> None:
    """Validate cross-field semantics for one MeetingContextEvent."""

    if (
        event["event_type"] == "screenshot"
        and event["payload"]["media_offset_ms"] != event["media_offset_ms"]
    ):
        raise SemanticValidationError(
            "screenshot payload offset must match event media_offset_ms"
        )


def validate_live_caption_sequence_semantics(
    events: Sequence[Mapping[str, Any]],
) -> None:
    """Validate stable identity and revision ordering for one live segment."""

    if not 1 <= len(events) <= 1000:
        raise SemanticValidationError(
            "live caption sequence must contain 1-1000 events"
        )
    stable_identity: tuple[Any, ...] | None = None
    previous_revision = -1
    final_seen = False
    for event in events:
        validate_live_caption_event_semantics(event)
        identity = tuple(
            event[key]
            for key in (
                "meeting_id",
                "session_id",
                "segment_id",
                "provider_id",
                "channel",
            )
        )
        stable_identity = stable_identity or identity
        if identity != stable_identity:
            raise SemanticValidationError("live segment identity changed")
        if event["revision"] <= previous_revision:
            raise SemanticValidationError(
                "live caption revisions must be strictly increasing"
            )
        if final_seen:
            raise SemanticValidationError("live caption event follows final revision")
        previous_revision = event["revision"]
        final_seen = event["status"] == "final"


def validate_transcription_lifecycle_semantics(
    lifecycle: Mapping[str, Any],
) -> None:
    """Validate relationships between lifecycle counters and identities."""

    realtime = lifecycle["realtime"]
    fast = lifecycle["fast"]
    _validate_provider_lane(realtime["provider_id"], "realtime")
    _validate_provider_lane(fast["provider_id"], "fast")
    if realtime["provider_id"] == fast["provider_id"]:
        raise SemanticValidationError(
            "realtime and Fast provider identities must differ"
        )
    for branch in (realtime, fast):
        if branch["retry"]["attempts"] > branch["retry"]["max_attempts"]:
            raise SemanticValidationError("retry attempts exceed policy")
        error = branch["last_error"]
        if error is not None and (
            error["meeting_id"] != lifecycle["meeting_id"]
            or error["session_id"] != branch["session_id"]
            or error["provider_id"] != branch["provider_id"]
            or error["pipeline"] != branch["pipeline"]
        ):
            raise SemanticValidationError(
                "error identity does not match its lifecycle"
            )
    if (
        realtime["backpressure"]["queued_frames"]
        > realtime["backpressure"]["capacity_frames"]
    ):
        raise SemanticValidationError("queued frames exceed capacity")
    if (
        realtime["metrics"]["reconnect_successes"]
        > realtime["metrics"]["reconnect_attempts"]
    ):
        raise SemanticValidationError("reconnect successes exceed attempts")


def _no_cross_field_semantics(_: Mapping[str, Any]) -> None:
    pass


def validate_transcription_error_semantics(error: Mapping[str, Any]) -> None:
    """Validate reserved provider identity against the error pipeline."""

    _validate_provider_lane(error["provider_id"], error["pipeline"])


_VALIDATORS: dict[str, Callable[[Mapping[str, Any]], None]] = {
    "provider-capabilities": validate_provider_capabilities_semantics,
    "live-caption-event": validate_live_caption_event_semantics,
    "final-transcript-segment": validate_final_transcript_segment_semantics,
    "meeting-context-event": validate_meeting_context_event_semantics,
    "speaker-identity-evidence": _no_cross_field_semantics,
    "transcription-error": validate_transcription_error_semantics,
    "transcription-lifecycle": validate_transcription_lifecycle_semantics,
}


def validate_transcription_semantics(
    contract_name: str,
    value: Mapping[str, Any],
) -> None:
    """Apply the reusable semantic validation stage for a v1 contract."""

    try:
        validator = _VALIDATORS[contract_name]
    except KeyError as exc:
        raise ValueError(f"unknown transcription contract: {contract_name}") from exc
    validator(value)
