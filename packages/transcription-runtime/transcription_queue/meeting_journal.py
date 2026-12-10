from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import re
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from .durable_io import fsync_dir, replace_durably
from .io_lock import SingleInstanceLock
from .note_targets import NoteTargetError, confine

EVENT_VERSION = 1
COMMAND_VERSION = 1
SNAPSHOT_VERSION = 1
COMMIT_VERSION = 1

JOURNAL_FOLDER = "meeting-journal"
EVENTS_FILE = "events.ndjson"
PAYLOAD_FILE = "payload.json"
COMMIT_FILE = "commit.json"
LOCK_FILE = "journal.lock"

_UUID4_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_EVENT_TYPE_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")

_EVENT_KEYS = {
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
_COMMAND_REQUIRED_KEYS = {
    "version",
    "meeting_id",
    "command_id",
    "idempotency_key",
    "event_type",
    "payload",
}
_COMMAND_OPTIONAL_KEYS = {"expected_seq", "submitted_at"}
_SNAPSHOT_KEYS = {
    "version",
    "meeting_id",
    "cutoff_seq",
    "generated_at",
    "head_hash",
    "base_state",
    "events",
}
_COMMIT_KEYS = {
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

_LOCKS: dict[Path, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


class JournalError(RuntimeError):
    """Base class for meeting-journal failures."""


class JournalValidationError(JournalError):
    """Raised when a command or payload violates the declared contract."""


class JournalConflictError(JournalError):
    """Raised when CAS/idempotency/process-lock constraints fail."""


class JournalCorruptionError(JournalError):
    """Raised when an on-disk journal violates seq/hash/json invariants.

    ``quarantine_failed`` records whether the corrupt bytes were successfully
    set aside for inspection. It never affects *whether* this error is
    raised -- the journal is untrustworthy either way -- only whether the
    evidence still exists for a human to recover by hand.
    """

    def __init__(self, *args: Any, quarantine_failed: bool = False) -> None:
        super().__init__(*args)
        self.quarantine_failed = quarantine_failed


@dataclass(frozen=True)
class ValidationReport:
    events: list[dict[str, Any]]
    recovered_tail: bool = False


@dataclass(frozen=True)
class _CommitEntry:
    manifest: dict[str, Any]
    snapshot: dict[str, Any]
    folder: Path


def canonical_json_text(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def canonical_json_bytes(value: Any) -> bytes:
    return canonical_json_text(value).encode("utf-8")


def compute_record_hash(event: Mapping[str, Any]) -> str:
    payload = dict(event)
    payload.pop("record_hash", None)
    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


def _atomic_write_bytes(data: bytes, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name("." + destination.name + ".partial")
    expected_hash = hashlib.sha256(data).hexdigest()
    try:
        with partial.open("wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        actual = partial.read_bytes()
        if len(actual) != len(data):
            raise OSError("atomic write verification failed: size mismatch")
        if hashlib.sha256(actual).hexdigest() != expected_hash:
            raise OSError("atomic write verification failed: hash mismatch")
        replace_durably(partial, destination)
    except Exception:
        partial.unlink(missing_ok=True)
        raise


def _atomic_write_text(text: str, destination: Path) -> None:
    # newline="\n" was the only reason this wrote in text mode; encoding the
    # string here keeps the single verified implementation below.
    _atomic_write_bytes(text.encode("utf-8"), destination)


def _sha256_file(path: Path) -> str | None:
    """Digest of a file, or None when it is absent or unreadable."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except (FileNotFoundError, IsADirectoryError):
        return None


# Public alias. The verified write path (temp file, fsync, read-back size and
# SHA-256 check, atomic rename) is the only one this package may use for a
# document a crash must never leave half-written; re-implementing it elsewhere
# is how the second copy quietly loses the verification step.
atomic_write_text = _atomic_write_text


def _utcnow() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _meeting_lock(path: Path) -> threading.RLock:
    with _LOCKS_GUARD:
        lock = _LOCKS.get(path)
        if lock is None:
            lock = threading.RLock()
            _LOCKS[path] = lock
        return lock


def _as_uuid4(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise JournalValidationError(f"{field} must be a UUIDv4 string")
    try:
        parsed = uuid.UUID(value)
    except ValueError as exc:
        raise JournalValidationError(f"{field} must be a UUIDv4 string") from exc
    text = str(parsed)
    if not _UUID4_RE.fullmatch(text):
        raise JournalValidationError(f"{field} must be a UUIDv4 string")
    return text


def parse_uuid4(value: Any, field: str) -> str:
    """The journal's UUIDv4 rule, for callers holding an id from outside it.

    A meeting id that arrives in a recording sidecar has to be rejected by
    exactly the rule the journal would apply, or it fails later — after a
    folder has been created for it — instead of at the boundary.
    """
    return _as_uuid4(value, field)


def _as_non_negative_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise JournalValidationError(f"{field} must be a non-negative integer")
    return value


def _as_positive_int(value: Any, field: str) -> int:
    result = _as_non_negative_int(value, field)
    if result < 1:
        raise JournalValidationError(f"{field} must be a positive integer")
    return result


def _as_optional_non_negative_int(value: Any, field: str) -> int | None:
    if value is None:
        return None
    return _as_non_negative_int(value, field)


def _as_timestamp(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise JournalValidationError(f"{field} must be an RFC3339 timestamp string")
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise JournalValidationError(f"{field} must be an RFC3339 timestamp string") from exc
    if parsed.tzinfo is None:
        raise JournalValidationError(f"{field} must include a UTC offset")
    return value


def _as_event_type(value: Any, field: str = "event_type") -> str:
    if not isinstance(value, str) or not _EVENT_TYPE_RE.fullmatch(value):
        raise JournalValidationError(
            f"{field} must match {_EVENT_TYPE_RE.pattern} and be <=64 chars"
        )
    return value


def _ensure_finite_numbers(value: Any, field: str) -> None:
    """Reject NaN/Infinity anywhere inside a nested structure.

    json.loads accepts the bare literals even though RFC 8259 does not, and
    canonical_json_text serialises with allow_nan=False. Without this check a
    non-finite float reaches serialisation and raises a bare ValueError, which
    is not a JournalError and so escapes every caller's error handling. The
    HTTP surface rejects these at the request boundary too; this is the
    defence for direct library callers and for hand-edited journals on disk.
    """
    if isinstance(value, float):
        if not math.isfinite(value):
            raise JournalValidationError(f"{field} must contain only finite numbers")
        return
    if isinstance(value, Mapping):
        for child in value.values():
            _ensure_finite_numbers(child, field)
    elif isinstance(value, (list, tuple)):
        for child in value:
            _ensure_finite_numbers(child, field)


def _ensure_object(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise JournalValidationError(f"{field} must be an object")
    _ensure_finite_numbers(value, field)
    return value


def _validate_context_range(event_type: str, payload: Mapping[str, Any]) -> None:
    if event_type != "meeting_context":
        return
    start_present = "range_start_ms" in payload
    end_present = "range_end_ms" in payload
    if start_present != end_present:
        raise JournalValidationError(
            "meeting_context range_start_ms and range_end_ms must appear together"
        )
    if not start_present:
        return
    start, end = payload["range_start_ms"], payload["range_end_ms"]
    if (
        isinstance(start, bool)
        or not isinstance(start, int)
        or start < 0
        or isinstance(end, bool)
        or not isinstance(end, int)
        or end < start
    ):
        raise JournalValidationError(
            "meeting_context range must be non-negative with end >= start"
        )


def _ensure_keys(
    payload: Mapping[str, Any],
    *,
    required: set[str],
    optional: set[str] | None = None,
    label: str,
) -> None:
    optional = optional or set()
    missing = required - payload.keys()
    if missing:
        raise JournalValidationError(f"{label} missing required fields: {sorted(missing)}")
    allowed = required | optional
    extras = set(payload.keys()) - allowed
    if extras:
        raise JournalValidationError(f"{label} has unknown fields: {sorted(extras)}")


def _payload_semantics(event_type: str, payload: Mapping[str, Any]) -> str:
    return canonical_json_text({"event_type": event_type, "payload": payload})


def validate_meeting_event(
    payload: Mapping[str, Any], *, expected_meeting_id: str | None = None
) -> dict[str, Any]:
    _ensure_keys(payload, required=_EVENT_KEYS, label="meeting event")
    event = dict(payload)
    version = event.get("version")
    if version != EVENT_VERSION or isinstance(version, bool):
        raise JournalValidationError("meeting event version must be 1")
    meeting_id = _as_uuid4(event.get("meeting_id"), "meeting_id")
    if expected_meeting_id and meeting_id != expected_meeting_id:
        raise JournalValidationError("meeting_id does not match this journal")
    event["meeting_id"] = meeting_id
    event["event_id"] = _as_uuid4(event.get("event_id"), "event_id")
    event["idempotency_key"] = _as_uuid4(event.get("idempotency_key"), "idempotency_key")
    event["seq"] = _as_positive_int(event.get("seq"), "seq")
    event["event_type"] = _as_event_type(event.get("event_type"))
    event["payload"] = _ensure_object(event.get("payload"), "payload")
    _validate_context_range(event["event_type"], event["payload"])
    event["created_at"] = _as_timestamp(event.get("created_at"), "created_at")
    prev_hash = event.get("prev_hash")
    if not isinstance(prev_hash, str) or (prev_hash and not _HASH_RE.fullmatch(prev_hash)):
        raise JournalValidationError("prev_hash must be empty or a lowercase SHA-256 hex")
    event["prev_hash"] = prev_hash
    record_hash = event.get("record_hash")
    if not isinstance(record_hash, str) or not _HASH_RE.fullmatch(record_hash):
        raise JournalValidationError("record_hash must be a lowercase SHA-256 hex")
    event["record_hash"] = record_hash
    return event


def validate_command_envelope(
    payload: Mapping[str, Any], *, expected_meeting_id: str | None = None
) -> dict[str, Any]:
    _ensure_keys(
        payload,
        required=_COMMAND_REQUIRED_KEYS,
        optional=_COMMAND_OPTIONAL_KEYS,
        label="command envelope",
    )
    command = dict(payload)
    version = command.get("version")
    if version != COMMAND_VERSION or isinstance(version, bool):
        raise JournalValidationError("command envelope version must be 1")
    meeting_id = _as_uuid4(command.get("meeting_id"), "meeting_id")
    if expected_meeting_id and meeting_id != expected_meeting_id:
        raise JournalValidationError("meeting_id does not match this journal")
    command["meeting_id"] = meeting_id
    command["command_id"] = _as_uuid4(command.get("command_id"), "command_id")
    command["idempotency_key"] = _as_uuid4(command.get("idempotency_key"), "idempotency_key")
    command["event_type"] = _as_event_type(command.get("event_type"))
    command["payload"] = _ensure_object(command.get("payload"), "payload")
    _validate_context_range(command["event_type"], command["payload"])
    command["expected_seq"] = _as_optional_non_negative_int(
        command.get("expected_seq"), "expected_seq"
    )
    submitted_at = command.get("submitted_at")
    command["submitted_at"] = (
        None if submitted_at is None else _as_timestamp(submitted_at, "submitted_at")
    )
    return command


def validate_base_snapshot(
    payload: Mapping[str, Any], *, expected_meeting_id: str | None = None
) -> dict[str, Any]:
    _ensure_keys(payload, required=_SNAPSHOT_KEYS, label="base snapshot")
    snapshot = dict(payload)
    version = snapshot.get("version")
    if version != SNAPSHOT_VERSION or isinstance(version, bool):
        raise JournalValidationError("base snapshot version must be 1")
    meeting_id = _as_uuid4(snapshot.get("meeting_id"), "meeting_id")
    if expected_meeting_id and meeting_id != expected_meeting_id:
        raise JournalValidationError("meeting_id does not match this journal")
    snapshot["meeting_id"] = meeting_id
    snapshot["cutoff_seq"] = _as_non_negative_int(snapshot.get("cutoff_seq"), "cutoff_seq")
    snapshot["generated_at"] = _as_timestamp(snapshot.get("generated_at"), "generated_at")
    head_hash = snapshot.get("head_hash")
    if not isinstance(head_hash, str) or (head_hash and not _HASH_RE.fullmatch(head_hash)):
        raise JournalValidationError("head_hash must be empty or a lowercase SHA-256 hex")
    snapshot["head_hash"] = head_hash
    snapshot["base_state"] = _ensure_object(snapshot.get("base_state"), "base_state")
    events = snapshot.get("events")
    if not isinstance(events, list):
        raise JournalValidationError("events must be an array")
    normalized_events = [
        validate_meeting_event(item, expected_meeting_id=meeting_id) for item in events
    ]
    expected_seq = 1
    expected_prev = ""
    for index, event in enumerate(normalized_events):
        if event["seq"] != expected_seq:
            raise JournalValidationError(
                f"events[{index}] seq must be {expected_seq}, got {event['seq']}"
            )
        if event["prev_hash"] != expected_prev:
            raise JournalValidationError(
                f"events[{index}] prev_hash must be {expected_prev!r}, got {event['prev_hash']!r}"
            )
        expected_hash = compute_record_hash(event)
        if event["record_hash"] != expected_hash:
            raise JournalValidationError(
                f"events[{index}] record_hash mismatch: expected {expected_hash}"
            )
        expected_prev = event["record_hash"]
        expected_seq += 1
    if normalized_events:
        tail = normalized_events[-1]
        if tail["seq"] != snapshot["cutoff_seq"]:
            raise JournalValidationError("cutoff_seq must equal tail event seq")
        if snapshot["head_hash"] != tail["record_hash"]:
            raise JournalValidationError("head_hash must equal tail event record_hash")
    elif snapshot["cutoff_seq"] != 0 or snapshot["head_hash"] != "":
        raise JournalValidationError("empty events require cutoff_seq=0 and empty head_hash")
    snapshot["events"] = normalized_events
    return snapshot


def validate_commit_manifest(
    payload: Mapping[str, Any],
    *,
    expected_meeting_id: str | None = None,
    expected_staging_id: str | None = None,
) -> dict[str, Any]:
    _ensure_keys(payload, required=_COMMIT_KEYS, label="commit manifest")
    manifest = dict(payload)
    version = manifest.get("version")
    if version != COMMIT_VERSION or isinstance(version, bool):
        raise JournalValidationError("commit manifest version must be 1")
    meeting_id = _as_uuid4(manifest.get("meeting_id"), "meeting_id")
    if expected_meeting_id and meeting_id != expected_meeting_id:
        raise JournalValidationError("meeting_id does not match this journal")
    manifest["meeting_id"] = meeting_id
    staging_id = _as_uuid4(manifest.get("staging_id"), "staging_id")
    if expected_staging_id and staging_id != expected_staging_id:
        raise JournalValidationError("staging_id does not match staging folder name")
    manifest["staging_id"] = staging_id
    manifest["cutoff_seq"] = _as_non_negative_int(manifest.get("cutoff_seq"), "cutoff_seq")
    manifest["commit_revision"] = _as_positive_int(
        manifest.get("commit_revision"), "commit_revision"
    )
    payload_file = manifest.get("payload_file")
    if payload_file != PAYLOAD_FILE:
        raise JournalValidationError(f"payload_file must be {PAYLOAD_FILE}")
    manifest["payload_file"] = payload_file
    payload_sha = manifest.get("payload_sha256")
    if not isinstance(payload_sha, str) or not _HASH_RE.fullmatch(payload_sha):
        raise JournalValidationError("payload_sha256 must be a lowercase SHA-256 hex")
    manifest["payload_sha256"] = payload_sha
    manifest["event_count"] = _as_non_negative_int(manifest.get("event_count"), "event_count")
    head_hash = manifest.get("head_hash")
    if not isinstance(head_hash, str) or (head_hash and not _HASH_RE.fullmatch(head_hash)):
        raise JournalValidationError("head_hash must be empty or a lowercase SHA-256 hex")
    manifest["head_hash"] = head_hash
    manifest["committed_at"] = _as_timestamp(manifest.get("committed_at"), "committed_at")
    return manifest


class MeetingJournal:
    """Append-only local meeting journal in the runtime state workspace."""

    def __init__(self, state_workspace: Path | str, meeting_id: str):
        self.state_workspace = Path(state_workspace).resolve()
        self.state_workspace.mkdir(parents=True, exist_ok=True)
        self.meeting_id = _as_uuid4(meeting_id, "meeting_id")
        self.meeting_root = self._inside(
            self.state_workspace / JOURNAL_FOLDER / self.meeting_id
        )
        self.events_path = self._inside(self.meeting_root / EVENTS_FILE)
        self.lock_path = self._inside(self.meeting_root / LOCK_FILE)
        self.quarantine_root = self._inside(self.meeting_root / "quarantine")
        self.staging_root = self._inside(self.meeting_root / ".staging")
        self._lock = _meeting_lock(self.meeting_root)

    def append_command(self, envelope: Mapping[str, Any]) -> dict[str, Any]:
        with self._lock, self._process_lock():
            command = validate_command_envelope(
                envelope, expected_meeting_id=self.meeting_id
            )
            report = self._load_events_locked(recover_tail=True)
            existing = next(
                (
                    event
                    for event in report.events
                    if event["idempotency_key"] == command["idempotency_key"]
                ),
                None,
            )
            if existing is not None:
                existing_semantics = _payload_semantics(
                    existing["event_type"], existing["payload"]
                )
                command_semantics = _payload_semantics(
                    command["event_type"], command["payload"]
                )
                if existing_semantics != command_semantics:
                    raise JournalConflictError(
                        "idempotency_key already exists with different event_type/payload"
                    )
                return {
                    "status": "duplicate",
                    "event": existing,
                    "recovered_tail": report.recovered_tail,
                }

            current_seq = report.events[-1]["seq"] if report.events else 0
            if command["expected_seq"] is not None and command["expected_seq"] != current_seq:
                raise JournalConflictError(
                    f"expected_seq={command['expected_seq']} but current_seq={current_seq}"
                )

            event = {
                "version": EVENT_VERSION,
                "meeting_id": self.meeting_id,
                "event_id": str(uuid.uuid4()),
                "idempotency_key": command["idempotency_key"],
                "seq": current_seq + 1,
                "event_type": command["event_type"],
                "payload": command["payload"],
                "created_at": command["submitted_at"] or _utcnow(),
                "prev_hash": report.events[-1]["record_hash"] if report.events else "",
            }
            event["record_hash"] = compute_record_hash(event)
            self._append_event_line_locked(event)
            return {
                "status": "appended",
                "event": event,
                "recovered_tail": report.recovered_tail,
            }

    def validate(self) -> ValidationReport:
        with self._lock, self._process_lock():
            return self._load_events_locked(recover_tail=False)

    def recover(self) -> ValidationReport:
        with self._lock, self._process_lock():
            return self._load_events_locked(recover_tail=True)

    def quarantine(self, reason: str) -> Path:
        with self._lock, self._process_lock():
            raw = self._read_events_locked()
            if not raw:
                raise JournalValidationError("journal is empty; nothing to quarantine")
            return self._quarantine_locked(raw, reason)

    def stage_cutoff(
        self, cutoff_seq: int, *, base_state: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        with self._lock, self._process_lock():
            cutoff = _as_non_negative_int(cutoff_seq, "cutoff_seq")
            report = self._load_events_locked(recover_tail=True)
            current_seq = report.events[-1]["seq"] if report.events else 0
            if cutoff > current_seq:
                raise JournalValidationError(
                    f"cutoff_seq={cutoff} exceeds current_seq={current_seq}"
                )
            selected = [event for event in report.events if event["seq"] <= cutoff]
            snapshot = {
                "version": SNAPSHOT_VERSION,
                "meeting_id": self.meeting_id,
                "cutoff_seq": cutoff,
                "generated_at": _utcnow(),
                "head_hash": selected[-1]["record_hash"] if selected else "",
                "base_state": dict(base_state or {}),
                "events": selected,
            }
            snapshot = validate_base_snapshot(snapshot, expected_meeting_id=self.meeting_id)
            staging_id = str(uuid.uuid4())
            staging_path = self._inside(self.staging_root / staging_id)
            staging_path.mkdir(parents=True, exist_ok=False)
            # The directory entry itself has to reach stable storage, or a crash
            # can lose the whole staging folder even though payload.json below
            # was fsynced into it.
            fsync_dir(self.staging_root)
            payload_path = self._inside(staging_path / PAYLOAD_FILE)
            _atomic_write_text(canonical_json_text(snapshot) + "\n", payload_path)
            return {
                "staging_id": staging_id,
                "payload_path": str(payload_path),
                "snapshot": snapshot,
                "recovered_tail": report.recovered_tail,
            }

    def commit_staging(self, staging_id: str) -> dict[str, Any]:
        with self._lock, self._process_lock():
            staging_uuid = _as_uuid4(staging_id, "staging_id")
            staging_path = self._inside(self.staging_root / staging_uuid)
            if not staging_path.is_dir():
                raise JournalValidationError("staging payload does not exist")

            payload_path = self._inside(staging_path / PAYLOAD_FILE)
            if not payload_path.is_file():
                raise JournalValidationError("staging payload missing payload.json")
            payload_bytes = payload_path.read_bytes()
            payload_hash = hashlib.sha256(payload_bytes).hexdigest()
            snapshot = self._parse_snapshot_payload(
                payload_bytes, where=f"staging payload {staging_uuid}"
            )

            commit_path = self._inside(staging_path / COMMIT_FILE)
            if commit_path.is_file():
                existing_raw = json.loads(commit_path.read_text(encoding="utf-8"))
                existing = validate_commit_manifest(
                    _ensure_object(existing_raw, "existing commit manifest"),
                    expected_meeting_id=self.meeting_id,
                    expected_staging_id=staging_uuid,
                )
                self._cross_check_manifest_snapshot(
                    existing, snapshot, payload_hash, where=f"staging {staging_uuid}"
                )
                return existing

            entries = self._load_commit_entries_locked()
            existing_for_cutoff = [
                entry for entry in entries if entry.manifest["cutoff_seq"] == snapshot["cutoff_seq"]
            ]
            namespace = self._materialization_namespace(snapshot)
            for entry in existing_for_cutoff:
                same_payload = entry.manifest["payload_sha256"] == payload_hash
                same_head = entry.manifest["head_hash"] == snapshot["head_hash"]
                other_namespace = self._materialization_namespace(entry.snapshot)
                independent_materializers = (
                    namespace is not None
                    and other_namespace is not None
                    and namespace != other_namespace
                )
                if not same_head or (not same_payload and not independent_materializers):
                    raise JournalConflictError(
                        f"cutoff_seq={snapshot['cutoff_seq']} already committed with different payload/head"
                    )

            next_revision = (
                max(entry.manifest["commit_revision"] for entry in entries) + 1 if entries else 1
            )
            manifest = {
                "version": COMMIT_VERSION,
                "meeting_id": self.meeting_id,
                "staging_id": staging_uuid,
                "cutoff_seq": snapshot["cutoff_seq"],
                "commit_revision": next_revision,
                "payload_file": PAYLOAD_FILE,
                "payload_sha256": payload_hash,
                "event_count": len(snapshot["events"]),
                "head_hash": snapshot["head_hash"],
                "committed_at": _utcnow(),
            }
            manifest = validate_commit_manifest(
                manifest,
                expected_meeting_id=self.meeting_id,
                expected_staging_id=staging_uuid,
            )
            self._cross_check_manifest_snapshot(
                manifest, snapshot, payload_hash, where=f"staging {staging_uuid}"
            )
            _atomic_write_text(canonical_json_text(manifest) + "\n", commit_path)
            return manifest

    def rebuild_commits(self) -> list[dict[str, Any]]:
        with self._lock, self._process_lock():
            entries = self._load_commit_entries_locked()
            sorted_entries = self._assert_and_sort_commit_entries(entries)
            return [entry.manifest for entry in sorted_entries]

    def find_materialization_commit(
        self, cutoff_seq: int, head_hash: str, *, state_key: str
    ) -> dict[str, Any] | None:
        """Return the commit carrying one materializer's merge base."""
        with self._lock, self._process_lock():
            entries = self._assert_and_sort_commit_entries(
                self._load_commit_entries_locked()
            )
            for entry in entries:
                if (
                    entry.manifest["cutoff_seq"] == cutoff_seq
                    and entry.manifest["head_hash"] == head_hash
                    and state_key in entry.snapshot["base_state"]
                ):
                    return dict(entry.manifest)
        return None

    def _inside(self, destination: Path) -> Path:
        try:
            return confine(self.state_workspace, destination)
        except NoteTargetError as exc:
            raise JournalValidationError(str(exc)) from exc

    def _process_lock(self):
        return _MeetingProcessLock(self.lock_path)

    def _append_event_line_locked(self, event: Mapping[str, Any]) -> None:
        self.meeting_root.mkdir(parents=True, exist_ok=True)
        line = canonical_json_text(dict(event))
        encoded = (line + "\n").encode("utf-8")
        # Appending to a file that already exists only needs the file's own
        # fsync. Creating it also creates a directory entry, and that link is
        # only durable once the directory itself is fsynced.
        created = not self.events_path.exists()
        with self.events_path.open("ab") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        if created:
            fsync_dir(self.meeting_root)

    def _read_events_locked(self) -> bytes:
        if not self.events_path.exists():
            return b""
        if not self.events_path.is_file():
            raise JournalCorruptionError("events.ndjson exists but is not a regular file")
        return self.events_path.read_bytes()

    def _load_events_locked(self, *, recover_tail: bool) -> ValidationReport:
        raw = self._read_events_locked()
        if not raw:
            return ValidationReport(events=[], recovered_tail=False)
        try:
            events, recovered = self._parse_events_locked(raw, recover_tail=recover_tail)
        except JournalCorruptionError as exc:
            # A quarantine failure must never replace the corruption signal:
            # the client has to be told the journal is untrustworthy so it
            # enters manual recovery, not that storage was briefly flaky.
            try:
                self._quarantine_locked(raw, str(exc))
            except OSError:
                # Report the loss of evidence without downgrading the
                # corruption signal: the client must still enter manual
                # recovery, and the operator must know the bytes are gone.
                exc.quarantine_failed = True
            raise
        return ValidationReport(events=events, recovered_tail=recovered)

    def _parse_events_locked(
        self, raw: bytes, *, recover_tail: bool
    ) -> tuple[list[dict[str, Any]], bool]:
        parts = raw.split(b"\n")
        complete = parts[:-1]
        tail = b"" if raw.endswith(b"\n") else parts[-1]
        events: list[dict[str, Any]] = []
        expected_seq = 1
        expected_prev = ""
        for line_number, line in enumerate(complete, start=1):
            event = self._parse_event_line(line, line_number)
            if event["seq"] != expected_seq:
                raise JournalCorruptionError(
                    f"line {line_number}: seq gap, expected {expected_seq} got {event['seq']}"
                )
            if event["prev_hash"] != expected_prev:
                raise JournalCorruptionError(
                    f"line {line_number}: prev_hash mismatch, "
                    f"expected {expected_prev!r} got {event['prev_hash']!r}"
                )
            expected_hash = compute_record_hash(event)
            if event["record_hash"] != expected_hash:
                raise JournalCorruptionError(
                    f"line {line_number}: record_hash mismatch, "
                    f"expected {expected_hash} got {event['record_hash']}"
                )
            expected_prev = event["record_hash"]
            expected_seq += 1
            events.append(event)
        if not tail:
            return events, False

        line_number = len(complete) + 1
        try:
            tail_text = tail.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise JournalCorruptionError(
                f"line {line_number}: tail fragment is not valid UTF-8"
            ) from exc
        if tail_text.startswith("\ufeff"):
            raise JournalCorruptionError(f"line {line_number}: tail fragment has UTF-8 BOM")
        try:
            json.loads(tail_text)
        except json.JSONDecodeError:
            if not recover_tail:
                raise JournalCorruptionError(
                    f"line {line_number}: unterminated tail fragment without trailing LF"
                ) from None
            kept = b"\n".join(complete)
            if complete:
                kept += b"\n"
            self._rewrite_events_locked(kept)
            return events, True
        raise JournalCorruptionError(
            f"line {line_number}: complete JSON without trailing LF is not recoverable"
        )

    def _parse_event_line(self, line: bytes, line_number: int) -> dict[str, Any]:
        if not line:
            raise JournalCorruptionError(f"line {line_number}: blank line is not allowed")
        try:
            text = line.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise JournalCorruptionError(f"line {line_number}: invalid UTF-8") from exc
        if text.startswith("\ufeff"):
            raise JournalCorruptionError(f"line {line_number}: UTF-8 BOM is forbidden")
        try:
            loaded = json.loads(text)
        except json.JSONDecodeError as exc:
            raise JournalCorruptionError(f"line {line_number}: invalid JSON: {exc.msg}") from exc
        event = validate_meeting_event(
            _ensure_object(loaded, f"line {line_number} event"),
            expected_meeting_id=self.meeting_id,
        )
        canonical = canonical_json_text(event)
        if text != canonical:
            raise JournalCorruptionError(
                f"line {line_number}: non-canonical JSON serialization"
            )
        return event

    def _rewrite_events_locked(self, data: bytes) -> None:
        self.meeting_root.mkdir(parents=True, exist_ok=True)
        text = data.decode("utf-8")
        _atomic_write_text(text, self.events_path)

    def _quarantine_locked(self, raw: bytes, reason: str) -> Path:
        self.quarantine_root.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(raw).hexdigest()
        token = digest[:24]
        payload_path = self._inside(self.quarantine_root / f"{token}.events.ndjson")
        reason_path = self._inside(self.quarantine_root / f"{token}.reason.txt")
        marker_path = self._inside(self.quarantine_root / f"{token}.blocked.json")
        if marker_path.is_file() and payload_path.is_file():
            try:
                marker = json.loads(marker_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise JournalCorruptionError(
                    f"quarantine marker {marker_path.name} is invalid JSON"
                ) from exc
            # The marker is only trustworthy if the payload it points at
            # really does hash to the digest it claims. A payload left
            # truncated by an earlier crash must not be certified.
            if marker.get("raw_sha256") == digest and _sha256_file(payload_path) == digest:
                return payload_path

        # Retire the marker before touching the payload: a crash mid-write
        # then leaves evidence with no certificate (retried next time), never
        # a certificate describing bytes that are no longer there.
        marker_path.unlink(missing_ok=True)
        if _sha256_file(payload_path) != digest:
            _atomic_write_bytes(raw, payload_path)
        _atomic_write_text(reason.strip() + "\n", reason_path)
        marker = {
            "raw_sha256": digest,
            "payload_file": payload_path.name,
            "reason_file": reason_path.name,
            "blocked_at": _utcnow(),
        }
        _atomic_write_text(canonical_json_text(marker) + "\n", marker_path)
        return payload_path

    def _parse_snapshot_payload(self, payload: bytes, *, where: str) -> dict[str, Any]:
        try:
            text = payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise JournalCorruptionError(f"{where} is not valid UTF-8") from exc
        if text.startswith("\ufeff"):
            raise JournalCorruptionError(f"{where} has forbidden UTF-8 BOM")
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            raise JournalCorruptionError(f"{where} is not valid JSON") from exc
        return validate_base_snapshot(
            _ensure_object(raw, where), expected_meeting_id=self.meeting_id
        )

    def _cross_check_manifest_snapshot(
        self,
        manifest: Mapping[str, Any],
        snapshot: Mapping[str, Any],
        payload_hash: str,
        *,
        where: str,
    ) -> None:
        if manifest["meeting_id"] != snapshot["meeting_id"]:
            raise JournalCorruptionError(f"{where}: meeting_id mismatch")
        if manifest["cutoff_seq"] != snapshot["cutoff_seq"]:
            raise JournalCorruptionError(f"{where}: cutoff_seq mismatch")
        if manifest["event_count"] != len(snapshot["events"]):
            raise JournalCorruptionError(f"{where}: event_count mismatch")
        if manifest["head_hash"] != snapshot["head_hash"]:
            raise JournalCorruptionError(f"{where}: head_hash mismatch")
        if manifest["payload_sha256"] != payload_hash:
            raise JournalCorruptionError(f"{where}: payload_sha256 mismatch")

    def _load_commit_entries_locked(self) -> list[_CommitEntry]:
        if not self.staging_root.is_dir():
            return []

        entries: list[_CommitEntry] = []
        for folder in self.staging_root.iterdir():
            if not folder.is_dir():
                continue
            folder = self._inside(folder)
            commit_path = self._inside(folder / COMMIT_FILE)
            if not commit_path.is_file():
                continue

            try:
                commit_raw = json.loads(commit_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise JournalCorruptionError(
                    f"commit marker in {folder.name} is invalid JSON"
                ) from exc
            manifest = validate_commit_manifest(
                _ensure_object(commit_raw, f"commit marker {folder.name}"),
                expected_meeting_id=self.meeting_id,
                expected_staging_id=folder.name,
            )

            payload_path = self._inside(folder / manifest["payload_file"])
            if not payload_path.is_file():
                raise JournalCorruptionError(
                    f"staging {folder.name} has commit.json but missing payload.json"
                )
            payload_bytes = payload_path.read_bytes()
            payload_hash = hashlib.sha256(payload_bytes).hexdigest()
            snapshot = self._parse_snapshot_payload(
                payload_bytes, where=f"staging payload {folder.name}"
            )
            self._cross_check_manifest_snapshot(
                manifest, snapshot, payload_hash, where=f"staging {folder.name}"
            )
            entries.append(_CommitEntry(manifest=manifest, snapshot=snapshot, folder=folder))
        return entries

    def _assert_and_sort_commit_entries(
        self, entries: list[_CommitEntry]
    ) -> list[_CommitEntry]:
        by_cutoff: dict[int, tuple[str, int, str]] = {}
        payloads_by_cutoff: dict[int, list[tuple[str, str | None]]] = {}
        seen_key: set[tuple[int, int]] = set()
        for entry in entries:
            manifest = entry.manifest
            key = (manifest["cutoff_seq"], manifest["commit_revision"])
            if key in seen_key:
                raise JournalConflictError(
                    f"duplicate commit identity cutoff_seq={key[0]} commit_revision={key[1]}"
                )
            seen_key.add(key)

            cutoff = manifest["cutoff_seq"]
            fingerprint = (
                manifest["head_hash"],
                manifest["event_count"],
                manifest["meeting_id"],
            )
            previous = by_cutoff.get(cutoff)
            if previous is None:
                by_cutoff[cutoff] = fingerprint
            elif previous != fingerprint:
                raise JournalConflictError(
                    f"conflicting commit fork at cutoff_seq={cutoff}"
                )
            namespace = self._materialization_namespace(entry.snapshot)
            prior_payloads = payloads_by_cutoff.setdefault(cutoff, [])
            for prior_payload, prior_namespace in prior_payloads:
                if prior_payload == manifest["payload_sha256"]:
                    continue
                if (
                    namespace is None
                    or prior_namespace is None
                    or namespace == prior_namespace
                ):
                    raise JournalConflictError(
                        f"conflicting commit fork at cutoff_seq={cutoff}"
                    )
            prior_payloads.append((manifest["payload_sha256"], namespace))
        return sorted(entries, key=lambda entry: (
            entry.manifest["cutoff_seq"],
            entry.manifest["commit_revision"],
        ))

    @staticmethod
    def _materialization_namespace(
        snapshot: Mapping[str, Any],
    ) -> str | None:
        keys = list(snapshot.get("base_state", {}))
        if len(keys) != 1:
            return None
        key = keys[0]
        if key == "materialization" or re.fullmatch(
            r"materialization_[a-z0-9][a-z0-9_-]{0,31}", key
        ):
            return key
        return None


class _MeetingProcessLock:
    def __init__(self, path: Path):
        self._lock = SingleInstanceLock(
            path, error_message="meeting journal is locked by another process"
        )

    def __enter__(self) -> "_MeetingProcessLock":
        try:
            self._lock.__enter__()
        except RuntimeError as exc:
            raise JournalConflictError(str(exc)) from exc
        return self

    def __exit__(self, *args: object) -> None:
        self._lock.__exit__(*args)


def append_command(state_workspace: Path | str, envelope: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(envelope, Mapping):
        raise JournalValidationError("command envelope must be an object")
    return MeetingJournal(state_workspace, str(envelope.get("meeting_id"))).append_command(
        envelope
    )


__all__ = [
    "COMMIT_FILE",
    "COMMIT_VERSION",
    "COMMAND_VERSION",
    "EVENT_VERSION",
    "EVENTS_FILE",
    "JOURNAL_FOLDER",
    "LOCK_FILE",
    "JournalConflictError",
    "JournalCorruptionError",
    "JournalError",
    "JournalValidationError",
    "MeetingJournal",
    "PAYLOAD_FILE",
    "SNAPSHOT_VERSION",
    "ValidationReport",
    "append_command",
    "atomic_write_text",
    "canonical_json_bytes",
    "canonical_json_text",
    "compute_record_hash",
    "validate_base_snapshot",
    "validate_command_envelope",
    "validate_commit_manifest",
    "validate_meeting_event",
]
