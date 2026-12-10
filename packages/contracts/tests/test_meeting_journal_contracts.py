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
    "meeting_event": ROOT / "schemas" / "meeting-event-v1.schema.json",
    "command_envelope": ROOT / "schemas" / "command-envelope-v1.schema.json",
    "commit_manifest": ROOT / "schemas" / "commit-manifest-v1.schema.json",
    "base_snapshot": ROOT / "schemas" / "base-snapshot-v1.schema.json",
}
FIXTURE_PATHS = {
    "meeting_event": ROOT / "fixtures" / "meeting-event-v1-valid.json",
    "meeting_event_canonical": ROOT / "fixtures" / "meeting-event-v1-canonical.json",
    "command_envelope": ROOT / "fixtures" / "command-envelope-v1-valid.json",
    "commit_manifest": ROOT / "fixtures" / "commit-manifest-v1-valid.json",
    "base_snapshot": ROOT / "fixtures" / "base-snapshot-v1-valid.json",
}

UUID4_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)
HASH_RE = re.compile(r"^[0-9a-f]{64}$")
EVENT_TYPE_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
EVENT_KEYS = {
    "version",
    "meeting_id",
    "event_id",
    "idempotency_key",
    "seq",
    "event_type",
    "payload",
    "created_at",
    "prev_hash",
    "record_hash",
}


def _require_keys(payload: dict[str, Any], required: set[str], label: str) -> None:
    missing = required - payload.keys()
    extras = set(payload.keys()) - required
    if missing:
        raise AssertionError(f"{label} missing fields: {sorted(missing)}")
    if extras:
        raise AssertionError(f"{label} unknown fields: {sorted(extras)}")


def _as_uuid4(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise AssertionError(f"{field} must be UUIDv4")
    try:
        text = str(uuid.UUID(value))
    except ValueError as exc:
        raise AssertionError(f"{field} must be UUIDv4") from exc
    if not UUID4_RE.fullmatch(text):
        raise AssertionError(f"{field} must be UUIDv4")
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


def _canonical_hash_without_record(payload: dict[str, Any]) -> str:
    copied = dict(payload)
    copied.pop("record_hash")
    canonical = json.dumps(
        copied,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _validate_meeting_event(payload: Any, expected_meeting_id: str | None = None) -> None:
    if not isinstance(payload, dict):
        raise AssertionError("meeting event must be an object")
    _require_keys(payload, EVENT_KEYS, "meeting event")
    if payload["version"] != 1 or isinstance(payload["version"], bool):
        raise AssertionError("meeting event version must be 1")
    meeting_id = _as_uuid4(payload["meeting_id"], "meeting_id")
    if expected_meeting_id and meeting_id != expected_meeting_id:
        raise AssertionError("meeting_id mismatch")
    _as_uuid4(payload["event_id"], "event_id")
    _as_uuid4(payload["idempotency_key"], "idempotency_key")
    seq = _as_non_negative_int(payload["seq"], "seq")
    if seq < 1:
        raise AssertionError("seq must be >=1")
    event_type = payload["event_type"]
    if not isinstance(event_type, str) or not EVENT_TYPE_RE.fullmatch(event_type):
        raise AssertionError("event_type is invalid")
    if not isinstance(payload["payload"], dict):
        raise AssertionError("payload must be an object")
    _as_timestamp(payload["created_at"], "created_at")
    prev_hash = payload["prev_hash"]
    if not isinstance(prev_hash, str) or (prev_hash and not HASH_RE.fullmatch(prev_hash)):
        raise AssertionError("prev_hash is invalid")
    record_hash = payload["record_hash"]
    if not isinstance(record_hash, str) or not HASH_RE.fullmatch(record_hash):
        raise AssertionError("record_hash is invalid")
    if _canonical_hash_without_record(payload) != record_hash:
        raise AssertionError("record_hash mismatch")


def _validate_command_envelope(payload: Any, expected_meeting_id: str) -> None:
    required = {
        "version",
        "meeting_id",
        "command_id",
        "idempotency_key",
        "event_type",
        "payload",
    }
    optional = {"expected_seq", "submitted_at"}
    if not isinstance(payload, dict):
        raise AssertionError("command envelope must be an object")
    missing = required - payload.keys()
    extras = set(payload.keys()) - (required | optional)
    if missing:
        raise AssertionError(f"command envelope missing fields: {sorted(missing)}")
    if extras:
        raise AssertionError(f"command envelope unknown fields: {sorted(extras)}")
    if payload["version"] != 1 or isinstance(payload["version"], bool):
        raise AssertionError("command envelope version must be 1")
    if _as_uuid4(payload["meeting_id"], "meeting_id") != expected_meeting_id:
        raise AssertionError("command meeting_id mismatch")
    _as_uuid4(payload["command_id"], "command_id")
    _as_uuid4(payload["idempotency_key"], "idempotency_key")
    event_type = payload["event_type"]
    if not isinstance(event_type, str) or not EVENT_TYPE_RE.fullmatch(event_type):
        raise AssertionError("command event_type is invalid")
    if not isinstance(payload["payload"], dict):
        raise AssertionError("command payload must be an object")
    if "expected_seq" in payload:
        _as_non_negative_int(payload["expected_seq"], "expected_seq")
    if "submitted_at" in payload:
        _as_timestamp(payload["submitted_at"], "submitted_at")


def _validate_commit_manifest(payload: Any, expected_meeting_id: str) -> None:
    required = {
        "version",
        "meeting_id",
        "staging_id",
        "cutoff_seq",
        "commit_revision",
        "payload_file",
        "payload_sha256",
        "event_count",
        "head_hash",
        "committed_at",
    }
    if not isinstance(payload, dict):
        raise AssertionError("commit manifest must be an object")
    _require_keys(payload, required, "commit manifest")
    if payload["version"] != 1 or isinstance(payload["version"], bool):
        raise AssertionError("commit version must be 1")
    if _as_uuid4(payload["meeting_id"], "meeting_id") != expected_meeting_id:
        raise AssertionError("commit meeting_id mismatch")
    _as_uuid4(payload["staging_id"], "staging_id")
    _as_non_negative_int(payload["cutoff_seq"], "cutoff_seq")
    commit_revision = _as_non_negative_int(payload["commit_revision"], "commit_revision")
    if commit_revision < 1:
        raise AssertionError("commit_revision must be >=1")
    if payload["payload_file"] != "payload.json":
        raise AssertionError("payload_file must be payload.json")
    if not isinstance(payload["payload_sha256"], str) or not HASH_RE.fullmatch(
        payload["payload_sha256"]
    ):
        raise AssertionError("payload_sha256 must be lowercase sha256")
    _as_non_negative_int(payload["event_count"], "event_count")
    head_hash = payload["head_hash"]
    if not isinstance(head_hash, str) or (head_hash and not HASH_RE.fullmatch(head_hash)):
        raise AssertionError("head_hash is invalid")
    _as_timestamp(payload["committed_at"], "committed_at")


def _validate_base_snapshot(payload: Any, expected_meeting_id: str) -> None:
    required = {
        "version",
        "meeting_id",
        "cutoff_seq",
        "generated_at",
        "head_hash",
        "base_state",
        "events",
    }
    if not isinstance(payload, dict):
        raise AssertionError("base snapshot must be an object")
    _require_keys(payload, required, "base snapshot")
    if payload["version"] != 1 or isinstance(payload["version"], bool):
        raise AssertionError("base snapshot version must be 1")
    if _as_uuid4(payload["meeting_id"], "meeting_id") != expected_meeting_id:
        raise AssertionError("snapshot meeting_id mismatch")
    _as_non_negative_int(payload["cutoff_seq"], "cutoff_seq")
    _as_timestamp(payload["generated_at"], "generated_at")
    head_hash = payload["head_hash"]
    if not isinstance(head_hash, str) or (head_hash and not HASH_RE.fullmatch(head_hash)):
        raise AssertionError("head_hash is invalid")
    if not isinstance(payload["base_state"], dict):
        raise AssertionError("base_state must be object")
    if not isinstance(payload["events"], list):
        raise AssertionError("events must be array")
    expected_seq = 1
    expected_prev = ""
    for index, event in enumerate(payload["events"]):
        _validate_meeting_event(event, expected_meeting_id=expected_meeting_id)
        if event["seq"] != expected_seq:
            raise AssertionError(f"events[{index}] seq must be {expected_seq}")
        if event["prev_hash"] != expected_prev:
            raise AssertionError(f"events[{index}] prev_hash must be {expected_prev!r}")
        expected_prev = event["record_hash"]
        expected_seq += 1
    if payload["events"]:
        tail = payload["events"][-1]
        if tail["seq"] != payload["cutoff_seq"]:
            raise AssertionError("cutoff_seq must match tail seq")
        if payload["head_hash"] != tail["record_hash"]:
            raise AssertionError("head_hash must match tail record_hash")
    elif payload["cutoff_seq"] != 0 or payload["head_hash"] != "":
        raise AssertionError("empty events require zero cutoff and empty head hash")


class MeetingJournalContractTests(unittest.TestCase):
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

    def test_schema_metadata_and_required_keys(self):
        for key, schema in self.schemas.items():
            with self.subTest(schema=key):
                self.assertEqual(
                    schema["$schema"], "https://json-schema.org/draft/2020-12/schema"
                )
                self.assertEqual(schema["type"], "object")
                self.assertFalse(schema.get("additionalProperties", True))

        event_schema = self.schemas["meeting_event"]
        self.assertEqual(set(event_schema["required"]), EVENT_KEYS)
        self.assertNotIn("revision", event_schema["properties"])

        command_schema = self.schemas["command_envelope"]
        self.assertIn("expected_seq", command_schema["properties"])
        self.assertNotIn("expected_revision", command_schema["properties"])

        snapshot_schema = self.schemas["base_snapshot"]
        self.assertNotIn("cutoff_revision", snapshot_schema["properties"])
        event_item = snapshot_schema["properties"]["events"]["items"]["properties"]
        self.assertNotIn("revision", event_item)

        commit_schema = self.schemas["commit_manifest"]
        self.assertIn("commit_revision", commit_schema["properties"])
        self.assertIn("head_hash", commit_schema["properties"])

    def test_fixtures_satisfy_contract(self):
        meeting_id = self.fixtures["meeting_event"]["meeting_id"]
        _validate_meeting_event(self.fixtures["meeting_event"], expected_meeting_id=meeting_id)
        _validate_meeting_event(
            self.fixtures["meeting_event_canonical"], expected_meeting_id=meeting_id
        )
        _validate_command_envelope(self.fixtures["command_envelope"], expected_meeting_id=meeting_id)
        _validate_base_snapshot(self.fixtures["base_snapshot"], expected_meeting_id=meeting_id)
        _validate_commit_manifest(self.fixtures["commit_manifest"], expected_meeting_id=meeting_id)

    def test_canonical_hash_fixture_matches_sorted_compact_json(self):
        payload = dict(self.fixtures["meeting_event_canonical"])
        expected_hash = payload["record_hash"]
        payload.pop("record_hash")
        canonical = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        self.assertNotIn("\n", canonical)
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        self.assertEqual(digest, expected_hash)


if __name__ == "__main__":
    unittest.main()
