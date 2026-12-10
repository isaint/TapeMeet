"""Searching the meeting record, and answering from it without inventing.

Two failures matter here and they are not the same. Search returning nothing
useful is visible and annoying. A confident answer whose citations do not
resolve is invisible and gets repeated out loud in the next meeting, so the
citation checks below are the point of the feature, not a detail of it.
"""

from __future__ import annotations

import shutil
import unittest
import uuid
from contextlib import contextmanager
from pathlib import Path

from transcription_queue import consultation
from transcription_queue.consultation import (
    ConsultationError,
    build_evidence,
    consult,
    render_evidence,
)
from transcription_queue.meeting_journal import MeetingJournal
from transcription_queue.meeting_search import Excerpt, meeting_ids, search, tokenize
from tests._scratch import scratch_dir

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = scratch_dir(ROOT / ".test-scratch")

MEETING_A = "9d2b6f14-5c83-4a17-9f0e-2c7b1d4a6e58"
MEETING_B = "1f7c3a90-6b24-4d51-8e3a-7d6b2c4f1a09"


def context_note(text, *, kind="quick_note", offset_ms=0):
    """A `meeting_context` event in the shape the app actually writes.

    The kind-specific body is nested under `payload`, not flattened beside
    `kind` — the same structure `vault_materializer._context_rows` reads. A
    test that flattens it proves nothing, because the code under test would
    then never see a real note.
    """
    return {
        "version": 1,
        "context_id": str(uuid.uuid4()),
        "kind": kind,
        "media_offset_ms": offset_ms,
        "payload": {"text": text},
        "created_at": "2024-06-01T10:00:00+00:00",
    }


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


def append(journal: MeetingJournal, event_type: str, payload: dict) -> None:
    journal.append_command({
        "version": 1,
        "meeting_id": journal.meeting_id,
        "command_id": str(uuid.uuid4()),
        "idempotency_key": str(uuid.uuid4()),
        "event_type": event_type,
        "payload": payload,
        "expected_seq": None,
    })


def make_journal(state_dir: Path, meeting: str) -> MeetingJournal:
    journal = MeetingJournal(state_dir, meeting)
    journal.meeting_root.mkdir(parents=True, exist_ok=True)
    return journal


def segment(text: str, *, start: int) -> dict:
    return {
        "version": 1,
        "segment_id": str(uuid.uuid4()),
        "start_ms": start,
        "end_ms": start + 2000,
        "text": text,
    }


class TokenizeTests(unittest.TestCase):
    def test_chinese_is_split_into_bigrams_not_one_whole_sentence(self):
        # Splitting on whitespace would make this a single token, and only a
        # query repeating the entire sentence could ever match it.
        tokens = tokenize("供应商合同")
        self.assertIn("供应", tokens)
        self.assertIn("应商", tokens)
        self.assertNotIn("供应商合同", tokens)

    def test_a_lone_ideograph_still_produces_a_token(self):
        self.assertEqual(tokenize("会"), ["会"])

    def test_ascii_words_survive_and_case_is_ignored(self):
        self.assertEqual(set(tokenize("Vendor SLA")), {"vendor", "sla"})

    def test_mixed_scripts_yield_both_forms(self):
        tokens = set(tokenize("改用 Azure 方案"))
        self.assertIn("azure", tokens)
        self.assertIn("方案", tokens)

    def test_punctuation_alone_is_not_a_term(self):
        self.assertEqual(tokenize("!!! ??? ,,,"), [])


class SearchTests(unittest.TestCase):
    def test_no_meetings_at_all_is_an_empty_result_not_a_crash(self):
        with temp_dir() as root:
            self.assertEqual(meeting_ids(root), [])
            self.assertEqual(search(root, "供应商"), [])

    def test_finds_a_line_and_says_where_to_hear_it(self):
        with temp_dir() as root:
            journal = make_journal(root, MEETING_A)
            append(journal, "final_transcript_segment",
                   segment("我们决定改用新的供应商", start=125000))
            hits = search(root, "供应商")
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0].meeting_id, MEETING_A)
            self.assertEqual(hits[0].media_offset_ms, 125000)

    def test_searches_across_every_meeting_by_default(self):
        with temp_dir() as root:
            first = make_journal(root, MEETING_A)
            second = make_journal(root, MEETING_B)
            append(first, "final_transcript_segment", segment("供应商合同已经签了", start=1000))
            append(second, "final_transcript_segment", segment("供应商还没有回复", start=2000))
            self.assertEqual(
                {hit.meeting_id for hit in search(root, "供应商")},
                {MEETING_A, MEETING_B},
            )

    def test_a_scoped_search_does_not_leak_another_meeting(self):
        with temp_dir() as root:
            first = make_journal(root, MEETING_A)
            second = make_journal(root, MEETING_B)
            append(first, "final_transcript_segment", segment("供应商合同", start=1000))
            append(second, "final_transcript_segment", segment("供应商报价", start=1000))
            hits = search(root, "供应商", meeting_ids_filter=[MEETING_A])
            self.assertEqual({hit.meeting_id for hit in hits}, {MEETING_A})

    def test_a_rare_term_outranks_one_in_every_meeting(self):
        with temp_dir() as root:
            journal = make_journal(root, MEETING_A)
            for _ in range(8):
                append(journal, "final_transcript_segment",
                       segment("我们讨论了项目进度", start=1000))
            append(journal, "final_transcript_segment",
                   segment("我们讨论了项目预算超支", start=9000))
            hits = search(root, "预算超支")
            self.assertTrue(hits)
            self.assertIn("预算", hits[0].text)

    def test_a_written_note_outranks_a_spoken_line_of_equal_weight(self):
        with temp_dir() as root:
            journal = make_journal(root, MEETING_A)
            append(journal, "final_transcript_segment", segment("延期两周", start=1000))
            append(journal, "meeting_context", context_note("延期两周",
                                                             kind="decision",
                                                             offset_ms=1500))
            hits = search(root, "延期两周")
            self.assertEqual(len(hits), 2)
            self.assertEqual(hits[0].source, "meeting_context")

    def test_a_quick_note_is_findable_at_all(self):
        """The notes the user deliberately captured must be searchable.

        `meeting_context` nests its body one level deeper than a caption or a
        transcript segment. Reading only the outer level found nothing and
        raised nothing — consultation simply behaved as though the user had
        never taken a note, which is the one failure the feature cannot have.
        """
        with temp_dir() as root:
            journal = make_journal(root, MEETING_A)
            append(journal, "meeting_context",
                   context_note("改用新的供应商", kind="decision", offset_ms=4000))

            hits = search(root, "供应商")

            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0].text, "改用新的供应商")
            self.assertEqual(hits[0].kind, "decision")
            self.assertEqual(hits[0].media_offset_ms, 4000,
                             "the citation must seek to where the note was taken")

    def test_captions_step_aside_once_the_real_transcript_exists(self):
        # Otherwise every sentence is returned twice and the rough live wording
        # competes with the accurate one.
        with temp_dir() as root:
            journal = make_journal(root, MEETING_A)
            append(journal, "live_caption",
                   {"segment_id": str(uuid.uuid4()), "revision": 1,
                    "media_offset_ms": 1000, "text": "改用新供应商"})
            append(journal, "final_transcript_segment",
                   segment("改用新供应商", start=1000))
            hits = search(root, "供应商")
            self.assertEqual([hit.source for hit in hits], ["final_transcript_segment"])

    def test_captions_are_searchable_while_the_meeting_is_still_running(self):
        with temp_dir() as root:
            journal = make_journal(root, MEETING_A)
            append(journal, "live_caption",
                   {"segment_id": str(uuid.uuid4()), "revision": 1,
                    "media_offset_ms": 1000, "text": "改用新供应商"})
            hits = search(root, "供应商")
            self.assertEqual([hit.source for hit in hits], ["live_caption"])

    def test_an_unreadable_meeting_does_not_break_the_rest_of_the_library(self):
        with temp_dir() as root:
            broken = make_journal(root, MEETING_A)
            broken.events_path.write_bytes(b"{ not json\n")
            good = make_journal(root, MEETING_B)
            append(good, "final_transcript_segment", segment("供应商合同", start=1000))
            hits = search(root, "供应商")
            self.assertEqual([hit.meeting_id for hit in hits], [MEETING_B])

    def test_repeating_a_search_returns_the_same_order(self):
        # A citation the user followed once has to still resolve to the same
        # passage the next time they ask.
        with temp_dir() as root:
            journal = make_journal(root, MEETING_A)
            for index in range(5):
                append(journal, "final_transcript_segment",
                       segment("供应商合同条款", start=index * 1000))
            first = [(hit.meeting_id, hit.seq) for hit in search(root, "供应商合同")]
            second = [(hit.meeting_id, hit.seq) for hit in search(root, "供应商合同")]
            self.assertEqual(first, second)

    def test_an_empty_query_matches_nothing_rather_than_everything(self):
        with temp_dir() as root:
            journal = make_journal(root, MEETING_A)
            append(journal, "final_transcript_segment", segment("任何内容", start=0))
            self.assertEqual(search(root, "   "), [])

    def test_the_limit_is_respected(self):
        with temp_dir() as root:
            journal = make_journal(root, MEETING_A)
            for index in range(20):
                append(journal, "final_transcript_segment",
                       segment(f"供应商第{index}次沟通", start=index * 1000))
            self.assertEqual(len(search(root, "供应商", limit=5)), 5)


def excerpt(text: str, *, meeting: str = MEETING_A, offset: int = 1000) -> Excerpt:
    return Excerpt(
        meeting_id=meeting,
        event_id=str(uuid.uuid4()),
        seq=1,
        source="final_transcript_segment",
        media_offset_ms=offset,
        text=text,
        score=1.0,
    )


class EvidenceTests(unittest.TestCase):
    def test_labels_are_positional_and_start_at_one(self):
        items = build_evidence([excerpt("甲"), excerpt("乙")])
        self.assertEqual([item.ref for item in items], ["E1", "E2"])

    def test_evidence_is_capped(self):
        items = build_evidence([excerpt(str(index)) for index in range(50)])
        self.assertEqual(len(items), consultation.MAX_EVIDENCE)

    def test_rendered_evidence_carries_the_meeting_and_a_timecode(self):
        rendered = render_evidence(build_evidence([excerpt("改用新供应商", offset=125000)]))
        self.assertIn("[E1]", rendered)
        self.assertIn(MEETING_A, rendered)
        self.assertIn("00:02:05", rendered)


class ConsultTests(unittest.TestCase):
    def test_a_question_with_no_evidence_is_answered_honestly_without_a_model(self):
        def explode(*_args):
            raise AssertionError("the model must not be asked with no evidence")

        result = consult({}, "我们决定了什么", excerpts=[], ask=explode)
        self.assertFalse(result["grounded"])
        self.assertEqual(result["citations"], [])
        self.assertEqual(result["evidence"], [])

    def test_a_cited_answer_resolves_its_citations_to_playable_passages(self):
        def reply(_config, _system, _user):
            return '{"answer": "改用了新供应商 [E1]", "citations": ["E1"]}'

        result = consult(
            {}, "供应商定了吗",
            excerpts=[excerpt("我们决定改用新的供应商", offset=125000)],
            ask=reply,
        )
        self.assertTrue(result["grounded"])
        self.assertEqual(len(result["citations"]), 1)
        self.assertEqual(result["citations"][0]["mediaOffsetMs"], 125000)
        self.assertEqual(result["citations"][0]["meetingId"], MEETING_A)

    def test_an_invented_citation_is_reported_and_the_answer_is_not_grounded(self):
        # The failure this whole module exists to catch: a label that does not
        # exist reads exactly like one that does.
        def reply(_config, _system, _user):
            return '{"answer": "上季度已经批准了 [E9]", "citations": ["E9"]}'

        result = consult({}, "批准了吗", excerpts=[excerpt("无关内容")], ask=reply)
        self.assertFalse(result["grounded"])
        self.assertEqual(result["unsupportedRefs"], ["E9"])
        self.assertEqual(result["citations"], [])

    def test_a_partly_invented_citation_still_refuses_to_call_itself_grounded(self):
        def reply(_config, _system, _user):
            return '{"answer": "A [E1] 而且 B [E7]", "citations": ["E1", "E7"]}'

        result = consult({}, "问题", excerpts=[excerpt("A 的依据")], ask=reply)
        self.assertFalse(result["grounded"])
        self.assertEqual(result["unsupportedRefs"], ["E7"])
        self.assertEqual(len(result["citations"]), 1)

    def test_an_uncited_answer_is_not_grounded(self):
        def reply(_config, _system, _user):
            return '{"answer": "大概是批准了吧", "citations": []}'

        result = consult({}, "批准了吗", excerpts=[excerpt("无关内容")], ask=reply)
        self.assertFalse(result["grounded"])

    def test_inline_markers_count_even_when_the_array_forgot_them(self):
        def reply(_config, _system, _user):
            return '{"answer": "改用新供应商 [E1]", "citations": []}'

        result = consult({}, "问题", excerpts=[excerpt("改用新供应商")], ask=reply)
        self.assertTrue(result["grounded"])
        self.assertEqual([c["ref"] for c in result["citations"]], ["E1"])

    def test_a_fenced_json_reply_is_understood(self):
        def reply(_config, _system, _user):
            return '```json\n{"answer": "是 [E1]", "citations": ["E1"]}\n```'

        result = consult({}, "问题", excerpts=[excerpt("依据")], ask=reply)
        self.assertTrue(result["grounded"])

    def test_a_prose_reply_degrades_to_its_inline_citations(self):
        def reply(_config, _system, _user):
            return "根据记录，供应商已经确定 [E1]。"

        result = consult({}, "问题", excerpts=[excerpt("供应商已确定")], ask=reply)
        self.assertTrue(result["grounded"])
        self.assertEqual([c["ref"] for c in result["citations"]], ["E1"])

    def test_the_evidence_is_returned_so_a_citation_resolves_against_this_answer(self):
        def reply(_config, _system, _user):
            return '{"answer": "是 [E1]", "citations": ["E1"]}'

        result = consult({}, "问题", excerpts=[excerpt("甲"), excerpt("乙")], ask=reply)
        self.assertEqual([item["ref"] for item in result["evidence"]], ["E1", "E2"])

    def test_an_empty_question_is_refused(self):
        with self.assertRaises(ConsultationError):
            consult({}, "   ", excerpts=[excerpt("甲")], ask=lambda *_: "")

    def test_an_oversized_question_is_refused(self):
        with self.assertRaises(ConsultationError):
            consult({}, "问" * 500, excerpts=[excerpt("甲")], ask=lambda *_: "")

    def test_searching_requires_somewhere_to_search(self):
        with self.assertRaises(ConsultationError):
            consult({}, "问题", ask=lambda *_: "")

    def test_consulting_the_journals_end_to_end(self):
        captured = {}

        def reply(_config, _system, user):
            captured["prompt"] = user
            return '{"answer": "改用新供应商 [E1]", "citations": ["E1"]}'

        with temp_dir() as root:
            journal = make_journal(root, MEETING_A)
            append(journal, "final_transcript_segment",
                   segment("我们决定改用新的供应商", start=125000))
            result = consult({}, "供应商", state_dir=root, ask=reply)
            self.assertTrue(result["grounded"])
            self.assertIn("供应商", captured["prompt"])
            self.assertEqual(result["citations"][0]["mediaOffsetMs"], 125000)


if __name__ == "__main__":
    unittest.main()
