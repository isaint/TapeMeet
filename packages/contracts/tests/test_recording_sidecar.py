import copy
import datetime as dt
import json
import math
import re
import unittest
from pathlib import Path, PurePosixPath
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATHS = {
    version: ROOT / "schemas" / f"recording-sidecar-v{version}.schema.json"
    for version in (2, 3)
}
FIXTURES = sorted((ROOT / "fixtures").glob("recording-sidecar-v*-*.json"))
REQUIRED = {
    "version", "title", "appName", "startedAt", "stoppedAt",
    "participants", "micDelaySeconds", "files",
}
FILE_ROLES = ("mix", "app", "mic")
UUID4 = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)


def _is_string_or_null(value: Any) -> bool:
    return value is None or isinstance(value, str)


def _date_time(value: Any) -> dt.datetime:
    if not isinstance(value, str):
        raise AssertionError("timestamp must be a string")
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise AssertionError(f"invalid RFC 3339 timestamp: {value}") from exc
    if parsed.tzinfo is None:
        raise AssertionError("timestamp must include a UTC offset")
    return parsed


def _relative_note_path(value: Any) -> None:
    if value is None:
        return
    if not isinstance(value, str) or not value or "\\" in value:
        raise AssertionError("noteRelativePath must be null or a non-empty POSIX path")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        raise AssertionError("noteRelativePath must stay beneath the vault root")


def _file_name(value: Any, role: str) -> None:
    if value is None:
        return
    if not isinstance(value, str) or not value or "/" in value or "\\" in value:
        raise AssertionError(f"files.{role} must be null or a basename")


def _meeting_id(value: Any, version: int) -> None:
    """The live meeting journal a recording belongs to, when it has one.

    The runtime turns this id straight into a directory name, so anything that
    is not exactly a UUIDv4 has to be refused here rather than at the point
    where a path is built from it.
    """
    if value is None:
        return
    if version < 3:
        raise AssertionError("meetingId requires sidecar version 3")
    if not isinstance(value, str) or not UUID4.fullmatch(value):
        raise AssertionError("meetingId must be null or a UUIDv4 string")


def validate_sidecar(payload: Any) -> None:
    if not isinstance(payload, dict):
        raise AssertionError("sidecar must be an object")
    missing = REQUIRED - payload.keys()
    if missing:
        raise AssertionError(f"missing required fields: {sorted(missing)}")
    version = payload["version"]
    if version not in SCHEMA_PATHS or isinstance(version, bool):
        raise AssertionError("version must be a supported integer")
    for key in ("title", "appName"):
        if not _is_string_or_null(payload[key]):
            raise AssertionError(f"{key} must be string or null")
    started = _date_time(payload["startedAt"])
    stopped = _date_time(payload["stoppedAt"])
    if stopped < started:
        raise AssertionError("stoppedAt must not precede startedAt")
    participants = payload["participants"]
    if not isinstance(participants, list) or not all(
        isinstance(value, str) for value in participants
    ):
        raise AssertionError("participants must be an array of strings")
    delay = payload["micDelaySeconds"]
    if isinstance(delay, bool) or not isinstance(delay, (int, float)) or not math.isfinite(delay):
        raise AssertionError("micDelaySeconds must be a finite number")
    _relative_note_path(payload.get("noteRelativePath"))
    _meeting_id(payload.get("meetingId"), version)
    files = payload["files"]
    if not isinstance(files, dict) or "mix" not in files:
        raise AssertionError("files must be an object with required mix")
    if set(files) - set(FILE_ROLES):
        raise AssertionError("files contains an unknown role")
    for role in FILE_ROLES:
        _file_name(files.get(role), role)
    if not any(files.get(role) is not None for role in FILE_ROLES):
        raise AssertionError("at least one audio file is required")
    calendar_event = payload.get("calendarEvent")
    if calendar_event is not None:
        if version < 3 or not isinstance(calendar_event, dict):
            raise AssertionError("calendarEvent requires sidecar version 3")
        for key in ("title", "startAt", "endAt", "participants"):
            if key not in calendar_event:
                raise AssertionError(f"calendarEvent missing {key}")
        if not isinstance(calendar_event["title"], str):
            raise AssertionError("calendarEvent.title must be a string")
        start = _date_time(calendar_event["startAt"])
        end = _date_time(calendar_event["endAt"])
        if end < start:
            raise AssertionError("calendarEvent.endAt must not precede startAt")
        event_participants = calendar_event["participants"]
        if not isinstance(event_participants, list):
            raise AssertionError("calendarEvent.participants must be an array")
        for participant in event_participants:
            if not isinstance(participant, dict):
                raise AssertionError("calendar participant must be an object")
            if not isinstance(participant.get("isOrganizer"), bool):
                raise AssertionError("calendar participant isOrganizer must be boolean")
            if not isinstance(participant.get("isCurrentUser"), bool):
                raise AssertionError("calendar participant isCurrentUser must be boolean")
            for key in ("name", "email"):
                if not _is_string_or_null(participant.get(key)):
                    raise AssertionError(f"calendar participant {key} must be string or null")


class RecordingSidecarContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.schemas = {
            version: json.loads(path.read_text(encoding="utf-8"))
            for version, path in SCHEMA_PATHS.items()
        }
        cls.fixtures = [json.loads(path.read_text(encoding="utf-8")) for path in FIXTURES]

    def test_schema_declares_required_and_nullable_fields(self):
        for version, schema in self.schemas.items():
            with self.subTest(version=version):
                self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
                self.assertEqual(set(schema["required"]), REQUIRED)
                properties = schema["properties"]
                self.assertEqual(properties["version"]["const"], version)
                self.assertEqual(properties["title"]["type"], ["string", "null"])
                self.assertEqual(properties["appName"]["type"], ["string", "null"])
                self.assertEqual(properties["noteRelativePath"]["type"], ["string", "null"])
                self.assertEqual(properties["files"]["required"], ["mix"])
                audio_roles = {
                    next(iter(branch["properties"]))
                    for branch in properties["files"]["anyOf"]
                }
                self.assertEqual(audio_roles, set(FILE_ROLES))
                for role in FILE_ROLES:
                    self.assertEqual(
                        properties["files"]["properties"][role]["type"],
                        ["string", "null"],
                    )
        self.assertNotIn("calendarEvent", self.schemas[2]["properties"])
        self.assertNotIn("meetingId", self.schemas[2]["properties"])
        self.assertEqual(
            self.schemas[3]["properties"]["calendarEvent"]["required"],
            ["title", "startAt", "endAt", "participants"],
        )
        # Additive within v3: a recording that predates the field, or that was
        # never a live meeting, must stay valid, so it is optional and nullable.
        self.assertNotIn("meetingId", self.schemas[3]["required"])
        self.assertEqual(
            self.schemas[3]["properties"]["meetingId"]["type"], ["string", "null"]
        )

    def test_schema_path_patterns_compile(self):
        for schema in self.schemas.values():
            properties = schema["properties"]
            re.compile(properties["noteRelativePath"]["pattern"])
            for role in FILE_ROLES:
                re.compile(properties["files"]["properties"][role]["pattern"])
        # The schema and this test must reject the same ids, or the contract
        # passes here and the runtime refuses the sidecar in the field.
        self.assertEqual(self.schemas[3]["properties"]["meetingId"]["pattern"],
                         UUID4.pattern)

    def test_all_fixtures_satisfy_contract(self):
        self.assertGreaterEqual(len(self.fixtures), 3)
        for path, fixture in zip(FIXTURES, self.fixtures):
            with self.subTest(path=path.name):
                validate_sidecar(fixture)

    def test_rejects_missing_bad_type_and_unsafe_paths(self):
        base = self.fixtures[0]
        mutations = []
        missing = copy.deepcopy(base)
        del missing["participants"]
        mutations.append(missing)
        bad_delay = copy.deepcopy(base)
        bad_delay["micDelaySeconds"] = float("nan")
        mutations.append(bad_delay)
        bad_note = copy.deepcopy(base)
        bad_note["noteRelativePath"] = "../outside.md"
        mutations.append(bad_note)
        bad_file = copy.deepcopy(base)
        bad_file["files"]["mix"] = "audio/mix.flac"
        mutations.append(bad_file)
        no_audio = copy.deepcopy(base)
        no_audio["files"] = {"mix": None, "app": None, "mic": None}
        mutations.append(no_audio)
        backwards = copy.deepcopy(base)
        backwards["stoppedAt"] = "2026-08-24T08:59:59Z"
        mutations.append(backwards)
        v3 = next(f for f in self.fixtures if f["version"] == 3)
        # A UUIDv1 is a real UUID and still wrong: the id names a directory the
        # runtime opens, and only v4 is what the journal mints.
        for bad in ("", "not-a-uuid", "6ba7b810-9dad-11d1-80b4-00c04fd430c8",
                    "../../etc/passwd"):
            wrong_meeting = copy.deepcopy(v3)
            wrong_meeting["meetingId"] = bad
            mutations.append(wrong_meeting)
        early_meeting = copy.deepcopy(self.fixtures[0])
        early_meeting["meetingId"] = "b0f5f3a8-2f1e-4a2c-9f7a-9c2f6b1d4e35"
        mutations.append(early_meeting)
        for payload in mutations:
            with self.subTest(payload=payload):
                with self.assertRaises(AssertionError):
                    validate_sidecar(payload)


if __name__ == "__main__":
    unittest.main()
