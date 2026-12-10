"""Delivering a finished transcription into the meeting it was recorded for.

`final-transcript-segment-v1` had a producer (`process_job`, writing a
`.segments.json` sidecar) and a consumer (`vault_materializer`, rendering
`final_transcript_segment` journal events) that had never been connected, so
every meeting note ended with an empty 转录（正式） section. These tests pin the
join, and — more importantly — pin that the join can never cost a job its
result: a missing, unusable or broken journal is a quiet no-op, not a failure.
"""

from __future__ import annotations

import json
import shutil
import unittest
import uuid
from contextlib import contextmanager
from pathlib import Path

from transcription_queue.journal_ingest import (
    TRANSCRIPT_EVENT_TYPE,
    ingest_final_transcript_segments,
    linked_meeting_id,
)
from transcription_queue.meeting_journal import MeetingJournal
from transcription_queue.vault_materializer import TRANSCRIPT_EVENT_TYPE as RENDERED_TYPE
from tests._scratch import scratch_dir

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = scratch_dir(ROOT / ".test-scratch")

MEETING = "9d2b6f14-5c83-4a17-9f0e-2c7b1d4a6e58"


@contextmanager
def temp_dir():
    root = SCRATCH / uuid.uuid4().hex
    root.mkdir(parents=True, exist_ok=True)
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)
        if SCRATCH.exists() and not any(SCRATCH.iterdir()):
            SCRATCH.rmdir()


def segment(index: int, *, text: str = "hello", start: int = 0) -> dict:
    return {
        "version": 1,
        "meeting_id": MEETING,
        "segment_id": str(uuid.UUID(int=index, version=4)),
        "authority": "authoritative",
        "source": "fast_transcription",
        "provider_id": "azure_speech",
        "start_ms": start,
        "end_ms": start + 1000,
        "text": text,
        "produced_at": "2026-08-24T09:00:00Z",
    }


def open_journal(state_dir: Path) -> MeetingJournal:
    """A journal that exists, the way `POST /v1/meetings` would have made it."""
    journal = MeetingJournal(state_dir, MEETING)
    journal.meeting_root.mkdir(parents=True, exist_ok=True)
    return journal


def events_of(journal: MeetingJournal) -> list[dict]:
    return journal.validate().events


class LinkedMeetingIdTests(unittest.TestCase):
    def test_reads_the_recorder_supplied_meeting_id(self):
        self.assertEqual(linked_meeting_id({"meetingId": MEETING}), MEETING)

    def test_absent_id_is_an_unlinked_recording_not_an_error(self):
        self.assertIsNone(linked_meeting_id({}))
        self.assertIsNone(linked_meeting_id({"meetingId": None}))

    def test_unusable_ids_are_refused_rather_than_turned_into_paths(self):
        for value in ("", "not-a-uuid", "../../etc/passwd", 17,
                      "6ba7b810-9dad-11d1-80b4-00c04fd430c8"):
            with self.subTest(value=value):
                self.assertIsNone(linked_meeting_id({"meetingId": value}))


class IngestTests(unittest.TestCase):
    def test_segments_become_events_the_materializer_already_renders(self):
        with temp_dir() as root:
            journal = open_journal(root)
            appended = ingest_final_transcript_segments(
                root, MEETING, [segment(1), segment(2, start=1000)]
            )
            self.assertEqual(appended, 2)
            events = events_of(journal)
            self.assertEqual([e["event_type"] for e in events],
                             [TRANSCRIPT_EVENT_TYPE, TRANSCRIPT_EVENT_TYPE])
            self.assertEqual([e["seq"] for e in events], [1, 2])
            self.assertEqual(events[0]["payload"]["text"], "hello")

    def test_the_event_type_is_the_one_the_renderer_looks_for(self):
        # Two modules naming the same wire independently is exactly how this
        # feature came to have a producer and a consumer that never met.
        self.assertEqual(TRANSCRIPT_EVENT_TYPE, RENDERED_TYPE)

    def test_a_replayed_job_re_sends_without_duplicating_the_transcript(self):
        with temp_dir() as root:
            journal = open_journal(root)
            segments = [segment(1), segment(2, start=1000)]
            ingest_final_transcript_segments(root, MEETING, segments)
            again = ingest_final_transcript_segments(root, MEETING, segments)
            self.assertEqual(again, 0)
            self.assertEqual(len(events_of(journal)), 2)

    def test_a_meeting_that_was_never_created_is_not_conjured_from_a_stale_id(self):
        with temp_dir() as root:
            self.assertEqual(
                ingest_final_transcript_segments(root, MEETING, [segment(1)]), 0
            )
            self.assertFalse((root / "meeting-journal" / MEETING).exists())

    def test_nothing_to_deliver_is_not_an_error(self):
        with temp_dir() as root:
            open_journal(root)
            self.assertEqual(ingest_final_transcript_segments(root, MEETING, []), 0)

    def test_a_broken_journal_costs_the_timeline_not_the_job(self):
        with temp_dir() as root:
            journal = open_journal(root)
            journal.events_path.write_bytes(b"{not json at all\n")
            self.assertEqual(
                ingest_final_transcript_segments(root, MEETING, [segment(1)]), 0
            )

    def test_a_segment_without_an_id_is_skipped_not_fatal(self):
        with temp_dir() as root:
            journal = open_journal(root)
            broken = segment(1)
            del broken["segment_id"]
            appended = ingest_final_transcript_segments(
                root, MEETING, [broken, segment(2, start=1000)]
            )
            self.assertEqual(appended, 1)
            self.assertEqual(len(events_of(journal)), 1)

    def test_ingested_events_join_a_meeting_that_already_has_a_timeline(self):
        with temp_dir() as root:
            journal = open_journal(root)
            journal.append_command({
                "version": 1,
                "meeting_id": MEETING,
                "command_id": str(uuid.uuid4()),
                "idempotency_key": str(uuid.uuid4()),
                "event_type": "meeting_context",
                "payload": {"segment_id": str(uuid.uuid4()), "kind": "decision",
                            "text": "ship it"},
                "expected_seq": None,
            })
            ingest_final_transcript_segments(root, MEETING, [segment(1)])
            events = events_of(journal)
            self.assertEqual([e["seq"] for e in events], [1, 2])
            self.assertEqual(events[1]["event_type"], TRANSCRIPT_EVENT_TYPE)
            # The hash chain is what makes the timeline auditable; an appended
            # transcript has to extend it, not restart it.
            self.assertEqual(events[1]["prev_hash"], events[0]["record_hash"])

    def test_the_payload_survives_verbatim_for_the_renderer(self):
        with temp_dir() as root:
            journal = open_journal(root)
            item = segment(1)
            item["speaker_tag"] = "speaker-2"
            item["confidence"] = 0.91
            ingest_final_transcript_segments(root, MEETING, [item])
            payload = events_of(journal)[0]["payload"]
            self.assertEqual(json.loads(json.dumps(payload)), item)


if __name__ == "__main__":
    unittest.main()
