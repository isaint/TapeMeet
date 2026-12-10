"""Deliver a finished transcription into the meeting it belongs to.

The producer and the consumer of ``final-transcript-segment-v1`` were both
already written and neither could see the other. ``process_job`` wrote the
segments to a ``.segments.json`` sidecar next to the note, and
``vault_materializer`` rendered a "转录（正式）" section from
``final_transcript_segment`` *journal events* — a kind of event nothing ever
appended. Every meeting therefore ended with a timed transcript on disk and an
empty transcript section in its note.

The gap is an identity one. A live meeting is a UUIDv4 minted by
``POST /v1/meetings`` when recording starts; a queue job is keyed by the sha256
of its audio and derives its own id via ``stable_meeting_id``. The two
namespaces never met, so a finished recording could not name the journal it
came from. The recorder now writes that id into the sidecar as ``meetingId``,
and this module is the one place that spends it.

Nothing here is allowed to fail a job. The note, the audio and the sidecar are
the transcription's result; the journal is an additional destination for it.
A meeting the user deleted, a quarantined journal, or a read-only state
directory must all cost the timeline its transcript, not the user their
transcript.
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

from .meeting_journal import (
    JournalError,
    JournalValidationError,
    MeetingJournal,
    parse_uuid4,
)
from .timed_transcript import stable_uuid4

TRANSCRIPT_EVENT_TYPE = "final_transcript_segment"
"""Matches ``vault_materializer.TRANSCRIPT_EVENT_TYPE``; the two are one wire."""


def linked_meeting_id(metadata: Mapping[str, Any]) -> str | None:
    """The live journal this recording was made for, if the recorder said so.

    Absent for every recording made before the recorder learned to write it,
    and for imports that were never a live meeting, so its absence is normal
    and silent. A *malformed* id is different — that is a recorder bug — but it
    still only costs the journal its transcript, never the job.
    """
    value = metadata.get("meetingId")
    if value is None:
        return None
    try:
        return parse_uuid4(value, "meetingId")
    except JournalValidationError:
        print(
            f"ignoring unusable meetingId in recording metadata: {value!r}",
            file=sys.stderr,
        )
        return None


def _idempotency_key(segment_id: str) -> str:
    """Stable across reruns, so a retried job re-sends rather than duplicates.

    A job can reach publication more than once — a lost lease, a crash after
    the provider response was cached, an operator replay. Deriving the key from
    the segment id makes the journal recognise the second delivery as the same
    fact and return ``duplicate`` instead of appending the meeting's transcript
    twice.
    """
    seed = f"aimeetings/journal-ingest/{segment_id}".encode("utf-8")
    return stable_uuid4(hashlib.sha256(seed).digest())


def ingest_final_transcript_segments(
    state_dir: Path | str,
    meeting_id: str,
    segments: Sequence[Mapping[str, Any]],
) -> int:
    """Append ``segments`` to ``meeting_id``'s journal; return how many landed.

    Returns ``0`` — without raising — when there is nothing to do or nothing to
    do it to: no segments, or a meeting id that never existed on this machine.
    Appending to a journal that was never created would mint a meeting folder
    out of a stale id, so an unknown id is treated as an unlinked recording.
    """
    if not segments:
        return 0
    try:
        journal = MeetingJournal(state_dir, meeting_id)
        if not journal.meeting_root.is_dir():
            return 0
    except (JournalError, OSError) as exc:
        print(
            f"cannot open meeting journal {meeting_id} for transcript ingest: {exc}",
            file=sys.stderr,
        )
        return 0

    appended = 0
    for segment in segments:
        segment_id = segment.get("segment_id")
        if not isinstance(segment_id, str) or not segment_id:
            continue
        envelope = {
            "version": 1,
            "meeting_id": meeting_id,
            "command_id": _idempotency_key(f"command/{segment_id}"),
            "idempotency_key": _idempotency_key(segment_id),
            "event_type": TRANSCRIPT_EVENT_TYPE,
            "payload": dict(segment),
            # No CAS. Live captions and user notes are appended to this same
            # journal while a transcription job runs, so pinning a sequence
            # here would turn ordinary concurrency into a conflict.
            "expected_seq": None,
        }
        try:
            result = journal.append_command(envelope)
        except (JournalError, OSError) as exc:
            print(
                f"stopped transcript ingest for meeting {meeting_id} after "
                f"{appended} segment(s): {exc}",
                file=sys.stderr,
            )
            return appended
        if result["status"] == "appended":
            appended += 1
    return appended
