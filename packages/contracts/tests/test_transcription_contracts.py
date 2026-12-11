import datetime as dt
import hashlib
import json
import re
import unittest
import uuid
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATHS = {
    "caption_channel": ROOT / "schemas" / "caption-channel-v1.schema.json",
    "live_caption_event": ROOT / "schemas" / "live-caption-event-v1.schema.json",
    "final_transcript_segment": ROOT / "schemas" / "final-transcript-segment-v1.schema.json",
    "speaker_identity_evidence": ROOT / "schemas" / "speaker-identity-evidence-v1.schema.json",
    "provider_capabilities": ROOT / "schemas" / "provider-capabilities-v1.schema.json",
    "transcription_error": ROOT / "schemas" / "transcription-error-v1.schema.json",
    "meeting_context_event": ROOT / "schemas" / "meeting-context-event-v1.schema.json",
    "transcription_metrics": ROOT / "schemas" / "transcription-metrics-v1.schema.json",
}
FIXTURE_PATHS = {
    "caption_channel_mic": ROOT / "fixtures" / "caption-channel-v1-mic.json",
    "caption_channel_app": ROOT / "fixtures" / "caption-channel-v1-app.json",
    "live_caption_partial": ROOT / "fixtures" / "live-caption-event-v1-partial.json",
    "live_caption_sequence": ROOT / "fixtures" / "live-caption-event-v1-revision-sequence.json",
    "final_segment": ROOT / "fixtures" / "final-transcript-segment-v1-valid.json",
    "final_segment_deterministic": (
        ROOT / "fixtures" / "final-transcript-segment-v1-deterministic.json"
    ),
    "identity_voiceprint": ROOT / "fixtures" / "speaker-identity-evidence-v1-voiceprint.json",
    "identity_diarization": ROOT / "fixtures" / "speaker-identity-evidence-v1-diarization.json",
    "capabilities_azure_speech": ROOT / "fixtures" / "provider-capabilities-v1-azure-speech.json",
    "capabilities_azure_openai_audio": (
        ROOT / "fixtures" / "provider-capabilities-v1-azure-openai-audio.json"
    ),
    "capabilities_azure_openai_realtime": (
        ROOT / "fixtures" / "provider-capabilities-v1-azure-openai-realtime.json"
    ),
    "capabilities_on_device": (
        ROOT / "fixtures" / "provider-capabilities-v1-on-device.json"
    ),
    "error_realtime": ROOT / "fixtures" / "transcription-error-v1-realtime.json",
    "error_fast": ROOT / "fixtures" / "transcription-error-v1-fast.json",
    "context_event": ROOT / "fixtures" / "meeting-context-event-v1-valid.json",
    "metrics_realtime": ROOT / "fixtures" / "transcription-metrics-v1-realtime.json",
    "metrics_fast": ROOT / "fixtures" / "transcription-metrics-v1-fast.json",
}

UUID45_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[45][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)
SPEAKER_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
# A speaker tag is session-local by contract, but the charset above happily
# accepts a UUID (hex plus hyphens, 36 <= 64 chars). Excluded explicitly so a
# person_id cannot be laundered through the field the schema says is not one.
UUID_SHAPE_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-5][0-9a-fA-F]{3}"
    r"-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}$"
)

PROVIDER_IDS = {"azure_speech", "azure_openai_audio", "azure_openai_realtime", "on_device"}
AZURE_PROVIDER_IDS = {"azure_speech", "azure_openai_audio", "azure_openai_realtime"}


def _declared_provider_limits() -> dict[str, int]:
    """Largest media duration each provider declares it accepts, in milliseconds.

    Read from the capability fixtures rather than written here, so the bound
    below tracks a provider's declared limit instead of a second copy of it.

    That is only half the story, and the other half is deliberate: raising a
    declared limit is *not* silent, because
    `test_azure_fast_limits_are_conservative_and_flagged_unverified` pins the
    Azure Fast values against `AZURE_FAST_MAX_*` and fails first. A number
    carrying `limits_verified: false` should be hard to raise by accident.

    What none of this can do is tell you whether 7200 is correct. Every
    occurrence of it in this repository -- fixture, three schema descriptions,
    the README, and the constants above -- descends from one value that was
    chosen, not measured. The fixture is the citation, and the tests are built
    on the fixture, so no test here can check it. Only a captured response from
    the live service can, which is exactly what `limits_verified` records.
    """
    limits: dict[str, int] = {}
    for key, path in FIXTURE_PATHS.items():
        if not key.startswith("capabilities_"):
            continue
        doc = json.loads(path.read_text(encoding="utf-8"))
        limits[doc["provider_id"]] = doc["max_audio_duration_seconds"] * 1000
    return limits


PROVIDER_MAX_MEDIA_MS = _declared_provider_limits()
REALTIME_SOURCES = {
    "azure_speech_realtime",
    "azure_openai_realtime_audio",
    "on_device_streaming",
}
FAST_SOURCE = "azure_speech_fast_transcription"
CAPTION_CHANNEL_IDS = {"mic", "app"}
PATHS = {"realtime", "fast"}
ERROR_CODES = {
    "auth",
    "quota",
    "rate_limited",
    "network",
    "audio_format",
    "service",
    "internal",
}
IDENTITY_METHODS = {"diarization", "voiceprint", "manual"}
DISPLAY_LABELS_THAT_MUST_NOT_BE_CHANNEL_IDS = {"Me", "Meeting", "Remote", "我", "对方"}
CONTEXT_KINDS = {
    "quick_note",
    "decision",
    "action_item",
    "question",
    "highlight",
    "participant_change",
    "ocr_note",
}
REALTIME_METRIC_KEYS = {
    "first_token_latency_ms",
    "final_latency_ms",
    "reconnect_attempts",
    "reconnect_successes",
    "dropped_frame_rate",
}
FAST_METRIC_KEYS = {
    "transcription_duration_ms",
    "failure_rate",
    "retry_count_429",
    "retry_count_5xx",
}
# A silent cross-path fallback is the failure mode this contract set exists to
# prevent, so no schema may offer a field that expresses one.
FORBIDDEN_FALLBACK_TOKENS = (
    "fallback",
    "fall_back",
    "failover",
    "fail_over",
    "degrade_to",
    "escalate_to",
    "retry_on_other_path",
)

AZURE_FAST_MAX_DURATION_SECONDS = 7200
AZURE_FAST_MAX_BYTES = 262144000


def _require_keys(
    payload: dict[str, Any],
    required: set[str],
    label: str,
    optional: set[str] | None = None,
) -> None:
    missing = required - payload.keys()
    extras = set(payload.keys()) - (required | (optional or set()))
    if missing:
        raise AssertionError(f"{label} missing fields: {sorted(missing)}")
    if extras:
        raise AssertionError(f"{label} unknown fields: {sorted(extras)}")


def _as_uuid(value: Any, field: str) -> str:
    """A UUIDv4 (randomly minted) or UUIDv5 (deterministically name-derived).

    The version nibble is left meaningful rather than pinned: a producer whose
    identity is a hash of its input should be able to say so with uuid5 instead
    of reshaping the digest into v4 clothing.
    """
    if not isinstance(value, str):
        raise AssertionError(f"{field} must be UUIDv4 or UUIDv5")
    try:
        text = str(uuid.UUID(value))
    except ValueError as exc:
        raise AssertionError(f"{field} must be UUIDv4 or UUIDv5") from exc
    if not UUID45_RE.fullmatch(text):
        raise AssertionError(f"{field} must be UUIDv4 or UUIDv5")
    return text


def _as_timestamp(value: Any, field: str) -> None:
    if not isinstance(value, str):
        raise AssertionError(f"{field} must be timestamp")
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise AssertionError(f"{field} must be timestamp") from exc
    if parsed.tzinfo is None:
        raise AssertionError(f"{field} must include offset")


def _as_non_negative_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise AssertionError(f"{field} must be non-negative int")
    return value


def _as_bool(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise AssertionError(f"{field} must be boolean")
    return value


def _as_unit_interval(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AssertionError(f"{field} must be a number in [0, 1]")
    if not 0.0 <= float(value) <= 1.0:
        raise AssertionError(f"{field} must be a number in [0, 1]")
    return float(value)


def _as_version(payload: dict[str, Any], label: str) -> None:
    if payload.get("version") != 1 or isinstance(payload.get("version"), bool):
        raise AssertionError(f"{label} version must be 1")


def _as_enum(value: Any, allowed: set[str], field: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise AssertionError(f"{field} must be one of {sorted(allowed)}")
    return value


def _as_speaker_tag(value: Any, field: str) -> str:
    if not isinstance(value, str) or not SPEAKER_TAG_RE.fullmatch(value):
        raise AssertionError(f"{field} must be a session-local speaker tag")
    if UUID_SHAPE_RE.fullmatch(value):
        raise AssertionError(f"{field} must not be a person-shaped identifier")
    return value


def _as_caption_channel_id(value: Any, field: str) -> str:
    return _as_enum(value, CAPTION_CHANNEL_IDS, field)


def _as_text(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise AssertionError(f"{field} must be a string")
    return value


def _validate_caption_channel(payload: Any) -> None:
    required = {"version", "channel_id"}
    if not isinstance(payload, dict):
        raise AssertionError("caption channel must be an object")
    _require_keys(payload, required, "caption channel")
    _as_version(payload, "caption channel")
    _as_caption_channel_id(payload["channel_id"], "channel_id")


def _validate_live_caption_event(
    payload: Any, expected_meeting_id: str | None = None
) -> None:
    required = {
        "version",
        "meeting_id",
        "segment_id",
        "revision",
        "is_final",
        "authority",
        "source",
        "provider_id",
        "media_offset_ms",
        "duration_ms",
        "text",
        "emitted_at",
    }
    optional = {"speaker_tag", "channel_id"}
    if not isinstance(payload, dict):
        raise AssertionError("live caption event must be an object")
    _require_keys(payload, required, "live caption event", optional)
    _as_version(payload, "live caption event")
    meeting_id = _as_uuid(payload["meeting_id"], "meeting_id")
    if expected_meeting_id and meeting_id != expected_meeting_id:
        raise AssertionError("meeting_id mismatch")
    _as_uuid(payload["segment_id"], "segment_id")
    _as_non_negative_int(payload["revision"], "revision")
    _as_bool(payload["is_final"], "is_final")
    if payload["authority"] != "provisional":
        raise AssertionError("live caption authority must be provisional")
    _as_enum(payload["source"], REALTIME_SOURCES, "source")
    _as_enum(payload["provider_id"], PROVIDER_IDS, "provider_id")
    _as_non_negative_int(payload["media_offset_ms"], "media_offset_ms")
    _as_non_negative_int(payload["duration_ms"], "duration_ms")
    if "channel_id" in payload:
        _as_caption_channel_id(payload["channel_id"], "channel_id")
    _as_text(payload["text"], "text")
    _as_timestamp(payload["emitted_at"], "emitted_at")
    if "speaker_tag" in payload:
        _as_speaker_tag(payload["speaker_tag"], "speaker_tag")


def _validate_final_transcript_segment(
    payload: Any, expected_meeting_id: str | None = None
) -> None:
    required = {
        "version",
        "meeting_id",
        "segment_id",
        "authority",
        "source",
        "provider_id",
        "start_ms",
        "end_ms",
        "text",
        "produced_at",
    }
    optional = {"confidence", "speaker_tag"}
    if not isinstance(payload, dict):
        raise AssertionError("final transcript segment must be an object")
    _require_keys(payload, required, "final transcript segment", optional)
    _as_version(payload, "final transcript segment")
    meeting_id = _as_uuid(payload["meeting_id"], "meeting_id")
    if expected_meeting_id and meeting_id != expected_meeting_id:
        raise AssertionError("meeting_id mismatch")
    _as_uuid(payload["segment_id"], "segment_id")
    if payload["authority"] != "authoritative":
        raise AssertionError("final transcript authority must be authoritative")
    if payload["source"] != FAST_SOURCE:
        raise AssertionError("final transcript source must be the fast path")
    provider_id = _as_enum(payload["provider_id"], PROVIDER_IDS, "provider_id")
    start_ms = _as_non_negative_int(payload["start_ms"], "start_ms")
    end_ms = _as_non_negative_int(payload["end_ms"], "end_ms")
    if end_ms < start_ms:
        raise AssertionError("end_ms must be >= start_ms")
    # An offset past the media the provider says it accepts is not a timestamp.
    # This is the one bound the contracts can put on a wire-unit mistake: the
    # schema never names a provider's field names, so it cannot check that the
    # right key was read, but reading a 100ns tick count as milliseconds
    # inflates every offset by 10000x and lands here.
    if end_ms > PROVIDER_MAX_MEDIA_MS[provider_id]:
        raise AssertionError("end_ms exceeds the media duration provider_id accepts")
    _as_text(payload["text"], "text")
    _as_timestamp(payload["produced_at"], "produced_at")
    if "confidence" in payload:
        _as_unit_interval(payload["confidence"], "confidence")
    if "speaker_tag" in payload:
        _as_speaker_tag(payload["speaker_tag"], "speaker_tag")


def _validate_speaker_identity_evidence(
    payload: Any, expected_meeting_id: str | None = None
) -> None:
    required = {
        "version",
        "meeting_id",
        "evidence_id",
        "speaker_tag",
        "person_id",
        "method",
        "confidence",
        "confirmed_by_human",
        "observed_at",
    }
    optional = {"note"}
    if not isinstance(payload, dict):
        raise AssertionError("speaker identity evidence must be an object")
    _require_keys(payload, required, "speaker identity evidence", optional)
    _as_version(payload, "speaker identity evidence")
    meeting_id = _as_uuid(payload["meeting_id"], "meeting_id")
    if expected_meeting_id and meeting_id != expected_meeting_id:
        raise AssertionError("meeting_id mismatch")
    _as_uuid(payload["evidence_id"], "evidence_id")
    _as_uuid(payload["person_id"], "person_id")
    _as_speaker_tag(payload["speaker_tag"], "speaker_tag")
    method = _as_enum(payload["method"], IDENTITY_METHODS, "method")
    _as_unit_interval(payload["confidence"], "confidence")
    confirmed = _as_bool(payload["confirmed_by_human"], "confirmed_by_human")
    if method == "diarization" and confirmed:
        raise AssertionError("diarization evidence can never be human-confirmed")
    _as_timestamp(payload["observed_at"], "observed_at")
    if "note" in payload:
        _as_text(payload["note"], "note")


def _validate_provider_capabilities(payload: Any) -> None:
    required = {
        "version",
        "provider_id",
        "supports_realtime",
        "supports_fast_transcription",
        "supports_diarization",
        "supports_speaker_identification",
        "max_audio_duration_seconds",
        "max_audio_bytes",
        "limits_verified",
    }
    if not isinstance(payload, dict):
        raise AssertionError("provider capabilities must be an object")
    _require_keys(payload, required, "provider capabilities")
    _as_version(payload, "provider capabilities")
    _as_enum(payload["provider_id"], PROVIDER_IDS, "provider_id")
    for flag in (
        "supports_realtime",
        "supports_fast_transcription",
        "supports_diarization",
        "supports_speaker_identification",
        "limits_verified",
    ):
        _as_bool(payload[flag], flag)
    duration = _as_non_negative_int(
        payload["max_audio_duration_seconds"], "max_audio_duration_seconds"
    )
    size = _as_non_negative_int(payload["max_audio_bytes"], "max_audio_bytes")
    if duration < 1 or size < 1:
        raise AssertionError("provider limits must be positive")


def _validate_transcription_error(
    payload: Any, expected_meeting_id: str | None = None
) -> None:
    required = {
        "version",
        "meeting_id",
        "error_id",
        "code",
        "retryable",
        "provider_id",
        "path",
        "message",
        "occurred_at",
    }
    optional = {"retry_after_ms"}
    if not isinstance(payload, dict):
        raise AssertionError("transcription error must be an object")
    _require_keys(payload, required, "transcription error", optional)
    _as_version(payload, "transcription error")
    meeting_id = _as_uuid(payload["meeting_id"], "meeting_id")
    if expected_meeting_id and meeting_id != expected_meeting_id:
        raise AssertionError("meeting_id mismatch")
    _as_uuid(payload["error_id"], "error_id")
    _as_enum(payload["code"], ERROR_CODES, "code")
    _as_bool(payload["retryable"], "retryable")
    _as_enum(payload["provider_id"], PROVIDER_IDS, "provider_id")
    _as_enum(payload["path"], PATHS, "path")
    _as_text(payload["message"], "message")
    _as_timestamp(payload["occurred_at"], "occurred_at")
    if "retry_after_ms" in payload:
        _as_non_negative_int(payload["retry_after_ms"], "retry_after_ms")


def _validate_meeting_context_event(
    payload: Any, expected_meeting_id: str | None = None
) -> None:
    required = {
        "version",
        "meeting_id",
        "context_id",
        "media_offset_ms",
        "kind",
        "payload",
        "created_at",
    }
    if not isinstance(payload, dict):
        raise AssertionError("meeting context event must be an object")
    optional = {"range_start_ms", "range_end_ms"}
    _require_keys(payload, required, "meeting context event", optional)
    _as_version(payload, "meeting context event")
    meeting_id = _as_uuid(payload["meeting_id"], "meeting_id")
    if expected_meeting_id and meeting_id != expected_meeting_id:
        raise AssertionError("meeting_id mismatch")
    _as_uuid(payload["context_id"], "context_id")
    _as_non_negative_int(payload["media_offset_ms"], "media_offset_ms")
    has_start = "range_start_ms" in payload
    has_end = "range_end_ms" in payload
    if has_start != has_end:
        raise AssertionError("range_start_ms and range_end_ms must appear together")
    if has_start:
        start = _as_non_negative_int(payload["range_start_ms"], "range_start_ms")
        end = _as_non_negative_int(payload["range_end_ms"], "range_end_ms")
        if end < start:
            raise AssertionError("range_end_ms must be >= range_start_ms")
    _as_enum(payload["kind"], CONTEXT_KINDS, "kind")
    if not isinstance(payload["payload"], dict):
        raise AssertionError("payload must be an object")
    _as_timestamp(payload["created_at"], "created_at")


def _validate_transcription_metrics(
    payload: Any, expected_meeting_id: str | None = None
) -> None:
    required = {
        "version",
        "meeting_id",
        "provider_id",
        "path",
        "window_started_at",
        "window_ended_at",
    }
    optional = {"realtime", "fast"}
    if not isinstance(payload, dict):
        raise AssertionError("transcription metrics must be an object")
    _require_keys(payload, required, "transcription metrics", optional)
    _as_version(payload, "transcription metrics")
    meeting_id = _as_uuid(payload["meeting_id"], "meeting_id")
    if expected_meeting_id and meeting_id != expected_meeting_id:
        raise AssertionError("meeting_id mismatch")
    _as_enum(payload["provider_id"], PROVIDER_IDS, "provider_id")
    path = _as_enum(payload["path"], PATHS, "path")
    _as_timestamp(payload["window_started_at"], "window_started_at")
    _as_timestamp(payload["window_ended_at"], "window_ended_at")
    if path == "realtime":
        if "fast" in payload:
            raise AssertionError("realtime metrics must not carry fast-path metrics")
        realtime = payload.get("realtime")
        if not isinstance(realtime, dict):
            raise AssertionError("realtime metrics require a realtime block")
        _require_keys(realtime, REALTIME_METRIC_KEYS, "realtime metrics")
        _as_non_negative_int(realtime["first_token_latency_ms"], "first_token_latency_ms")
        _as_non_negative_int(realtime["final_latency_ms"], "final_latency_ms")
        attempts = _as_non_negative_int(realtime["reconnect_attempts"], "reconnect_attempts")
        successes = _as_non_negative_int(
            realtime["reconnect_successes"], "reconnect_successes"
        )
        if successes > attempts:
            raise AssertionError("reconnect_successes cannot exceed reconnect_attempts")
        _as_unit_interval(realtime["dropped_frame_rate"], "dropped_frame_rate")
    else:
        if "realtime" in payload:
            raise AssertionError("fast metrics must not carry realtime-path metrics")
        fast = payload.get("fast")
        if not isinstance(fast, dict):
            raise AssertionError("fast metrics require a fast block")
        _require_keys(fast, FAST_METRIC_KEYS, "fast metrics")
        _as_non_negative_int(fast["transcription_duration_ms"], "transcription_duration_ms")
        _as_unit_interval(fast["failure_rate"], "failure_rate")
        _as_non_negative_int(fast["retry_count_429"], "retry_count_429")
        _as_non_negative_int(fast["retry_count_5xx"], "retry_count_5xx")


def _schema_text(schema: Any) -> str:
    return json.dumps(schema, ensure_ascii=False).lower()


def _property_names(schema: dict[str, Any]) -> set[str]:
    names: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            properties = node.get("properties")
            if isinstance(properties, dict):
                names.update(properties.keys())
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(schema)
    return names


class TranscriptionContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.schemas = {
            key: json.loads(path.read_text(encoding="utf-8"))
            for key, path in SCHEMA_PATHS.items()
        }
        cls.fixtures = {
            key: json.loads(path.read_text(encoding="utf-8"))
            for key, path in FIXTURE_PATHS.items()
        }

    def test_schema_metadata_and_version_pinning(self):
        for key, schema in self.schemas.items():
            with self.subTest(schema=key):
                self.assertEqual(
                    schema["$schema"], "https://json-schema.org/draft/2020-12/schema"
                )
                self.assertEqual(schema["type"], "object")
                self.assertFalse(schema.get("additionalProperties", True))
                self.assertEqual(schema["properties"]["version"]["const"], 1)
                self.assertIn("version", schema["required"])

        self.assertEqual(
            set(self.schemas["caption_channel"]["properties"]["channel_id"]["enum"]),
            CAPTION_CHANNEL_IDS,
        )

        for key in (
            "live_caption_event",
            "final_transcript_segment",
            "speaker_identity_evidence",
            "transcription_error",
            "meeting_context_event",
            "transcription_metrics",
        ):
            with self.subTest(schema=key):
                meeting_id = self.schemas[key]["properties"]["meeting_id"]
                self.assertEqual(meeting_id["pattern"], UUID45_RE.pattern)
                self.assertIn("meeting_id", self.schemas[key]["required"])

        for key, field in (
            ("live_caption_event", "media_offset_ms"),
            ("live_caption_event", "duration_ms"),
            ("final_transcript_segment", "start_ms"),
            ("final_transcript_segment", "end_ms"),
            ("meeting_context_event", "media_offset_ms"),
        ):
            with self.subTest(schema=key, field=field):
                prop = self.schemas[key]["properties"][field]
                self.assertEqual(prop["type"], "integer")
                self.assertEqual(prop["minimum"], 0)

        for key, field in (
            ("live_caption_event", "emitted_at"),
            ("final_transcript_segment", "produced_at"),
            ("speaker_identity_evidence", "observed_at"),
            ("transcription_error", "occurred_at"),
            ("meeting_context_event", "created_at"),
            ("transcription_metrics", "window_started_at"),
            ("transcription_metrics", "window_ended_at"),
        ):
            with self.subTest(schema=key, field=field):
                self.assertEqual(
                    self.schemas[key]["properties"][field]["format"], "date-time"
                )

    def test_fixtures_satisfy_contract(self):
        meeting_id = self.fixtures["live_caption_partial"]["meeting_id"]
        _validate_caption_channel(self.fixtures["caption_channel_mic"])
        _validate_caption_channel(self.fixtures["caption_channel_app"])
        _validate_live_caption_event(
            self.fixtures["live_caption_partial"], expected_meeting_id=meeting_id
        )
        for event in self.fixtures["live_caption_sequence"]:
            _validate_live_caption_event(event, expected_meeting_id=meeting_id)
        _validate_final_transcript_segment(
            self.fixtures["final_segment"], expected_meeting_id=meeting_id
        )
        _validate_speaker_identity_evidence(
            self.fixtures["identity_voiceprint"], expected_meeting_id=meeting_id
        )
        _validate_speaker_identity_evidence(
            self.fixtures["identity_diarization"], expected_meeting_id=meeting_id
        )
        for key in (
            "capabilities_azure_speech",
            "capabilities_azure_openai_audio",
            "capabilities_azure_openai_realtime",
        ):
            _validate_provider_capabilities(self.fixtures[key])
        _validate_transcription_error(
            self.fixtures["error_realtime"], expected_meeting_id=meeting_id
        )
        _validate_transcription_error(
            self.fixtures["error_fast"], expected_meeting_id=meeting_id
        )
        _validate_meeting_context_event(
            self.fixtures["context_event"], expected_meeting_id=meeting_id
        )
        _validate_transcription_metrics(
            self.fixtures["metrics_realtime"], expected_meeting_id=meeting_id
        )
        _validate_transcription_metrics(
            self.fixtures["metrics_fast"], expected_meeting_id=meeting_id
        )

    def test_realtime_and_fast_paths_stay_decoupled(self):
        error_schema = self.schemas["transcription_error"]
        self.assertIn("path", error_schema["required"])
        self.assertEqual(
            set(error_schema["properties"]["path"]["enum"]), PATHS
        )
        self.assertIn(
            "must never silently fall back",
            error_schema["description"].lower(),
        )

        for key, schema in self.schemas.items():
            haystack = _schema_text(schema)
            for name in _property_names(schema):
                for token in FORBIDDEN_FALLBACK_TOKENS:
                    with self.subTest(schema=key, field=name, token=token):
                        self.assertNotIn(token, name.lower())
            for token in ("fallback_path", "fallback_provider_id", "fallback_to"):
                with self.subTest(schema=key, token=token):
                    self.assertNotIn(token, haystack)

        for key in ("error_realtime", "error_fast"):
            fixture = self.fixtures[key]
            expected = "realtime" if key == "error_realtime" else "fast"
            self.assertEqual(fixture["path"], expected)

        orphaned = dict(self.fixtures["error_realtime"])
        orphaned.pop("path")
        with self.assertRaises(AssertionError):
            _validate_transcription_error(orphaned)

        smuggled = dict(self.fixtures["error_realtime"])
        smuggled["fallback_path"] = "fast"
        with self.assertRaises(AssertionError):
            _validate_transcription_error(smuggled)

        mixed = dict(self.fixtures["metrics_realtime"])
        mixed["fast"] = dict(self.fixtures["metrics_fast"]["fast"])
        with self.assertRaises(AssertionError):
            _validate_transcription_metrics(mixed)

    def test_realtime_captions_are_never_authoritative(self):
        caption_schema = self.schemas["live_caption_event"]
        segment_schema = self.schemas["final_transcript_segment"]
        self.assertEqual(caption_schema["properties"]["authority"]["const"], "provisional")
        self.assertEqual(
            segment_schema["properties"]["authority"]["const"], "authoritative"
        )
        self.assertEqual(
            set(caption_schema["properties"]["source"]["enum"]), REALTIME_SOURCES
        )
        self.assertEqual(segment_schema["properties"]["source"]["const"], FAST_SOURCE)
        self.assertIn("authority", caption_schema["required"])
        self.assertIn("authority", segment_schema["required"])
        self.assertIn("never the authoritative transcript", caption_schema["description"])

        promoted = dict(self.fixtures["live_caption_partial"])
        promoted["authority"] = "authoritative"
        with self.assertRaises(AssertionError):
            _validate_live_caption_event(promoted)

        demoted = dict(self.fixtures["final_segment"])
        demoted["source"] = "azure_speech_realtime"
        with self.assertRaises(AssertionError):
            _validate_final_transcript_segment(demoted)

    def test_caption_channels_are_stable_tokens_not_display_labels(self):
        channel_schema = self.schemas["caption_channel"]
        live_schema = self.schemas["live_caption_event"]
        self.assertEqual(
            channel_schema["$id"],
            "https://aimeetings.local/contracts/caption-channel-v1.schema.json",
        )
        self.assertEqual(
            set(channel_schema["properties"]["channel_id"]["enum"]),
            CAPTION_CHANNEL_IDS,
        )
        self.assertEqual(
            set(live_schema["properties"]["channel_id"]["enum"]),
            CAPTION_CHANNEL_IDS,
        )
        self.assertNotIn("channel_id", live_schema["required"])
        self.assertNotIn("display_label", _property_names(channel_schema))
        self.assertIn("never localized display strings", channel_schema["description"])
        self.assertIn(
            "never a localized display label",
            live_schema["properties"]["channel_id"]["description"],
        )

        emitted = dict(self.fixtures["live_caption_partial"])
        emitted["channel_id"] = "app"
        _validate_live_caption_event(emitted, expected_meeting_id=emitted["meeting_id"])

        for label in DISPLAY_LABELS_THAT_MUST_NOT_BE_CHANNEL_IDS:
            with self.subTest(display_label=label):
                channel = dict(self.fixtures["caption_channel_mic"])
                channel["channel_id"] = label
                with self.assertRaises(AssertionError):
                    _validate_caption_channel(channel)

                caption = dict(self.fixtures["live_caption_partial"])
                caption["channel_id"] = label
                with self.assertRaises(AssertionError):
                    _validate_live_caption_event(caption)

    def test_segment_end_is_absolute_never_a_duration(self):
        """Reject the converter bug the repo's other Azure parser makes possible.

        `apps/android/.../AzureSpeechBatchTranscriber.kt:61-62` reads Azure's
        `offsetMilliseconds` + `durationMilliseconds` and computes the end as
        `offset + duration`. A port that assigns the raw duration to `end_ms`
        instead produces `end_ms < start_ms`, which every `minimum: 0` in the
        schema accepts — JSON Schema cannot express a cross-field ordering, so
        the invariant lives only in `_validate_final_transcript_segment`.

        That check was **inert** before this test: severing
        `if end_ms < start_ms` left all 18 tests green, because no fixture ever
        exercised an out-of-order segment. This supplies the missing input.
        """
        schema = self.schemas["final_transcript_segment"]
        self.assertNotIn("allOf", schema)
        self.assertNotIn("if", schema)

        valid = self.fixtures["final_segment"]
        self.assertGreater(valid["end_ms"], valid["start_ms"])

        duration_as_end = dict(valid)
        duration_as_end["end_ms"] = valid["end_ms"] - valid["start_ms"]
        self.assertLess(duration_as_end["end_ms"], duration_as_end["start_ms"])
        with self.assertRaises(AssertionError):
            _validate_final_transcript_segment(duration_as_end)

        equal_bounds = dict(valid)
        equal_bounds["end_ms"] = equal_bounds["start_ms"]
        _validate_final_transcript_segment(equal_bounds)

    def test_every_provider_declares_a_media_limit(self):
        """The per-provider bound must not silently skip an unlisted provider.

        `PROVIDER_MAX_MEDIA_MS` is built from the capability fixtures, so a
        provider added to `PROVIDER_IDS` without a fixture would make the bound
        below raise `KeyError` rather than enforce. Pinning the coverage keeps
        the failure at "you forgot a fixture" instead of somewhere downstream.
        """
        self.assertEqual(set(PROVIDER_MAX_MEDIA_MS), PROVIDER_IDS)
        for provider_id, limit_ms in PROVIDER_MAX_MEDIA_MS.items():
            self.assertGreater(limit_ms, 0, provider_id)

    def test_segment_offsets_cannot_exceed_the_declared_provider_limit(self):
        """Bound the one part of a wire-unit mistake the contracts can see.

        Raised by session `87731e31`: the contracts name no Azure field, so
        they cannot corroborate that the right key was read, and a segment
        built from a wrong key is still well-formed, schema-valid and
        ordering-valid -- contract validity is orthogonal to timing
        correctness. That is true of the *identity* of the key. It is not true
        of its *magnitude*: Azure also reports durations in 100ns ticks, and
        reading a tick count as milliseconds multiplies every offset by 10000.

        Measured before this guard existed: a 1.5s phrase read as ticks becomes
        `end_ms = 15_000_000` -- 4.17 hours -- and `_validate_final_transcript_segment`
        accepted it. `azure_speech` declares it accepts 7200s, so the bad value
        overshoots the provider's own declared limit by 2.1x. Any phrase longer
        than 0.72s is caught this way; shorter ones are not, so this narrows the
        window rather than closing it, and a captured live response is still the
        only thing that verifies the key names.
        """
        valid = self.fixtures["final_segment"]
        limit_ms = PROVIDER_MAX_MEDIA_MS[valid["provider_id"]]

        ticks_read_as_ms = dict(valid)
        ticks_read_as_ms["start_ms"] = 0
        ticks_read_as_ms["end_ms"] = 15_000_000
        self.assertGreater(ticks_read_as_ms["end_ms"], limit_ms)
        with self.assertRaises(AssertionError):
            _validate_final_transcript_segment(ticks_read_as_ms)

        at_limit = dict(valid)
        at_limit["start_ms"] = 0
        at_limit["end_ms"] = limit_ms
        _validate_final_transcript_segment(at_limit)

        one_past = dict(at_limit)
        one_past["end_ms"] = limit_ms + 1
        with self.assertRaises(AssertionError):
            _validate_final_transcript_segment(one_past)

    def test_stated_invariants_are_enforced_not_merely_written(self):
        """Supply inputs for guards a mutation sweep proved carried no information.

        Severing each `raise` below one at a time left the whole suite green,
        because every fixture is well-formed and nothing ever fed the negative
        case. These are not defensive plumbing -- each one is an invariant this
        PR's description states as a product guarantee, so an inert guard here
        means the guarantee was never actually checked.

        The fast/realtime pair is the sharpest illustration: the validator
        rejects a realtime payload carrying a `fast` block *and* a fast payload
        carrying a `realtime` block, but only the first direction was exercised.
        One half of a symmetric invariant was load-bearing and the other was
        decoration, and nothing in a green run distinguished them.
        """
        other_meeting = "99999999-9999-4999-8999-999999999999"

        # version pinning (_as_version)
        wrong_version = dict(self.fixtures["final_segment"])
        wrong_version["version"] = 2
        with self.assertRaises(AssertionError):
            _validate_final_transcript_segment(wrong_version)

        # finals are authoritative by construction, not by convention
        demoted = dict(self.fixtures["final_segment"])
        demoted["authority"] = "provisional"
        with self.assertRaises(AssertionError):
            _validate_final_transcript_segment(demoted)

        # speaker tags stay session-local: a person-shaped id must not pass
        person_shaped = dict(self.fixtures["final_segment"])
        person_shaped["speaker_tag"] = "11111111-1111-4111-8111-111111111111"
        with self.assertRaises(AssertionError):
            _validate_final_transcript_segment(person_shaped)

        # cross-payload meeting_id consistency
        with self.assertRaises(AssertionError):
            _validate_final_transcript_segment(
                self.fixtures["final_segment"], expected_meeting_id=other_meeting
            )
        with self.assertRaises(AssertionError):
            _validate_transcription_metrics(
                self.fixtures["metrics_fast"], expected_meeting_id=other_meeting
            )

        # a limit of zero is not a limit
        zero_limit = dict(self.fixtures["capabilities_azure_speech"])
        zero_limit["max_audio_bytes"] = 0
        with self.assertRaises(AssertionError):
            _validate_provider_capabilities(zero_limit)

        # the untested half of the path-decoupling invariant
        fast_with_realtime = dict(self.fixtures["metrics_fast"])
        fast_with_realtime["realtime"] = dict(self.fixtures["metrics_realtime"]["realtime"])
        with self.assertRaises(AssertionError):
            _validate_transcription_metrics(fast_with_realtime)

        fast_without_fast = dict(self.fixtures["metrics_fast"])
        fast_without_fast.pop("fast")
        with self.assertRaises(AssertionError):
            _validate_transcription_metrics(fast_without_fast)

    def test_speaker_tag_pattern_structurally_excludes_person_ids(self):
        """The charset alone did not enforce the sentence the schema ships.

        `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$` accepts a UUIDv4 -- hex plus hyphens,
        36 characters, well inside 64. So every schema carrying `speaker_tag`
        described it as "never a cross-meeting identity ... must not be treated
        as a person_id" while accepting a person_id verbatim. Prose, not
        structure. Each schema now carries an explicit `not`/`pattern` and the
        validator rejects the shape, so the guarantee is checkable.
        """
        person_id = "11111111-1111-4111-8111-111111111111"
        carriers = [
            "live_caption_event",
            "final_transcript_segment",
            "speaker_identity_evidence",
        ]
        for key in carriers:
            schema = self.schemas[key]
            prop = schema["properties"]["speaker_tag"]
            with self.subTest(schema=key):
                self.assertTrue(
                    re.fullmatch(prop["pattern"], person_id),
                    "the charset is expected to still admit it on its own",
                )
                excluded = prop["not"]["pattern"]
                self.assertTrue(re.fullmatch(excluded, person_id))
                self.assertIsNone(re.fullmatch(excluded, "speaker-1"))

        with self.assertRaises(AssertionError):
            _as_speaker_tag(person_id, "speaker_tag")
        # The charset branch needs its own input: a person_id trips the new
        # UUID guard and would leave the original check untested again.
        for illegal in ("-speaker", "speaker/1", "", "s" * 65, " Speaker 1"):
            with self.subTest(tag=illegal), self.assertRaises(AssertionError):
                _as_speaker_tag(illegal, "speaker_tag")
        self.assertEqual(_as_speaker_tag("speaker-1", "speaker_tag"), "speaker-1")
        # A spaced "Speaker 1" is a display label, not this field. Three places
        # outside this package already reject it, all predating these contracts:
        # LiveCaptionEvent.sanitizedSpeakerTag drops it (its charset is letter |
        # number | "_" | "-"), and control_api answers invalid_speaker_tag
        # (tests/test_control_api.py:784 and :2611). Admitting it here would put
        # the schema in disagreement with shipped enforcement in two other
        # layers, and a spaced tag reaching the macOS panel renders an English
        # "Speaker 1" in a Chinese UI, which TimedTranscriptPanelTests forbids.
        for label_not_tag in ("Speaker 1", "Speaker 2", "Speaker A"):
            with self.subTest(tag=label_not_tag), self.assertRaises(AssertionError):
                _as_speaker_tag(label_not_tag, "speaker_tag")

    def test_caption_revisions_are_monotonic_and_final_supersedes_partials(self):
        sequence = self.fixtures["live_caption_sequence"]
        self.assertGreaterEqual(len(sequence), 3)
        segment_ids = {event["segment_id"] for event in sequence}
        self.assertEqual(len(segment_ids), 1, "sequence must describe one segment")

        revisions = [event["revision"] for event in sequence]
        self.assertEqual(revisions, sorted(revisions))
        self.assertEqual(len(set(revisions)), len(revisions))

        finals = [event for event in sequence if event["is_final"]]
        self.assertEqual(len(finals), 1, "exactly one final per segment")
        final = finals[0]
        self.assertEqual(final["revision"], max(revisions))
        for event in sequence:
            if event is final:
                continue
            self.assertLess(event["revision"], final["revision"])

        caption_schema = self.schemas["live_caption_event"]
        for field in ("segment_id", "revision", "is_final"):
            self.assertIn(field, caption_schema["required"])
        self.assertEqual(caption_schema["properties"]["revision"]["minimum"], 0)

    def test_speaker_tags_are_session_local_only(self):
        caption_schema = self.schemas["live_caption_event"]
        tag_description = caption_schema["properties"]["speaker_tag"]["description"]
        self.assertIn("session-local", tag_description.lower())
        self.assertIn("never a cross-meeting identity", tag_description.lower())
        self.assertNotIn("speaker_tag", caption_schema["required"])

        for key in ("live_caption_event", "final_transcript_segment"):
            with self.subTest(schema=key):
                self.assertNotIn("person_id", _property_names(self.schemas[key]))

        leaked = dict(self.fixtures["live_caption_partial"])
        leaked["person_id"] = "44444444-4444-4444-8444-444444444444"
        with self.assertRaises(AssertionError):
            _validate_live_caption_event(leaked)

    def test_diarization_alone_cannot_confirm_identity(self):
        schema = self.schemas["speaker_identity_evidence"]
        self.assertIn("confirmed_by_human", schema["required"])
        self.assertEqual(set(schema["properties"]["method"]["enum"]), IDENTITY_METHODS)
        self.assertIn(
            "diarization alone can never produce a confirmed identity",
            schema["description"].lower(),
        )
        guard = schema["allOf"][0]
        self.assertEqual(guard["if"]["properties"]["method"]["const"], "diarization")
        self.assertFalse(guard["then"]["properties"]["confirmed_by_human"]["const"])

        self.assertEqual(self.fixtures["identity_diarization"]["method"], "diarization")
        self.assertFalse(self.fixtures["identity_diarization"]["confirmed_by_human"])

        forged = dict(self.fixtures["identity_diarization"])
        forged["confirmed_by_human"] = True
        with self.assertRaises(AssertionError):
            _validate_speaker_identity_evidence(forged)

        confirmed = dict(self.fixtures["identity_voiceprint"])
        self.assertTrue(confirmed["confirmed_by_human"])
        self.assertNotEqual(confirmed["method"], "diarization")
        _validate_speaker_identity_evidence(confirmed)

    def test_azure_providers_are_never_conflated(self):
        capabilities = {
            key: self.fixtures[key]
            for key in (
                "capabilities_azure_speech",
                "capabilities_azure_openai_audio",
                "capabilities_azure_openai_realtime",
            )
        }
        ids = {value["provider_id"] for value in capabilities.values()}
        self.assertEqual(ids, AZURE_PROVIDER_IDS)

        speech = capabilities["capabilities_azure_speech"]
        openai_audio = capabilities["capabilities_azure_openai_audio"]
        openai_realtime = capabilities["capabilities_azure_openai_realtime"]

        self.assertTrue(speech["supports_realtime"])
        self.assertTrue(speech["supports_fast_transcription"])
        self.assertFalse(openai_audio["supports_realtime"])
        self.assertFalse(openai_realtime["supports_fast_transcription"])
        for capability in capabilities.values():
            self.assertFalse(capability["supports_speaker_identification"])

        for key in (
            "provider_capabilities",
            "live_caption_event",
            "final_transcript_segment",
            "transcription_error",
            "transcription_metrics",
        ):
            with self.subTest(schema=key):
                self.assertEqual(
                    set(self.schemas[key]["properties"]["provider_id"]["enum"]),
                    PROVIDER_IDS,
                )

        wrong = dict(self.fixtures["capabilities_azure_speech"])
        wrong["provider_id"] = "azure"
        with self.assertRaises(AssertionError):
            _validate_provider_capabilities(wrong)

    def test_azure_fast_limits_are_conservative_and_flagged_unverified(self):
        speech = self.fixtures["capabilities_azure_speech"]
        self.assertEqual(
            speech["max_audio_duration_seconds"], AZURE_FAST_MAX_DURATION_SECONDS
        )
        self.assertEqual(speech["max_audio_bytes"], AZURE_FAST_MAX_BYTES)
        self.assertFalse(speech["limits_verified"])

        schema = self.schemas["provider_capabilities"]
        self.assertIn("limits_verified", schema["required"])
        description = " ".join(
            [
                schema["description"],
                schema["properties"]["max_audio_duration_seconds"]["description"],
                schema["properties"]["max_audio_bytes"]["description"],
                schema["properties"]["limits_verified"]["description"],
            ]
        ).lower()
        self.assertIn("unverified", description)
        self.assertIn("measured", description)

    def test_transcription_metrics_capture_required_observability_fields(self):
        realtime = self.fixtures["metrics_realtime"]
        fast = self.fixtures["metrics_fast"]
        self.assertEqual(set(realtime["realtime"].keys()), REALTIME_METRIC_KEYS)
        self.assertEqual(set(fast["fast"].keys()), FAST_METRIC_KEYS)

        schema = self.schemas["transcription_metrics"]
        self.assertEqual(
            set(schema["properties"]["realtime"]["required"]), REALTIME_METRIC_KEYS
        )
        self.assertEqual(set(schema["properties"]["fast"]["required"]), FAST_METRIC_KEYS)
        self.assertFalse(schema["properties"]["realtime"].get("additionalProperties", True))
        self.assertFalse(schema["properties"]["fast"].get("additionalProperties", True))

        missing_block = dict(realtime)
        missing_block.pop("realtime")
        with self.assertRaises(AssertionError):
            _validate_transcription_metrics(missing_block)

        impossible = dict(realtime)
        impossible["realtime"] = dict(realtime["realtime"])
        impossible["realtime"]["reconnect_successes"] = (
            impossible["realtime"]["reconnect_attempts"] + 1
        )
        with self.assertRaises(AssertionError):
            _validate_transcription_metrics(impossible)

    def test_identifiers_admit_deterministic_v5_without_admitting_anything_else(self):
        """A hash-derived id may say so, instead of wearing v4's clothing.

        The first real producer keys its work by the sha256 of the audio, so its
        identifiers must be reproducible across reruns. `uuid5` is exactly that
        -- a name-derived UUID -- but a version nibble pinned to 4 rejected it,
        which left the producer reshaping the digest into v4 shape. That makes a
        deterministic id indistinguishable from a random one and quietly lies to
        anything that reads the version.

        The relaxation is deliberately narrow: v4 or v5, nothing else. v3 is
        still refused, so this widens provenance without giving up the shape.
        """
        id_fields = {
            "live_caption_event": ("meeting_id", "segment_id"),
            "final_transcript_segment": ("meeting_id", "segment_id"),
            "speaker_identity_evidence": ("meeting_id", "evidence_id", "person_id"),
            "transcription_error": ("meeting_id", "error_id"),
            "meeting_context_event": ("meeting_id", "context_id"),
            "transcription_metrics": ("meeting_id",),
        }
        for key, fields in id_fields.items():
            for field in fields:
                with self.subTest(schema=key, field=field):
                    self.assertEqual(
                        self.schemas[key]["properties"][field]["pattern"],
                        UUID45_RE.pattern,
                        f"{key}.{field} must admit a deterministic uuid5",
                    )

        seed = "aimeetings/meeting/" + "a" * 64
        v5 = str(uuid.uuid5(uuid.NAMESPACE_URL, seed))
        self.assertEqual(uuid.UUID(v5).version, 5)
        self.assertRegex(v5, UUID45_RE)
        self.assertEqual(v5, str(uuid.uuid5(uuid.NAMESPACE_URL, seed)), "not stable")
        self.assertRegex(str(uuid.uuid4()), UUID45_RE)
        self.assertNotRegex(str(uuid.uuid3(uuid.NAMESPACE_URL, seed)), UUID45_RE)

        deterministic = self.fixtures["final_segment_deterministic"]
        self.assertEqual(uuid.UUID(deterministic["segment_id"]).version, 5)
        self.assertEqual(uuid.UUID(deterministic["meeting_id"]).version, 5)
        _validate_final_transcript_segment(deterministic)

    def test_meeting_context_events_align_to_the_media_timeline(self):
        schema = self.schemas["meeting_context_event"]
        self.assertEqual(set(schema["properties"]["kind"]["enum"]), CONTEXT_KINDS)
        self.assertIn("media_offset_ms", schema["required"])
        self.assertEqual(schema["properties"]["payload"]["type"], "object")

        negative = dict(self.fixtures["context_event"])
        negative["media_offset_ms"] = -1
        with self.assertRaises(AssertionError):
            _validate_meeting_context_event(negative)

        ranged = dict(self.fixtures["context_event"])
        ranged.update({"range_start_ms": 1_000, "range_end_ms": 2_500})
        _validate_meeting_context_event(ranged)
        for mutation in (
            {"range_start_ms": 1_000},
            {"range_start_ms": -1, "range_end_ms": 2_500},
            {"range_start_ms": 3_000, "range_end_ms": 2_500},
        ):
            invalid = dict(self.fixtures["context_event"])
            invalid.update(mutation)
            with self.subTest(mutation=mutation), self.assertRaises(AssertionError):
                _validate_meeting_context_event(invalid)


class InertGuardTests(unittest.TestCase):
    """Supply the inputs 23 written-but-silent guards were never given.

    `tools/guard_inertness_sweep.py` severs each guard and reruns the suite. Before
    this class, 23 of 43 could be deleted outright with everything still green: the
    assertions were reached, but no fixture ever took the failing branch, so more
    than half of what the validator claims to check it did not actually check.

    That is invisible to coverage, because nothing is missing — the lines run. It
    matters because these validators are the executable half of the contract: a
    consumer trusting them to reject a malformed event was trusting a check that
    would have passed anything. Every case here is a shape a real producer bug
    would emit, not a synthetic type error for its own sake.
    """

    def setUp(self):
        self.fixtures = {
            key: json.loads(path.read_text(encoding="utf-8"))
            for key, path in FIXTURE_PATHS.items()
        }
        self.other_meeting = "9b6f1f4c-0d3a-4e6a-8a44-2c1c9f0b7d55"

    # --- field helpers ------------------------------------------------------

    def test_a_uuid_field_rejects_every_way_it_can_be_wrong(self):
        """Three separate guards: not a string, unparseable, and parseable but not
        an admitted version. The third is the one that matters most — a v1 UUID
        encodes a MAC address and a timestamp, so accepting one would let a meeting
        id leak the host that made it. v5 is admitted deliberately: it is how a
        producer keyed by a content hash says its id is derived rather than random."""
        for bad in (None, 7, True, ["id"], {"id": 1}):
            with self.subTest(value=bad), self.assertRaises(AssertionError):
                _as_uuid(bad, "meeting_id")
        for bad in ("", "not-a-uuid", "9b6f1f4c0d3a4e6a", "z" * 36):
            with self.subTest(value=bad), self.assertRaises(AssertionError):
                _as_uuid(bad, "meeting_id")
        for wrong_version in (
            "6ba7b810-9dad-11d1-80b4-00c04fd430c8",  # v1
            "000003e8-cbb9-21ee-8c00-325096b39f47",  # v2
            "3f703955-aaba-3e70-a3cb-baff6aa3b28f",  # v3
        ):
            with self.subTest(value=wrong_version), self.assertRaises(AssertionError):
                _as_uuid(wrong_version, "meeting_id")
        self.assertEqual(_as_uuid(self.other_meeting, "meeting_id"), self.other_meeting)
        deterministic = "886313e1-3b8a-5372-9b90-0c9aee199e5d"  # v5
        self.assertEqual(_as_uuid(deterministic, "meeting_id"), deterministic)

    def test_a_timestamp_field_rejects_every_way_it_can_be_wrong(self):
        """The offset guard is the load-bearing one. A naive timestamp is not
        merely untidy: the consumer has no way to know whether it is the
        producer's wall clock or UTC, and captions from two machines would be
        ordered against each other by an hour that means different things."""
        for bad in (None, 0, True, ["2026-01-01"]):
            with self.subTest(value=bad), self.assertRaises(AssertionError):
                _as_timestamp(bad, "emitted_at")
        for bad in ("", "yesterday", "2026-13-01T00:00:00Z", "2026-01-01 lunchtime"):
            with self.subTest(value=bad), self.assertRaises(AssertionError):
                _as_timestamp(bad, "emitted_at")
        for naive in ("2026-08-24T09:00:00", "2026-08-24T09:00:00.123"):
            with self.subTest(value=naive), self.assertRaises(AssertionError):
                _as_timestamp(naive, "emitted_at")
        _as_timestamp("2026-08-24T09:00:00Z", "emitted_at")
        _as_timestamp("2026-08-24T09:00:00+08:00", "emitted_at")

    def test_a_boolean_field_does_not_accept_a_truthy_stand_in(self):
        """`is_final` decides whether a caption may be superseded. A producer
        sending 1, or the string "true", would have every partial treated as a
        final and the sentence frozen at its first guess."""
        for bad in (None, 0, 1, "true", "false", "", [], {}):
            with self.subTest(value=bad), self.assertRaises(AssertionError):
                _as_bool(bad, "is_final")
        self.assertIs(_as_bool(True, "is_final"), True)
        self.assertIs(_as_bool(False, "is_final"), False)

    def test_a_confidence_field_rejects_non_numbers_and_out_of_range_values(self):
        """Two guards. The range one catches the percentage mistake: a provider
        reporting 87 instead of 0.87 is the single most likely way this field goes
        wrong, and it is silently plausible to every consumer that only checks the
        type."""
        for bad in (None, "0.9", True, False, [0.9], {}):
            with self.subTest(value=bad), self.assertRaises(AssertionError):
                _as_unit_interval(bad, "confidence")
        for out_of_range in (-0.0001, -1, 1.0001, 87, 100):
            with self.subTest(value=out_of_range), self.assertRaises(AssertionError):
                _as_unit_interval(out_of_range, "confidence")
        for ok in (0, 0.5, 1, 1.0):
            self.assertEqual(_as_unit_interval(ok, "confidence"), float(ok))

    def test_a_text_field_rejects_a_missing_value_posing_as_text(self):
        """None is the shape a producer emits when the provider returned no
        hypothesis. Accepting it would put a null in the meeting journal where a
        sentence belongs."""
        for bad in (None, 0, True, ["hello"], {"text": "hello"}):
            with self.subTest(value=bad), self.assertRaises(AssertionError):
                _as_text(bad, "text")
        self.assertEqual(_as_text("", "text"), "")

    # --- validator entry points ---------------------------------------------

    def test_every_validator_refuses_something_that_is_not_an_object(self):
        """A JSON array, a bare string, or a null is what arrives when a producer
        sends a batch where the contract expects one event, or forwards an error
        body verbatim. Without this each validator would raise TypeError or
        KeyError from somewhere deeper, if it raised at all."""
        validators = (
            _validate_caption_channel,
            _validate_live_caption_event,
            _validate_final_transcript_segment,
            _validate_speaker_identity_evidence,
            _validate_provider_capabilities,
            _validate_transcription_error,
            _validate_meeting_context_event,
            _validate_transcription_metrics,
        )
        for validate in validators:
            for bad in (None, [], ["event"], "event", 1, True):
                with self.subTest(validator=validate.__name__, value=bad):
                    with self.assertRaises(AssertionError):
                        validate(bad)

    def test_an_event_for_another_meeting_is_refused_by_every_validator(self):
        """The guard that stops one meeting's words entering another's journal.
        A caller passing expected_meeting_id is asserting provenance, and until
        now that assertion was decorative for four of the shapes."""
        cases = (
            (_validate_live_caption_event, "live_caption_partial"),
            (_validate_final_transcript_segment, "final_segment"),
            (_validate_speaker_identity_evidence, "identity_voiceprint"),
            (_validate_transcription_error, "error_realtime"),
            (_validate_meeting_context_event, "context_event"),
            (_validate_transcription_metrics, "metrics_realtime"),
        )
        for validate, fixture in cases:
            payload = self.fixtures[fixture]
            with self.subTest(fixture=fixture):
                self.assertNotEqual(payload["meeting_id"], self.other_meeting)
                # Same payload, right meeting: accepted.
                validate(payload, expected_meeting_id=payload["meeting_id"])
                with self.assertRaises(AssertionError):
                    validate(payload, expected_meeting_id=self.other_meeting)

    def test_a_meeting_context_event_body_must_be_an_object(self):
        """The kind-specific body is where a note, decision or question lives.
        A producer that sent the note's text directly instead of wrapping it would
        pass every other check in the validator."""
        for bad in (None, "a quick note", ["note"], 1, True):
            payload = dict(self.fixtures["context_event"])
            payload["payload"] = bad
            with self.subTest(value=bad), self.assertRaises(AssertionError):
                _validate_meeting_context_event(payload)
class IdentitySpaceTests(unittest.TestCase):
    """`meeting_id` is a shape here and a *denotation* everywhere it is used.

    Two production sites mint a `meeting_id`, and they name different things:
    the journal mints a random one per meeting, while the transcription queue
    derives one from the sha256 of the audio, because a queue job has no
    meeting to point at. Both are valid under every pattern in this repository,
    so a segment can carry a perfectly well-formed `meeting_id` that names no
    journal meeting at all.

    This class exists to make that limit explicit rather than to close it.
    Closing it is a reconciliation decision belonging to the queue and the
    journal. What is in scope here is that the contract must not *imply* the
    problem is handled -- and the field description previously did exactly
    that, defining `meeting_id` by shape alone and then advising a producer to
    reshape a derived id into v4 form "so it can also appear in the journal",
    which yields a well-formed id in the wrong identity space.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.schemas = {name: json.loads(p.read_text(encoding="utf-8")) for name, p in SCHEMA_PATHS.items()}

    def test_shape_cannot_distinguish_the_two_identity_spaces(self):
        """The reason prose is the only mechanism available at this layer.

        A hash-derived id reshaped into v4 form and a randomly minted one are
        indistinguishable by every pattern in play. No amount of tightening the
        schema can catch a cross-space id, so validation must not be mistaken
        for coverage of it.
        """
        derived = bytearray(
            hashlib.sha256(b"aimeetings/meeting/" + b"a" * 64).digest()[:16]
        )
        derived[6] = (derived[6] & 0x0F) | 0x40
        derived[8] = (derived[8] & 0x3F) | 0x80
        reshaped = str(uuid.UUID(bytes=bytes(derived)))
        random_id = str(uuid.uuid4())

        self.assertEqual(4, uuid.UUID(reshaped).version)
        self.assertEqual(4, uuid.UUID(random_id).version)
        for name, schema in sorted(self.schemas.items()):
            pattern = schema["properties"].get("meeting_id", {}).get("pattern")
            if pattern is None:
                continue
            with self.subTest(schema=name):
                self.assertRegex(reshaped, pattern)
                self.assertRegex(
                    random_id, pattern,
                    "the two identity spaces are distinguishable by shape, "
                    "which would make this whole class unnecessary",
                )

    def test_every_meeting_id_description_names_the_identity_space(self):
        """A weak instrument, deliberately, because the layer allows no strong one.

        A schema cannot express which meeting an id denotes, so the only
        available mechanism is telling the producer. This pins that the telling
        exists: it does not verify any producer obeys it. Its job is to make
        deletion loud, not to make the invariant safe.
        """
        for name, schema in sorted(self.schemas.items()):
            description = schema["properties"].get("meeting_id", {}).get("description")
            if description is None:
                continue
            with self.subTest(schema=name):
                self.assertIn(
                    "identity space", description,
                    f"{name} describes meeting_id without saying which meeting "
                    "it must denote; shape alone does not pin that",
                )

    def test_no_description_advises_reshaping_as_a_route_into_the_journal(self):
        """The specific wrong turn, kept nameable so it cannot quietly return.

        Reshaping a derived id into v4 satisfies the journal's *pattern* while
        leaving it in the queue's identity space. Advice to reshape is advice
        to produce exactly the id this class warns about.
        """
        for name, schema in sorted(self.schemas.items()):
            description = schema["properties"].get("meeting_id", {}).get("description", "")
            with self.subTest(schema=name):
                self.assertNotIn(
                    "has to be v4", description,
                    f"{name} still frames journal compatibility as a shape "
                    "requirement, which invites a cross-space id",
                )


if __name__ == "__main__":
    unittest.main()
