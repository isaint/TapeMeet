from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

from .core import (
    AUTH_MODES,
    DEFAULT_TRANSCRIPTION_PROVIDER,
    MAX_PHRASE_LIST_ENTRIES,
    PermanentError,
    QueueDB,
    RetryableError,
    _canonical_draft_path,
    _canonical_note_for_job,
    _canonical_transcript_for_job,
    _row_value,
    approve_ai_draft,
    ask_transcript,
    atomic_text,
    auth_mode,
    build_people_index,
    enqueue_ai_draft,
    issue_speech_token,
    normalized_config,
    people_source_signature,
    normalized_tag,
    read_note_speakers,
    read_note_tags,
    safe_note,
    safe_publish_destination,
    set_note_speakers,
    set_note_tags,
)
from .durable_io import replace_durably
from . import azure_discovery
from . import entity_links
from . import live_board
from . import note_targets
from . import markdown_library
from . import quick_note_ingest
from . import vault_materializer
from .vault_search import search_vault
from .meeting_journal import (
    COMMAND_VERSION,
    JOURNAL_FOLDER,
    JournalConflictError,
    JournalCorruptionError,
    JournalError,
    JournalValidationError,
    MeetingJournal,
    parse_uuid4,
)
from .consultation import ConsultationError, consult
from .templates import (
    TemplateError, default_template_key, parse_template, template_registry,
)
from . import people_store
from . import person_identity
from . import person_rollup

MAX_REQUEST_BODY = 4096
# Config updates may carry a custom AI-draft prompt of up to 20000 characters,
# which is far larger than any other request body; give the config endpoint a
# dedicated, larger ceiling while keeping every other route tightly bounded.
MAX_CONFIG_BODY = 128 * 1024
MAX_CONTENT_BYTES = 1024 * 1024
MAX_LIBRARY_DOCUMENT_BODY = markdown_library.MAX_DOCUMENT_BYTES + 16 * 1024
MAX_QUESTION_CHARS = 1000
MAX_NOTE_TAGS = 20
DEFAULT_PORT = 9877
DEFAULT_HOST = "127.0.0.1"

# --- Meeting journal control-API surface (Vault-first P0 slice 2) ----------
# Meetings are created and appended through this loopback API only; nothing
# in this slice ever creates or touches a real Obsidian vault note, and the
# staging/cutoff commit API is intentionally not exposed here. Idempotency
# keys are opaque caller-supplied strings (header or body); they are never
# used as a filesystem path, only as a JSON dictionary key in a small local
# creation registry that lives alongside the journal state.
MEETING_CREATION_REGISTRY_FILE = "_creation_registry.json"
MAX_IDEMPOTENCY_KEY_LEN = 200
DEFAULT_TIMELINE_LIMIT = 100
MAX_TIMELINE_LIMIT = 500
MEETING_LOCK_RETRY_AFTER_MS = 250
# Fixed substrings from meeting_journal's own exception messages, used to
# distinguish conflict flavors without re-deriving journal state.
_LOCK_CONTENTION_MARKER = "locked by another process"
_IDEMPOTENCY_CONFLICT_MARKER = "idempotency_key already exists with different"
_SEQ_CONFLICT_MARKER = "expected_seq="
# The session-local diarization tag a piece of identity evidence is about,
# restated from `speaker-identity-evidence-v1` so a malformed one is rejected
# at the HTTP edge with a structured code instead of reaching the journal.
_SPEAKER_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
# Interval (seconds) between server-sent status snapshots on /v1/events.
SSE_INTERVAL = 2.0
STATIC_DIR = Path(__file__).resolve().parent / "static"


class _NonFiniteJSONError(ValueError):
    """A bare NaN/Infinity/-Infinity literal appeared in a request body.

    Python's json module accepts these even though RFC 8259 does not. The
    journal serialises with allow_nan=False, so letting one through the
    boundary turns into an uncaught ValueError deep inside a handler, which
    drops the client's connection and prints a traceback. Reject on parse.
    """


def _reject_non_finite(constant: str) -> Any:
    raise _NonFiniteJSONError(constant)


_ERROR_URL = re.compile(r"https?://[^\s]+", re.IGNORECASE)
_ERROR_SECRET = re.compile(
    r"(?i)(authorization|bearer|api[-_ ]?key|token|secret)(\s*[:=]?\s*)([^\s,;]+)"
)
# Absolute filesystem locations in any client-facing error detail. Covers a
# POSIX path of at least two segments, a Windows drive path, and a UNC share.
# A lone "/" or a bare "/tmp" is not matched, so ordinary prose survives.
#
# Interior segments may contain spaces -- this project's own default macOS
# state directory is "~/Library/Application Support/AIME Meeting Capture" --
# but only when a separator follows, so a space-bearing segment is provably
# still inside the path. The final segment must be space-free, which stops
# the match at the path and leaves the surrounding prose ("... now", "... end")
# intact instead of swallowing it.
_FS_SEG = r"[^/\\'\"\s]+(?: +[^/\\'\"\s]+)*"
_FS_TAIL = r"[^/\\'\"\s]*"
_ERROR_FS_PATH = re.compile(
    rf"\\\\{_FS_SEG}\\(?:{_FS_SEG}\\)*{_FS_TAIL}"
    rf"|[A-Za-z]:[\\/](?:{_FS_SEG}[\\/])*{_FS_TAIL}"
    rf"|(?<![\w.])/(?:{_FS_SEG}/)+{_FS_TAIL}"
)

# Whitelist of config fields the panel may read and write. Everything else in
# the config file is preserved verbatim and never sent over the wire.
#: Keys every provider section accepts for device-code sign-in. Listed once
#: rather than repeated four times, so a provider cannot be accidentally left
#: unable to be signed into.
_DEVICE_CODE_FIELDS = ("aad_client_id", "aad_tenant", "aad_authority", "aad_scope")

CONFIG_FIELDS: dict[str, tuple[str, ...]] = {
    "provider": (),
    "azure_speech": ("endpoint", "model", "token_endpoint", "region", "api_path", "api_version",
                     "locales", "diarization", "max_speakers", "phrase_list",
                     "auth_mode", "token_command", "token_timeout_seconds", *_DEVICE_CODE_FIELDS,
                     "key_service", "key_account"),
    "litellm_speech": ("endpoint", "model", "key_service", "key_account",
                       "language", "response_format", "chunking_strategy",
                       "auth_mode", "token_command", "token_timeout_seconds", *_DEVICE_CODE_FIELDS),
    "aoai_transcription": ("endpoint", "deployment", "model", "api_version",
                           "language", "auth_mode", "token_command", "token_timeout_seconds", *_DEVICE_CODE_FIELDS,
                           "key_service", "key_account"),
    "ai_draft": ("enabled", "endpoint", "model", "key_service", "key_account",
                 "custom_instructions", "temperature", "language", "prompt",
                 "max_input_chars", "templates", "default_template",
                 "auth_mode", "token_command", "token_timeout_seconds", *_DEVICE_CODE_FIELDS),
    "control_api": ("host", "port"),
    "library": ("root", "meetings_dir", "inbox_dir", "assets_dir"),
    # Where notes are published. `note_targets` is a list and
    # `default_note_target` a bare string, so both are validated by shape below
    # rather than by the per-key whitelist the provider sections use.
    "note_targets": (),
    "default_note_target": (),
    # Vault-relative folder of project/document notes whose names may be linked
    # from meeting prose. Empty (the default) means no topic linking at all.
    "topics_dir": (),
}
# Sections whose value is a list of note-target objects rather than a string or
# an object of whitelisted keys.
LIST_CONFIG_SECTIONS = ("note_targets",)
# A picker may only offer this many destinations; an unbounded list would let a
# single config update make every publish walk an arbitrarily long registry.
MAX_NOTE_TARGETS = 32
PROVIDER_NAMES = ("azure_speech", "litellm_speech", "aoai_transcription", "ai_draft")

# Allowed OpenAI-compatible transcription response formats. "diarized_json"
# enables speaker diarization; the others disable it.
_LITELLM_RESPONSE_FORMATS = ("diarized_json", "json", "text", "verbose_json")

# A BCP-47-ish language tag, e.g. "zh", "en-US". Used only for the
# transcription providers; `ai_draft.language` stays free-form prose.
_LANGUAGE_TAG = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*")

# Keychain/Credential Manager service/account names are constrained to a strict
# whitelist so a crafted config value can never smuggle option-like or otherwise
# unexpected arguments into a platform secret backend.
_KEYCHAIN_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _valid_keychain_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_KEYCHAIN_ID.fullmatch(value))


def load_or_create_token(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(path.parent, 0o700)
    if path.is_symlink():
        raise RuntimeError("control API token path must not be a symlink")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        token = path.read_text(encoding="utf-8").strip()
        if len(token) != 64:
            raise RuntimeError("control API token file is invalid")
        if os.name != "nt":
            os.chmod(path, 0o600)
        return token
    token = secrets.token_hex(32)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(token)
        stream.flush()
        os.fsync(stream.fileno())
    if os.name != "nt":
        os.chmod(path, 0o600)
    return token


def redact_error(value: Any) -> str | None:
    if not value:
        return None
    text = " ".join(str(value).split())
    text = _ERROR_URL.sub("[redacted-url]", text)
    text = _ERROR_SECRET.sub(lambda match: f"{match.group(1)}{match.group(2)}[redacted]", text)
    return text[:300]


def _scrub_filesystem_paths(value: str | None) -> str | None:
    """Removes absolute filesystem paths from a client-facing error detail.

    Journal and registry diagnostics are written by code that runs with the
    state directory in hand, and an OSError's ``strerror``/``filename`` can
    embed it verbatim. The state directory sits under the user's home and its
    name can itself be identifying, so no absolute path may ever cross the
    HTTP boundary -- even on loopback. Relative fragments and the journal's
    own ``line N:``/``expected_seq=`` diagnostics carry no location and are
    deliberately left intact so operators keep an actionable message.
    """
    if value is None:
        return None
    return _ERROR_FS_PATH.sub("[redacted-path]", value)


def _journal_detail(value: Any, fallback: str) -> str:
    return _scrub_filesystem_paths(redact_error(value)) or fallback


def _meeting_creation_registry_path(state_dir: Path) -> Path:
    return state_dir / JOURNAL_FOLDER / MEETING_CREATION_REGISTRY_FILE


def _meeting_creation_registry_quarantine_dir(state_dir: Path) -> Path:
    return state_dir / JOURNAL_FOLDER / "_creation_registry.quarantine"


class MeetingRegistryError(RuntimeError):
    """Raised when the meeting-creation idempotency registry can't be trusted.

    ``corruption=True`` means the file's *content* failed an integrity check
    (bad JSON/shape/version/by_key/stored meeting id) -- this fails loud at
    423, mirroring a journal quarantine: the original file is never
    overwritten, and a best-effort hash-deduped copy is archived for
    inspection. ``corruption=False`` means the file exists but could not even
    be read (a plain I/O error) -- mapped to 500, distinct from corruption
    because there is nothing on disk to distrust, just a read that failed.
    """

    def __init__(self, message: str, *, corruption: bool = False):
        super().__init__(message)
        self.corruption = corruption


def _registry_error_response(exc: MeetingRegistryError) -> tuple[int, dict[str, Any]]:
    if exc.corruption:
        return 423, {
            "error": "registry_quarantined",
            "detail": "meeting creation registry failed integrity check",
        }
    return 500, {
        "error": "registry_unavailable",
        "detail": "meeting creation registry is unavailable",
    }


def _read_meeting_creation_registry_bytes(path: Path) -> bytes:
    """Thin wrapper around the raw read so tests can simulate an I/O failure
    without relying on platform-specific file-permission behavior."""
    return path.read_bytes()


def _atomic_bytes(data: bytes, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(f".{destination.name}.{secrets.token_hex(8)}.partial")
    try:
        with partial.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        replace_durably(partial, destination)
    finally:
        partial.unlink(missing_ok=True)


def _quarantine_meeting_creation_registry(state_dir: Path, raw: bytes, reason: str) -> None:
    """Archives a corrupt registry snapshot, deduped by content hash.

    Only ever adds new files under a dedicated quarantine folder; the
    original (corrupt) registry file itself is never opened for writing.
    """
    quarantine_dir = _meeting_creation_registry_quarantine_dir(state_dir)
    quarantine_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(raw).hexdigest()
    token = digest[:24]
    payload_path = quarantine_dir / f"{token}.registry.json"
    reason_path = quarantine_dir / f"{token}.reason.txt"
    marker_path = quarantine_dir / f"{token}.blocked.json"
    marker: dict[str, Any] = {}
    payload_matches = False
    if marker_path.is_file() and payload_path.is_file():
        try:
            loaded_marker = json.loads(marker_path.read_text(encoding="utf-8"))
            payload_matches = hashlib.sha256(payload_path.read_bytes()).hexdigest() == digest
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            payload_matches = False
        else:
            if isinstance(loaded_marker, dict):
                marker = loaded_marker
        if payload_matches and marker.get("raw_sha256") == digest:
            return
    if not payload_matches:
        try:
            payload_matches = hashlib.sha256(payload_path.read_bytes()).hexdigest() == digest
        except FileNotFoundError:
            pass
    if not payload_matches:
        marker_path.unlink(missing_ok=True)
        _atomic_bytes(raw, payload_path)
    atomic_text(reason.strip() + "\n", reason_path)
    marker = {
        "raw_sha256": digest,
        "payload_file": payload_path.name,
        "reason_file": reason_path.name,
    }
    atomic_text(json.dumps(marker, sort_keys=True) + "\n", marker_path)


def _load_meeting_creation_registry(path: Path, state_dir: Path) -> dict[str, str]:
    """Loads and strictly validates the meeting-creation idempotency registry.

    Only a genuinely missing file means "no registry yet" (``{}``). Every
    other failure mode fails loud instead of silently returning ``{}``,
    which would otherwise let a second create request mint a brand-new
    meeting for an idempotency key that already has one on record:

    * an I/O error while reading raises ``MeetingRegistryError`` (500);
    * bad UTF-8/JSON, an unexpected top-level shape/version, a malformed
      ``by_key`` map, or a stored meeting id that is not a strict UUIDv4
      all raise ``MeetingRegistryError(corruption=True)`` (423) after
      archiving the raw bytes to quarantine -- the original file is never
      rewritten.

    Stored meeting ids are validated by constructing a ``MeetingJournal``
    (reusing its UUIDv4 check) without ever creating the per-meeting
    directory -- only ``state_dir`` itself may be created as a side effect,
    and it already exists by this point.
    """
    try:
        if not path.is_file():
            return {}
    except OSError as exc:
        raise MeetingRegistryError(
            f"failed to probe meeting creation registry: {exc}"
        ) from exc
    try:
        raw_bytes = _read_meeting_creation_registry_bytes(path)
    except OSError as exc:
        raise MeetingRegistryError(
            f"failed to read meeting creation registry: {exc}"
        ) from exc

    def _corrupt(reason: str) -> None:
        # ``reason`` is a diagnostic string for local operators only: it may
        # name the specific idempotency key or value that failed validation,
        # and idempotency keys are opaque caller-supplied strings that can
        # carry PII (e.g. an email address used as a dedup key). It is
        # written solely to the local quarantine reason file and must never
        # be echoed back to an HTTP caller, so the exception raised here
        # (whose message becomes the client-facing ``detail``) stays a
        # fixed, generic string regardless of ``reason``.
        try:
            _quarantine_meeting_creation_registry(state_dir, raw_bytes, reason)
        except OSError as exc:
            raise MeetingRegistryError(
                "meeting creation registry quarantine failed"
            ) from exc
        raise MeetingRegistryError(
            "meeting creation registry failed integrity check", corruption=True
        )

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        _corrupt(f"not valid UTF-8: {exc}")
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        _corrupt(f"not valid JSON: {exc}")
    if not isinstance(raw, dict) or raw.get("version") != 1:
        _corrupt("unexpected registry shape or version")
    by_key = raw.get("by_key")
    if not isinstance(by_key, dict):
        _corrupt("by_key is missing or not an object")
    validated: dict[str, str] = {}
    for key, value in by_key.items():
        if not isinstance(key, str) or not isinstance(value, str):
            _corrupt("by_key entries must be string keys mapped to string meeting ids")
        try:
            MeetingJournal(state_dir, value)
        except JournalValidationError:
            _corrupt(f"stored meeting id for key {key!r} is not a UUIDv4")
        except OSError as exc:
            # Storage is unavailable, which says nothing about whether the
            # stored id is valid: this must not be reported as corruption.
            raise MeetingRegistryError(
                f"failed to validate meeting creation registry: {exc}"
            ) from exc
        validated[key] = value
    return validated


def _save_meeting_creation_registry(path: Path, by_key: dict[str, str]) -> None:
    text = json.dumps({"version": 1, "by_key": by_key}, ensure_ascii=False, sort_keys=True)
    atomic_text(text + "\n", path)


def _cleanup_uncommitted_meeting_root(journal: MeetingJournal) -> None:
    """Best-effort rollback of a brand-new, still-empty meeting root.

    Used only when the meeting root was just created for a new meeting id
    but the registry commit that records its idempotency mapping then
    failed (e.g. disk full) -- the root must not linger as an orphan with
    no backing registry entry. This is deliberately conservative: if the
    events file exists (meaning some writer already recorded data, however
    that could have happened in the same narrow crash window), cleanup is
    skipped entirely so no data is ever discarded. Any residual lock file
    from that same window is removed first so the directory can become
    empty. All errors here are swallowed -- this is a courtesy step, not a
    correctness guarantee; the caller has already decided to fail loud with
    a 5xx regardless of whether this cleanup succeeds.
    """
    try:
        if journal.events_path.exists():
            return
        if journal.lock_path.exists():
            journal.lock_path.unlink(missing_ok=True)
        if journal.meeting_root.is_dir() and not any(journal.meeting_root.iterdir()):
            journal.meeting_root.rmdir()
    except OSError:
        pass


def _journal_error_response(
    exc: JournalError | OSError,
) -> tuple[int, dict[str, Any], dict[str, str] | None]:
    """Maps a meeting-journal failure to an (status, body, headers) response.

    Corruption/quarantine always fails loud at 423: retrying cannot help
    because the on-disk chain is broken and needs manual recovery. Conflicts
    (idempotency mismatch, CAS/expected_seq mismatch, and process-lock
    contention) map to 409; only lock contention -- a transient race a short
    retry can resolve -- also carries a bounded backoff hint.

    A bare ``OSError`` is not a ``JournalError``: the journal only raises one
    for a state it can reason about, so an unwritable directory, an
    unreadable events file or an exhausted disk arrives as the raw errno.
    Those must still become a structured 500 rather than escaping the
    handler, which would tear the connection down mid-request and emit a
    traceback naming the absolute state directory. It is deliberately *not*
    reported as corruption: nothing on disk has been shown to be untrustworthy,
    so the client must not be sent down the manual-recovery path.
    """
    if isinstance(exc, OSError):
        return 500, {
            "error": "journal_io_error",
            "detail": "meeting journal storage is unavailable",
        }, None
    if isinstance(exc, JournalCorruptionError):
        preserved = not getattr(exc, "quarantine_failed", False)
        body = {
            "error": "journal_quarantined",
            "detail": _journal_detail(exc, "journal integrity check failed"),
            "evidencePreserved": preserved,
        }
        if not preserved:
            body["detail"] += (
                "; the corrupt journal could not be copied aside, so no "
                "quarantined evidence is available for recovery"
            )
        return 423, body, None
    if isinstance(exc, JournalConflictError):
        message = str(exc)
        if _LOCK_CONTENTION_MARKER in message:
            return 409, {
                "error": "meeting_locked",
                "detail": "another writer holds the meeting journal lock; retry shortly",
                "retryAfterMs": MEETING_LOCK_RETRY_AFTER_MS,
            }, {"Retry-After": "1"}
        if _IDEMPOTENCY_CONFLICT_MARKER in message:
            return 409, {
                "error": "idempotency_conflict",
                "detail": _journal_detail(message, "idempotency key conflict"),
            }, None
        if message.startswith(_SEQ_CONFLICT_MARKER):
            return 409, {
                "error": "seq_conflict",
                "detail": _journal_detail(message, "expected_seq conflict"),
            }, None
        return 409, {
            "error": "command_conflict",
            "detail": _journal_detail(message, "command conflict"),
        }, None
    if isinstance(exc, JournalValidationError):
        return 400, {
            "error": "invalid_command",
            "detail": _journal_detail(exc, "command failed validation"),
        }, None
    return 500, {
        "error": "journal_error",
        "detail": _journal_detail(exc, "meeting journal failed"),
    }, None


# Keys `speaker-identity-evidence-v1` lets a client send. Everything else the
# server owns (version/evidence_id/meeting_id/observed_at) or forbids.
_IDENTITY_CLIENT_KEYS = {
    "speaker_tag", "person_id", "method", "confidence", "confirmed_by_human", "note",
}


def _validate_identity_body(payload: dict[str, Any]) -> str | None:
    """Check one identity-evidence body against the contract invariants.

    Returns a structured error code when the body is invalid, or ``None`` when
    it is safe to turn into a `SpeakerIdentityEvidence v1` document. This is the
    contract guard the meeting journal cannot apply itself (it stores opaque
    payloads), so it runs before anything reaches the durable timeline.
    """
    extra = set(payload) - _IDENTITY_CLIENT_KEYS
    if extra:
        # A `person_name` (or any other unknown key) lands here: the contract is
        # additionalProperties:false, and names are resolved client-side only.
        return "unknown_property"
    tag = payload.get("speaker_tag")
    if not isinstance(tag, str) or not _SPEAKER_TAG_RE.fullmatch(tag):
        return "invalid_speaker_tag"
    if not person_identity.is_person_id(payload.get("person_id")):
        return "invalid_person_id"
    method = payload.get("method")
    if method not in person_identity.METHODS:
        return "invalid_method"
    confidence = payload.get("confidence")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        return "invalid_confidence"
    if not 0 <= float(confidence) <= 1:
        return "invalid_confidence"
    confirmed = payload.get("confirmed_by_human")
    if not isinstance(confirmed, bool):
        return "invalid_confirmed_by_human"
    note = payload.get("note")
    if note is not None and not isinstance(note, str):
        return "invalid_note"
    # The contract forbids this outright: diarization tags are session-local and
    # carry no cross-meeting identity, so no human can "confirm" one.
    if method == "diarization" and confirmed:
        return "diarization_cannot_be_confirmed"
    return None


def _identity_claim(payload: Any) -> tuple[Any, ...]:
    """The client-controlled part of an identity claim, for replay comparison.

    Deliberately excludes ``evidence_id`` and ``observed_at``: the server mints
    both, so including them would make every replay look like a different
    claim. What remains is exactly what the user decided.
    """
    if not isinstance(payload, dict):
        return ()
    confidence = payload.get("confidence")
    return (
        payload.get("speaker_tag"),
        payload.get("person_id"),
        payload.get("method"),
        float(confidence) if isinstance(confidence, (int, float))
        and not isinstance(confidence, bool) else None,
        payload.get("confirmed_by_human"),
        payload.get("note"),
    )


def _materialization_error_response(
    exc: vault_materializer.MaterializationError,
) -> tuple[int, dict[str, Any], dict[str, str] | None]:
    """Maps a materialization failure to an (status, body, headers) response.

    Deliberately mirrors ``_journal_error_response``'s discipline. The only
    423 here is an unreadable materialization record: like a journal
    quarantine, retrying cannot help, because the merge base the next write
    would need is gone and only a human can decide what the note should say.
    Everything else that a retry or a hand edit can fix is a 409, and a bad
    request is a 400 -- none of them are ever reported as corruption.
    """
    if isinstance(exc, vault_materializer.MaterializationStateError):
        return 423, {
            "error": "materialization_state_quarantined",
            "detail": _journal_detail(exc, "materialization record failed its check"),
        }, None
    if isinstance(exc, vault_materializer.MaterializationValidationError):
        return 400, {
            "error": "invalid_cutoff_seq",
            "detail": _journal_detail(exc, "cutoff_seq failed validation"),
        }, None
    if isinstance(exc, vault_materializer.MaterializationOrderError):
        return 409, {
            "error": "materialization_out_of_order",
            "detail": _journal_detail(exc, "a newer cutoff is already materialized"),
        }, None
    if isinstance(exc, vault_materializer.MaterializationForkError):
        return 409, {
            "error": "materialization_fork",
            "detail": _journal_detail(exc, "journal history diverged from the note"),
        }, None
    if isinstance(exc, vault_materializer.MaterializationLockedError):
        return 409, {
            "error": "materialization_locked",
            "detail": "another writer is materializing this note; retry shortly",
            "retryAfterMs": MEETING_LOCK_RETRY_AFTER_MS,
        }, {"Retry-After": "1"}
    if isinstance(exc, vault_materializer.MaterializationNoteError):
        return 409, {
            "error": "note_markers_malformed",
            "detail": _journal_detail(
                exc, "the note's aimeetings markers are malformed"
            ),
        }, None
    return 409, {
        "error": "materialization_conflict",
        "detail": _journal_detail(exc, "materialization failed"),
    }, None


def note_name(payload_text: str) -> str | None:
    try:
        payload = json.loads(payload_text)
    except (TypeError, json.JSONDecodeError):
        return None
    raw = _payload_note(payload)
    if not isinstance(raw, str) or not raw.strip():
        return None
    name = PurePosixPath(raw.replace("\\", "/")).name
    return name[:200] if name not in {"", ".", ".."} else None


def note_path(payload_text: str) -> str | None:
    """Full vault-relative note path from a job payload (used by the panel to
    derive the transcript sidecar for speaker mapping)."""
    try:
        payload = json.loads(payload_text)
    except (TypeError, json.JSONDecodeError):
        return None
    raw = _payload_note(payload)
    if not isinstance(raw, str) or not raw.strip():
        return None
    return raw.replace("\\", "/")[:1000]


def _payload_note(payload: Any) -> Any:
    if not isinstance(payload, dict):
        return None
    metadata = payload.get("metadata")
    if isinstance(metadata, dict) and metadata.get("noteRelativePath"):
        return metadata["noteRelativePath"]
    return payload.get("noteRelativePath")


def public_job(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "kind": row["kind"],
        "state": row["state"],
        "attempts": row["attempts"],
        "availableAt": row["available_at"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
        "noteName": note_name(row["payload"]),
        "notePath": note_path(row["payload"]),
        "error": redact_error(row["error"]),
    }


def public_summary_job(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "kind": "ai_draft",
        "state": row["state"],
        "attempts": row["attempts"],
        "availableAt": row["available_at"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
        "noteName": PurePosixPath(row["note_relative_path"].replace("\\", "/")).name[:200],
        "notePath": row["note_relative_path"].replace("\\", "/")[:1000],
        "template": _row_value(row, "template", "general"),
        # Empty means the row predates note targets, i.e. the default target.
        "noteTarget": str(_row_value(row, "note_target", ""))[:200],
        "error": redact_error(row["error"]),
    }


# Job/draft states that represent a finished outcome the user cares about:
# `published` (success) and `dead` (permanently failed). Used to emit
# `terminal` SSE events that drive native completion notifications.
TERMINAL_STATES = ("published", "dead")


def terminal_events(job_rows: Any, draft_rows: Any) -> list[dict[str, Any]]:
    """Build terminal-completion events from job/draft rows.

    Pure function (no I/O): each returned event carries the deep-link route
    (`jobs`/`drafts`), the row id, its terminal state, and the note name so
    the native app can title a notification with the meeting name and link to
    `#/jobs/{id}` or `#/drafts/{id}`. Never includes transcript/summary body.
    """
    events: list[dict[str, Any]] = []
    for row in job_rows:
        if row["state"] in TERMINAL_STATES:
            events.append({
                "route": "jobs",
                "id": row["id"],
                "state": row["state"],
                "noteName": note_name(row["payload"]),
            })
    for row in draft_rows:
        if row["state"] in TERMINAL_STATES:
            name = PurePosixPath(row["note_relative_path"].replace("\\", "/")).name[:200]
            events.append({
                "route": "drafts",
                "id": row["id"],
                "state": row["state"],
                "noteName": name,
            })
    return events


def public_config(config: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for section, keys in CONFIG_FIELDS.items():
        if not keys:
            if section in config:
                result[section] = config[section]
            continue
        raw = config.get(section)
        if isinstance(raw, dict):
            visible_keys = keys
            if section == "library":
                visible_keys = tuple(key for key in keys if key != "root")
            result[section] = {
                key: raw[key] for key in visible_keys if key in raw
            }
    # Expose the vault location so the native menu-bar app can build
    # `obsidian://open?vault=<name>` deep links and validate reveal-in-Finder
    # targets. This is a local filesystem path, not a credential; it stays
    # behind the same bearer-token / loopback / same-origin guards as every
    # other field and is never a secret. The panel/app takes the last path
    # segment for the Obsidian vault name.
    vault_root = config.get("vault_root")
    if isinstance(vault_root, str) and vault_root:
        result["vaultRoot"] = vault_root
        result["vaultName"] = PurePosixPath(vault_root.replace("\\", "/")).name
    # The destination picker needs the resolved targets, not the raw config
    # entries, so a legacy vault-only install still shows one selectable target.
    try:
        result["noteTargets"] = note_targets.describe(config)
    except note_targets.NoteTargetError:
        result["noteTargets"] = {"targets": [], "default": "",
                                 "kinds": list(note_targets.KINDS),
                                 "writeModes": list(note_targets.WRITE_MODES),
                                 "dialects": list(note_targets.DIALECTS)}
    return result


def _validate_note_targets(value: Any) -> list[dict[str, Any]]:
    """Shape-check a note-target list before it reaches the config file.

    Parsing each entry here means a malformed picker submission is rejected with
    a field-level message instead of being written and only failing later when
    the daemon reloads and can no longer publish anything.
    """
    if not isinstance(value, list):
        raise ValueError("note_targets must be a list")
    if len(value) > MAX_NOTE_TARGETS:
        raise ValueError(f"note_targets may hold at most {MAX_NOTE_TARGETS} entries")
    seen: set[str] = set()
    clean: list[dict[str, Any]] = []
    for entry in value:
        try:
            target = note_targets.parse_target(entry)
        except note_targets.NoteTargetError as exc:
            raise ValueError(str(exc)) from exc
        if target.id in seen:
            raise ValueError(f"duplicate note target id: {target.id}")
        seen.add(target.id)
        clean.append({
            "id": target.id,
            "label": target.label,
            "kind": target.kind,
            "location": str(target.location),
            "write_mode": target.write_mode,
            "dialect": target.dialect,
            "naming_template": target.naming_template,
            "heading": target.heading,
            "attachments_dir": target.attachments_dir,
            "backup_keep": target.backup_keep,
        })
    return clean


def _validate_config_update(update: Any) -> dict[str, Any]:
    if not isinstance(update, dict) or not update:
        raise ValueError("config update must be a non-empty object")
    clean: dict[str, Any] = {}
    for section, value in update.items():
        if section not in CONFIG_FIELDS:
            raise ValueError(f"unknown config section: {section}")
        keys = CONFIG_FIELDS[section]
        if section in LIST_CONFIG_SECTIONS:
            clean[section] = _validate_note_targets(value)
            continue
        if not keys:
            if not isinstance(value, str):
                raise ValueError(f"{section} must be a string")
            if section == "topics_dir" and value.strip():
                # Refused here rather than ignored at render time, so a path
                # that can never link anything fails in the settings pane
                # instead of looking configured and doing nothing.
                if not entity_links.topic_dir_is_addressable(value):
                    raise ValueError(
                        "topics_dir must be a relative path inside the vault")
            clean[section] = value
            continue
        if not isinstance(value, dict) or not value:
            raise ValueError(f"{section} must be a non-empty object")
        clean_section: dict[str, Any] = {}
        for key, item in value.items():
            if key not in keys:
                raise ValueError(f"unknown config field: {section}.{key}")
            if section == "library" and (
                not isinstance(item, str) or not item.strip()
            ):
                raise ValueError(f"{section}.{key} must be a non-empty string")
            if key in {"key_service", "key_account"} and not _valid_keychain_id(item):
                raise ValueError(f"{section}.{key} must match [A-Za-z0-9._-]{{1,64}}")
            if key == "locales":
                if (not isinstance(item, list) or not item
                        or not all(isinstance(loc, str) and loc.strip() for loc in item)):
                    raise ValueError(f"{section}.locales must be a non-empty list of strings")
            if key == "phrase_list":
                # Every entry is uploaded to Azure with the audio, so the bound
                # is enforced on the way in as well as on the way out: a
                # settings client that pastes a whole address book must be
                # refused here, not quietly truncated at request time where the
                # user would never learn their hints were dropped.
                if (not isinstance(item, list)
                        or len(item) > MAX_PHRASE_LIST_ENTRIES
                        or not all(isinstance(hint, str) and 0 < len(hint) <= 200
                                   for hint in item)):
                    raise ValueError(
                        f"{section}.phrase_list must be a list of at most "
                        f"{MAX_PHRASE_LIST_ENTRIES} non-empty strings")
            if key == "max_speakers":
                if isinstance(item, bool) or not isinstance(item, int) or not 1 <= item <= 36:
                    raise ValueError(f"{section}.max_speakers must be an integer between 1 and 36")
            if key == "custom_instructions":
                # Appended to the summariser system prompt; bounded so the PUT
                # body stays within MAX_REQUEST_BODY and prompts stay sane.
                if not isinstance(item, str) or len(item) > 2000:
                    raise ValueError(
                        f"{section}.custom_instructions must be a string of at most 2000 chars")
            if key == "temperature":
                if isinstance(item, bool) or not isinstance(item, (int, float)) \
                        or not 0 <= float(item) <= 2:
                    raise ValueError(f"{section}.temperature must be a number between 0 and 2")
            if key == "language":
                # Free-form language directive for AI-draft output. An empty
                # string means "follow the transcript / model default".
                if not isinstance(item, str) or len(item) > 100:
                    raise ValueError(
                        f"{section}.language must be a string of at most 100 chars")
                # The transcription providers hand this straight to the
                # OpenAI-compatible `language` form field, which takes a tag and
                # not prose. Rejecting a sentence here converts a silent wrong
                # answer — the model quietly guessing the language and returning
                # a fluent transcript in the wrong one — into a configuration
                # error the user can see.
                if section != "ai_draft" and item and not _LANGUAGE_TAG.fullmatch(item):
                    raise ValueError(
                        f'{section}.language must be a language tag such as "zh" '
                        f'or "zh-CN"')
            if key == "prompt":
                # Replaces the role/style portion of the summariser system
                # prompt; the JSON contract and safety clause are appended
                # unconditionally by the provider. Empty restores the default.
                if not isinstance(item, str) or len(item) > 20000:
                    raise ValueError(
                        f"{section}.prompt must be a string of at most 20000 chars")
            if key == "max_input_chars":
                if isinstance(item, bool) or not isinstance(item, int) or item <= 0:
                    raise ValueError(
                        f"{section}.max_input_chars must be a positive integer")
            if key == "diarization":
                # Azure Speech speaker diarization toggle.
                if not isinstance(item, bool):
                    raise ValueError(f"{section}.diarization must be a boolean")
            if key == "response_format":
                # OpenAI-compatible transcription output shape. "diarized_json"
                # turns on speaker diarization; the others disable it.
                if item not in _LITELLM_RESPONSE_FORMATS:
                    allowed = ", ".join(sorted(_LITELLM_RESPONSE_FORMATS))
                    raise ValueError(
                        f"{section}.response_format must be one of: {allowed}")
            if key == "chunking_strategy":
                if not isinstance(item, str) or not item.strip() or len(item) > 64:
                    raise ValueError(
                        f"{section}.chunking_strategy must be a non-empty string")
            if key == "auth_mode":
                # Which credential this provider uses. Independent of the
                # provider itself — every provider supports both.
                if item not in AUTH_MODES:
                    raise ValueError(
                        f"{section}.auth_mode must be one of: {', '.join(AUTH_MODES)}")
            if key == "token_command":
                # argv list executed (without a shell) by AADTokenSource to mint
                # an Azure AD bearer token, e.g. ["az","account","get-access-token",
                # …]. Constrained to a bounded list of non-empty strings so a
                # crafted value can't smuggle absurdly large payloads; there is no
                # shell interpolation, so each element is passed verbatim.
                if (not isinstance(item, list) or not item or len(item) > 32
                        or not all(isinstance(a, str) and a and len(a) <= 512
                                   for a in item)):
                    raise ValueError(
                        f"{section}.token_command must be a non-empty list of "
                        "1–32 strings (each ≤512 chars)")
            if key == "token_timeout_seconds":
                if isinstance(item, bool) or not isinstance(item, (int, float)) \
                        or not 1 <= float(item) <= 300:
                    raise ValueError(
                        f"{section}.token_timeout_seconds must be a number between 1 and 300")
            if key == "region":
                # Speech region slug for the realtime captions host; required
                # when the endpoint is a resource-scoped (custom-domain) URL.
                if not isinstance(item, str) or (item and not re.fullmatch(r"[a-z0-9]{2,40}", item)):
                    raise ValueError(f"{section}.region must be an Azure region slug such as eastus2")
            if key in {"endpoint", "token_endpoint"} and not isinstance(item, str):
                raise ValueError(f"{section}.{key} must be a string")
            if key == "api_path":
                if not isinstance(item, str) or not item.startswith("/") or len(item) > 256:
                    raise ValueError(
                        f"{section}.api_path must be a string path starting with '/'")
            if key == "templates":
                # Meeting templates drive both the model's JSON contract and the
                # rendered draft sections, so every entry is parsed here and a
                # malformed one is rejected before it can reach a draft.
                if not isinstance(item, dict):
                    raise ValueError(f"{section}.templates must be an object")
                if len(item) > 50:
                    raise ValueError(f"{section}.templates must have at most 50 entries")
                try:
                    for name, value in item.items():
                        parse_template(name, value)
                except TemplateError as exc:
                    raise ValueError(f"{section}.templates: {exc}") from exc
            if key == "default_template":
                try:
                    default_template_key({"default_template": item})
                except TemplateError as exc:
                    raise ValueError(f"{section}.{key}: {exc}") from exc
            clean_section[key] = item
        clean[section] = clean_section
    return clean


def apply_config_update(config_path: Path, update: dict[str, Any]) -> dict[str, Any]:
    """Merge a whitelisted update into the raw config file atomically.

    Writes a sibling .partial file, validates it with normalized_config (same
    base directory, so relative paths resolve identically), then replaces the
    original. Returns the new normalized config.
    """
    clean = _validate_config_update(update)
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("config file must contain a JSON object")
    for section, value in clean.items():
        if isinstance(value, dict):
            merged = dict(raw.get(section) or {})
            merged.update(value)
            raw[section] = merged
        else:
            raw[section] = value
    partial = config_path.with_name("." + config_path.name + ".partial")
    text = json.dumps(raw, ensure_ascii=False, indent=2) + "\n"
    try:
        with partial.open("w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        normalized = normalized_config(partial)
        replace_durably(partial, config_path)
    except Exception:
        partial.unlink(missing_ok=True)
        raise
    return normalized


def keychain_key_status(settings: dict[str, Any], timeout: float = 15) -> dict[str, Any]:
    service = settings.get("key_service")
    account = settings.get("key_account")
    if not service or not account:
        return {"configured": False, "present": False, "detail": "key_service/key_account not set"}
    if not _valid_keychain_id(service) or not _valid_keychain_id(account):
        return {"configured": False, "present": False, "detail": "invalid key_service/key_account"}
    if sys.platform == "win32":
        try:
            import keyring
            present = bool(keyring.get_password(str(service), str(account)))
        except Exception:
            return {"configured": True, "present": False,
                    "detail": "Credential Manager lookup failed"}
        return {"configured": True, "present": present, "detail": None}
    if sys.platform != "darwin":
        return {"configured": True, "present": False,
                "detail": "Keychain requires macOS or Windows"}
    try:
        result = subprocess.run(
            ["security", "find-generic-password", "-s", str(service), "-a", str(account)],
            capture_output=True, text=True, check=False, timeout=timeout,
        )
    except (subprocess.TimeoutExpired, OSError):
        return {"configured": True, "present": False, "detail": "Keychain lookup failed"}
    return {"configured": True, "present": result.returncode == 0, "detail": None}


def write_keychain_key(settings: dict[str, Any], secret: str, timeout: float = 15) -> None:
    service = settings.get("key_service")
    account = settings.get("key_account")
    if not service or not account:
        raise PermanentError("key_service/key_account not configured")
    if not _valid_keychain_id(service) or not _valid_keychain_id(account):
        raise PermanentError("key_service/key_account contains unsupported characters")
    if sys.platform == "win32":
        try:
            import keyring
            keyring.set_password(str(service), str(account), secret)
        except Exception as exc:
            raise RetryableError("Credential Manager write failed") from exc
        return
    if sys.platform != "darwin":
        raise PermanentError("Keychain writes require macOS or Windows")
    try:
        result = subprocess.run(
            ["security", "add-generic-password", "-U",
             "-s", str(service), "-a", str(account), "-w", secret],
            capture_output=True, text=True, check=False, timeout=timeout,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise RetryableError("Keychain write failed") from exc
    if result.returncode:
        raise RetryableError("Keychain write failed")


def delete_keychain_key(settings: dict[str, Any], timeout: float = 15) -> bool:
    service = settings.get("key_service")
    account = settings.get("key_account")
    if not service or not account:
        return False
    if not _valid_keychain_id(service) or not _valid_keychain_id(account):
        return False
    if sys.platform == "win32":
        try:
            import keyring
            keyring.delete_password(str(service), str(account))
            return True
        except Exception:
            return False
    if sys.platform != "darwin":
        return False
    try:
        result = subprocess.run(
            ["security", "delete-generic-password",
             "-s", str(service), "-a", str(account)],
            capture_output=True, text=True, check=False, timeout=timeout,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    return result.returncode == 0


# Gateways in front of these endpoints drop a share of connections without
# answering (measured ~1 in 3 against one LiteLLM deployment). A single-shot
# probe therefore reports a healthy provider as unreachable a third of the
# time, which reads as "my API key is wrong" — the one conclusion it never
# means. The transcription path itself retries, so the probe must too or it
# is stricter than the thing it claims to describe.
_REACHABILITY_ATTEMPTS = 3


def _provider_probe_url(name: str, settings: dict[str, Any]) -> str:
    """The URL a request would actually go to, not just the host.

    `azure_speech` keeps its route in `api_path`, so probing the bare endpoint
    only proves the *host* answers. A gateway that proxies chat completions but
    not `/speechtotext/transcriptions:transcribe` answers the host happily and
    404s every real transcription — which is how a provider can report healthy
    while every job it touches dies. For `ai_draft` with a Claude model, probes
    follow the same `/v1/messages` routing as real requests.
    """
    endpoint = str(settings.get("endpoint", "")).rstrip("/")
    api_path = str(settings.get("api_path", "")).strip()
    if name == "azure_speech" and api_path:
        # Same query as the real upload: Azure 404s `:transcribe` without api-version.
        from .core import FAST_TRANSCRIPTION_API_VERSION

        query = urllib.parse.urlencode(
            {"api-version": settings.get("api_version") or FAST_TRANSCRIPTION_API_VERSION})
        return endpoint + ("" if api_path.startswith("/") else "/") + api_path + "?" + query
    if name == "ai_draft" and endpoint:
        from . import companion

        url, _ = companion.request_target(settings)
        return url
    return endpoint


def _endpoint_reachable(endpoint: str, timeout: float = 8, method: str = "GET") -> tuple[bool, str]:
    parsed = urllib.parse.urlparse(str(endpoint))
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False, "endpoint is not a valid HTTP(S) URL"
    request = urllib.request.Request(
        str(endpoint), data=b"" if method == "POST" else None, method=method)
    detail = "unreachable"
    for attempt in range(_REACHABILITY_ATTEMPTS):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return True, f"HTTP {response.status}"
        except urllib.error.HTTPError as exc:
            # Any HTTP status means the endpoint answered — including 401,
            # which says the endpoint is fine and only the credential is not.
            # 404 is the exception: the host answered, but the route a request
            # needs is not there, so calling this healthy would be a lie the
            # user only discovers as dead-lettered jobs. (405 stays healthy:
            # the route exists and merely rejects this probe's GET.)
            if exc.code == 404:
                return False, "HTTP 404"
            return True, f"HTTP {exc.code}"
        except (urllib.error.URLError, TimeoutError, socket.error, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            detail = redact_error(str(reason)) or "unreachable"
            if attempt + 1 < _REACHABILITY_ATTEMPTS:
                time.sleep(0.3 * (attempt + 1))
    return False, f"{detail}（连续 {_REACHABILITY_ATTEMPTS} 次未应答）"


_MODELS_CACHE: dict[str, Any] = {"at": 0.0, "data": None}
_MODELS_CACHE_LOCK = threading.Lock()
_MODELS_CACHE_TTL = 300.0

# `realtime` belongs here: gpt-realtime-* are speech models, and without it
# they matched neither hint and so were offered as *summarisation* models —
# silently wrong, since nothing downstream checks that a chosen model can take
# text. The buckets only order the picker; `all` stays authoritative so a model
# this heuristic misjudges is still selectable by hand.
_AUDIO_MODEL_HINT = re.compile(
    r"whisper|transcribe|speech|audio|tts|diariz|realtime", re.IGNORECASE)
_NON_TEXT_MODEL_HINT = re.compile(r"image|embed|rerank|moderation|dall-e|tts", re.IGNORECASE)


def list_gateway_models(config: dict[str, Any]) -> dict[str, Any]:
    """Fetch the model catalogue from the configured gateway (`GET /v1/models`),
    classified into transcription vs text buckets. Cached for 5 minutes; the
    API key never leaves the server."""
    now = time.time()
    with _MODELS_CACHE_LOCK:
        cached = _MODELS_CACHE["data"]
        if cached is not None and now - _MODELS_CACHE["at"] < _MODELS_CACHE_TTL:
            return cached
    from .core import KeychainSecretSource

    snapshot = config if isinstance(config, dict) else {}
    # Try the active gateway provider first, then fall back to ai_draft or
    # litellm_speech so the Windows default (azure_speech gateway mode) also
    # populates the model picker.
    candidates: list[tuple[str, dict[str, Any]]] = []
    for name in ("litellm_speech", "ai_draft", "azure_speech"):
        section = snapshot.get(name)
        if not isinstance(section, dict):
            continue
        if name == "azure_speech" and not str(section.get("model") or "").strip():
            continue
        endpoint = str(section.get("endpoint") or "").strip()
        parsed = urllib.parse.urlparse(endpoint)
        if parsed.scheme in {"http", "https"} and parsed.hostname:
            candidates.append((name, section))
    if not candidates:
        raise PermanentError("gateway endpoint is not configured")
    last_error: Exception | None = None
    for name, settings in candidates:
        parsed = urllib.parse.urlparse(str(settings.get("endpoint") or "").strip())
        base = f"{parsed.scheme}://{parsed.netloc}"
        try:
            key = KeychainSecretSource(settings, name).get()
        except PermanentError as exc:
            last_error = exc
            continue
        request = urllib.request.Request(
            base + "/v1/models", headers={"Authorization": f"Bearer {key}"}, method="GET")
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
        ids = sorted({str(m.get("id", "")) for m in payload.get("data", []) if m.get("id")})
        transcription = [m for m in ids if _AUDIO_MODEL_HINT.search(m) and "tts" not in m.lower()]
        text = [m for m in ids
                if not _AUDIO_MODEL_HINT.search(m) and not _NON_TEXT_MODEL_HINT.search(m)]
        result = {"all": ids, "transcription": transcription, "text": text,
                  "fetchedAt": int(now)}
        with _MODELS_CACHE_LOCK:
            _MODELS_CACHE["at"] = now
            _MODELS_CACHE["data"] = result
        return result
    raise last_error or PermanentError("gateway API key is not configured")


_PEOPLE_CACHE: dict[str, Any] = {
    "at": 0.0, "data": None, "root": None, "sig": None, "extra": None,
}
_PEOPLE_CACHE_LOCK = threading.Lock()
# Backstop so the file-signature scan is skipped on rapid repeat requests; the
# signature (path/size/mtime) is the primary, precise invalidation trigger.
_PEOPLE_CACHE_TTL = 30.0


def invalidate_people_cache() -> None:
    """Drop the cached people index so the next scan re-reads the vault.

    Called whenever this process writes a person note (a voiceprint store or
    delete), because that write can add or remove the note's ``person_id`` and
    the short TTL backstop would otherwise serve the pre-write index for up to
    ``_PEOPLE_CACHE_TTL`` seconds without ever recomputing the file signature.
    """
    with _PEOPLE_CACHE_LOCK:
        _PEOPLE_CACHE["data"] = None
        _PEOPLE_CACHE["sig"] = None


def list_people(config: dict[str, Any]) -> dict[str, Any]:
    """Scan the vault's person notes (``type: person``) for the panel's speaker
    mapping combo. Cached and invalidated on a cheap file signature (path, size,
    mtime) so edits to the vault surface promptly without re-reading every note
    on each request; a short TTL avoids re-scanning on bursts."""
    # Person notes live wherever the default note target points, so a plain
    # folder user gets a speaker list too.
    snapshot = config if isinstance(config, dict) else {}
    root = str(people_store.people_target(snapshot).root)
    # A configured people_dir away from the built-in globs is indexed too, so a
    # note there carries a person_id into the client's speaker picker.
    extra_dirs = people_store.configured_people_extra_dirs(snapshot)
    now = time.time()
    with _PEOPLE_CACHE_LOCK:
        if (_PEOPLE_CACHE["data"] is not None
                and _PEOPLE_CACHE["root"] == root
                and _PEOPLE_CACHE["extra"] == extra_dirs
                and now - _PEOPLE_CACHE["at"] < _PEOPLE_CACHE_TTL):
            return _PEOPLE_CACHE["data"]
    signature = people_source_signature(Path(root), extra_dirs=extra_dirs)
    with _PEOPLE_CACHE_LOCK:
        if (_PEOPLE_CACHE["data"] is not None
                and _PEOPLE_CACHE["root"] == root
                and _PEOPLE_CACHE["extra"] == extra_dirs
                and _PEOPLE_CACHE["sig"] == signature):
            _PEOPLE_CACHE["at"] = now
            return _PEOPLE_CACHE["data"]
    people = build_people_index(Path(root), extra_dirs=extra_dirs)
    result = {"people": people, "fetchedAt": int(now)}
    with _PEOPLE_CACHE_LOCK:
        _PEOPLE_CACHE["at"] = now
        _PEOPLE_CACHE["data"] = result
        _PEOPLE_CACHE["root"] = root
        _PEOPLE_CACHE["extra"] = extra_dirs
        _PEOPLE_CACHE["sig"] = signature
    return result


def list_note_targets(config: dict[str, Any]) -> dict[str, Any]:
    """Every configured note destination plus the current default, for the
    panel's destination picker. A legacy ``vault_root``-only config reports the
    single migrated Obsidian target, so the picker is never empty."""
    try:
        return note_targets.describe(config)
    except note_targets.NoteTargetError as exc:
        raise PermanentError(str(exc)) from exc


def list_templates(config: dict[str, Any]) -> dict[str, Any]:
    """Available meeting templates plus the configured default, for the panel's
    template picker. Built-ins come first, then configured additions."""
    ai = config.get("ai_draft", {})
    try:
        registry = template_registry(ai)
        default = default_template_key(ai)
    except TemplateError as exc:
        raise PermanentError(str(exc)) from exc
    if default not in registry:
        default = "general"
    return {
        "templates": [registry[key].public() for key in sorted(registry)],
        "default": default,
    }


def provider_status(config: dict[str, Any]) -> list[dict[str, Any]]:
    active = config.get("provider", DEFAULT_TRANSCRIPTION_PROVIDER)
    result = []
    for name in PROVIDER_NAMES:
        settings = config.get(name) or {}
        # Reported auth follows the provider's own `auth_mode`, so the panel
        # shows the credential the request will actually carry.
        auth = "keychain" if auth_mode(settings, name) == "api_key" else "aad"
        entry: dict[str, Any] = {
            "name": name,
            "kind": "ai_draft" if name == "ai_draft" else "transcription",
            "active": name == active or (name == "ai_draft" and bool(settings.get("enabled"))),
            "endpoint": settings.get("endpoint", ""),
            "model": settings.get("model") or settings.get("deployment") or "",
            "auth": auth,
        }
        if auth == "keychain":
            entry["key"] = keychain_key_status(settings)
        else:
            cmd = settings.get("token_command")
            entry["aad"] = {
                "configured": isinstance(cmd, list) and bool(cmd),
                "tokenCommand": cmd if isinstance(cmd, list) else [],
            }
        result.append(entry)
    return result


def _zh_test_hint(name: str, credential: str, reachable: bool, detail: str | None,
                  auth_mode: str = "aad") -> str:
    if credential != "ok":
        low = (detail or "").lower()
        if auth_mode == "api_key":
            return "凭据缺失：请在下方写入 Keychain Key（401 通常为 key 错误或已过期）"
        if auth_mode == "aad_device_code":
            if "sign_in_required" in low or "sign-in" in low:
                return "尚未完成设备码登录：点击「使用设备码登录」，在浏览器中输入显示的代码"
            if "aad_client_id" in low or "client_id" in low:
                return "设备码登录缺少 aad_client_id：请填写应用注册的客户端 ID"
            return "设备码登录失败：登录可能已被撤销或过期，请重新登录"
        if "timed out" in low:
            return "AAD 令牌命令超时：检查 az 是否可用、网络是否通，或调大 token_timeout_seconds"
        return "AAD 令牌获取失败：检查是否已 az login、token_command 是否正确（如资源/查询参数）"
    if not reachable:
        if (detail or "").strip() == "HTTP 404":
            return ("转录路径不存在（404）：主机能应答，但该 provider 需要的接口"
                    "没有部署。若 endpoint 指向 LiteLLM 等网关，请改用网关实际"
                    "提供的 provider（如 litellm_speech），或把 endpoint 指向"
                    "真正的 Azure Speech 资源")
        return "endpoint 不可达：检查 URL 是否正确、网络/代理是否通"
    return "连接正常"


def azure_cli_status(timeout: float = 15.0) -> dict[str, Any]:
    """Inspect local Azure CLI availability and signed-in account (never returns tokens)."""
    from .core import AADTokenSource

    az = AADTokenSource.resolve_executable("az")
    if not az or (az == "az" and shutil.which("az") is None):
        return {
            "installed": False,
            "loggedIn": False,
            "account": None,
            "tenantId": None,
            "subscription": None,
            "detail": "未检测到 Azure CLI（请先安装 Azure CLI 或使用 API Key 认证）",
        }
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "check": False,
        "timeout": timeout,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run([az, "account", "show", "-o", "json"], **kwargs)
    except subprocess.TimeoutExpired:
        return {
            "installed": True,
            "loggedIn": False,
            "account": None,
            "tenantId": None,
            "subscription": None,
            "detail": "检查 Azure CLI 登录状态超时",
        }
    except OSError as exc:
        return {
            "installed": False,
            "loggedIn": False,
            "account": None,
            "tenantId": None,
            "subscription": None,
            "detail": redact_error(str(exc)),
        }
    if result.returncode != 0:
        return {
            "installed": True,
            "loggedIn": False,
            "account": None,
            "tenantId": None,
            "subscription": None,
            "detail": "已安装 Azure CLI，但尚未登录",
        }
    try:
        data = json.loads(result.stdout or "{}")
    except ValueError:
        data = {}
    user = data.get("user") if isinstance(data.get("user"), dict) else {}
    return {
        "installed": True,
        "loggedIn": True,
        "account": str(user.get("name") or "") or None,
        "tenantId": str(data.get("tenantId") or "") or None,
        "subscription": str(data.get("name") or "") or None,
        "detail": "已通过 Azure CLI 登录",
    }


def azure_cli_login(timeout: float = 180.0) -> dict[str, Any]:
    """Run ``az login`` interactively (opens the system browser) and verify token minting."""
    from .core import AADTokenSource

    az = AADTokenSource.resolve_executable("az")
    if not az or (az == "az" and shutil.which("az") is None):
        raise PermanentError("未检测到 Azure CLI，请先安装 Azure CLI（winget install Microsoft.AzureCLI）")
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "check": False,
        "timeout": timeout,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run([az, "login", "--only-show-errors", "-o", "none"], **kwargs)
    except subprocess.TimeoutExpired as exc:
        raise RetryableError("Azure CLI 登录超时，请在浏览器中完成登录后重试") from exc
    except OSError as exc:
        raise RetryableError(f"无法启动 Azure CLI：{redact_error(str(exc))}") from exc
    if result.returncode != 0:
        stderr = (result.stderr or "").strip().splitlines()
        msg = redact_error(stderr[-1][:180]) if stderr else "登录未完成"
        raise RetryableError(f"Azure CLI 登录失败：{msg}")
    AADTokenSource.reset_cache()
    status = azure_cli_status()
    token_ok = False
    token_detail = None
    try:
        AADTokenSource({}).get(force_refresh=True)
        token_ok = True
    except (PermanentError, RetryableError) as exc:
        token_detail = redact_error(str(exc))
    return {
        **status,
        "tokenReady": token_ok,
        "tokenDetail": token_detail,
    }


def test_provider_connection(config: dict[str, Any], name: str) -> dict[str, Any]:
    if name not in PROVIDER_NAMES:
        raise PermanentError(f"unknown provider: {name}")
    settings = config.get(name) or {}
    endpoint = str(settings.get("endpoint", ""))
    if not endpoint:
        return {"ok": False, "credential": "unknown", "endpoint": "missing",
                "detail": "endpoint is not configured",
                "zhHint": "endpoint 未配置：请先在「模型与配置」填写该 provider 的 endpoint"}
    credential = "ok"
    credential_detail = None
    # The probe follows the *configured auth mode*, not the provider name.
    # Checking a Keychain entry for a provider that authenticates with AAD (or
    # vice versa) reports a healthy connection as broken.
    from .core import AADTokenSource, KeychainSecretSource, auth_mode
    try:
        mode = auth_mode(settings, name)
    except PermanentError as exc:
        return {"ok": False, "credential": "missing", "endpoint": "unknown",
                "detail": redact_error(str(exc)),
                "zhHint": "认证方式配置无效：auth_mode 只能是 "
                          "aad、aad_device_code 或 api_key"}
    if mode == "api_key":
        try:
            KeychainSecretSource(settings, name).get()
        except PermanentError as exc:
            credential = "missing"
            credential_detail = redact_error(str(exc))
    elif mode == "aad_device_code":
        from .aad_device_code import DeviceCodeError, DeviceCodeTokenSource

        try:
            # force_refresh: the probe is asking "can I mint a token now". A
            # cached token would report healthy long after the sign-in was
            # revoked, which is the state the user most needs to be told about.
            DeviceCodeTokenSource(settings, name).get(force_refresh=True)
        except DeviceCodeError as exc:
            credential = "missing"
            credential_detail = redact_error(str(exc))
    else:
        try:
            # force_refresh: a health probe must actually exercise the token
            # command, not report OK off a still-valid cached token.
            AADTokenSource(settings).get(force_refresh=True)
        except (PermanentError, RetryableError) as exc:
            credential = "missing"
            credential_detail = redact_error(str(exc))
    # Fast Transcription's `:transcribe` route is POST-only: Azure answers a GET
    # with 404, which read as "route missing" on a perfectly healthy resource.
    # An empty POST without credentials gets 401/400 when the route exists and
    # still 404 when it does not, so the probe keeps its meaning.
    reachable, detail = _endpoint_reachable(
        _provider_probe_url(name, settings),
        method="POST" if name == "azure_speech" else "GET")
    return {
        "ok": credential == "ok" and reachable,
        "credential": credential,
        "endpoint": "reachable" if reachable else "unreachable",
        "detail": credential_detail or detail,
        "zhHint": _zh_test_hint(name, credential, reachable, credential_detail or detail,
                                auth_mode=mode),
    }


class QueueControlHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, port: int, db_path: Path, token: str, config: dict[str, Any],
                 host: str = DEFAULT_HOST, config_path: Path | None = None,
                 endpoint_path: Path | None = None):
        self.db_path = db_path
        self.config = config
        self.config_path = config_path
        self.config_lock = threading.Lock()
        self.meetings_lock = threading.Lock()
        self.token = token
        self.expected_auth = f"Bearer {token}"
        self.sse_interval = SSE_INTERVAL
        self.endpoint_path = endpoint_path
        # An SSE stream outlives the request that opened it, so shutting the
        # server down has to reach into the stream rather than wait for it to
        # notice. Without this the only exit is a write failing on a socket the
        # client already closed -- and every tick before that failure re-opens
        # the queue database, which is how a closed server ends up re-creating
        # the sqlite file underneath whoever is cleaning up its state directory.
        self.streams_closing = threading.Event()
        self._stream_idle = threading.Condition()
        self._stream_count = 0
        super().__init__((host, port), QueueControlHandler)

    def stream_opened(self) -> None:
        with self._stream_idle:
            self._stream_count += 1

    def stream_closed(self) -> None:
        with self._stream_idle:
            self._stream_count -= 1
            if self._stream_count == 0:
                self._stream_idle.notify_all()

    def publish_endpoint(self) -> None:
        if self.endpoint_path is None:
            return
        host, port = self.server_address[0], self.server_address[1]
        payload = json.dumps(
            {"host": host, "port": port, "pid": os.getpid()},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        atomic_text(payload + "\n", self.endpoint_path)
        os.chmod(self.endpoint_path, 0o600)

    def server_close(self) -> None:
        # Tell open streams to stop and wait for them to actually be gone, so
        # that "the server is closed" also means "nothing is still touching the
        # state directory". Callers tear that directory down immediately after.
        self.streams_closing.set()
        with self._stream_idle:
            self._stream_idle.wait_for(lambda: self._stream_count == 0, timeout=5)
        try:
            if self.endpoint_path is not None:
                try:
                    current = json.loads(self.endpoint_path.read_text(encoding="utf-8"))
                except (FileNotFoundError, json.JSONDecodeError, OSError):
                    current = {}
                host, port = self.server_address[0], self.server_address[1]
                if (
                    current.get("host") == host
                    and current.get("port") == port
                    and current.get("pid") == os.getpid()
                ):
                    self.endpoint_path.unlink(missing_ok=True)
        finally:
            super().server_close()


class QueueControlHandler(BaseHTTPRequestHandler):
    server: QueueControlHTTPServer

    def log_message(self, _format: str, *_args: Any) -> None:
        return

    def _json(
        self, status: int, value: dict[str, Any], headers: dict[str, str] | None = None
    ) -> None:
        body = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        if headers:
            for key, header_value in headers.items():
                self.send_header(key, header_value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _static(self, name: str) -> None:
        target = (STATIC_DIR / name).resolve()
        if not target.is_relative_to(STATIC_DIR) or not target.is_file():
            self._json(404, {"error": "not_found"})
            return
        body = target.read_bytes()
        types = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}
        mime = types.get(target.suffix, "application/octet-stream")
        self.send_response(200)
        self.send_header("Content-Type", f"{mime}; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                         "style-src 'self' 'unsafe-inline'; connect-src 'self'")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _host_allowed(self) -> bool:
        host = self.headers.get("Host", "").lower().strip()
        bind_host, port = self.server.server_address[0], self.server.server_address[1]
        if bind_host in {"127.0.0.1", "localhost"}:
            return host in {"127.0.0.1", "localhost",
                            f"127.0.0.1:{port}", f"localhost:{port}"}
        # Non-loopback binding is explicit opt-in; the bearer token remains
        # required and cross-origin browsers are still rejected below.
        return bool(host)

    def _origin_allowed(self) -> bool:
        origin = self.headers.get("Origin", "").strip()
        if not origin:
            return True
        # Allow only same-origin requests (the bundled web panel).
        parsed = urllib.parse.urlparse(origin.lower())
        if parsed.scheme != "http":
            return False
        host = self.headers.get("Host", "").lower().strip()
        return parsed.netloc == host

    def _authorized(self) -> bool:
        if not self._origin_allowed():
            self._json(403, {"error": "origin_not_allowed"})
            return False
        if not self._host_allowed():
            self._json(403, {"error": "host_not_allowed"})
            return False
        supplied = self.headers.get("Authorization", "")
        if not hmac.compare_digest(supplied, self.server.expected_auth):
            self._json(401, {"error": "unauthorized"})
            return False
        return True

    def _db(self) -> QueueDB:
        return QueueDB(self.server.db_path)

    def _limit(self, query: str) -> int | None:
        try:
            return int(urllib.parse.parse_qs(query).get("limit", ["100"])[0])
        except ValueError:
            self._json(400, {"error": "invalid_limit"})
            return None

    # --- Meeting journal (Vault-first P0 slice 2) ---------------------------

    def _resolve_meeting(self, raw_meeting_id: str) -> MeetingJournal | None:
        """Decodes and strictly validates a path-embedded meeting id.

        The id must be a UUIDv4; anything else -- including any traversal
        attempt smuggled in via percent-encoding -- fails validation before a
        single filesystem Path is built from caller input. A syntactically
        valid id that was never created via POST /v1/meetings is a 404.
        """
        candidate = urllib.parse.unquote(raw_meeting_id)
        with self.server.config_lock:
            state_dir = Path(self.server.config["state_dir"])
        # MeetingJournal.__init__ creates state_workspace, and is_dir() raises
        # on EACCES/EPERM, so both are storage operations that can fail. They
        # run before every meeting route's own guarded block, so without this
        # the OSError would escape the handler and tear down the connection.
        try:
            journal = MeetingJournal(state_dir, candidate)
        except JournalValidationError:
            self._json(400, {"error": "invalid_meeting_id"})
            return None
        except OSError as exc:
            status, body, headers = _journal_error_response(exc)
            self._json(status, body, headers=headers)
            return None
        try:
            exists = journal.meeting_root.is_dir()
        except OSError as exc:
            status, body, headers = _journal_error_response(exc)
            self._json(status, body, headers=headers)
            return None
        if not exists:
            self._json(404, {"error": "meeting_not_found"})
            return None
        return journal

    def _meeting_status_body(
        self, journal: MeetingJournal
    ) -> tuple[int, dict[str, Any], dict[str, str] | None]:
        """Builds the safe status view shared by the create and status routes.

        Only seq/hash/quarantine/lock facts are ever included here -- never
        an event payload, so raw meeting text can never leak through status.
        """
        try:
            report = journal.validate()
        except (JournalError, OSError) as exc:
            status, body, headers = _journal_error_response(exc)
            body = dict(body)
            body["meetingId"] = journal.meeting_id
            body["quarantined"] = isinstance(exc, JournalCorruptionError)
            body["locked"] = (
                isinstance(exc, JournalConflictError)
                and _LOCK_CONTENTION_MARKER in str(exc)
            )
            return status, body, headers
        events = report.events
        head = events[-1] if events else None
        return 200, {
            "meetingId": journal.meeting_id,
            "headSeq": head["seq"] if head else 0,
            "headHash": head["record_hash"] if head else "",
            "quarantined": False,
            "locked": False,
        }, None

    def _create_meeting(self, raw_body: bytes) -> None:
        if raw_body:
            payload = self._json_body(raw_body)
            if payload is None:
                return
        else:
            payload = {}
        # The header takes precedence when both are supplied; this keeps
        # duplicate-creation semantics unambiguous rather than requiring the
        # two mechanisms to agree.
        header_key = self.headers.get("Idempotency-Key")
        body_key = payload.get("idempotency_key")
        idempotency_key = header_key if header_key is not None else body_key
        if idempotency_key is not None and (
            not isinstance(idempotency_key, str)
            or not (1 <= len(idempotency_key) <= MAX_IDEMPOTENCY_KEY_LEN)
        ):
            self._json(400, {"error": "invalid_idempotency_key"})
            return
        with self.server.config_lock:
            state_dir = Path(self.server.config["state_dir"])
        registry_path = _meeting_creation_registry_path(state_dir)

        def _mkdir_or_error(journal: MeetingJournal) -> dict[str, Any] | None:
            # Only the local journal folder is created here -- never a real
            # Vault note. The runtime remains the sole writer of events.
            try:
                journal.meeting_root.mkdir(parents=True, exist_ok=True)
            except OSError:
                return {
                    "error": "meeting_root_unavailable",
                    "detail": "failed to prepare meeting workspace",
                }
            return None

        with self.server.meetings_lock:
            try:
                registry = _load_meeting_creation_registry(registry_path, state_dir)
            except MeetingRegistryError as exc:
                status, body = _registry_error_response(exc)
                self._json(status, body)
                return

            if idempotency_key is not None and idempotency_key in registry:
                # Retry of an existing mapping: the stored id was already
                # strictly validated (UUIDv4) by the registry loader. This
                # path never touches the registry -- it only has to make
                # sure the meeting root actually exists before reporting
                # "duplicate"; if that fails, fail loud without mutating
                # anything on disk.
                meeting_id = registry[idempotency_key]
                try:
                    journal = MeetingJournal(state_dir, meeting_id)
                except OSError as exc:
                    status, body, headers = _journal_error_response(exc)
                    self._json(status, body, headers=headers)
                    return
                error_body = _mkdir_or_error(journal)
                if error_body is not None:
                    self._json(500, error_body)
                    return
                created = False
            else:
                # New meeting: the root must exist BEFORE the registry
                # commit, never after. The registry save below is the
                # actual commit point for idempotent creation -- if it were
                # written first and the root creation then failed, a
                # dangling idempotency mapping would point at a meeting
                # that was never created.
                meeting_id = str(uuid.uuid4())
                try:
                    journal = MeetingJournal(state_dir, meeting_id)
                except OSError as exc:
                    status, body, headers = _journal_error_response(exc)
                    self._json(status, body, headers=headers)
                    return
                error_body = _mkdir_or_error(journal)
                if error_body is not None:
                    self._json(500, error_body)
                    return
                created = True
                if idempotency_key is not None:
                    registry[idempotency_key] = meeting_id
                    try:
                        _save_meeting_creation_registry(registry_path, registry)
                    except OSError:
                        # The commit failed (e.g. disk full): this meeting
                        # must not be left half-created with no idempotency
                        # record behind it. Best-effort roll back the
                        # just-created, still-empty root -- a crash in this
                        # exact narrow window could still leave an orphaned
                        # empty directory behind, which is harmless (no data
                        # loss, no dangling registry entry) and is cleaned
                        # up or simply reused by a future request.
                        _cleanup_uncommitted_meeting_root(journal)
                        self._json(500, {
                            "error": "registry_unavailable",
                            "detail": "failed to persist meeting creation registry",
                        })
                        return
        status, body, headers = self._meeting_status_body(journal)
        body = dict(body)
        body["status"] = "created" if created else "duplicate"
        if created and status == 200:
            status = 201
        self._json(status, body, headers=headers)

    def _append_meeting_event(self, raw_meeting_id: str, raw_body: bytes) -> None:
        journal = self._resolve_meeting(raw_meeting_id)
        if journal is None:
            return
        payload = self._json_body(raw_body)
        if payload is None:
            return
        try:
            result = journal.append_command(payload)
        except (JournalError, OSError) as exc:
            status, body, headers = _journal_error_response(exc)
            self._json(status, body, headers=headers)
            return
        http_status = 201 if result["status"] == "appended" else 200
        self._json(http_status, {"status": result["status"], "event": result["event"]})

    def _append_identity_evidence(self, raw_meeting_id: str, raw_body: bytes) -> None:
        """Record evidence linking a session-local ``speaker_tag`` to a durable
        ``person_id`` as a first-class ``speaker_identity_evidence`` event.

        The body must name a ``person_id`` the client already obtained from
        ``GET /v1/people``. A ``person_name`` alternative is deliberately not
        accepted: names are ambiguous -- two people share one and people get
        renamed -- so resolving a name server-side would silently pick a person
        and file a claim under the wrong identity. The client sends the id it
        saw, and an unknown key (including ``person_name``) is rejected.

        Every contract invariant is validated here, before the journal, because
        the journal stores opaque payloads and cannot enforce the contract
        itself. On success the server owns the envelope: it mints
        ``evidence_id``, sets ``version`` and an RFC3339 UTC ``observed_at``, and
        echoes ``meeting_id``. The append reuses the ``/events`` path's
        idempotency, 4096-byte ceiling and error mapping unchanged.
        """
        journal = self._resolve_meeting(raw_meeting_id)
        if journal is None:
            return
        payload = self._json_body(raw_body)
        if payload is None:
            return
        error = _validate_identity_body(payload)
        if error is not None:
            self._json(400, {"error": error})
            return
        idempotency_key = self.headers.get("Idempotency-Key")
        if idempotency_key is not None:
            if not person_identity.is_uuid4(idempotency_key):
                self._json(400, {"error": "invalid_idempotency_key"})
                return
            # A replay of the same key returns the original evidence unchanged.
            # The key identifies the operation; the server-minted evidence_id and
            # observed_at would otherwise make every construction a fresh payload
            # the journal could never recognise as a duplicate. This mirrors the
            # create-meeting route, where a reused key yields the original result.
            try:
                report = journal.validate()
            except (JournalError, OSError) as exc:
                status, body, headers = _journal_error_response(exc)
                self._json(status, body, headers=headers)
                return
            for event in report.events:
                if event.get("idempotency_key") != idempotency_key:
                    continue
                # Same key, different claim, is a client bug, and the one bug
                # that must not be answered with a 200: silently returning the
                # first event would drop a confirmation the user actually made
                # and leave the speaker attributed to the wrong person. The
                # /events route reports this as a conflict; so does this one.
                if _identity_claim(event.get("payload")) != _identity_claim(payload):
                    self._json(409, {"error": "idempotency_conflict"})
                    return
                self._json(200, {"status": "duplicate", "event": event})
                return
        else:
            # No key means "append once"; a fresh UUID makes each request its
            # own event rather than colliding on the journal's required key.
            idempotency_key = str(uuid.uuid4())
        evidence = {
            "version": 1,
            "meeting_id": journal.meeting_id,
            "evidence_id": str(uuid.uuid4()),
            "speaker_tag": payload["speaker_tag"],
            "person_id": payload["person_id"],
            "method": payload["method"],
            "confidence": float(payload["confidence"]),
            "confirmed_by_human": payload["confirmed_by_human"],
            "observed_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        }
        note = payload.get("note")
        if note is not None:
            evidence["note"] = note
        command = {
            "version": COMMAND_VERSION,
            "meeting_id": journal.meeting_id,
            "command_id": str(uuid.uuid4()),
            "idempotency_key": idempotency_key,
            "event_type": person_identity.EVIDENCE_EVENT_TYPE,
            "payload": evidence,
        }
        try:
            result = journal.append_command(command)
        except (JournalError, OSError) as exc:
            status, body, headers = _journal_error_response(exc)
            self._json(status, body, headers=headers)
            return
        http_status = 201 if result["status"] == "appended" else 200
        self._json(http_status, {"status": result["status"], "event": result["event"]})

    def _get_meeting_timeline(self, raw_meeting_id: str, query: str) -> None:
        journal = self._resolve_meeting(raw_meeting_id)
        if journal is None:
            return
        params = urllib.parse.parse_qs(query)
        try:
            since_seq = int(params.get("since_seq", ["0"])[0])
        except ValueError:
            self._json(400, {"error": "invalid_since_seq"})
            return
        if since_seq < 0:
            self._json(400, {"error": "invalid_since_seq"})
            return
        try:
            limit = int(params.get("limit", [str(DEFAULT_TIMELINE_LIMIT)])[0])
        except ValueError:
            self._json(400, {"error": "invalid_limit"})
            return
        if limit < 1:
            self._json(400, {"error": "invalid_limit"})
            return
        limit = min(limit, MAX_TIMELINE_LIMIT)
        try:
            report = journal.validate()
        except (JournalError, OSError) as exc:
            status, body, headers = _journal_error_response(exc)
            self._json(status, body, headers=headers)
            return
        matching = [event for event in report.events if event["seq"] > since_seq]
        page = matching[:limit]
        has_more = len(matching) > len(page)
        next_since_seq = page[-1]["seq"] if page else since_seq
        self._json(200, {
            "events": page,
            "nextSinceSeq": next_since_seq,
            "hasMore": has_more,
        })

    def _materialize_meeting(self, raw_meeting_id: str, raw_body: bytes) -> None:
        """Publishes a committed cutoff into the configured note target.

        This is the one route that writes outside the runtime's own state
        directory, so every caller-supplied component is validated before a
        Path is built from it and the final destination goes through
        ``note_targets.confine`` inside the materializer. The response carries
        only the note's *base name* -- never a directory -- because the
        configured vault sits under the user's home and its layout must not
        cross the HTTP boundary even on loopback.
        """
        journal = self._resolve_meeting(raw_meeting_id)
        if journal is None:
            return
        payload = self._json_body(raw_body)
        if payload is None:
            return
        cutoff_seq = payload.get("cutoff_seq")
        if isinstance(cutoff_seq, bool) or not isinstance(cutoff_seq, int) or cutoff_seq < 0:
            self._json(400, {"error": "invalid_cutoff_seq"})
            return
        note = payload.get("note")
        if note is not None and (
            not isinstance(note, str) or not (1 <= len(note) <= 1024)
        ):
            self._json(400, {"error": "invalid_note_path"})
            return
        requested_target = payload.get("note_target")
        if requested_target is not None and not isinstance(requested_target, str):
            self._json(400, {"error": "invalid_note_target"})
            return
        with self.server.config_lock:
            snapshot = dict(self.server.config)
        base = (
            self.server.config_path.parent
            if self.server.config_path is not None
            else None
        )
        try:
            canonical = markdown_library.materialize_journal(
                snapshot,
                journal,
                cutoff_seq=cutoff_seq,
                base=base,
            )
        except vault_materializer.MaterializationError as exc:
            status, body, headers = _materialization_error_response(exc)
            body["destination"] = "canonical"
            self._json(status, body, headers=headers)
            return
        except JournalError as exc:
            status, body, headers = _journal_error_response(exc)
            self._json(status, body, headers=headers)
            return
        except (markdown_library.LibraryError, OSError):
            self._json(500, {
                "error": "note_write_failed",
                "detail": "failed to write the meeting note",
                "destination": "canonical",
            })
            return

        has_connector = bool(snapshot.get("note_targets") or snapshot.get("vault_root"))
        target = None
        result = canonical
        connector: dict[str, Any] = {"status": "not_configured"}
        if has_connector:
            try:
                target = note_targets.resolve_target(
                    snapshot, requested_target, base=base
                )
                result = vault_materializer.materialize(
                    journal,
                    cutoff_seq=cutoff_seq,
                    target=target,
                    note_path=note,
                    people_dir=people_store.default_people_dir(snapshot),
                    topics_dir=people_store.default_topics_dir(snapshot),
                )
                connector = {"status": result["status"], "target": target.id}
            except note_targets.NoteTargetError as exc:
                self._json(400, {
                    "error": "invalid_note_target",
                    "detail": _journal_detail(exc, "the note target is unusable"),
                    "canonical": {
                        "status": canonical["status"],
                        "path": canonical["note_path"],
                        "sha256": canonical["digest"],
                    },
                    "connector": {"status": "error"},
                })
                return
            except vault_materializer.MaterializationError as exc:
                status, body, headers = _materialization_error_response(exc)
                body["canonical"] = {
                    "status": canonical["status"],
                    "path": canonical["note_path"],
                    "sha256": canonical["digest"],
                }
                body["connector"] = {"status": "error"}
                self._json(status, body, headers=headers)
                return
            except JournalError as exc:
                status, body, headers = _journal_error_response(exc)
                body["canonical"] = {"status": canonical["status"],
                                     "path": canonical["note_path"],
                                     "sha256": canonical["digest"]}
                body["connector"] = {"status": "error"}
                self._json(status, body, headers=headers)
                return
            except OSError:
                self._json(500, {
                    "error": "note_write_failed",
                    "detail": "failed to write the meeting note",
                    "canonical": {"status": canonical["status"],
                                  "path": canonical["note_path"],
                                  "sha256": canonical["digest"]},
                    "connector": {"status": "error"},
                })
                return
            except ValueError:
                self._json(500, {
                    "error": "materialization_failed",
                    "detail": "failed to materialize the meeting note",
                    "canonical": {"status": canonical["status"],
                                  "path": canonical["note_path"],
                                  "sha256": canonical["digest"]},
                    "connector": {"status": "error"},
                })
                return
        elif requested_target is not None:
            connector = {
                "status": "error",
                "error": "invalid_note_target",
                "detail": "no connector is configured",
            }
        # The person notes are folded *after* the meeting note is safely on
        # disk and are never allowed to fail this request: a person note is
        # downstream of the meeting note, and a vault where one person's file is
        # read-only must not be able to block publishing the meeting itself.
        # The outcome is reported either way, because a rollup that silently did
        # nothing and a rollup that wrote six notes must not look the same.
        try:
            if target is None or connector["status"] == "error":
                raise ValueError("connector unavailable")
            rolled = person_rollup.roll_up_journal(
                journal,
                cutoff_seq=result["cutoff_seq"],
                target=target,
                note_name=Path(result["note_name"]).stem,
                people_dir=people_store.default_people_dir(snapshot),
            )
            rollup_error = ""
        except (OSError, UnicodeDecodeError, JournalError, ValueError) as exc:
            rolled = []
            rollup_error = _journal_detail(exc, "person notes were not updated")

        self._json(200, {
            "status": result["status"],
            "meetingId": journal.meeting_id,
            "cutoffSeq": result["cutoff_seq"],
            "commitRevision": result["commit_revision"],
            "headHash": result["head_hash"],
            "note": result["note_name"],
            "sections": result["sections"],
            "conflicts": result["conflicts"],
            "reinstated": result["reinstated"],
            "hasBackup": bool(result["backup"]),
            "canonical": {
                "status": canonical["status"],
                "path": canonical["note_path"],
                "sha256": canonical["digest"],
            },
            "connector": connector,
            "people": rolled,
            "peopleError": rollup_error,
        })

    def _get_meeting_status(self, raw_meeting_id: str) -> None:
        journal = self._resolve_meeting(raw_meeting_id)
        if journal is None:
            return
        status, body, headers = self._meeting_status_body(journal)
        self._json(status, body, headers=headers)

    def _note_for_job(self, db: QueueDB, job_id: int, summary: bool) -> str | None:
        if summary:
            row = db.summary_job(job_id)
            return row["note_relative_path"] if row else None
        row = db.conn.execute(
            "SELECT * FROM jobs WHERE id=?", (job_id,)
        ).fetchone()
        if row is None:
            return None
        if not (
            self.server.config.get("note_targets")
            or self.server.config.get("vault_root")
        ):
            try:
                return _canonical_note_for_job(self.server.config, row)[2]
            except (PermanentError, RetryableError):
                return None
        note = _payload_note(json.loads(row["payload"]))
        return note if isinstance(note, str) and note else None

    def _serve_content(self, job_id: int, summary: bool, artifact: str = "markdown") -> None:
        resolved = self._artifact_for_job(job_id, summary, artifact)
        if resolved is None:
            self._json(404, {"error": "job_not_found"})
            return
        note_relative, target = resolved
        if target is None:
            self._json(404, {"error": "content_not_available"})
            return
        if target.stat().st_size > MAX_CONTENT_BYTES:
            self._json(413, {"error": "content_too_large"})
            return
        self._json(200, {
            "jobId": job_id,
            "noteRelativePath": note_relative,
            "content": target.read_text(encoding="utf-8"),
            "fileName": target.name,
        })

    def _artifact_for_job(
        self, job_id: int, summary: bool, artifact: str = "markdown"
    ) -> tuple[str, Path | None] | None:
        db = self._db()
        try:
            table = "summary_jobs" if summary else "jobs"
            row = db.conn.execute(
                f"SELECT * FROM {table} WHERE id=?", (job_id,)
            ).fetchone()
        finally:
            db.close()
        if row is None:
            return None
        with self.server.config_lock:
            snapshot = dict(self.server.config)
        connector_free = not (
            snapshot.get("note_targets") or snapshot.get("vault_root")
        )
        if connector_free:
            try:
                if summary:
                    note_relative = str(row["note_relative_path"])
                    library = markdown_library.settings(
                        snapshot, base=self._library_base()
                    )
                    note = safe_note(library.root, note_relative)
                    target = _canonical_draft_path(
                        snapshot, note, str(row["source_hash"])
                    )
                else:
                    _target, _note, note_relative = _canonical_note_for_job(
                        snapshot, row
                    )
                    target = (
                        None
                        if artifact == "srt"
                        else _canonical_transcript_for_job(
                            snapshot, row, note_relative
                        )
                    )
            except (
                PermanentError,
                RetryableError,
                markdown_library.LibraryError,
                OSError,
            ):
                return (str(row["note_relative_path"]), None) if summary else None
            return (
                note_relative,
                target if target is not None and target.is_file() else None,
            )
        note_relative = (
            str(row["note_relative_path"])
            if summary
            else _payload_note(json.loads(row["payload"]))
        )
        if not isinstance(note_relative, str) or not note_relative:
            return None
        suffix = "ai-draft" if summary else "transcript"
        extension = "md"
        if artifact == "srt" and not summary:
            suffix, extension = "", "srt"
        return note_relative, self._attachment_for(
            note_relative, suffix, extension
        )

    def _attachment_for(self, note_relative: str, suffix: str, extension: str = "md") -> Path | None:
        """Resolve one of a note's published attachment artifacts.

        Markdown transcript/draft bodies and SRT subtitles are served through the
        same bounded JSON path, so the panel never needs an absolute vault path
        to export a file. Returns None when the path escapes the vault or the
        file is absent.
        """
        with self.server.config_lock:
            snapshot = dict(self.server.config)
        connector_free = not (
            snapshot.get("note_targets") or snapshot.get("vault_root")
        )
        if connector_free:
            return None
        try:
            resolved_target = note_targets.resolve_target(
                snapshot, None, base=self._library_base()
            )
        except note_targets.NoteTargetError:
            return None
        vault = resolved_target.root
        try:
            note = safe_note(vault, note_relative)
            name = f"{note.stem}.{suffix}.{extension}" if suffix else f"{note.stem}.{extension}"
            target = note.parent / resolved_target.attachments_dir / name
            safe_publish_destination(vault, target)
        except PermanentError:
            return None
        return target if target.is_file() else None

    def _search(self, query: str) -> None:
        """Full-text search across the vault and this app's own output.

        It used to search only what this app produced — the `transcript` and
        `ai-draft` attachments of published jobs — while calling itself
        full-text search. A user asking "what did I write about the vendor
        contract" got nothing unless the phrase happened to appear in a
        recording we transcribed, which is the wrong half of requirement 2:
        the 速查 (quick lookup) half is about the notes the user already has.

        Vault results come from `vault_search`, the same scan `consultation`
        uses for background evidence, so the two cannot drift into disagreeing
        about what "search the vault" means. They differ only in presentation:
        this returns rows to display, that returns labelled evidence to cite.

        Bounds are no longer inherited. The job half stays bounded by the job
        limit and MAX_CONTENT_BYTES; the vault half is bounded by
        `vault_search.MAX_NOTES_SCANNED` because a vault can be far larger than
        the job table, and `coverage.vault.truncated` reports when that bound
        was reached — a partial search that looks complete would tell the user
        they never wrote the note.
        """
        params = urllib.parse.parse_qs(query)
        needle = (params.get("q", [""])[0] or "").strip()
        if not needle:
            self._json(400, {"error": "missing_query"})
            return
        if len(needle) > 200:
            self._json(400, {"error": "query_too_long"})
            return
        limit = self._limit(query)
        if limit is None:
            return
        results: list[dict[str, Any]] = []
        with self.server.config_lock:
            snapshot = dict(self.server.config)
        base = self.server.config_path.parent if self.server.config_path else None
        connector_free = not (
            snapshot.get("vault_root") or snapshot.get("note_targets")
        )
        if connector_free or markdown_library.is_owned_corpus(snapshot, base=base):
            try:
                library_results = markdown_library.search_documents(
                    snapshot, needle, limit=limit, base=base
                )
            except (markdown_library.LibraryError, OSError, sqlite3.Error):
                self._json(500, {"error": "library_search_failed"})
                return
            results.extend({
                "kind": "note",
                "source": "canonical_library",
                "noteName": PurePosixPath(item["path"]).stem,
                "notePath": item["path"],
                "updatedAt": item["modifiedAt"],
                "snippet": item["snippet"],
            } for item in library_results["documents"])
            coverage = {
                "library": {
                    "searched": True,
                    "fts5": library_results["fts5"],
                }
            }
        else:
            db = self._db()
            try:
                jobs = [public_job(row) for row in db.jobs(limit)]
                drafts = [public_summary_job(row) for row in db.summary_jobs(limit)]
            finally:
                db.close()
            lowered = needle.lower()
            for kind, suffix, rows in (
                ("transcript", "transcript", jobs),
                ("draft", "ai-draft", drafts),
            ):
                for row in rows:
                    note_relative = row.get("notePath") or ""
                    if not note_relative or row.get("state") != "published":
                        continue
                    target = self._attachment_for(note_relative, suffix)
                    if target is None or target.stat().st_size > MAX_CONTENT_BYTES:
                        continue
                    try:
                        text = target.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        continue
                    index = text.lower().find(lowered)
                    if index < 0:
                        continue
                    start = max(0, index - 60)
                    results.append({
                        "kind": kind,
                        "jobId": row["id"],
                        "noteName": row.get("noteName", ""),
                        "notePath": note_relative,
                        "updatedAt": row.get("updatedAt", ""),
                        "snippet": text[start:index + len(needle) + 120].replace("\n", " "),
                    })
            try:
                hits, report = search_vault(snapshot, needle, limit=limit)
            except OSError:
                hits, report = [], None
            results.extend(hit.as_public() for hit in hits)
            coverage = {
                "vault": report.as_public() if report is not None else {"searched": False},
            }

        # One ordering for one list, and it stays the mtime ordering the client
        # already parses. Vault rows carry `score` so a caller that wants
        # relevance can re-rank without a second request; re-sorting the merged
        # list by score here would silently reorder the job rows, which have no
        # score and would all collapse to the end.
        results.sort(key=lambda item: item.get("updatedAt", ""), reverse=True)
        self._json(200, {"query": needle, "results": results[:limit],
                         "coverage": coverage})

    def _library_base(self) -> Path | None:
        return self.server.config_path.parent if self.server.config_path else None

    def _library_failure(self, exc: Exception) -> None:
        if isinstance(exc, markdown_library.LibraryNotFoundError):
            status = 404
        elif isinstance(exc, markdown_library.LibraryConflictError):
            status = 409
        elif isinstance(exc, markdown_library.LibraryTooLargeError):
            status = 413
        elif isinstance(exc, markdown_library.LibraryValidationError):
            status = 400
        else:
            status = 500
        self._json(status, {
            "error": getattr(exc, "code", "library_io_failed"),
            "detail": _journal_detail(exc, "library operation failed"),
        })

    def _library_list(self, query: str) -> None:
        params = urllib.parse.parse_qs(query)
        try:
            with self.server.config_lock:
                snapshot = dict(self.server.config)
            result = markdown_library.list_documents(
                snapshot,
                scope=params.get("scope", ["all"])[0],
                query=params.get("query", [""])[0],
                limit=params.get("limit", [str(markdown_library.DEFAULT_LIMIT)])[0],
                base=self._library_base(),
            )
        except (markdown_library.LibraryError, OSError, sqlite3.Error) as exc:
            self._library_failure(exc)
            return
        self._json(200, result)

    def _library_read(self, encoded_path: str) -> None:
        try:
            with self.server.config_lock:
                snapshot = dict(self.server.config)
            result = markdown_library.read_document(
                snapshot,
                urllib.parse.unquote(encoded_path),
                base=self._library_base(),
            )
        except (markdown_library.LibraryError, OSError) as exc:
            self._library_failure(exc)
            return
        self._json(200, result)

    def _all_note_tags(self, query: str) -> None:
        """Every known meeting's tags in one response.

        The library renders tag chips on every card and offers a tag filter, so
        fetching them per note would be one request per card. Reading is
        bounded by the job limit and skips notes that are missing.
        """
        limit = self._limit(query)
        if limit is None:
            return
        db = self._db()
        try:
            rows = [public_job(row) for row in db.jobs(limit)]
            rows += [public_summary_job(row) for row in db.summary_jobs(limit)]
        finally:
            db.close()
        with self.server.config_lock:
            snapshot = dict(self.server.config)
        if snapshot.get("note_targets") or snapshot.get("vault_root"):
            try:
                vault = note_targets.resolve_target(
                    snapshot, None, base=self._library_base()
                ).root
            except note_targets.NoteTargetError:
                self._json(200, {"notes": {}, "tags": []})
                return
        else:
            try:
                vault = markdown_library.settings(
                    snapshot, base=self._library_base()
                ).root
            except markdown_library.LibraryError:
                self._json(200, {"notes": {}, "tags": []})
                return
        notes: dict[str, list[str]] = {}
        for row in rows:
            note_relative = row.get("notePath") or ""
            if not note_relative or note_relative in notes:
                continue
            try:
                note = safe_note(vault, note_relative)
            except PermanentError:
                continue
            if not note.is_file():
                continue
            try:
                notes[note_relative] = read_note_tags(
                    note.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                continue
        every: list[str] = []
        for tags in notes.values():
            for tag in tags:
                if tag not in every:
                    every.append(tag)
        self._json(200, {"notes": notes, "tags": sorted(every)})

    def _authorized_stream(self, query: str) -> bool:
        """Authorize the SSE endpoint via bearer header or `token` query param.

        The browser EventSource API cannot attach an Authorization header, so
        the same-origin web panel authenticates by passing the raw token as a
        query parameter. Non-browser clients (curl) may still use the bearer
        header. All comparisons are constant-time; the origin/host guards used
        by every other endpoint still apply.
        """
        if not self._origin_allowed():
            self._json(403, {"error": "origin_not_allowed"})
            return False
        if not self._host_allowed():
            self._json(403, {"error": "host_not_allowed"})
            return False
        header = self.headers.get("Authorization", "")
        supplied = urllib.parse.parse_qs(query).get("token", [""])[0]
        header_ok = hmac.compare_digest(header, self.server.expected_auth)
        token_ok = bool(supplied) and hmac.compare_digest(supplied, self.server.token)
        if not (header_ok or token_ok):
            self._json(401, {"error": "unauthorized"})
            return False
        return True

    def _status_snapshot(self) -> dict[str, Any]:
        db = self._db()
        try:
            jobs = {row["state"]: row["count"] for row in db.status()}
            drafts = {row["state"]: row["count"] for row in db.summary_status()}
        finally:
            db.close()
        return {"jobs": jobs, "aiDrafts": drafts}

    def _sse_send(self, payload: dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        self.wfile.write(f"data: {data}\n\n".encode("utf-8"))
        self.wfile.flush()

    def _sse_send_event(self, name: str, payload: dict[str, Any]) -> None:
        """Send a named SSE event. Browsers' default `onmessage` ignores these
        (they require `addEventListener(name, ...)`), so adding named events
        keeps the existing web panel's unnamed status stream unchanged."""
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        self.wfile.write(f"event: {name}\ndata: {data}\n\n".encode("utf-8"))
        self.wfile.flush()

    def _terminal_snapshot(self) -> list[dict[str, Any]]:
        db = self._db()
        try:
            return terminal_events(db.jobs(200), db.summary_jobs(200))
        finally:
            db.close()

    def _sse_events(self, query: str) -> None:
        if not self._authorized_stream(query):
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        interval = max(0.05, float(getattr(self.server, "sse_interval", SSE_INTERVAL)))
        # Seed with jobs/drafts already terminal at connect time so pre-existing
        # completions never fire a (stale) notification — only transitions that
        # happen while this stream is open are emitted. Keyed by state too, so a
        # dead→retry→published path still notifies on the eventual success.
        seen = {(e["route"], e["id"], e["state"]) for e in self._terminal_snapshot()}
        closing = self.server.streams_closing
        self.server.stream_opened()
        try:
            self._sse_send(self._status_snapshot())
            # `wait` is the sleep: a shutdown ends the stream on the spot
            # instead of after one more full interval and one more DB read.
            while not closing.wait(interval):
                self._sse_send(self._status_snapshot())
                for event in self._terminal_snapshot():
                    key = (event["route"], event["id"], event["state"])
                    if key in seen:
                        continue
                    seen.add(key)
                    self._sse_send_event("terminal", event)
        except (BrokenPipeError, ConnectionResetError, OSError):
            # Client disconnected; the daemon thread simply exits.
            return
        finally:
            self.server.stream_closed()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path in {"/", "/index.html", "/ui", "/ui/"}:
            self._static("index.html")
            return
        if parsed.path == "/v1/events":
            # Server-Sent Events use the native EventSource API, which cannot
            # set an Authorization header, so this endpoint (and only this one)
            # additionally accepts the raw token as a `token` query parameter.
            self._sse_events(parsed.query)
            return
        if not self._authorized():
            return
        if parsed.path == "/healthz":
            self._json(200, {"status": "ok"})
            return
        if parsed.path == "/v1/status":
            db = self._db()
            try:
                jobs = {row["state"]: row["count"] for row in db.status()}
                drafts = {row["state"]: row["count"] for row in db.summary_status()}
            finally:
                db.close()
            self._json(200, {"jobs": jobs, "aiDrafts": drafts})
            return
        match = re.fullmatch(r"/v1/meetings/([^/]+)/timeline", parsed.path)
        if match:
            self._get_meeting_timeline(match.group(1), parsed.query)
            return
        match = re.fullmatch(r"/v1/meetings/([^/]+)/status", parsed.path)
        if match:
            self._get_meeting_status(match.group(1))
            return
        if parsed.path == "/v1/azure/subscriptions":
            self._json(200, azure_discovery.cli_subscriptions())
            return
        if parsed.path == "/v1/config":
            with self.server.config_lock:
                snapshot = public_config(self.server.config)
            snapshot["configWritable"] = self.server.config_path is not None
            self._json(200, snapshot)
            return
        if parsed.path == "/v1/providers":
            with self.server.config_lock:
                providers = provider_status(self.server.config)
            self._json(200, {"providers": providers})
            return
        if parsed.path == "/v1/auth/azure-cli/status":
            self._json(200, azure_cli_status())
            return
        if parsed.path == "/v1/models":
            with self.server.config_lock:
                snapshot = dict(self.server.config)
            try:
                self._json(200, list_gateway_models(snapshot))
            except PermanentError as exc:
                self._json(502, {"error": redact_error(str(exc))})
            except Exception as exc:  # gateway unreachable etc.
                self._json(502, {"error": redact_error(str(exc)) or "gateway unreachable"})
            return
        if parsed.path == "/v1/summary/presets":
            # Static, so it answers when `/v1/models` cannot: the settings
            # screen must be able to show which models this feature was built
            # for before the user has entered a gateway credential.
            from .summary_presets import preset_catalogue
            self._json(200, preset_catalogue())
            return
        if parsed.path == "/v1/templates":
            with self.server.config_lock:
                snapshot = dict(self.server.config)
            try:
                self._json(200, list_templates(snapshot))
            except PermanentError as exc:
                self._json(500, {"error": redact_error(str(exc)) or "invalid templates"})
            return
        if parsed.path == "/v1/note-targets":
            with self.server.config_lock:
                snapshot = dict(self.server.config)
            try:
                self._json(200, list_note_targets(snapshot))
            except PermanentError as exc:
                self._json(500, {"error": redact_error(str(exc))
                                 or "invalid note targets"})
            return
        if parsed.path == "/v1/people":
            with self.server.config_lock:
                snapshot = dict(self.server.config)
            try:
                self._json(200, list_people(snapshot))
            except PermanentError as exc:
                self._json(400, {"error": redact_error(str(exc))})
            except Exception as exc:  # scan failure
                self._json(500, {"error": redact_error(str(exc)) or "people scan failed"})
            return
        if parsed.path.startswith("/v1/people/"):
            self._people_route("GET", parsed.path, parsed.query)
            return
        if parsed.path == "/v1/live-board/settings":
            with self.server.config_lock:
                snapshot = dict(self.server.config)
            self._json(200, {
                "live": live_board.live_enabled(snapshot),
                "screen": live_board.screen_enabled(snapshot),
                "intervalMinutes": live_board.interval_minutes(snapshot),
            })
            return
        if parsed.path == "/v1/notes/speakers":
            self._get_note_speakers(parsed.query)
            return
        if parsed.path == "/v1/notes/tags":
            self._get_note_tags(parsed.query)
            return
        if parsed.path == "/v1/tags":
            self._all_note_tags(parsed.query)
            return
        if parsed.path == "/v1/search":
            self._search(parsed.query)
            return
        if parsed.path == "/v1/library/documents":
            self._library_list(parsed.query)
            return
        library_match = re.fullmatch(r"/v1/library/documents/(.+)", parsed.path)
        if library_match:
            self._library_read(library_match.group(1))
            return
        if parsed.path == "/v1/jobs":
            limit = self._limit(parsed.query)
            if limit is None:
                return
            db = self._db()
            try:
                jobs = [public_job(row) for row in db.jobs(limit)]
            finally:
                db.close()
            self._json(200, {"jobs": jobs})
            return
        if parsed.path == "/v1/ai-drafts":
            limit = self._limit(parsed.query)
            if limit is None:
                return
            db = self._db()
            try:
                jobs = [public_summary_job(row) for row in db.summary_jobs(limit)]
            finally:
                db.close()
            self._json(200, {"jobs": jobs})
            return
        match = re.fullmatch(r"/v1/jobs/(\d+)/transcript", parsed.path)
        if match:
            self._serve_content(int(match.group(1)), summary=False)
            return
        match = re.fullmatch(r"/v1/jobs/(\d+)/srt", parsed.path)
        if match:
            self._serve_content(int(match.group(1)), summary=False, artifact="srt")
            return
        match = re.fullmatch(r"/v1/ai-drafts/(\d+)/content", parsed.path)
        if match:
            self._serve_content(int(match.group(1)), summary=True)
            return
        match = re.fullmatch(r"/v1/ai-drafts/(\d+)", parsed.path)
        if match:
            db = self._db()
            try:
                row = db.summary_job(int(match.group(1)))
            finally:
                db.close()
            if row is None:
                self._json(404, {"error": "job_not_found"})
            else:
                self._json(200, {"job": public_summary_job(row)})
            return
        match = re.fullmatch(r"/v1/jobs/(\d+)", parsed.path)
        if match:
            db = self._db()
            try:
                row = db.job(int(match.group(1)))
            finally:
                db.close()
            if row is None:
                self._json(404, {"error": "job_not_found"})
            else:
                self._json(200, {"job": public_job(row)})
            return
        self._json(404, {"error": "not_found"})

    def _live_board_post(self, path: str) -> None:
        """``POST /v1/live-board/audio?stem=&offset=`` (WAV body) and
        ``POST /v1/live-board/screen?stem=&at=`` (JPEG / PNG body).

        The body stays in memory: audio is written to a temporary file only for
        the provider call and removed straight after; images never touch disk.
        """
        audio = path.endswith("/audio")
        with self.server.config_lock:
            snapshot = dict(self.server.config)
        enabled = (live_board.live_enabled(snapshot) if audio
                   else live_board.screen_enabled(snapshot))
        if not enabled:
            # Refuse before reading: a disabled board never receives content.
            self.close_connection = True
            self._json(409, {"error": "live_board_disabled" if audio else "screen_watch_disabled"})
            return
        body = self._read_body(live_board.MAX_AUDIO_BYTES if audio else live_board.MAX_IMAGE_BYTES)
        if body is None:
            return
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)

        def first(name: str) -> str:
            values = query.get(name) or [""]
            return values[0]

        try:
            seconds = float(first("offset" if audio else "at") or "0")
        except ValueError:
            self._json(400, {"error": "invalid_offset"})
            return
        try:
            if audio:
                result = live_board.accept_audio(
                    snapshot, first("stem"), seconds, body,
                    meta={"title": first("title"), "app": first("app"), "started": first("started")})
            else:
                result = live_board.accept_screen(snapshot, first("stem"), seconds, body)
        except live_board.LiveBoardError as exc:
            self._json(exc.status, {"error": exc.code})
            return
        except Exception as exc:  # noqa: BLE001 - never echo content
            print(f"live board request failed: {type(exc).__name__}", file=sys.stderr)
            self._json(500, {"error": "live_board_failed"})
            return
        finally:
            del body
        self._json(200, result)

    def _read_body(self, max_bytes: int = MAX_REQUEST_BODY) -> bytes | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._json(400, {"error": "invalid_content_length"})
            return None
        if length < 0 or length > max_bytes:
            self._json(413, {"error": "request_too_large"})
            return None
        return self.rfile.read(length) if length else b""

    def _json_body(self, raw_body: bytes) -> dict[str, Any] | None:
        try:
            payload = json.loads(
                raw_body.decode("utf-8"),
                parse_constant=_reject_non_finite,
            )
        except (UnicodeDecodeError, json.JSONDecodeError, _NonFiniteJSONError):
            self._json(400, {"error": "invalid_json"})
            return None
        if not isinstance(payload, dict):
            self._json(400, {"error": "invalid_json"})
            return None
        return payload

    def do_POST(self) -> None:
        if not self._authorized():
            return
        # Voiceprint uploads carry embedding vectors, which are far larger than
        # the default body ceiling, so they are dispatched before the shared
        # read and manage their own (still bounded) limit.
        people_path = urllib.parse.urlparse(self.path).path
        if people_path.startswith("/v1/people/"):
            self._people_route("POST", people_path, "")
            return
        # Live-board audio windows and screen captures are binary bodies far
        # over the JSON ceiling; they carry their own bounded limits.
        if people_path in ("/v1/live-board/audio", "/v1/live-board/screen"):
            self._live_board_post(people_path)
            return
        raw_body = self._read_body()
        if raw_body is None:
            return
        path = urllib.parse.urlparse(self.path).path
        publish_match = re.fullmatch(
            r"/v1/library/documents/(.+)/publish", path
        )
        if publish_match:
            payload: dict[str, Any]
            if raw_body:
                parsed = self._json_body(raw_body)
                if parsed is None:
                    return
                payload = parsed
            else:
                payload = {}
            if set(payload) - {"target"}:
                self._json(400, {"error": "invalid_library_request"})
                return
            requested = payload.get("target")
            if requested is not None and (
                not isinstance(requested, str) or not requested.strip()
            ):
                self._json(400, {"error": "invalid_library_request"})
                return
            try:
                with self.server.config_lock:
                    snapshot = dict(self.server.config)
                result = markdown_library.publish_document(
                    snapshot,
                    urllib.parse.unquote(publish_match.group(1)),
                    requested_target=requested.strip() if requested else None,
                    base=self._library_base(),
                )
            except (
                markdown_library.LibraryError,
                vault_materializer.MaterializationError,
                OSError,
                sqlite3.Error,
            ) as exc:
                self._library_failure(exc)
                return
            self._json(200, result)
            return
        if path == "/v1/meetings":
            self._create_meeting(raw_body)
            return
        if path == "/v1/library/reindex":
            try:
                with self.server.config_lock:
                    snapshot = dict(self.server.config)
                result = markdown_library.reindex(
                    snapshot, base=self._library_base()
                )
            except (markdown_library.LibraryError, OSError, sqlite3.Error) as exc:
                self._library_failure(exc)
                return
            self._json(200, result)
            return
        match = re.fullmatch(r"/v1/meetings/([^/]+)/events", path)
        if match:
            self._append_meeting_event(match.group(1), raw_body)
            return
        match = re.fullmatch(r"/v1/meetings/([^/]+)/identities", path)
        if match:
            self._append_identity_evidence(match.group(1), raw_body)
            return
        match = re.fullmatch(r"/v1/meetings/([^/]+)/materialize", path)
        if match:
            self._materialize_meeting(match.group(1), raw_body)
            return
        if path == "/v1/consult":
            self._consult(raw_body)
            return
        if path == "/v1/ai-drafts":
            self._create_ai_draft(raw_body)
            return
        match = re.fullmatch(r"/v1/providers/([a-z_]+)/test-connection", path)
        if match:
            with self.server.config_lock:
                snapshot = dict(self.server.config)
            try:
                result = test_provider_connection(snapshot, match.group(1))
            except PermanentError:
                self._json(404, {"error": "provider_not_found"})
                return
            self._json(200, result)
            return
        if path == "/v1/providers/azure_speech/realtime-token":
            with self.server.config_lock:
                snapshot = dict(self.server.config)
            try:
                self._json(200, issue_speech_token(snapshot))
            except (PermanentError, RetryableError) as exc:
                self._json(502, {"error": "issue_token_failed",
                                 "detail": redact_error(str(exc))})
            return
        match = re.fullmatch(r"/v1/providers/([a-z_]+)/key", path)
        if match:
            self._write_provider_key(match.group(1), raw_body)
            return
        match = re.fullmatch(r"/v1/ai-drafts/(\d+)/approve", path)
        if match:
            self._approve_ai_draft(int(match.group(1)))
            return
        match = re.fullmatch(r"/v1/ai-drafts/(\d+)/retemplate", path)
        if match:
            self._retemplate_ai_draft(int(match.group(1)), raw_body)
            return
        if path == "/v1/notes/speakers":
            self._post_note_speakers(raw_body)
            return
        if path == "/v1/notes/tags":
            self._post_note_tags(raw_body)
            return
        if path == "/v1/notes/quick":
            self._post_quick_note(raw_body)
            return
        match = re.fullmatch(r"/v1/auth/device-code/(begin|poll|forget)", path)
        if match:
            self._device_code_route(match.group(1), raw_body)
            return
        if path == "/v1/auth/azure-cli/login":
            try:
                self._json(200, azure_cli_login())
            except PermanentError as exc:
                self._json(409, {"error": "azure_cli_missing", "detail": redact_error(str(exc))})
            except RetryableError as exc:
                self._json(502, {"error": "azure_cli_login_failed", "detail": redact_error(str(exc))})
            return
        if path in ("/v1/azure/subscription", "/v1/azure/discover", "/v1/gateway/discover",
                    "/v1/connection/apply"):
            self._connection_route(path, raw_body)
            return
        if path == "/v1/auth/azure-cli/verify":
            from .core import AADTokenSource

            status = azure_cli_status()
            token_ok = False
            token_detail = None
            if status.get("loggedIn"):
                try:
                    AADTokenSource({}).get(force_refresh=True)
                    token_ok = True
                except (PermanentError, RetryableError) as exc:
                    token_detail = redact_error(str(exc))
            self._json(200, {**status, "tokenReady": token_ok, "tokenDetail": token_detail})
            return
        match = re.fullmatch(r"/v1/jobs/(\d+)/ask", path)
        if match:
            self._ask_transcript(int(match.group(1)), raw_body)
            return
        summary_match = re.fullmatch(r"/v1/ai-drafts/(\d+)/retry", path)
        job_match = re.fullmatch(r"/v1/jobs/(\d+)/retry", path)
        if not summary_match and not job_match:
            self._json(404, {"error": "not_found"})
            return
        db = self._db()
        try:
            job_id = int((summary_match or job_match).group(1))
            row = db.summary_job(job_id) if summary_match else db.job(job_id)
            retry = db.retry_summary if summary_match else db.retry
            if row is None:
                status, body = 404, {"error": "job_not_found"}
            elif retry(job_id):
                status, body = 200, {"retried": True, "jobId": job_id}
            else:
                status, body = 409, {"error": "job_not_retryable", "state": row["state"]}
        finally:
            db.close()
        self._json(status, body)

    def _approve_ai_draft(self, job_id: int) -> None:
        db = self._db()
        try:
            row = db.summary_job(job_id)
        finally:
            db.close()
        if row is None:
            self._json(404, {"error": "job_not_found"})
            return
        if row["state"] != "published":
            self._json(409, {"error": "draft_not_published", "state": row["state"]})
            return
        with self.server.config_lock:
            snapshot = dict(self.server.config)
        try:
            result = approve_ai_draft(snapshot, row)
        except PermanentError as exc:
            self._json(409, {"error": "approve_failed",
                             "detail": redact_error(str(exc))})
            return
        self._json(200, result)

    def _ask_transcript(self, job_id: int, raw_body: bytes) -> None:
        """Answer one question about a published transcript.

        Stateless by design: nothing is persisted, so this stays a read-only
        lens over an asset the user already owns.
        """
        payload = self._json_body(raw_body)
        if payload is None:
            return
        question = payload.get("question")
        if not isinstance(question, str) or not question.strip():
            self._json(400, {"error": "invalid_question"})
            return
        question = question.strip()[:MAX_QUESTION_CHARS]
        resolved = self._artifact_for_job(job_id, summary=False)
        if resolved is None:
            self._json(404, {"error": "job_not_found"})
            return
        _note_relative, target = resolved
        if target is None:
            self._json(404, {"error": "content_not_available"})
            return
        if target.stat().st_size > MAX_CONTENT_BYTES:
            self._json(413, {"error": "content_too_large"})
            return
        with self.server.config_lock:
            snapshot = dict(self.server.config)
        try:
            answer = ask_transcript(
                snapshot, target.read_text(encoding="utf-8"), question
            )
        except PermanentError as exc:
            self._json(409, {"error": "ask_failed",
                             "detail": redact_error(str(exc))})
            return
        except RetryableError as exc:
            self._json(503, {"error": "ask_unavailable",
                             "detail": redact_error(str(exc))})
            return
        self._json(200, {"jobId": job_id, "question": question, "answer": answer})

    def _consult(self, raw_body: bytes) -> None:
        """Answer a question from the meeting record, with its sources.

        Unlike ``/v1/jobs/{id}/ask``, this reads the meeting *journals*, so it
        works during a recording and across meetings, and every claim comes
        back with the meeting and millisecond offset it rests on.

        An answer the model could not ground is a 200, not an error. It is a
        real result the caller has to show honestly — the caller cannot render
        the distinction it was never told about, and an error would just make
        the UI retry an ungroundable question.
        """
        payload = self._json_body(raw_body)
        if payload is None:
            return
        question = payload.get("question")
        if not isinstance(question, str) or not question.strip():
            self._json(400, {"error": "invalid_question"})
            return

        scope = payload.get("meetingIds")
        meeting_filter: list[str] | None = None
        if scope is not None:
            if not isinstance(scope, list) or not all(
                isinstance(value, str) for value in scope
            ):
                self._json(400, {"error": "invalid_meeting_ids"})
                return
            try:
                meeting_filter = [parse_uuid4(value, "meetingIds") for value in scope]
            except JournalValidationError:
                self._json(400, {"error": "invalid_meeting_ids"})
                return

        include_vault = payload.get("includeVault", True)
        if not isinstance(include_vault, bool):
            self._json(400, {"error": "invalid_include_vault"})
            return

        with self.server.config_lock:
            snapshot = dict(self.server.config)
        state_dir = Path(snapshot["state_dir"])
        try:
            result = consult(
                snapshot,
                question,
                state_dir=state_dir,
                meeting_ids_filter=meeting_filter,
                include_vault=include_vault,
            )
        except ConsultationError as exc:
            self._json(400, {"error": "consult_failed",
                             "detail": redact_error(str(exc))})
            return
        except PermanentError as exc:
            self._json(409, {"error": "consult_failed",
                             "detail": redact_error(str(exc))})
            return
        except RetryableError as exc:
            self._json(503, {"error": "consult_unavailable",
                             "detail": redact_error(str(exc))})
            return
        except OSError as exc:
            status, body, headers = _journal_error_response(exc)
            self._json(status, body, headers=headers)
            return
        self._json(200, result)

    def _retemplate_ai_draft(self, job_id: int, raw_body: bytes) -> None:
        """Re-queues an existing draft under a different template.

        This is the "apply another template" action: the transcript is already
        published, so reshaping the summary must not require a re-capture.
        """
        payload = self._json_body(raw_body)
        if payload is None:
            return
        template = payload.get("template")
        if not isinstance(template, str) or not template.strip():
            self._json(400, {"error": "invalid_template"})
            return
        template = template.strip()
        with self.server.config_lock:
            ai = dict(self.server.config).get("ai_draft", {})
        try:
            registry = template_registry(ai)
        except TemplateError as exc:
            self._json(409, {"error": "template_config_invalid",
                             "detail": redact_error(str(exc))})
            return
        if template not in registry:
            self._json(404, {"error": "template_not_found", "template": template})
            return
        db = self._db()
        try:
            row = db.summary_job(job_id)
            if row is None:
                status, body = 404, {"error": "job_not_found"}
            elif db.retemplate_summary(job_id, template):
                status, body = 200, {"requeued": True, "jobId": job_id,
                                     "template": template}
            else:
                status, body = 409, {"error": "job_not_retemplatable",
                                     "state": row["state"]}
        finally:
            db.close()
        self._json(status, body)

    def _create_ai_draft(self, raw_body: bytes) -> None:
        if not self.server.config.get("ai_draft", {}).get("enabled", False):
            self._json(409, {"error": "ai_draft_disabled"})
            return
        payload = self._json_body(raw_body)
        if payload is None:
            return
        note = payload.get("noteRelativePath")
        if not isinstance(note, str) or not note:
            self._json(400, {"error": "invalid_note"})
            return
        template = payload.get("template")
        if template is not None and (not isinstance(template, str) or not template.strip()):
            self._json(400, {"error": "invalid_template"})
            return
        with self.server.config_lock:
            snapshot = dict(self.server.config)
        connector_free = not (
            snapshot.get("note_targets") or snapshot.get("vault_root")
        )
        db = self._db()
        try:
            if connector_free:
                transcription = None
                candidates = db.conn.execute(
                    "SELECT * FROM jobs WHERE state='published' ORDER BY id DESC"
                )
                for candidate in candidates:
                    try:
                        _target, _path, canonical_relative = _canonical_note_for_job(
                            snapshot, candidate
                        )
                    except (
                        IndexError,
                        KeyError,
                        PermanentError,
                        RetryableError,
                        markdown_library.LibraryError,
                    ):
                        continue
                    if canonical_relative == note:
                        transcription = candidate
                        break
            else:
                transcription = db.published_job_for_note(note)
            if transcription is None:
                status, body = 409, {"error": "transcript_not_published"}
            else:
                try:
                    created = enqueue_ai_draft(
                        db, snapshot, transcription, template
                    )
                except (IndexError, KeyError, PermanentError):
                    status, body = 409, {"error": "ai_draft_not_available"}
                except RetryableError:
                    status, body = 503, {"error": "transcript_not_available"}
                else:
                    try:
                        transcription_id = transcription["id"]
                    except (IndexError, KeyError, TypeError):
                        status, body = 409, {"error": "ai_draft_not_available"}
                    else:
                        row = db.conn.execute(
                            "SELECT id,state,template FROM summary_jobs "
                            "WHERE transcription_job_id=?",
                            (transcription_id,),
                        ).fetchone()
                        if row is None:
                            status, body = 500, {
                                "error": "ai_draft_state_unavailable"
                            }
                        else:
                            status = 201 if created else 200
                            body = {
                                "created": created,
                                "jobId": row["id"],
                                "state": row["state"],
                                "template": row["template"],
                            }
        finally:
            db.close()
        self._json(status, body)

    # --- Connection discovery (Azure CLI / gateway), shared with the Mac ----

    def _connection_route(self, path: str, raw_body: bytes) -> None:
        payload = self._json_body(raw_body) if raw_body else {}
        if payload is None:
            return
        try:
            if path == "/v1/azure/subscription":
                self._json(200, azure_discovery.set_subscription(str(payload.get("subscriptionId") or "")))
            elif path == "/v1/azure/discover":
                sub = payload.get("subscriptionId")
                self._json(200, azure_discovery.discover_azure(str(sub) if sub else None))
            elif path == "/v1/gateway/discover":
                endpoint = str(payload.get("endpoint") or "")
                key = payload.get("key")
                if not isinstance(key, str) or not key.strip():
                    key = self._stored_gateway_key()
                models = azure_discovery.gateway_models(endpoint, key)
                self._json(200, azure_discovery.classify_gateway(endpoint, models))
            else:
                self._apply_connection(payload)
        except ValueError as exc:
            self._json(400, {"error": "invalid_connection", "detail": redact_error(str(exc))})
        except PermanentError as exc:
            self._json(409, {"error": "connection_failed", "detail": redact_error(str(exc))})
        except RetryableError as exc:
            self._json(502, {"error": "connection_failed", "detail": redact_error(str(exc))})

    def _stored_gateway_key(self) -> str:
        from .core import KeychainSecretSource

        with self.server.config_lock:
            snapshot = dict(self.server.config)
        for name in ("ai_draft", "litellm_speech", "azure_speech"):
            settings = snapshot.get(name)
            if isinstance(settings, dict) and auth_mode(settings, name) == "api_key":
                try:
                    return KeychainSecretSource(settings, name).get()
                except (PermanentError, RetryableError):
                    continue
        raise PermanentError("请先填写网关 Key")

    def _apply_connection(self, payload: dict[str, Any]) -> None:
        if self.server.config_path is None:
            self._json(409, {"error": "config_not_writable"})
            return
        if set(payload) - {"scope", "selections", "key"}:
            raise ValueError("unknown field in connection apply")
        update, keyed = azure_discovery.selection_update(
            str(payload.get("scope") or ""), payload.get("selections") or {})
        key = payload.get("key")
        with self.server.config_lock:
            normalized = apply_config_update(self.server.config_path, update)
            self.server.config.clear()
            self.server.config.update(normalized)
            snapshot = dict(self.server.config)
        written: list[str] = []
        if isinstance(key, str) and key.strip():
            for name in keyed:
                write_keychain_key(dict(snapshot.get(name) or {}), key.strip())
                written.append(name)
        self._json(200, {"updated": True, "keysWritten": written,
                         "providers": provider_status(snapshot),
                         "config": public_config(snapshot)})

    def _write_provider_key(self, name: str, raw_body: bytes) -> None:
        if name not in PROVIDER_NAMES:
            self._json(404, {"error": "provider_not_found"})
            return
        payload = self._json_body(raw_body)
        if payload is None:
            return
        secret = payload.get("secret")
        if not isinstance(secret, str) or not secret.strip():
            self._json(400, {"error": "invalid_secret"})
            return
        with self.server.config_lock:
            settings = dict(self.server.config.get(name) or {})
        try:
            write_keychain_key(settings, secret)
        except (PermanentError, RetryableError) as exc:
            self._json(409, {"error": "keychain_write_failed",
                             "detail": redact_error(str(exc))})
            return
        self._json(200, {"written": True, "key": keychain_key_status(settings)})

    # --- Speaker ↔ people mapping -------------------------------------------

    def _notes_root(self) -> Path | None:
        with self.server.config_lock:
            snapshot = dict(self.server.config)
        if snapshot.get("note_targets") or snapshot.get("vault_root"):
            try:
                return note_targets.resolve_target(
                    snapshot, None, base=self._library_base()
                ).root
            except note_targets.NoteTargetError:
                return None
        try:
            return markdown_library.settings(
                snapshot, base=self._library_base()
            ).root
        except markdown_library.LibraryError:
            return None

    def _resolve_note(self, raw_note: Any) -> Path | None:
        """Resolve a vault-relative note path with traversal defense, replying
        with the appropriate error and returning ``None`` on failure."""
        if not isinstance(raw_note, str) or not raw_note.strip():
            self._json(400, {"error": "invalid_note_path"})
            return None
        root = self._notes_root()
        if root is None:
            self._json(400, {"error": "notes_not_configured"})
            return None
        try:
            note = safe_note(root, raw_note.replace("\\", "/"))
        except PermanentError as exc:
            self._json(400, {"error": redact_error(str(exc)) or "invalid_note_path"})
            return None
        return note

    def _get_note_speakers(self, query: str) -> None:
        params = urllib.parse.parse_qs(query)
        raw_note = (params.get("note_path") or [None])[0]
        note = self._resolve_note(raw_note)
        if note is None:
            return
        if not note.is_file():
            self._json(404, {"error": "note_not_found"})
            return
        try:
            text = note.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            self._json(500, {"error": redact_error(str(exc)) or "read_failed"})
            return
        state = read_note_speakers(text)
        self._json(200, {
            "notePath": raw_note.replace("\\", "/"),
            "speakers": state["speakers"],
            "speakersConfirmed": state["speakers_confirmed"],
            "speakerIds": state["speaker_ids"],
        })

    def _post_note_speakers(self, raw_body: bytes) -> None:
        payload = self._json_body(raw_body)
        if payload is None:
            return
        raw_note = payload.get("note_path")
        note = self._resolve_note(raw_note)
        if note is None:
            return
        mapping = payload.get("mapping")
        if not isinstance(mapping, dict):
            self._json(400, {"error": "invalid_mapping"})
            return
        clean: dict[str, str] = {}
        for key, value in mapping.items():
            if not isinstance(key, str) or not key.strip():
                self._json(400, {"error": "invalid_mapping"})
                return
            if value is None:
                clean[key.strip()] = ""
            elif isinstance(value, str):
                if len(value) > 200:
                    self._json(400, {"error": "invalid_mapping"})
                    return
                clean[key.strip()] = value.strip()
            else:
                self._json(400, {"error": "invalid_mapping"})
                return
        if not note.is_file():
            self._json(404, {"error": "note_not_found"})
            return
        try:
            text = note.read_text(encoding="utf-8")
            new_text, replacements = set_note_speakers(
                text, clean, confirmed=True, replace_map=clean)
            root = self._notes_root()
            if root is None:
                raise PermanentError("notes are not configured")
            atomic_text(new_text, note, root)
        except PermanentError as exc:
            self._json(409, {"error": redact_error(str(exc)) or "write_failed"})
            return
        except (OSError, UnicodeDecodeError) as exc:
            self._json(500, {"error": redact_error(str(exc)) or "write_failed"})
            return
        self._json(200, {"replacements": replacements, "speakers": clean,
                         "speakersConfirmed": True})

    def _get_note_tags(self, query: str) -> None:
        params = urllib.parse.parse_qs(query)
        raw_note = (params.get("note_path") or [None])[0]
        note = self._resolve_note(raw_note)
        if note is None:
            return
        if not note.is_file():
            self._json(404, {"error": "note_not_found"})
            return
        try:
            text = note.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            self._json(500, {"error": redact_error(str(exc)) or "read_failed"})
            return
        self._json(200, {"notePath": raw_note.replace("\\", "/"),
                         "tags": read_note_tags(text)})

    def _post_note_tags(self, raw_body: bytes) -> None:
        payload = self._json_body(raw_body)
        if payload is None:
            return
        note = self._resolve_note(payload.get("note_path"))
        if note is None:
            return
        raw_tags = payload.get("tags")
        if not isinstance(raw_tags, list) or len(raw_tags) > MAX_NOTE_TAGS:
            self._json(400, {"error": "invalid_tags"})
            return
        clean: list[str] = []
        for value in raw_tags:
            if not isinstance(value, str):
                self._json(400, {"error": "invalid_tags"})
                return
            tag = normalized_tag(value)
            if tag and tag not in clean:
                clean.append(tag)
        if not note.is_file():
            self._json(404, {"error": "note_not_found"})
            return
        try:
            root = self._notes_root()
            if root is None:
                raise PermanentError("notes are not configured")
            atomic_text(set_note_tags(note.read_text(encoding="utf-8"), clean),
                        note, root)
        except PermanentError as exc:
            self._json(409, {"error": redact_error(str(exc)) or "write_failed"})
            return
        except (OSError, UnicodeDecodeError) as exc:
            self._json(500, {"error": redact_error(str(exc)) or "write_failed"})
            return
        self._json(200, {"tags": clean})

    @staticmethod
    def _inbox_note_path(config: dict[str, Any], target: note_targets.NoteTarget,
                         day: str) -> str:
        """The day page an inbox capture lands on.

        Built from ``fallback_note_dir`` -- the folder the user already named
        for recordings that came from no note -- rather than a new hardcoded
        one. Hardcoding `10 Inbox` here would put notes somewhere the user
        never chose, and would ignore a vault whose target is not Obsidian.

        The day, not the note id, so a day's captures accumulate on one page
        instead of scattering into a file per thought.
        """
        folder = str(config.get("fallback_note_dir", "10 Inbox")).strip("/")
        name = note_targets.render_name(target, {"date": day, "title": "速记"})
        return f"{folder}/{name}" if folder else name

    def _post_quick_note(self, raw_body: bytes) -> None:
        """Land one captured thought, with or without a meeting behind it.

        The shape is pinned by ``docs/WORKSTREAM_CONTRACT.md`` because the
        macOS client is built against it in parallel; it is not ours to widen
        unilaterally.

        Everything reaches the note through the materializer. A capture path
        that appended directly would be a second writer on a file the merge
        already owns -- the exact defect the summary section was built to
        remove -- and it would arrive by the same reasoning ("this one write is
        too small to be worth the machinery").
        """
        payload = self._json_body(raw_body)
        if payload is None:
            return
        try:
            request = quick_note_ingest.validate_request(payload)
        except quick_note_ingest.QuickNoteError as exc:
            self._json(400, {"error": exc.code})
            return

        with self.server.config_lock:
            snapshot = dict(self.server.config)
        state_dir = snapshot.get("state_dir", "")
        base = (
            self.server.config_path.parent
            if self.server.config_path is not None
            else None
        )
        meeting_id = request.get("meeting_id")
        inbox = meeting_id is None
        if inbox:
            day = quick_note_ingest.capture_day(request["captured_at"])
            journal, resolved_id = quick_note_ingest.open_or_create_inbox(
                state_dir, day)
        else:
            journal = quick_note_ingest.open_journal(state_dir, str(meeting_id))
            if journal is None:
                # A meeting id the client made up must not mint a meeting
                # folder: the note would land on a timeline no recording ever
                # backed, and nothing downstream could tell it from a real one.
                self._json(404, {"error": "meeting_not_found"})
                return
            resolved_id = str(meeting_id)

        attachment = request.get("attachment")
        if isinstance(attachment, Mapping):
            sources: list[Path] = []
            if snapshot.get("note_targets") or snapshot.get("vault_root"):
                try:
                    screenshot_target = note_targets.resolve_target(
                        snapshot, None, base=base
                    )
                    sources.append(
                        screenshot_target.root
                        / screenshot_target.attachments_dir
                        / str(attachment["name"])
                    )
                except note_targets.NoteTargetError:
                    pass
            try:
                markdown_library.publish_screenshot_asset(
                    snapshot, attachment, sources=sources, base=base
                )
            except (markdown_library.LibraryAssetError, OSError) as exc:
                self._json(409, {
                    "error": "screenshot_asset_unavailable",
                    "detail": _journal_detail(
                        exc, "the screenshot did not match its metadata"
                    ),
                })
                return

        try:
            appended = quick_note_ingest.append_capture(
                journal, quick_note_ingest.build_event(
                    request, meeting_id=resolved_id, inbox=inbox),
                inbox=inbox,
            )
        except JournalConflictError:
            # The same note_id carrying different text. Reusing a key for new
            # content is a client bug, and answering "duplicate" would tell it
            # the new text was stored when it was not.
            self._json(409, {"error": "note_id_reused"})
            return
        except JournalError as exc:
            status, body, headers = _journal_error_response(exc)
            self._json(status, body, headers=headers)
            return

        try:
            canonical = markdown_library.materialize_journal(
                snapshot,
                journal,
                cutoff_seq=int(appended["event"]["seq"]),
                kind="inbox" if inbox else "meeting",
                base=base,
            )
        except vault_materializer.MaterializationError as exc:
            status, body, headers = _materialization_error_response(exc)
            self._json(status, body, headers=headers)
            return
        except JournalError as exc:
            status, body, headers = _journal_error_response(exc)
            self._json(status, body, headers=headers)
            return
        except (markdown_library.LibraryError, OSError) as exc:
            self._json(500, {
                "error": "canonical_write_failed",
                "detail": _journal_detail(exc, "the canonical document could not be written"),
            })
            return

        relative = PurePosixPath(canonical["note_path"])
        connector: dict[str, Any] = {"status": "not_configured"}
        if snapshot.get("note_targets") or snapshot.get("vault_root"):
            try:
                target = note_targets.resolve_target(snapshot, None, base=base)
                note_path = self._inbox_note_path(snapshot, target, day) if inbox else None
                result = vault_materializer.materialize(
                    journal,
                    cutoff_seq=int(appended["event"]["seq"]),
                    target=target,
                    note_path=note_path,
                    people_dir=people_store.default_people_dir(snapshot),
                    topics_dir=people_store.default_topics_dir(snapshot),
                    kind="inbox" if inbox else "meeting",
                )
                markdown_library.mirror_screenshot_assets(
                    snapshot, journal, target, base=base
                )
                written = Path(result["note_path"])
                relative = written.relative_to(Path(target.root))
                connector = {"status": result["status"], "target": target.id}
            except (
                note_targets.NoteTargetError,
                markdown_library.LibraryAssetError,
                vault_materializer.MaterializationError,
                JournalError,
                OSError,
                ValueError,
            ) as exc:
                connector = {
                    "status": "error",
                    "error": "connector_materialization_failed",
                    "detail": _journal_detail(exc, "the connector could not be written"),
                }
        response = {
            "version": 1,
            "note_id": request["note_id"],
            "state": "accepted",
            "target": relative.as_posix(),
            "duplicate": appended["status"] != "appended",
        }
        if connector["status"] != "written" and connector["status"] != "unchanged":
            response["canonical"] = {
                "status": canonical["status"],
                "path": canonical["note_path"],
                "sha256": canonical["digest"],
            }
            response["connector"] = connector
        self._json(200, response)

    def _device_code_route(self, action: str, raw_body: bytes) -> None:
        """Device-code sign-in: the half that needs a human.

        Deliberately three calls rather than one blocking call. Minting the
        first token requires someone to open a browser and type a code, and a
        request that waited for that would hold a worker thread for up to
        fifteen minutes with no way for the user to cancel. The caller owns the
        polling interval, which is also what makes the flow testable without
        real sleeps.
        """
        from .aad_device_code import DeviceCodeError, DeviceCodeTokenSource

        payload = self._json_body(raw_body)
        if payload is None:
            return
        provider = payload.get("provider")
        if provider is not None and provider not in PROVIDER_NAMES:
            self._json(400, {"error": "unknown_provider"})
            return
        with self.server.config_lock:
            snapshot = dict(self.server.config)
        name = str(provider or "azure_speech")
        settings = dict(snapshot.get(name) or {})
        source = DeviceCodeTokenSource(settings, name)

        try:
            if action == "begin":
                started = source.begin_sign_in()
                # The device code itself is the bearer of the pending sign-in
                # and is echoed back only so the caller can poll with it; the
                # user_code and URI are what a human is shown.
                self._json(200, {
                    "provider": name,
                    "scope": source.scope,
                    "device_code": started["device_code"],
                    "user_code": started["user_code"],
                    "verification_uri": started["verification_uri"],
                    "expires_in": started["expires_in"],
                    "interval": started["interval"],
                })
                return
            if action == "poll":
                device_code = payload.get("device_code")
                if not isinstance(device_code, str) or not device_code:
                    self._json(400, {"error": "invalid_device_code"})
                    return
                self._json(200, {"provider": name,
                                 **source.poll_sign_in(device_code)})
                return
            self._json(200, {"provider": name, "forgotten": source.forget()})
        except DeviceCodeError as exc:
            self._json(400, {"error": exc.code,
                             "detail": redact_error(str(exc)),
                             "zhHint": exc.zh_hint})

    # --- Person profiles: voiceprint sidecars + meeting footprint ------------

    def _people_route(self, method: str, path: str, query: str) -> None:
        """Dispatch every ``/v1/people/...`` sub-route.

        Kept as one entry point so the three HTTP verb handlers each need a
        single guard, and so the traversal defence for the person name lives in
        exactly one place.

        This is a contract guard, not a consent-verification system: a POST
        must carry an explicit ``consent_asserted`` flag (see
        ``_post_voiceprint``), but that flag is only an authenticated
        caller's self-reported claim, not proof the person actually
        consented. Any bearer-token holder can set it. There is no
        server-side consent ledger or ``person_id`` yet — real
        server-verified consent, independent of what the caller asserts, is
        a separate future slice; today the assertion only rejects requests
        that are missing the flag outright (an old client built before this
        contract existed, a replayed request, or an integration that forgot
        to check), which is a much weaker guarantee.

        A bare ``GET .../voiceprint`` never silently answers with a
        different schema than its historical one: it either serves the full
        legacy payload (only to the ``?include=vectors`` loopback carve-out,
        see ``_wants_full_voiceprint`` / ``_is_loopback_peer``) or rejects
        with an explicit, versioned "moved" error pointing at
        ``GET .../voiceprint/metadata`` — it does not return 200 with a
        vector-free summary at the same path a caller may have been decoding
        as the full shape. That keeps an old, un-migrated caller's failure
        loud (an explicit rejection it can branch on) instead of a silent
        `KeyError`/decode failure from a payload that quietly changed shape
        under the same 200.
        """
        if path == "/v1/people/voiceprints":
            if method == "GET":
                self._list_voiceprints()
            elif method == "DELETE":
                self._purge_voiceprints()
            else:
                self._json(405, {"error": "method_not_allowed"})
            return
        match = re.fullmatch(
            r"/v1/people/([^/]+)/(voiceprint/metadata|voiceprint|footprint)", path)
        if not match:
            self._json(404, {"error": "not_found"})
            return
        try:
            name = people_store.validate_person_name(
                urllib.parse.unquote(match.group(1)))
        except PermanentError as exc:
            self._json(400, {"error": redact_error(str(exc)) or "invalid person name"})
            return
        resource = match.group(2)
        if resource == "footprint":
            if method != "GET":
                self._json(405, {"error": "method_not_allowed"})
                return
            self._get_footprint(name, query)
            return
        if resource == "voiceprint/metadata":
            if method != "GET":
                self._json(405, {"error": "method_not_allowed"})
                return
            self._get_voiceprint_metadata(name)
            return
        if method == "GET":
            self._get_voiceprint(name, query)
        elif method == "POST":
            self._post_voiceprint(name)
        elif method == "DELETE":
            self._delete_voiceprint(name)
        else:
            self._json(405, {"error": "method_not_allowed"})

    def _vault_and_config(self) -> tuple[Path, dict[str, Any]] | None:
        with self.server.config_lock:
            snapshot = dict(self.server.config)
        try:
            target = people_store.people_target(snapshot)
        except PermanentError:
            self._json(400, {"error": "vault_root_not_configured"})
            return None
        return target.root, snapshot

    def _load_voiceprint(self, name: str) -> tuple[dict[str, Any], Path, Path] | None:
        """Resolve and read one person's sidecar, or ``None`` after already
        sending the 400 (invalid name / unconfigured vault) or 404
        (no sidecar yet) response. Shared by the full-payload and
        metadata-only routes so the resolution/redaction rules never drift
        between the two.
        """
        resolved = self._vault_and_config()
        if resolved is None:
            return None
        root, config = resolved
        try:
            note = people_store.person_note_path(root, name, config)
            sidecar = people_store.sidecar_path(note, name, existing_only=True)
        except PermanentError as exc:
            self._json(400, {"error": redact_error(str(exc)) or "invalid person name"})
            return None
        payload = people_store.read_sidecar(sidecar) if sidecar else None
        if payload is None:
            self._json(404, {"error": "voiceprint_not_found"})
            return None
        return payload, root, note

    def _get_voiceprint(self, name: str, query: str = "") -> None:
        """Legacy full-payload route.

        This path's historical contract was "200 with the full sidecar,
        centroid/embeddings included". It must keep meaning exactly that —
        or refuse outright — never silently answer 200 with a different
        (vector-free) schema: an un-migrated caller decoding the old shape
        would hit a confusing `KeyError`/type error deep in its own code
        instead of a clear, actionable rejection here.

        So this route only ever does one of two things:
        * the ``?include=vectors`` loopback carve-out (see
          ``_wants_full_voiceprint``) is satisfied → serve the full legacy
          payload, unchanged from before this slice;
        * otherwise → an explicit ``426`` "moved" error naming
          ``GET .../voiceprint/metadata`` as the replacement, never a 200.

        Every other caller — including one that used to rely on this path
        for a summary — must switch to ``/voiceprint/metadata``, which is
        the only route allowed to answer 200 with the vector-free shape.
        """
        if not self._wants_full_voiceprint(query):
            self._voiceprint_migrated(name)
            return
        loaded = self._load_voiceprint(name)
        if loaded is None:
            return
        payload, root, note = loaded
        body = dict(payload)
        body["notePath"] = self._vault_relative(root, note)
        self._json(200, body)

    def _voiceprint_migrated(self, name: str) -> None:
        """426 sent by the bare route whenever it would otherwise have to
        answer with anything other than the untouched legacy full payload.

        Carries an ``error`` code a caller can branch on and a
        ``metadataRoute`` pointing at the one route that is allowed to
        return the vector-free summary, so a caller that only ever wanted
        metadata has a documented, machine-readable way to fix itself
        instead of guessing.
        """
        self._json(426, {
            "error": "voiceprint_endpoint_migrated",
            "message": (
                "GET .../voiceprint now only serves the legacy full payload "
                "to the same-machine loopback ?include=vectors caller; "
                "everyone else must use metadataRoute for the vector-free "
                "summary."
            ),
            "metadataRoute": f"/v1/people/{urllib.parse.quote(name, safe='')}/voiceprint/metadata",
        })

    def _get_voiceprint_metadata(self, name: str) -> None:
        """Versioned route that always answers with the vector-free summary.

        Unlike the bare legacy route, this one never gates on loopback or
        ``include`` — every caller, local or not, gets the same 200 summary
        (or 404 when the person has no sidecar yet). This is the only route
        any caller should rely on for metadata going forward.

        It also carries the note's durable ``personId`` when one is present, so
        a caller inspecting a single person can send identity evidence naming a
        real person without a second round trip. This reads only the one note
        already resolved above — never a fresh vault scan — and never a vector.
        """
        loaded = self._load_voiceprint(name)
        if loaded is None:
            return
        payload, root, note = loaded
        body = people_store.voiceprint_summary(payload)
        body["notePath"] = self._vault_relative(root, note)
        try:
            person_id = person_identity.read_person_id(
                note.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            person_id = ""
        if person_id:
            body["personId"] = person_id
        self._json(200, body)

    def _wants_full_voiceprint(self, query: str) -> bool:
        """Whether this GET may see the raw ``centroid``/``embeddings``.

        The default response is always the vector-free summary — every
        consumer of this bearer-token-gated API gets that, including the
        bundled web panel and anyone else who has merely captured the token.

        The one exception is this machine's own cross-device sync
        (``VoiceprintVaultClient.fetch`` on the macOS side), which today
        still needs the raw vectors to merge voiceprints across a single
        user's own devices. It opts in with ``?include=vectors``, gated on
        the request having actually arrived over the loopback socket. This
        is *not* a hardened security boundary — it is a same-user, local
        trusted-boundary carve-out: a same-machine loopback caller is
        presumed to already have full local access (e.g. the Vault files
        themselves), so this shortcut does not hand out anything a local
        process couldn't already read another way. It is deliberately not
        the same test as ``_host_allowed`` (which also accepts a matching
        ``Host`` header, something a remote client fully controls): opting
        the server into a non-loopback bind must never let a peer elsewhere
        on the network read a raw vector off this machine. This carve-out is
        intended to be removed once local voiceprint sync moves to a local
        encrypted store instead of round-tripping vectors through this API.
        """
        params = urllib.parse.parse_qs(query)
        requested = (params.get("include") or [""])[0].split(",")
        return "vectors" in requested and self._is_loopback_peer()

    def _is_loopback_peer(self) -> bool:
        try:
            peer = self.client_address[0]
        except (AttributeError, IndexError, TypeError):
            return False
        return peer in {"127.0.0.1", "::1"}

    def _post_voiceprint(self, name: str) -> None:
        raw_body = self._read_body(people_store.MAX_VOICEPRINT_BODY)
        if raw_body is None:
            return
        payload = self._json_body(raw_body)
        if payload is None:
            return
        # Actual consent is decided on the macOS side (the vault has no
        # notion of the user's onboarding state, and there is no server-side
        # consent ledger yet — that, plus a real person_id, is a future
        # slice). This flag is only an *authenticated caller's assertion*
        # that consent was obtained upstream; it is not independently
        # verified and is not itself proof of consent. What it does buy is a
        # contract guard: any caller that omits it outright — an old client
        # built before this contract existed, a script replaying a captured
        # request, or a future integration that forgot to check — gets a
        # clear, explicit rejection instead of a silent write.
        if payload.get("consent_asserted") is not True:
            self._json(403, {
                "error": "consent_not_asserted",
                "detail": ("voiceprint writes require the caller to "
                           "explicitly assert consent_asserted=true; this "
                           "is a contract guard against callers that never "
                           "checked, not independent server-side consent "
                           "verification"),
            })
            return
        resolved = self._vault_and_config()
        if resolved is None:
            return
        root, config = resolved
        try:
            record = people_store.normalize_voiceprint(payload, name)
            note = people_store.person_note_path(root, name, config)
            created = people_store.ensure_person_note(note, name, root)
            sidecar = people_store.sidecar_path(note, name)
            people_store.write_sidecar(sidecar, record, root)
            reference = people_store.sidecar_reference(note, sidecar)
            target = people_store.people_target(config)
            rows = ([] if payload.get("footprint") is False
                    else people_store.build_footprint(root, name, target=target))
            text = note.read_text(encoding="utf-8")
            updated = people_store.apply_person_note_update(
                text,
                voiceprint_ref=reference,
                confirmed_count=record["use_count"],
                last_meeting=rows[0]["meeting"] if rows else None,
                footprint=None if payload.get("footprint") is False
                else people_store.render_footprint(rows, target),
                target=target,
            )
            if updated != text:
                atomic_text(updated, note, root)
        except PermanentError as exc:
            self._json(400, {"error": redact_error(str(exc)) or "invalid_voiceprint"})
            return
        except (OSError, UnicodeDecodeError) as exc:
            self._json(500, {"error": redact_error(str(exc)) or "write_failed"})
            return
        # The note just gained (or refreshed) its person_id; drop the cached
        # index so GET /v1/people reflects it without waiting out the TTL.
        invalidate_people_cache()
        self._json(200, {
            "written": True,
            "createdNote": created,
            "notePath": self._vault_relative(root, note),
            "voiceprint": reference,
            "voiceprintPath": self._vault_relative(root, sidecar),
            "summary": people_store.voiceprint_summary(record),
            "meetings": len(rows),
        })

    def _delete_voiceprint(self, name: str) -> None:
        resolved = self._vault_and_config()
        if resolved is None:
            return
        root, config = resolved
        try:
            note = people_store.person_note_path(root, name, config)
            sidecar = people_store.sidecar_path(note, name, existing_only=True)
            deleted = self._erase_voiceprint(note, sidecar, root)
        except PermanentError as exc:
            self._json(400, {"error": redact_error(str(exc)) or "invalid person name"})
            return
        except OSError as exc:
            self._json(500, {"error": redact_error(str(exc)) or "delete_failed"})
            return
        if not deleted:
            self._json(404, {"error": "voiceprint_not_found"})
            return
        invalidate_people_cache()
        self._json(200, {"deleted": True, "notePath": self._vault_relative(root, note)})

    @staticmethod
    def _erase_voiceprint(note: Path, sidecar: Path | None, root: Path) -> bool:
        """Remove one sidecar and the note keys that reference it. Returns False
        when there was nothing stored for that person."""
        if sidecar is None or not sidecar.is_file():
            return False
        sidecar.unlink()
        try:
            next(sidecar.parent.iterdir())
        except StopIteration:
            sidecar.parent.rmdir()
        except OSError:
            pass
        if note.is_file():
            try:
                text = note.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                return True
            cleared = people_store.clear_person_note_voiceprint(text)
            if cleared != text:
                atomic_text(cleared, note, root)
        return True

    def _list_voiceprints(self) -> None:
        resolved = self._vault_and_config()
        if resolved is None:
            return
        root, config = resolved
        entries = []
        for person in build_people_index(
                root, extra_dirs=people_store.configured_people_extra_dirs(config)):
            note = (root / person["note_path"]).resolve()
            try:
                sidecar = people_store.sidecar_path(note, person["name"], existing_only=True)
            except PermanentError:
                continue
            payload = people_store.read_sidecar(sidecar) if sidecar else None
            if payload is None:
                continue
            summary = people_store.voiceprint_summary(payload)
            summary["notePath"] = person["note_path"]
            entries.append(summary)
        self._json(200, {"voiceprints": entries, "peopleDir": people_store.default_people_dir(config)})

    def _purge_voiceprints(self) -> None:
        """Privacy control: erase every voiceprint the vault holds. Person notes
        keep all of their hand-written content."""
        resolved = self._vault_and_config()
        if resolved is None:
            return
        root, config = resolved
        deleted = 0
        # A purge that cannot see the configured people directory would report
        # success while leaving biometric data on disk, so it scans exactly the
        # directories the index does.
        for person in build_people_index(
                root, extra_dirs=people_store.configured_people_extra_dirs(config)):
            note = (root / person["note_path"]).resolve()
            try:
                sidecar = people_store.sidecar_path(note, person["name"], existing_only=True)
                if self._erase_voiceprint(note, sidecar, root):
                    deleted += 1
            except (PermanentError, OSError):
                continue
        self._json(200, {"deleted": deleted})

    def _get_footprint(self, name: str, query: str) -> None:
        resolved = self._vault_and_config()
        if resolved is None:
            return
        root, config = resolved
        params = urllib.parse.parse_qs(query)
        try:
            limit = int((params.get("limit") or [people_store.DEFAULT_FOOTPRINT_LIMIT])[0])
        except (TypeError, ValueError):
            self._json(400, {"error": "invalid_limit"})
            return
        if limit < 1 or limit > 500:
            self._json(400, {"error": "invalid_limit"})
            return
        try:
            note = people_store.person_note_path(root, name, config)
            rows = people_store.build_footprint(
                root, name, limit, target=people_store.people_target(config))
        except PermanentError as exc:
            self._json(400, {"error": redact_error(str(exc)) or "invalid person name"})
            return
        except OSError as exc:
            self._json(500, {"error": redact_error(str(exc)) or "scan_failed"})
            return
        self._json(200, {
            "name": name,
            "notePath": self._vault_relative(root, note),
            "noteExists": note.is_file(),
            "meetings": rows,
        })

    @staticmethod
    def _vault_relative(root: Path, path: Path) -> str:
        try:
            return path.resolve().relative_to(root.resolve()).as_posix()
        except (OSError, ValueError):
            return path.name

    def do_PUT(self) -> None:
        if not self._authorized():
            return
        path = urllib.parse.urlparse(self.path).path
        library_match = re.fullmatch(r"/v1/library/documents/(.+)", path)
        raw_body = self._read_body(
            MAX_LIBRARY_DOCUMENT_BODY if library_match else MAX_CONFIG_BODY
        )
        if raw_body is None:
            return
        if library_match:
            payload = self._json_body(raw_body)
            if payload is None:
                return
            if set(payload) != {"text", "expected_sha256"}:
                self._json(400, {"error": "invalid_library_request"})
                return
            try:
                with self.server.config_lock:
                    snapshot = dict(self.server.config)
                result = markdown_library.write_document(
                    snapshot,
                    urllib.parse.unquote(library_match.group(1)),
                    payload["text"],
                    payload["expected_sha256"],
                    base=self._library_base(),
                )
            except (markdown_library.LibraryError, OSError, sqlite3.Error) as exc:
                self._library_failure(exc)
                return
            self._json(200, result)
            return
        if path != "/v1/config":
            self._json(405, {"error": "method_not_allowed"})
            return
        if self.server.config_path is None:
            self._json(409, {"error": "config_not_writable"})
            return
        payload = self._json_body(raw_body)
        if payload is None:
            return
        with self.server.config_lock:
            try:
                normalized = apply_config_update(self.server.config_path, payload)
            except (ValueError, OSError, json.JSONDecodeError) as exc:
                self._json(400, {"error": "invalid_config",
                                 "detail": redact_error(str(exc))})
                return
            # Hot reload: the daemon loop shares this dict, so mutate in place.
            self.server.config.clear()
            self.server.config.update(normalized)
            restart_required = "control_api" in payload
            snapshot = public_config(self.server.config)
        self._json(200, {"updated": True, "restartRequired": restart_required,
                         "config": snapshot})

    def do_DELETE(self) -> None:
        if not self._authorized():
            return
        path = urllib.parse.urlparse(self.path).path
        if path.startswith("/v1/people/"):
            self._people_route("DELETE", path, "")
            return
        summary_match = re.fullmatch(r"/v1/ai-drafts/(\d+)", path)
        job_match = re.fullmatch(r"/v1/jobs/(\d+)", path)
        key_match = re.fullmatch(r"/v1/providers/([a-z_]+)/key", path)
        if key_match:
            name = key_match.group(1)
            if name not in PROVIDER_NAMES:
                self._json(404, {"error": "provider_not_found"})
                return
            with self.server.config_lock:
                settings = dict(self.server.config.get(name) or {})
            deleted = delete_keychain_key(settings)
            self._json(200 if deleted else 404,
                       {"deleted": deleted} if deleted else {"error": "key_not_found"})
            return
        if not summary_match and not job_match:
            self._json(404, {"error": "not_found"})
            return
        job_id = int((summary_match or job_match).group(1))
        db = self._db()
        try:
            if summary_match:
                row = db.summary_job(job_id)
                deleted = db.delete_summary(job_id) if row else False
            else:
                row = db.job(job_id)
                deleted = db.delete_job(job_id) if row else False
        finally:
            db.close()
        if row is None:
            self._json(404, {"error": "job_not_found"})
        elif deleted:
            self._json(200, {"deleted": True, "jobId": job_id})
        else:
            self._json(409, {"error": "job_not_deletable", "state": row["state"]})

    def do_PATCH(self) -> None:
        self._method_not_allowed()

    def _method_not_allowed(self) -> None:
        if self._authorized():
            self._json(405, {"error": "method_not_allowed"})


def control_settings(config: dict[str, Any]) -> tuple[str, int, Path, Path | None]:
    settings = config.get("control_api", {})
    host = str(settings.get("host", DEFAULT_HOST))
    port = int(settings.get("port", DEFAULT_PORT))
    state_dir = Path(config["state_dir"])
    raw_token = Path(settings.get("token_file", "control-api.token"))
    token_path = raw_token if raw_token.is_absolute() else state_dir / raw_token
    raw_endpoint = settings.get("endpoint_file")
    endpoint_path = None
    if raw_endpoint:
        candidate = Path(str(raw_endpoint))
        endpoint_path = candidate if candidate.is_absolute() else state_dir / candidate
    return host, port, token_path, endpoint_path


def start_control_server(
    config: dict[str, Any], db_path: Path, config_path: Path | None = None,
) -> tuple[QueueControlHTTPServer, threading.Thread]:
    host, port, token_path, endpoint_path = control_settings(config)
    token = load_or_create_token(token_path)
    resolved = config_path.resolve() if config_path is not None else None
    server = QueueControlHTTPServer(port, db_path, token, config,
                                    host=host, config_path=resolved,
                                    endpoint_path=endpoint_path)
    try:
        server.publish_endpoint()
    except Exception:
        server.server_close()
        raise
    thread = threading.Thread(target=server.serve_forever, name="queue-control-api", daemon=True)
    thread.start()
    return server, thread
