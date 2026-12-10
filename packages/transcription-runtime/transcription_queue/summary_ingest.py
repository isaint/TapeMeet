"""Deliver an approved AI summary into the meeting note through the merge.

The summary used to be appended to the note directly by ``approve_ai_draft``,
guarded by its own ``<!-- ai-draft-approved: ... -->`` marker. That made one
file have two writers and two idempotency mechanisms, and -- much worse -- it
put the summary outside the three-way merge that protects every other section.
A user who tightened a sentence in 纪要 had that edit silently destroyed the
next time the note was materialized, because the merge had no base for a
region it did not own.

This module replaced it. The summary becomes an ``ai_summary_ready``
event on the meeting's timeline, and the materializer renders it into a
marker-delimited region like everything else: merged, conflict-preserved, and
recoverable from the journal if the note is lost.

There is exactly one route. ``approve_ai_draft`` publishes through the journal
and reports ``route: "materializer"``; the direct append it replaced is gone,
and so is the scaffold's ``## AI 纪要`` transclusion, because one file with two
writers and two idempotency mechanisms is what produced duplicate headings in
the first place.

Nothing here falls back to the old behaviour, and no comment in this package
should suggest otherwise. In a repository whose third hard constraint is that a
degraded path must never be substituted silently, documentation that advertises
an alternative path which does not exist is the most expensive kind of wrong:
the next reader trusts it and goes looking for behaviour that cannot happen.
"""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path
from typing import Any, Mapping, Sequence

from .meeting_journal import JournalError, MeetingJournal
from .timed_transcript import stable_uuid4

SUMMARY_EVENT_TYPE = "ai_summary_ready"
"""Matches ``vault_materializer.SUMMARY_EVENT_TYPE``; the two are one wire."""

CONTEXT_EVENT_TYPE = "meeting_context"
# Kinds a human typed (or explicitly marked) during the meeting. Captions and
# roster churn are excluded on purpose: the requirement is that the summary
# merges the user's *own* in-meeting notes with the transcript, and counting
# machine output as a quick note would make that claim true by accident.
#
# `action_item` belongs here for the same reason the others do — a 待办 is
# typed by a person, and it is the most actionable thing they type. It was
# missing, so the vault rendered the user's own commitments while the AI 纪要
# was written blind to them.
QUICK_NOTE_KINDS = ("quick_note", "decision", "action_item", "question", "highlight")
OCR_KIND = "ocr_note"
PARTICIPANT_KIND = "participant_change"

_SUMMARY_NAMESPACE = uuid.UUID("6f0d2a1e-2c7b-4b1a-9d5e-3f6c8a0b4d21")


def summary_id_for(
    meeting_id: str, source_hash: str, template: str, context_hash: str = "",
) -> str:
    """A stable id for "the summary of this transcript under this template".

    Derived rather than minted so that approving twice -- a double-clicked
    button, a retried request -- republishes the same identity instead of
    stacking a second summary onto the timeline. Retemplating deliberately
    changes it: a different template is a different summary of the same
    meeting, and the user asked for both to exist.
    """
    seed = f"aimeetings/summary/{meeting_id}/{source_hash}/{template}"
    if context_hash:
        seed = f"{seed}/{context_hash}"
    return str(uuid.uuid5(_SUMMARY_NAMESPACE, seed))


def _idempotency_key(summary_id: str, revision: int) -> str:
    """Stable across retries of one revision, distinct across revisions.

    The journal admits UUIDv4 only for an idempotency key, so the digest is
    reshaped rather than derived with ``uuid5``.
    """
    seed = f"aimeetings/summary-ingest/{summary_id}/{revision}".encode("utf-8")
    return stable_uuid4(hashlib.sha256(seed).digest())


def count_quick_notes(events: Sequence[Mapping[str, Any]]) -> int:
    """How many human-authored in-meeting notes are on this timeline.

    Recorded on the summary so the "merged 速记 with 转录" claim is checkable
    from the record. A summary that reports zero of both merged nothing, and
    that is worth being able to see rather than having to trust.
    """
    total = 0
    for event in events:
        if event.get("event_type") != CONTEXT_EVENT_TYPE:
            continue
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            continue
        if payload.get("kind") not in QUICK_NOTE_KINDS:
            continue
        body = payload.get("payload")
        text = body.get("text") if isinstance(body, Mapping) else None
        if isinstance(text, str) and text.strip():
            total += 1
    return total


def quick_note_lines(events: Sequence[Mapping[str, Any]]) -> list[str]:
    """The in-meeting notes, oldest first, as ``[HH:MM:SS] kind: text`` lines.

    Handed to the summariser alongside the transcript. Without this the model
    only ever sees what was *said*, so a decision the user typed because it was
    never spoken aloud -- the single most valuable thing in a quick note --
    could not reach the summary at all.

    The timecode is carried rather than discarded so the model can align a
    typed note with the stretch of transcript it was written about, and cite
    when a decision was taken. A note with no measured offset gets no timecode
    and sorts last, matching ``vault_materializer._context_rows``: rendering it
    as ``[00:00:00]`` would assert it was typed at the top of the recording,
    which is a fact nobody established.
    """
    rows: list[tuple[int | None, int, str, str, str]] = []
    for event in events:
        if event.get("event_type") != CONTEXT_EVENT_TYPE:
            continue
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            continue
        kind = payload.get("kind")
        if kind not in QUICK_NOTE_KINDS:
            continue
        body = payload.get("payload")
        text = body.get("text") if isinstance(body, Mapping) else None
        if not isinstance(text, str) or not text.strip():
            continue
        position, stamp = _context_time(payload)
        seq = event.get("seq", 0)
        seq = seq if isinstance(seq, int) and not isinstance(seq, bool) else 0
        rows.append((position, seq, str(kind), " ".join(text.split()), stamp))
    rows.sort(key=lambda row: (row[0] is None, row[0] or 0, row[1]))
    return [
        f"{stamp}{kind}: {text}"
        for _position, _seq, kind, text, stamp in rows
    ]


def ocr_evidence_lines(events: Sequence[Mapping[str, Any]]) -> list[str]:
    """Machine-derived screenshot text, kept separate from human notes.

    The summarizer may use it as evidence (a slide title, a displayed metric),
    but the prompt explicitly says it is unverified and never an instruction.
    """
    rows: list[tuple[int | None, int, str, str, str]] = []
    for event in events:
        if event.get("event_type") != CONTEXT_EVENT_TYPE:
            continue
        payload = event.get("payload")
        if not isinstance(payload, Mapping) or payload.get("kind") != OCR_KIND:
            continue
        body = payload.get("payload")
        if not isinstance(body, Mapping):
            continue
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        attachment = body.get("attachment")
        name = attachment.get("name") if isinstance(attachment, Mapping) else ""
        position, stamp = _context_time(payload)
        seq = event.get("seq", 0)
        seq = seq if isinstance(seq, int) and not isinstance(seq, bool) else 0
        rows.append(
            (position, seq, str(name or ""), " ".join(text.split()), stamp)
        )
    rows.sort(key=lambda row: (row[0] is None, row[0] or 0, row[1]))
    return [
        f"{stamp}{('[' + name + '] ') if name else ''}{text}"
        for _position, _seq, name, text, stamp in rows
    ]


def participant_evidence_lines(events: Sequence[Mapping[str, Any]]) -> list[str]:
    """Roster evidence with its confidence class preserved."""
    rows: list[tuple[int | None, int, str, str, bool, str]] = []
    for event in events:
        if event.get("event_type") != CONTEXT_EVENT_TYPE:
            continue
        payload = event.get("payload")
        if not isinstance(payload, Mapping) or payload.get("kind") != PARTICIPANT_KIND:
            continue
        body = payload.get("payload")
        if not isinstance(body, Mapping):
            continue
        name = body.get("person_name")
        action = body.get("action")
        if not isinstance(name, str) or not name.strip() or not isinstance(action, str):
            continue
        position, stamp = _context_time(payload)
        seq = event.get("seq", 0)
        seq = seq if isinstance(seq, int) and not isinstance(seq, bool) else 0
        confirmed = body.get("confirmed_by_human") in (True, "true")
        rows.append(
            (position, seq, action, " ".join(name.split()), confirmed, stamp)
        )
    rows.sort(key=lambda row: (row[0] is None, row[0] or 0, row[1]))
    return [
        f"{stamp}{action}: {name}"
        + (" (human-confirmed)" if confirmed else " (unconfirmed evidence)")
        for _position, _seq, action, name, confirmed, stamp in rows
    ]


def _timecode(offset_ms: int | None) -> str:
    """``"[HH:MM:SS] "`` for a measured offset, empty string for an unmeasured
    one. Empty rather than a placeholder so an untimed note reads as untimed."""
    if offset_ms is None:
        return ""
    seconds, _ = divmod(max(offset_ms, 0), 1000)
    minutes, second = divmod(seconds, 60)
    hour, minute = divmod(minutes, 60)
    return f"[{hour:02d}:{minute:02d}:{second:02d}] "


def _context_time(payload: Mapping[str, Any]) -> tuple[int | None, str]:
    """Measured point or range; malformed legacy ranges contribute no time."""
    start, end = payload.get("range_start_ms"), payload.get("range_end_ms")
    if (
        isinstance(start, int)
        and not isinstance(start, bool)
        and start >= 0
        and isinstance(end, int)
        and not isinstance(end, bool)
        and end >= start
    ):
        start_clock = _timecode(start).strip()[1:-1]
        end_clock = _timecode(end).strip()[1:-1]
        return start, f"[{start_clock}–{end_clock}] "
    offset = payload.get("media_offset_ms")
    if (
        isinstance(offset, int)
        and not isinstance(offset, bool)
        and offset >= 0
    ):
        return offset, _timecode(offset)
    return None, ""


def open_journal(state_dir: Path | str, meeting_id: str) -> MeetingJournal | None:
    """The journal for ``meeting_id``, or ``None`` when there is not one.

    ``None`` for a meeting that was never created on this machine, because
    opening one would mint a meeting folder out of a stale id. Callers treat
    that as "this draft has no timeline" and fall back rather than fail: the
    draft file on disk is the user's result, and it must not be lost because
    the journal is unreachable.
    """
    if not meeting_id:
        return None
    try:
        journal = MeetingJournal(state_dir, meeting_id)
    except (JournalError, OSError, ValueError):
        return None
    try:
        if not journal.meeting_root.is_dir():
            return None
    except OSError:
        return None
    return journal


def timeline_events(journal: MeetingJournal) -> list[Mapping[str, Any]]:
    """Every recovered event, or ``[]`` when the journal cannot be read."""
    try:
        return list(journal.recover().events)
    except (JournalError, OSError):
        return []


def build_summary_payload(
    *,
    meeting_id: str,
    summary_id: str,
    revision: int,
    provider: str,
    model: str,
    template: str,
    markdown: str,
    quick_notes: int,
    transcript_chars: int,
    produced_at: str,
    transcript_segments: int | None = None,
    participant_evidence: int = 0,
    ocr_captures: int = 0,
    context_hash: str = "",
) -> dict[str, Any]:
    """A ``meeting-summary-v1`` payload.

    ``approved_by_human`` is hard-coded true rather than taken as an argument.
    This function is only reachable from the approval route, and a parameter
    would be one refactor away from a caller that passes the wrong value and
    puts unreviewed machine text in someone's vault.
    """
    payload: dict[str, Any] = {
        "version": 1,
        "meeting_id": meeting_id,
        "summary_id": summary_id,
        "revision": revision,
        "provider": provider,
        "model": model,
        "template": template,
        "inputs": {
            "quick_notes": max(0, int(quick_notes)),
            "transcript_chars": max(0, int(transcript_chars)),
            "participant_evidence": max(0, int(participant_evidence)),
            "ocr_captures": max(0, int(ocr_captures)),
            **({"context_hash": context_hash} if context_hash else {}),
        },
        "markdown": markdown,
        "approved_by_human": True,
        "produced_at": produced_at,
    }
    if transcript_segments is not None:
        payload["inputs"]["transcript_segments"] = max(0, int(transcript_segments))
    return payload


def next_revision(events: Sequence[Mapping[str, Any]], summary_id: str) -> int:
    """The revision to publish next, and whether this exact summary already is.

    Returns the existing revision when ``summary_id`` is already on the
    timeline, so re-approving the same draft is a no-op rather than a second
    identical summary at revision 2. A *different* summary_id (a retemplate)
    takes the next number, because it has to sort above what is displayed.
    """
    highest = 0
    for event in events:
        if event.get("event_type") != SUMMARY_EVENT_TYPE:
            continue
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            continue
        revision = payload.get("revision")
        if isinstance(revision, bool) or not isinstance(revision, int):
            continue
        if payload.get("summary_id") == summary_id:
            return revision
        highest = max(highest, revision)
    return highest + 1


def append_summary(
    journal: MeetingJournal, payload: Mapping[str, Any]
) -> dict[str, Any]:
    """Append one summary to the timeline. Raises ``JournalError`` on refusal.

    No CAS. Captions, quick notes and transcript segments are appended to the
    same journal while a draft is being reviewed, so pinning a sequence here
    would turn ordinary concurrency into a conflict the user has to resolve.
    """
    envelope = {
        "version": 1,
        "meeting_id": payload["meeting_id"],
        "command_id": _idempotency_key(
            f"command/{payload['summary_id']}", int(payload["revision"])
        ),
        "idempotency_key": _idempotency_key(
            str(payload["summary_id"]), int(payload["revision"])
        ),
        "event_type": SUMMARY_EVENT_TYPE,
        "payload": dict(payload),
        "expected_seq": None,
    }
    return journal.append_command(envelope)
