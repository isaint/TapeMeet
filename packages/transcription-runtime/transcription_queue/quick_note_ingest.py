"""Quick notes, with or without a meeting behind them.

A thought captured between meetings previously had nowhere to go: the outbox
required a non-optional meeting id, so the only way to keep an idea was to
start a recording you did not want. This module gives that capture a home
without opening a second writer on the vault -- the note becomes a journal
event and reaches the note through ``vault_materializer`` like everything
else, because the alternative is exactly the defect G1 existed to remove.

An inbox is not a meeting, but it is a timeline, and the journal is the only
durable, idempotent, mergeable timeline this runtime has. So a day's inbox is
stored as a journal whose id is derived from the date. That is deliberate
reuse rather than a metaphor stretched too far: the properties the inbox needs
-- append-once idempotency keyed by the client's id, ordering, a base to merge
against -- are precisely the properties the journal provides.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from .meeting_journal import (
    JournalConflictError,
    JournalError,
    MeetingJournal,
)
from .timed_transcript import stable_uuid4

QUICK_NOTE_EVENT_TYPE = "quick_note_capture"
CONTEXT_EVENT_TYPE = "meeting_context"

SOURCES = ("hotkey", "menu", "dictation", "ocr", "import")

# The client's own id doubles as the idempotency key, so it must be the shape
# the journal admits. Anything else is rejected at the door rather than
# coerced: coercing two different client ids onto one key would silently drop
# a note, which is the one outcome a capture inbox may never produce.
_UUID4_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)

MAX_TEXT_BYTES = 8192
MAX_TAGS = 32

#: 24 hours. A capture cannot be positioned further into a recording than the
#: longest recording this runtime will accept, and a larger value is a unit
#: confusion that would sort the note past everything real.
MAX_MEDIA_OFFSET_MS = 24 * 60 * 60 * 1000
MAX_TAG_LEN = 64
MAX_ATTACHMENT_BYTES = 8 * 1024 * 1024
MAX_ATTACHMENT_DIMENSION = 16384
_ATTACHMENT_NAME_RE = re.compile(
    r"^aimeetings-screenshot-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-"
    r"[89ab][0-9a-f]{3}-[0-9a-f]{12}\.png$",
)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class QuickNoteError(ValueError):
    """A request that cannot become a note. Carries the wire error code."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def inbox_meeting_id(day: str) -> str:
    """The stable journal id for one day's inbox.

    Derived from the date rather than random so that a retry, a restart, or a
    second capture on the same day all reach the same timeline. ``stable_uuid4``
    because journal ids are UUIDv4-shaped by contract and an inbox may not be
    the one place that shape is bent.
    """
    digest = hashlib.sha256(f"aimeetings:inbox:{day}".encode("utf-8")).digest()
    return stable_uuid4(digest)


def capture_day(captured_at: str) -> str:
    """Which day's inbox this capture belongs to, in the capturing zone.

    The client's zone, not UTC and not this process's. The client is the machine
    the user was sitting at, so its offset is the one where the thought
    happened; a note taken at 23:30 filed under tomorrow's page is the kind of
    small wrongness that makes a capture tool untrustworthy.

    The offset therefore has to be *in* ``captured_at``: the day is read in the
    zone the timestamp declares, so a client that normalises to GMT before
    sending has already destroyed the answer. `2026-09-01T23:30:00Z` and
    `2026-09-02T07:30:00+08:00` are the same instant and deliberately do **not**
    file to the same page -- only the second one says where the user was.

    `_parse_time` refuses a timestamp with no offset at all rather than assuming
    one, which is why there is no third case here.
    """
    return _parse_time(captured_at).strftime("%Y-%m-%d")


def _parse_time(value: str) -> dt.datetime:
    try:
        stamp = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise QuickNoteError("invalid_captured_at") from exc
    if stamp.tzinfo is None:
        raise QuickNoteError("invalid_captured_at")
    return stamp


def validate_request(payload: Any) -> dict[str, Any]:
    """Reject at the door, in the shape ``docs/WORKSTREAM_CONTRACT.md`` pins.

    Validation lives here rather than in the HTTP handler because the same
    checks have to hold for anything else that ever produces one of these
    events; a validator only the web layer runs is a validator the next caller
    forgets.
    """
    if not isinstance(payload, Mapping):
        raise QuickNoteError("invalid_body")
    if payload.get("version") != 1:
        raise QuickNoteError("unsupported_version")

    note_id = payload.get("note_id")
    if not isinstance(note_id, str) or not _UUID4_RE.fullmatch(note_id):
        raise QuickNoteError("invalid_note_id")

    text = payload.get("text")
    if not isinstance(text, str) or not text.strip():
        raise QuickNoteError("invalid_text")
    if len(text.encode("utf-8")) > MAX_TEXT_BYTES:
        raise QuickNoteError("text_too_long")

    captured_at = payload.get("captured_at")
    if not isinstance(captured_at, str):
        raise QuickNoteError("invalid_captured_at")
    stamp = _parse_time(captured_at)

    source = payload.get("source")
    if source not in SOURCES:
        raise QuickNoteError("invalid_source")

    meeting_id = payload.get("meeting_id")
    if meeting_id is not None:
        if not isinstance(meeting_id, str) or not _UUID4_RE.fullmatch(meeting_id):
            raise QuickNoteError("invalid_meeting_id")

    raw_tags = payload.get("tags")
    tags: list[str] = []
    if raw_tags is not None:
        if not isinstance(raw_tags, list) or len(raw_tags) > MAX_TAGS:
            raise QuickNoteError("invalid_tags")
        for value in raw_tags:
            if not isinstance(value, str) or not value.strip():
                raise QuickNoteError("invalid_tags")
            if len(value) > MAX_TAG_LEN:
                raise QuickNoteError("invalid_tags")
            tag = value.strip()
            if tag not in tags:
                tags.append(tag)

    # Where in the recording this note was taken. Absent is a real state --
    # a note captured before recording started has no position in the media --
    # and it is rendered as absent rather than as a zero that looks measured.
    media_offset_ms = payload.get("media_offset_ms")
    if media_offset_ms is not None:
        if not isinstance(media_offset_ms, int) or isinstance(media_offset_ms, bool):
            raise QuickNoteError("invalid_media_offset")
        if media_offset_ms < 0 or media_offset_ms > MAX_MEDIA_OFFSET_MS:
            raise QuickNoteError("invalid_media_offset")
        if meeting_id is None:
            # An inbox note has no recording to be an offset into. Accepting the
            # field here would tell a client its note was being placed on a
            # timeline that does not exist, and the value would be silently
            # dropped at render time.
            raise QuickNoteError("invalid_media_offset")

    attachment = payload.get("attachment")
    clean_attachment: dict[str, Any] | None = None
    if attachment is not None:
        if source != "ocr" or not isinstance(attachment, Mapping):
            raise QuickNoteError("invalid_attachment")
        expected = {
            "name", "sha256", "media_type", "byte_size", "width_px", "height_px",
        }
        if set(attachment) != expected:
            raise QuickNoteError("invalid_attachment")
        name = attachment.get("name")
        digest = attachment.get("sha256")
        byte_size = attachment.get("byte_size")
        width = attachment.get("width_px")
        height = attachment.get("height_px")
        if not isinstance(name, str) or not _ATTACHMENT_NAME_RE.fullmatch(name):
            raise QuickNoteError("invalid_attachment")
        if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
            raise QuickNoteError("invalid_attachment")
        if attachment.get("media_type") != "image/png":
            raise QuickNoteError("invalid_attachment")
        if (not isinstance(byte_size, int) or isinstance(byte_size, bool)
                or not 1 <= byte_size <= MAX_ATTACHMENT_BYTES):
            raise QuickNoteError("invalid_attachment")
        if (not isinstance(width, int) or isinstance(width, bool)
                or not 1 <= width <= MAX_ATTACHMENT_DIMENSION):
            raise QuickNoteError("invalid_attachment")
        if (not isinstance(height, int) or isinstance(height, bool)
                or not 1 <= height <= MAX_ATTACHMENT_DIMENSION):
            raise QuickNoteError("invalid_attachment")
        clean_attachment = dict(attachment)

    unknown = set(payload) - {
        "version", "note_id", "text", "captured_at", "source", "meeting_id",
        "tags", "media_offset_ms", "attachment",
    }
    if unknown:
        # Closed on purpose, matching the schema. An unrecognised key is a
        # client that believes it is sending something this build will honour.
        raise QuickNoteError("unknown_fields")

    return {
        "version": 1,
        "note_id": note_id,
        "text": text,
        # Stored verbatim, offset included. Normalising to UTC would erase the
        # only record of which wall clock the user was actually looking at, and
        # the note renders that clock. It also keeps a retry byte-identical to
        # the first attempt, which is what the idempotency check compares.
        "captured_at": captured_at,
        "source": source,
        "meeting_id": meeting_id,
        **({"tags": tags} if tags else {}),
        **({"media_offset_ms": media_offset_ms}
           if media_offset_ms is not None else {}),
        **({"attachment": clean_attachment} if clean_attachment else {}),
    }


def open_journal(state_dir: str | Path, meeting_id: str) -> MeetingJournal | None:
    """An existing timeline, or ``None``.

    Never creates. A meeting id supplied by a client names a meeting that must
    already exist; minting one from an unverified claim would let a stale or
    mistyped id conjure a meeting folder that no recording ever backed.
    """
    if not meeting_id:
        return None
    try:
        journal = MeetingJournal(state_dir, meeting_id)
    except (JournalError, ValueError):
        return None
    return journal if journal.events_path.is_file() else None


def open_or_create_inbox(state_dir: str | Path, day: str) -> tuple[MeetingJournal, str]:
    """The day's inbox timeline, created on first capture.

    Creating is safe here where it is not for a client-supplied meeting id: the
    id is computed from the date in hand, so the only thing it can ever name is
    that day's inbox.
    """
    meeting_id = inbox_meeting_id(day)
    journal = MeetingJournal(state_dir, meeting_id)
    journal.meeting_root.mkdir(parents=True, exist_ok=True)
    return journal, meeting_id


def build_event(request: Mapping[str, Any], *, meeting_id: str,
                inbox: bool) -> dict[str, Any]:
    """The journal payload for one capture.

    The stored payload is the request, unchanged apart from the meeting id
    being resolved. Keeping the two shapes identical is the point: what the
    client sent is what the timeline holds, so nothing is reinterpreted in
    between and the schema that guards the wire also guards the store.
    """
    payload = dict(request)
    payload["meeting_id"] = None if inbox else meeting_id
    return payload


def build_context_body(payload: Mapping[str, Any]) -> dict[str, Any]:
    """The ``meeting_context`` body for an in-meeting capture.

    Split out of `append_capture` so the shape can be asserted directly. What
    the renderer reads and what the summary counts is decided here, and a shape
    only reachable by appending to a journal is a shape nothing tests.
    """
    return {
        # Provenance is carried in the *kind*, not only in `source`, because
        # `kind` is what the renderer labels and what the summary counts. A line
        # OCR'd off a screenshot and a line a participant typed are not equally
        # trustworthy, and filing them under one kind makes the summary prompt's
        # "recorded by a participant, more reliable than the transcript"
        # heading true by accident.
        "kind": context_kind_for(str(payload["source"])),
        "payload": {
            "text": payload["text"],
            "note_id": str(payload["note_id"]),
            "source": payload["source"],
            **({"tags": list(payload["tags"])} if payload.get("tags") else {}),
            **({"attachment": dict(payload["attachment"])}
               if isinstance(payload.get("attachment"), Mapping) else {}),
        },
        "captured_at": payload["captured_at"],
        # Omitted rather than defaulted to zero. `_render_context` treats an
        # absent offset as "no position in the media" and prints no timecode; a
        # zero would print `00:00:00`, which is indistinguishable from a note
        # genuinely taken at the top of the recording and sorted above every
        # measured one.
        **({"media_offset_ms": payload["media_offset_ms"]}
           if payload.get("media_offset_ms") is not None else {}),
    }


def append_capture(journal: MeetingJournal, payload: Mapping[str, Any], *,
                   inbox: bool) -> dict[str, Any]:
    """Append the capture, returning the journal result.

    In-meeting notes are appended as ``meeting_context`` events so they render
    where in-meeting quick notes have always rendered; the contract requires
    that behaviour to be unchanged. Inbox notes get their own event type
    because they have no meeting clock to be offset against, and rendering them
    through a timecode built for one would print a fictional `00:00`.
    """
    note_id = str(payload["note_id"])
    if inbox:
        event_type = QUICK_NOTE_EVENT_TYPE
        body: dict[str, Any] = dict(payload)
    else:
        event_type = CONTEXT_EVENT_TYPE
        body = build_context_body(payload)
    # The client's note_id *is* the idempotency key, so a double-fired hot key
    # and a network retry both collapse onto the first append instead of
    # landing a second copy. command_id is derived from it rather than random
    # for the same reason: a retry must not look like a new command.
    return journal.append_command({
        "version": 1,
        "meeting_id": journal.meeting_id,
        "command_id": stable_uuid4(hashlib.sha256(
            f"aimeetings:quick-note-command:{note_id}".encode("utf-8")).digest()),
        "idempotency_key": note_id,
        "event_type": event_type,
        "payload": body,
        "expected_seq": None,
    })


def captures(events: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Inbox captures on a timeline, oldest first, one per ``note_id``.

    De-duplicated by ``note_id`` even though the journal already refuses a
    duplicate key: a journal restored from a partially-copied state directory
    can hold both halves of a re-keyed event, and rendering a note twice is
    worse than rendering it once from the earlier copy.
    """
    seen: set[str] = set()
    rows: list[dict[str, Any]] = []
    for event in events:
        if event.get("event_type") != QUICK_NOTE_EVENT_TYPE:
            continue
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            continue
        note_id = payload.get("note_id")
        if not isinstance(note_id, str) or note_id in seen:
            continue
        seen.add(note_id)
        rows.append(dict(payload))
    return rows


def timeline_events(journal: MeetingJournal) -> list[Mapping[str, Any]]:
    """Every recovered event, or ``[]`` when the journal cannot be read."""
    try:
        return list(journal.recover().events)
    except (JournalError, OSError):
        return []


__all__ = [
    "QUICK_NOTE_EVENT_TYPE",
    "QuickNoteError",
    "SOURCES",
    "append_capture",
    "build_event",
    "capture_day",
    "captures",
    "inbox_meeting_id",
    "open_journal",
    "open_or_create_inbox",
    "timeline_events",
    "validate_request",
]


#: Which `meeting_context` kind a capture becomes. Machine-extracted text gets
#: its own kind so that everything downstream -- the note's label, the summary's
#: quick-note count -- can tell it from something a participant typed, without
#: each of them re-deriving the distinction from `source` and drifting.
_CONTEXT_KINDS = {"ocr": "ocr_note"}
_DEFAULT_CONTEXT_KIND = "quick_note"


def context_kind_for(source: str) -> str:
    return _CONTEXT_KINDS.get(source, _DEFAULT_CONTEXT_KIND)


def context_kind(event: Mapping[str, Any]) -> str:
    """The kind a built meeting-context body carries, for callers and tests."""
    return str(event.get("kind") or "")


def context_payload(event: Mapping[str, Any]) -> dict[str, Any]:
    """A built meeting-context body as a plain dict, for callers and tests."""
    return dict(event)
