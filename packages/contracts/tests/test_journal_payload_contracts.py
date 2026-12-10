"""Validators for the payloads that ride *inside* a meeting event.

`test_meeting_journal_contracts` validates the journal's envelopes -- the
record that carries a payload, hashes it and orders it. It says nothing about
the payload itself, which is where the two newest contracts live: a reviewed
summary and a captured quick note.

The validators are hand-rolled and standard-library only, for the same reason
the rest of this package is: `jsonschema` is not a dependency, and a contract
that can only be checked when an optional package happens to be installed is
not checked. The producers in `transcription-runtime` import these directly, so
a schema change breaks the producer rather than the vault.
"""

import datetime as dt
import json
import re
import unittest
import uuid
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
SUMMARY_SCHEMA = ROOT / "schemas" / "meeting-summary-v1.schema.json"
QUICK_NOTE_SCHEMA = ROOT / "schemas" / "quick-note-v1.schema.json"
SUMMARY_FIXTURE = ROOT / "fixtures" / "meeting-summary-v1-valid.json"
QUICK_NOTE_FIXTURES = (
    ROOT / "fixtures" / "quick-note-v1-inbox.json",
    ROOT / "fixtures" / "quick-note-v1-in-meeting.json",
)

UUID4_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)
ATTACHMENT_NAME_PATTERN = (
    r"^aimeetings-screenshot-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-"
    r"[89ab][0-9a-f]{3}-[0-9a-f]{12}\.png$"
)
UUID45_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[45][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)
QUICK_NOTE_SOURCES = ("hotkey", "menu", "dictation", "ocr", "import")

SUMMARY_KEYS = {
    "version",
    "meeting_id",
    "summary_id",
    "revision",
    "provider",
    "model",
    "template",
    "inputs",
    "markdown",
    "approved_by_human",
    "produced_at",
}
SUMMARY_INPUT_REQUIRED = {"quick_notes", "transcript_chars"}
SUMMARY_INPUT_KEYS = SUMMARY_INPUT_REQUIRED | {
    "transcript_segments", "participant_evidence", "ocr_captures", "context_hash",
}
QUICK_NOTE_REQUIRED = {"version", "note_id", "text", "captured_at", "source"}
QUICK_NOTE_KEYS = QUICK_NOTE_REQUIRED | {
    "meeting_id", "tags", "media_offset_ms", "attachment",
}


def _require_keys(payload: dict[str, Any], required: set[str], label: str) -> None:
    missing = required - payload.keys()
    if missing:
        raise AssertionError(f"{label} missing fields: {sorted(missing)}")


def _reject_extras(payload: dict[str, Any], allowed: set[str], label: str) -> None:
    extras = set(payload.keys()) - allowed
    if extras:
        raise AssertionError(f"{label} unknown fields: {sorted(extras)}")


def _as_timestamp(value: Any, field: str) -> None:
    if not isinstance(value, str):
        raise AssertionError(f"{field} must be a timestamp")
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise AssertionError(f"{field} must be RFC3339") from exc
    if parsed.tzinfo is None:
        raise AssertionError(f"{field} must carry a UTC offset")


def _as_bounded_str(value: Any, field: str, *, minimum: int, maximum: int) -> str:
    if not isinstance(value, str):
        raise AssertionError(f"{field} must be a string")
    if not minimum <= len(value) <= maximum:
        raise AssertionError(f"{field} length {len(value)} outside [{minimum}, {maximum}]")
    return value


def _as_int_at_least(value: Any, field: str, minimum: int) -> int:
    # `bool` is an `int` in Python, so `True` would otherwise pass as revision 1.
    if isinstance(value, bool) or not isinstance(value, int):
        raise AssertionError(f"{field} must be an integer")
    if value < minimum:
        raise AssertionError(f"{field} must be >= {minimum}")
    return value


def _as_uuid(value: Any, field: str, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str):
        raise AssertionError(f"{field} must be a UUID string")
    try:
        text = str(uuid.UUID(value))
    except ValueError as exc:
        raise AssertionError(f"{field} must be a UUID string") from exc
    if not pattern.fullmatch(text):
        raise AssertionError(f"{field} has the wrong UUID version")
    return text


def _validate_meeting_summary(
    payload: Any, expected_meeting_id: str | None = None
) -> None:
    if not isinstance(payload, dict):
        raise AssertionError("meeting summary must be an object")
    _require_keys(payload, SUMMARY_KEYS, "meeting summary")
    _reject_extras(payload, SUMMARY_KEYS, "meeting summary")
    if payload["version"] != 1 or isinstance(payload["version"], bool):
        raise AssertionError("meeting summary version must be 1")
    meeting_id = _as_uuid(payload["meeting_id"], "meeting_id", UUID4_RE)
    if expected_meeting_id is not None and meeting_id != expected_meeting_id:
        raise AssertionError("summary meeting_id mismatch")
    _as_uuid(payload["summary_id"], "summary_id", UUID45_RE)
    _as_int_at_least(payload["revision"], "revision", 1)
    _as_bounded_str(payload["provider"], "provider", minimum=1, maximum=64)
    _as_bounded_str(payload["model"], "model", minimum=1, maximum=200)
    _as_bounded_str(payload["template"], "template", minimum=1, maximum=64)
    inputs = payload["inputs"]
    if not isinstance(inputs, dict):
        raise AssertionError("inputs must be an object")
    _require_keys(inputs, SUMMARY_INPUT_REQUIRED, "summary inputs")
    _reject_extras(inputs, SUMMARY_INPUT_KEYS, "summary inputs")
    for key in sorted((SUMMARY_INPUT_KEYS - {"context_hash"}) & inputs.keys()):
        _as_int_at_least(inputs[key], f"inputs.{key}", 0)
    if "context_hash" in inputs and not re.fullmatch(r"[0-9a-f]{64}", inputs["context_hash"]):
        raise AssertionError("inputs.context_hash must be sha256")
    _as_bounded_str(payload["markdown"], "markdown", minimum=1, maximum=200000)
    if payload["approved_by_human"] is not True:
        raise AssertionError("approved_by_human must be exactly true")
    _as_timestamp(payload["produced_at"], "produced_at")


def _validate_quick_note(payload: Any, *, expect_meeting: bool | None = None) -> None:
    if not isinstance(payload, dict):
        raise AssertionError("quick note must be an object")
    _require_keys(payload, QUICK_NOTE_REQUIRED, "quick note")
    _reject_extras(payload, QUICK_NOTE_KEYS, "quick note")
    if payload["version"] != 1 or isinstance(payload["version"], bool):
        raise AssertionError("quick note version must be 1")
    _as_uuid(payload["note_id"], "note_id", UUID4_RE)
    _as_bounded_str(payload["text"], "text", minimum=1, maximum=8192)
    _as_timestamp(payload["captured_at"], "captured_at")
    if payload["source"] not in QUICK_NOTE_SOURCES:
        raise AssertionError(f"source {payload['source']!r} is not a capture route")
    meeting_id = payload.get("meeting_id")
    if meeting_id is not None:
        _as_uuid(meeting_id, "meeting_id", UUID4_RE)
    if expect_meeting is True and meeting_id is None:
        raise AssertionError("expected a meeting-scoped quick note")
    if expect_meeting is False and meeting_id is not None:
        raise AssertionError("expected an inbox quick note")
    tags = payload.get("tags")
    if tags is not None:
        if not isinstance(tags, list) or len(tags) > 32:
            raise AssertionError("tags must be an array of at most 32 entries")
        for index, tag in enumerate(tags):
            _as_bounded_str(tag, f"tags[{index}]", minimum=1, maximum=64)
    offset = payload.get("media_offset_ms")
    if offset is not None:
        if not isinstance(offset, int) or isinstance(offset, bool):
            raise AssertionError("media_offset_ms must be an integer")
        if offset < 0 or offset > 86_400_000:
            raise AssertionError("media_offset_ms must be a position in a recording")
        if meeting_id is None:
            # An inbox note has no recording to be an offset into, so a value
            # here is a client that believes this note is going somewhere it is
            # not.
            raise AssertionError("media_offset_ms is meaningless without a meeting")
    attachment = payload.get("attachment")
    if attachment is not None:
        if payload["source"] != "ocr" or not isinstance(attachment, dict):
            raise AssertionError("attachment is only valid for OCR captures")
        expected = {
            "name", "sha256", "media_type", "byte_size", "width_px", "height_px",
        }
        _require_keys(attachment, expected, "quick note attachment")
        _reject_extras(attachment, expected, "quick note attachment")
        if not re.fullmatch(
            ATTACHMENT_NAME_PATTERN,
            attachment["name"],
        ):
            raise AssertionError("invalid screenshot attachment name")
        if not re.fullmatch(r"[0-9a-f]{64}", attachment["sha256"]):
            raise AssertionError("invalid screenshot sha256")
        if attachment["media_type"] != "image/png":
            raise AssertionError("screenshot media_type must be image/png")
        for key, maximum in (
            ("byte_size", 8 * 1024 * 1024),
            ("width_px", 16384),
            ("height_px", 16384),
        ):
            value = attachment[key]
            if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= maximum:
                raise AssertionError(f"invalid screenshot {key}")


class JournalPayloadContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.summary_schema = json.loads(SUMMARY_SCHEMA.read_text(encoding="utf-8"))
        cls.quick_note_schema = json.loads(QUICK_NOTE_SCHEMA.read_text(encoding="utf-8"))
        cls.summary = json.loads(SUMMARY_FIXTURE.read_text(encoding="utf-8"))
        cls.quick_notes = [
            json.loads(path.read_text(encoding="utf-8")) for path in QUICK_NOTE_FIXTURES
        ]

    def test_the_fixtures_actually_loaded(self):
        """Every case below reads these; an empty load would pass them all."""
        self.assertEqual(2, len(self.quick_notes))
        self.assertTrue(self.summary.get("markdown"))

    def test_fixtures_satisfy_the_validators(self):
        _validate_meeting_summary(self.summary, expected_meeting_id=self.summary["meeting_id"])
        _validate_quick_note(self.quick_notes[0], expect_meeting=False)
        _validate_quick_note(self.quick_notes[1], expect_meeting=True)

    def test_validators_agree_with_the_schema_on_required_keys(self):
        """A hand-rolled validator drifting from its schema checks nothing.

        The failure this prevents is the quiet one: the schema gains a field,
        the validator does not, and the producer stops being checked against
        the half of the contract that moved.
        """
        self.assertEqual(set(self.summary_schema["required"]), SUMMARY_KEYS)
        self.assertEqual(set(self.summary_schema["properties"]), SUMMARY_KEYS)
        self.assertEqual(set(self.quick_note_schema["required"]), QUICK_NOTE_REQUIRED)
        self.assertEqual(set(self.quick_note_schema["properties"]), QUICK_NOTE_KEYS)
        self.assertEqual(
            QUICK_NOTE_SOURCES,
            tuple(self.quick_note_schema["properties"]["source"]["enum"]),
        )
        self.assertEqual(
            ATTACHMENT_NAME_PATTERN,
            self.quick_note_schema["properties"]["attachment"]["properties"]["name"]["pattern"],
        )
        self.assertEqual(
            "ocr",
            self.quick_note_schema["allOf"][0]["then"]["properties"]["source"]["const"],
        )

    def test_an_unreviewed_summary_is_refused(self):
        broken = dict(self.summary, approved_by_human=False)
        with self.assertRaises(AssertionError):
            _validate_meeting_summary(broken)

    def test_a_truthy_non_true_approval_is_refused(self):
        # `1` is truthy and would satisfy a naive `if not approved` check, so
        # the near miss is pinned rather than only the obvious `False`.
        broken = dict(self.summary, approved_by_human=1)
        with self.assertRaises(AssertionError):
            _validate_meeting_summary(broken)

    def test_an_empty_summary_is_refused(self):
        with self.assertRaises(AssertionError):
            _validate_meeting_summary(dict(self.summary, markdown=""))

    def test_a_summary_revision_starts_at_one(self):
        with self.assertRaises(AssertionError):
            _validate_meeting_summary(dict(self.summary, revision=0))

    def test_a_boolean_revision_is_refused(self):
        with self.assertRaises(AssertionError):
            _validate_meeting_summary(dict(self.summary, revision=True))

    def test_a_v5_summary_meeting_id_is_refused(self):
        derived = str(uuid.uuid5(uuid.NAMESPACE_URL, "aimeetings"))
        with self.assertRaises(AssertionError):
            _validate_meeting_summary(dict(self.summary, meeting_id=derived))

    def test_an_unknown_field_on_a_summary_is_refused(self):
        with self.assertRaises(AssertionError):
            _validate_meeting_summary(dict(self.summary, authority="authoritative"))

    def test_an_empty_quick_note_is_refused(self):
        with self.assertRaises(AssertionError):
            _validate_quick_note(dict(self.quick_notes[0], text=""))

    def test_an_unlisted_capture_source_is_refused(self):
        with self.assertRaises(AssertionError):
            _validate_quick_note(dict(self.quick_notes[0], source="clipboard"))

    def test_a_v5_note_id_is_refused(self):
        derived = str(uuid.uuid5(uuid.NAMESPACE_URL, "aimeetings"))
        with self.assertRaises(AssertionError):
            _validate_quick_note(dict(self.quick_notes[0], note_id=derived))

    def test_a_null_meeting_id_is_a_valid_inbox_note(self):
        payload = dict(self.quick_notes[1])
        self.assertIsNotNone(payload["meeting_id"],
                             "the fixture must start meeting-scoped")
        payload["meeting_id"] = None
        # A media offset goes with the meeting: an inbox note has no recording
        # to be an offset into, and the contract refuses the pair.
        payload.pop("media_offset_ms", None)
        _validate_quick_note(payload, expect_meeting=False)

    def test_the_fixtures_carry_a_real_local_offset(self):
        """The fixtures are the worked example of the offset rule.

        A fixture spelled `+00:00` would pass every check here while quietly
        demonstrating the exact shape the rule exists to forbid, and a client
        author copying it would reintroduce the bug.
        """
        for note in self.quick_notes:
            captured = note["captured_at"]
            self.assertRegex(captured, r"[+-]\d{2}:\d{2}$",
                             f"{captured} must show an explicit local offset")
            self.assertNotEqual(captured[-6:], "+00:00",
                                f"{captured} demonstrates the GMT shape")

    def test_a_captured_at_without_an_offset_is_refused(self):
        for bare in ("2026-09-02T07:30:00", "2026-09-02"):
            with self.assertRaises(AssertionError, msg=f"accepted {bare!r}"):
                _validate_quick_note(dict(self.quick_notes[0],
                                          captured_at=bare))

    def test_a_media_offset_on_an_inbox_note_is_refused(self):
        payload = dict(self.quick_notes[0])
        self.assertIsNone(payload["meeting_id"],
                          "the fixture must already be an inbox note")
        self.assertNotIn("media_offset_ms", payload)
        # Proving the fixture is otherwise valid, so the refusal below is
        # attributable to the offset and not to something else in the payload.
        _validate_quick_note(payload, expect_meeting=False)
        with self.assertRaises(AssertionError):
            _validate_quick_note(dict(payload, media_offset_ms=1000),
                                 expect_meeting=False)

    def test_a_negative_media_offset_is_refused(self):
        with self.assertRaises(AssertionError):
            _validate_quick_note(dict(self.quick_notes[0], media_offset_ms=-1))


if __name__ == "__main__":
    unittest.main()
