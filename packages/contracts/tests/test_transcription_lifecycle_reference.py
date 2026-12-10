import copy
import json
import math
import sys
import unittest
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker, ValidationError
from referencing import Registry, Resource


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
ROOT = PACKAGE_ROOT / "reference-v1"
sys.path.insert(0, str(PACKAGE_ROOT))

from transcription_semantics import (  # noqa: E402
    SemanticValidationError,
    validate_final_transcript_segment_semantics,
    validate_live_caption_sequence_semantics,
    validate_meeting_context_event_semantics,
    validate_transcription_semantics,
)


SCHEMAS = {
    name: ROOT / "schemas" / f"{name}-v1.schema.json"
    for name in (
        "final-transcript-segment",
        "live-caption-event",
        "meeting-context-event",
        "provider-capabilities",
        "speaker-identity-evidence",
        "transcription-error",
        "transcription-lifecycle",
    )
}
FIXTURES = {
    "live": ROOT / "fixtures" / "live-caption-events-v1-valid.json",
    "final": ROOT / "fixtures" / "final-transcript-segment-v1-valid.json",
    "evidence": ROOT / "fixtures" / "speaker-identity-evidence-v1-valid.json",
    "error": ROOT / "fixtures" / "transcription-error-v1-valid.json",
    "lifecycle": ROOT / "fixtures" / "transcription-lifecycle-v1-valid.json",
    "context": ROOT / "fixtures" / "meeting-context-event-v1-valid.json",
}
PROVIDER_FIXTURES = {
    provider: ROOT / "fixtures" / f"provider-capabilities-v1-{provider}.json"
    for provider in (
        "azure-openai-audio-transcription",
        "azure-openai-realtime",
        "azure-speech-fast",
        "azure-speech-realtime",
    )
}

REALTIME_METRICS = {
    "first_caption_latency_ms",
    "final_caption_latency_ms",
    "reconnect_attempts",
    "reconnect_successes",
    "frames_accepted",
    "frames_dropped",
    "turn_rollovers",
    "token_refreshes",
}
FAST_METRICS = {
    "duration_ms",
    "successes",
    "failures",
    "retries_429",
    "retries_5xx",
    "timestamp_completeness",
}
MAX_DURATION_MS = 2 * 60 * 60 * 1000
MAX_MEDIA_BYTES = 250 * 1024 * 1024


def _load_json(path: Path) -> Any:
    def reject_constant(value: str) -> None:
        raise ValueError(f"non-finite JSON constant: {value}")

    return json.loads(path.read_text(encoding="utf-8"), parse_constant=reject_constant)


class TranscriptionContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.schemas = {name: _load_json(path) for name, path in SCHEMAS.items()}
        cls.fixtures = {name: _load_json(path) for name, path in FIXTURES.items()}
        cls.providers = {
            name: _load_json(path) for name, path in PROVIDER_FIXTURES.items()
        }
        registry = Registry().with_resources(
            (
                schema["$id"],
                Resource.from_contents(schema),
            )
            for schema in cls.schemas.values()
        )
        cls.validators = {
            name: Draft202012Validator(
                schema,
                registry=registry,
                format_checker=FormatChecker(),
            )
            for name, schema in cls.schemas.items()
        }

    def assert_schema_rejects(self, schema: str, payload: Any) -> None:
        with self.assertRaises(ValidationError):
            self.validators[schema].validate(payload)

    def validate_contract(self, schema: str, payload: Any) -> None:
        self.validators[schema].validate(payload)
        validate_transcription_semantics(schema, payload)

    def test_schemas_are_valid_versioned_and_strict(self):
        def assert_strict_objects(node: Any, path: str) -> None:
            if isinstance(node, dict):
                if node.get("type") == "object":
                    self.assertIs(node.get("additionalProperties"), False, path)
                for key, value in node.items():
                    assert_strict_objects(value, f"{path}/{key}")
            elif isinstance(node, list):
                for index, value in enumerate(node):
                    assert_strict_objects(value, f"{path}/{index}")

        for name, schema in self.schemas.items():
            with self.subTest(schema=name):
                Draft202012Validator.check_schema(schema)
                self.assertEqual(
                    schema["$schema"], "https://json-schema.org/draft/2020-12/schema"
                )
                self.assertEqual(
                    schema["properties"]["version"],
                    {"type": "integer", "const": 1},
                )
                self.assertEqual(set(schema["required"]), set(schema["properties"]))
                assert_strict_objects(schema, name)

    def test_all_valid_fixtures_satisfy_published_schemas(self):
        for provider, fixture in self.providers.items():
            with self.subTest(provider=provider):
                self.validate_contract("provider-capabilities", fixture)
        for index, event in enumerate(self.fixtures["live"]):
            with self.subTest(live_event=index):
                self.validate_contract("live-caption-event", event)
        validate_live_caption_sequence_semantics(self.fixtures["live"])
        for fixture, schema in (
            ("final", "final-transcript-segment"),
            ("evidence", "speaker-identity-evidence"),
            ("error", "transcription-error"),
            ("lifecycle", "transcription-lifecycle"),
            ("context", "meeting-context-event"),
        ):
            with self.subTest(fixture=fixture):
                self.validate_contract(schema, self.fixtures[fixture])

    def test_provider_products_capabilities_and_metric_vocabulary_are_distinct(self):
        identities = {item["provider_id"] for item in self.providers.values()}
        self.assertEqual(identities, {
            "azure_openai_audio_transcription",
            "azure_openai_realtime",
            "azure_speech_fast",
            "azure_speech_realtime",
        })
        for fixture in self.providers.values():
            expected = REALTIME_METRICS if fixture["mode"] == "realtime" else FAST_METRICS
            self.assertEqual(set(fixture["metrics"]), expected)

        lifecycle = self.fixtures["lifecycle"]
        self.assertEqual(set(lifecycle["realtime"]["metrics"]), REALTIME_METRICS)
        self.assertEqual(set(lifecycle["fast"]["metrics"]), FAST_METRICS)

        metric_schema = self.schemas["provider-capabilities"]["properties"]["metrics"]
        self.assertGreaterEqual(metric_schema["maxItems"], len(metric_schema["items"]["enum"]))
        mode_contract = self.schemas["provider-capabilities"]["allOf"][0]
        self.assertEqual(mode_contract["then"]["properties"]["metrics"]["maxItems"], 8)
        self.assertEqual(mode_contract["else"]["properties"]["metrics"]["maxItems"], 6)

        speech_realtime = self.providers["azure-speech-realtime"]
        self.assertTrue(speech_realtime["features"]["continuous_recognition"])
        self.assertEqual(
            speech_realtime["features"]["live_diarization_modes"],
            ["conversation_transcriber"],
        )
        self.assertEqual(
            self.providers["azure-speech-fast"]["limits"],
            {
                "max_media_duration_ms": MAX_DURATION_MS,
                "max_media_bytes": MAX_MEDIA_BYTES,
            },
        )

    def test_reserved_provider_ids_cannot_cross_lanes(self):
        cases = (
            ("azure_speech_realtime", "fast"),
            ("azure_openai_realtime", "fast"),
            ("azure_speech_fast", "realtime"),
            ("azure_openai_audio_transcription", "realtime"),
        )
        for provider_id, mode in cases:
            with self.subTest(provider_id=provider_id, mode=mode):
                capabilities = copy.deepcopy(
                    self.providers[
                        "azure-speech-realtime"
                        if mode == "realtime"
                        else "azure-speech-fast"
                    ]
                )
                capabilities["provider_id"] = provider_id
                with self.assertRaises(SemanticValidationError):
                    validate_transcription_semantics(
                        "provider-capabilities", capabilities
                    )

        future = copy.deepcopy(self.providers["azure-speech-realtime"])
        future["provider_id"] = "future_provider"
        self.validate_contract("provider-capabilities", future)

        live = copy.deepcopy(self.fixtures["live"][0])
        live["provider_id"] = "azure_speech_fast"
        with self.assertRaises(SemanticValidationError):
            validate_transcription_semantics("live-caption-event", live)

        final = copy.deepcopy(self.fixtures["final"])
        final["provider_id"] = "azure_openai_realtime"
        with self.assertRaises(SemanticValidationError):
            validate_transcription_semantics("final-transcript-segment", final)

        error = copy.deepcopy(self.fixtures["error"])
        error["provider_id"] = "azure_speech_fast"
        with self.assertRaises(SemanticValidationError):
            validate_transcription_semantics("transcription-error", error)

    def test_final_segment_requires_fast_session_provenance(self):
        segment = self.fixtures["final"]
        self.assertEqual(
            segment["session_id"],
            self.fixtures["lifecycle"]["fast"]["session_id"],
        )
        missing = copy.deepcopy(segment)
        missing.pop("session_id")
        self.assert_schema_rejects("final-transcript-segment", missing)
        with self.assertRaisesRegex(SemanticValidationError, "Fast run"):
            validate_final_transcript_segment_semantics(
                segment,
                expected_fast_session_id="99999999-9999-4999-8999-999999999999",
            )
        validate_final_transcript_segment_semantics(
            segment,
            expected_fast_session_id=self.fixtures["lifecycle"]["fast"]["session_id"],
        )

    def test_live_sequence_semantics_not_expressible_by_json_schema(self):
        events = self.fixtures["live"]
        validate_live_caption_sequence_semantics(events)
        equal = copy.deepcopy(events)
        equal[-1]["media_end_ms"] = equal[-1]["media_start_ms"]
        validate_live_caption_sequence_semantics(equal)
        for field, value in (
            ("revision", events[0]["revision"]),
            ("segment_id", "99999999-9999-4999-8999-999999999999"),
            ("media_start_ms", events[-1]["media_end_ms"] + 1),
        ):
            with self.subTest(field=field):
                invalid = copy.deepcopy(events)
                invalid[1 if field != "media_start_ms" else -1][field] = value
                with self.assertRaises(SemanticValidationError):
                    validate_live_caption_sequence_semantics(invalid)

    def test_final_segment_semantics_reject_reversed_but_allow_equal_timestamps(self):
        segment = copy.deepcopy(self.fixtures["final"])
        segment["media_end_ms"] = segment["media_start_ms"]
        self.validate_contract("final-transcript-segment", segment)

        segment["media_end_ms"] = segment["media_start_ms"] - 1
        self.validators["final-transcript-segment"].validate(segment)
        with self.assertRaisesRegex(
            SemanticValidationError, "media_end_ms must not precede media_start_ms"
        ):
            validate_transcription_semantics("final-transcript-segment", segment)

    def test_lifecycle_relationships_not_expressible_by_json_schema(self):
        lifecycle = self.fixtures["lifecycle"]
        validate_transcription_semantics("transcription-lifecycle", lifecycle)
        mutations = (
            ("same provider", lambda value: value["realtime"].update(
                provider_id=value["fast"]["provider_id"]
            )),
            ("retry overflow", lambda value: value["fast"]["retry"].update(
                attempts=value["fast"]["retry"]["max_attempts"] + 1
            )),
            ("queue overflow", lambda value: value["realtime"]["backpressure"].update(
                queued_frames=value["realtime"]["backpressure"]["capacity_frames"] + 1
            )),
            ("reconnect overflow", lambda value: value["realtime"]["metrics"].update(
                reconnect_successes=value["realtime"]["metrics"]["reconnect_attempts"] + 1
            )),
            ("error mismatch", lambda value: value["realtime"]["last_error"].update(
                session_id=value["fast"]["session_id"]
            )),
            ("reserved realtime provider", lambda value: value["realtime"].update(
                provider_id="azure_speech_fast"
            )),
            ("reserved Fast provider", lambda value: value["fast"].update(
                provider_id="azure_openai_realtime"
            )),
        )
        for name, mutate in mutations:
            with self.subTest(mutation=name):
                invalid = copy.deepcopy(lifecycle)
                mutate(invalid)
                with self.assertRaises(SemanticValidationError):
                    validate_transcription_semantics(
                        "transcription-lifecycle", invalid
                    )

    def test_actual_schemas_reject_boolean_versions_unknown_fields_and_bad_bounds(self):
        valid_by_schema = {
            "provider-capabilities": self.providers["azure-speech-realtime"],
            "live-caption-event": self.fixtures["live"][0],
            "final-transcript-segment": self.fixtures["final"],
            "speaker-identity-evidence": self.fixtures["evidence"],
            "transcription-error": self.fixtures["error"],
            "transcription-lifecycle": self.fixtures["lifecycle"],
            "meeting-context-event": self.fixtures["context"],
        }
        for schema, valid in valid_by_schema.items():
            with self.subTest(schema=schema, invalid="boolean version"):
                payload = copy.deepcopy(valid)
                payload["version"] = True
                self.assert_schema_rejects(schema, payload)

        live = copy.deepcopy(self.fixtures["live"][0])
        live["unknown"] = True
        self.assert_schema_rejects("live-caption-event", live)
        live = copy.deepcopy(self.fixtures["live"][0])
        live["text"] = "x" * 8193
        self.assert_schema_rejects("live-caption-event", live)

        final = copy.deepcopy(self.fixtures["final"])
        final["speaker_evidence"] *= 17
        self.assert_schema_rejects("final-transcript-segment", final)

        evidence = copy.deepcopy(self.fixtures["evidence"])
        evidence["label"] = "x" * 129
        self.assert_schema_rejects("speaker-identity-evidence", evidence)
        evidence = copy.deepcopy(self.fixtures["evidence"])
        evidence["scope"] = "cross_meeting"
        self.assert_schema_rejects("speaker-identity-evidence", evidence)

        error = copy.deepcopy(self.fixtures["error"])
        error["retryable"] = False
        self.assert_schema_rejects("transcription-error", error)

        lifecycle = copy.deepcopy(self.fixtures["lifecycle"])
        lifecycle["fast"]["limits"]["max_media_duration_ms"] = MAX_DURATION_MS + 1
        self.assert_schema_rejects("transcription-lifecycle", lifecycle)

        capabilities = copy.deepcopy(self.providers["azure-speech-realtime"])
        capabilities["metrics"].append("duration_ms")
        self.assert_schema_rejects("provider-capabilities", capabilities)
        capabilities = copy.deepcopy(self.providers["azure-speech-fast"])
        capabilities["features"]["media_timestamps"] = False
        self.assert_schema_rejects("provider-capabilities", capabilities)

    def test_meeting_context_event_types_and_authority_boundaries(self):
        base = self.fixtures["context"]
        valid_payloads = {
            "quick_note": {"text": "Follow up next week."},
            "marker": {"kind": "decision", "note": "Ship the reviewed option."},
            "participant_changed": {
                "participant_id": "91919191-9191-4191-8191-919191919191",
                "change": "joined",
                "display_label": None,
            },
            "relation_changed": {
                "target_meeting_id": "92929292-9292-4292-8292-929292929292",
                "relation": "related_to",
                "operation": "added",
            },
            "speaker_mapping_confirmed": {
                "speaker_id": "93939393-9393-4393-8393-939393939393",
                "diarization_label": "Guest-1",
                "mapping_scope": "meeting",
            },
            "voiceprint_enrollment_requested": {
                "speaker_id": "94949494-9494-4494-8494-949494949494",
                "requested_by_user": True,
                "consent_confirmed": True,
            },
            "screenshot": {
                "asset_relative_path": "assets/context/marker-1.png",
                "sha256": "a" * 64,
                "width_px": 1920,
                "height_px": 1080,
                "media_offset_ms": base["media_offset_ms"],
                "user_triggered": True,
                "confirmed": True,
                "default_ai_share": False,
            },
        }
        for event_type, payload in valid_payloads.items():
            with self.subTest(event_type=event_type):
                event = copy.deepcopy(base)
                event["event_type"] = event_type
                event["payload"] = payload
                if event_type in {
                    "speaker_mapping_confirmed",
                    "voiceprint_enrollment_requested",
                }:
                    event["authority"] = "confirmed"
                self.validate_contract("meeting-context-event", event)

        ai_event = copy.deepcopy(base)
        ai_event["source"] = "ai"
        ai_event["authority"] = "manual"
        self.assert_schema_rejects("meeting-context-event", ai_event)

        screenshot = copy.deepcopy(base)
        screenshot["event_type"] = "screenshot"
        screenshot["payload"] = valid_payloads["screenshot"] | {"base64": "forbidden"}
        self.assert_schema_rejects("meeting-context-event", screenshot)
        screenshot["payload"] = valid_payloads["screenshot"] | {
            "default_ai_share": True
        }
        self.assert_schema_rejects("meeting-context-event", screenshot)
        for path in ("/absolute.png", "../escape.png", "assets/../../escape.png"):
            screenshot["payload"] = valid_payloads["screenshot"] | {
                "asset_relative_path": path
            }
            self.assert_schema_rejects("meeting-context-event", screenshot)

        screenshot["payload"] = valid_payloads["screenshot"] | {
            "asset_relative_path": "x" * 513
        }
        self.assert_schema_rejects("meeting-context-event", screenshot)
        screenshot["payload"] = valid_payloads["screenshot"] | {
            "media_offset_ms": base["media_offset_ms"] + 1
        }
        self.validators["meeting-context-event"].validate(screenshot)
        with self.assertRaises(SemanticValidationError):
            validate_meeting_context_event_semantics(screenshot)

    def test_actual_schemas_enforce_bounded_strict_rfc3339_timestamps(self):
        cases = (
            ("live-caption-event", self.fixtures["live"][0], "emitted_at"),
            ("final-transcript-segment", self.fixtures["final"], "generated_at"),
            ("transcription-error", self.fixtures["error"], "occurred_at"),
            ("transcription-lifecycle", self.fixtures["lifecycle"], "observed_at"),
        )
        invalid_timestamps = (
            "2026-W35-6T21:55:28Z",
            "20260829T215528Z",
            "2026-08-29T21:55:28",
            "2026-02-30T21:55:28Z",
            "2026-08-29T21:55:28.1234567890Z",
        )
        for schema, valid, field in cases:
            timestamp_schema = self.schemas[schema]["properties"][field]
            self.assertEqual(timestamp_schema["format"], "date-time")
            self.assertIn("pattern", timestamp_schema)
            self.assertLessEqual(timestamp_schema["maxLength"], 35)
            for invalid in invalid_timestamps:
                with self.subTest(schema=schema, timestamp=invalid):
                    payload = copy.deepcopy(valid)
                    payload[field] = invalid
                    self.assert_schema_rejects(schema, payload)

    def test_non_finite_constants_are_rejected_at_json_parse_boundary(self):
        for constant in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(constant=constant):
                with self.assertRaises(ValueError):
                    json.loads(
                        f'{{"value": {constant}}}',
                        parse_constant=lambda value: (_ for _ in ()).throw(
                            ValueError(value)
                        ),
                    )
        with self.assertRaises(ValueError):
            json.dumps({"value": math.nan}, allow_nan=False)


if __name__ == "__main__":
    unittest.main()
