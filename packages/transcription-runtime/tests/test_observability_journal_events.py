"""Observability events must not corrupt the meeting record they live in.

The realtime caption path writes `transcription_metrics` and
`transcription_error` events into the same append-only meeting journal that
carries notes, captions and transcript segments. Those two event types are
produced by the macOS client, whose own tests stub the HTTP layer — so nothing
on the Python side had ever seen one.

That is the gap these tests close. The journal deliberately accepts an open
vocabulary of event types, which is what lets a client add observability
without a journal migration; the risk it creates is the opposite one, that an
unrecognised event reaches the materializer and either crashes it or leaks
operational telemetry into the user's Obsidian note. Health data about a
socket is not something the user asked to have written into their meeting
minutes.

Every test writes into a scratch directory. No test may ever touch a real
Obsidian vault, recording, voiceprint or credential.
"""

import unittest
import uuid

from transcription_queue import vault_materializer as vm

from tests.test_vault_materializer import MaterializerTestCase


def _metrics_payload(meeting_id: str) -> dict:
    """A realtime `transcription-metrics-v1` body, matching the contract."""
    return {
        "version": 1,
        "meeting_id": meeting_id,
        "provider_id": "azure_speech",
        "path": "realtime",
        "window_started_at": "2024-06-01T10:00:00+00:00",
        "window_ended_at": "2024-06-01T10:05:00+00:00",
        "realtime": {
            "first_token_latency_ms": 300,
            "final_latency_ms": 900,
            "reconnect_attempts": 2,
            "reconnect_successes": 1,
            "dropped_frame_rate": 0.02,
        },
    }


def _error_payload(meeting_id: str) -> dict:
    """A realtime `transcription-error-v1` body, matching the contract."""
    return {
        "version": 1,
        "meeting_id": meeting_id,
        "provider_id": "azure_speech",
        "path": "realtime",
        "code": "network",
        "retryable": True,
        "message": "socket closed by peer",
        "occurred_at": "2024-06-01T10:03:00+00:00",
    }


class ObservabilityEventJournalTests(MaterializerTestCase):
    def test_journal_accepts_observability_events_and_stays_verifiable(self):
        """A metrics event must not break the journal's hash chain.

        Each event links to the previous record's hash, so an event type the
        journal did not anticipate would, if it were mishandled, break
        verification for every note appended after it — losing the user's
        meeting record to protect a latency number.
        """
        self.quick_note("改用新供应商", kind="decision")
        self.append("transcription_metrics", _metrics_payload(self.meeting_id))
        self.append("transcription_error", _error_payload(self.meeting_id))
        self.quick_note("下周确认价格", offset_ms=5000)

        report = self.journal.validate()

        self.assertFalse(report.recovered_tail)
        self.assertEqual(
            [event["event_type"] for event in report.events],
            ["meeting_context", "transcription_metrics",
             "transcription_error", "meeting_context"],
        )
        self.assertEqual([event["seq"] for event in report.events], [1, 2, 3, 4])
        for previous, current in zip(report.events, report.events[1:]):
            self.assertEqual(current["prev_hash"], previous["record_hash"])

    def test_observability_events_are_not_rendered_into_the_note(self):
        """Telemetry stays out of the user's meeting minutes.

        The materializer renders by recognising event types, so an unknown one
        is skipped — this pins that behaviour rather than leaving it to be
        rediscovered when a socket error appears in someone's notes.
        """
        self.quick_note("改用新供应商", kind="decision")
        self.append("transcription_metrics", _metrics_payload(self.meeting_id))
        self.append("transcription_error", _error_payload(self.meeting_id))

        sections = vm.render_sections(
            self.journal.validate().events, self.target,
            meeting_id=self.meeting_id,
        )

        rendered = "\n".join(sections.values())
        self.assertIn("改用新供应商", rendered)
        for leak in ("azure_speech", "dropped_frame_rate", "reconnect_attempts",
                     "socket closed by peer", "transcription_metrics"):
            self.assertNotIn(leak, rendered,
                             f"operational telemetry leaked into the note: {leak}")

    def test_a_meeting_of_only_observability_events_renders_nothing(self):
        """A meeting where captions failed outright still renders cleanly.

        This is the case the error event exists to describe, so it is exactly
        the case where the materializer must not produce a note made entirely
        of diagnostics. The runtime's own marker block is still emitted — that
        is the frame the user's note is merged into, not content.
        """
        self.append("transcription_error", _error_payload(self.meeting_id))

        sections = vm.render_sections(
            self.journal.validate().events, self.target,
            meeting_id=self.meeting_id,
        )

        rendered = "\n".join(sections.values())
        for leak in ("azure_speech", "socket closed by peer", "network"):
            self.assertNotIn(leak, rendered)
        self.assertNotIn("## 会议记录", rendered,
                         "a meeting of pure diagnostics has no content section")

    def test_observability_events_are_not_searchable_as_meeting_content(self):
        """Consultation must not cite a latency report as something said.

        `/v1/consult` retrieves from the journal, so an event type it did not
        filter out would become quotable evidence — and a citation pointing at
        a metrics blob is worse than no citation, because it looks real.
        """
        from transcription_queue import meeting_search

        self.quick_note("改用新供应商", kind="decision")
        self.append("transcription_metrics", _metrics_payload(self.meeting_id))
        self.append("transcription_error", _error_payload(self.meeting_id))

        hits = meeting_search.search(self.state, "azure_speech socket 供应商")

        self.assertTrue(hits, "the decision itself must still be retrievable")
        for hit in hits:
            self.assertEqual(hit.source, "meeting_context")


class ObservabilityEventIsolationTests(MaterializerTestCase):
    def test_a_malformed_observability_event_does_not_hide_the_notes(self):
        """A client bug in telemetry must not cost the user their notes.

        The observability path is the least important thing in the journal, so
        it is the one that must fail smallest.
        """
        self.quick_note("改用新供应商", kind="decision")
        self.append("transcription_metrics", {"version": 1, "meeting_id": self.meeting_id})
        self.quick_note("下周确认价格", offset_ms=5000)

        sections = vm.render_sections(
            self.journal.validate().events, self.target,
            meeting_id=self.meeting_id,
        )

        rendered = "\n".join(sections.values())
        self.assertIn("改用新供应商", rendered)
        self.assertIn("下周确认价格", rendered)


class FastPathObservabilityIsolationTests(MaterializerTestCase):
    """The same guarantees, for the events the runtime itself now writes.

    Until the fast path had a producer, everything above was about a payload
    only the macOS client could ever create — so a Python-side regression could
    not be observed. `transcription_queue.observability` writes into this exact
    journal on every linked job, which makes these the events most likely to be
    in a real user's meeting, and the ones whose leak would be most visible.
    """

    def test_a_real_fast_path_report_stays_out_of_the_note(self):
        from transcription_queue import observability

        self.quick_note("改用新供应商", kind="decision")
        tally = observability.FastPathTally()
        tally.retry_429 = 3
        landed = observability.record_fast_attempt(
            self.state, self.meeting_id, "azure_speech",
            tally=tally, attempt=0,
            started_at="2026-08-24T09:00:00+00:00",
            ended_at="2026-08-24T09:04:00+00:00",
            error=RuntimeError("provider refused the upload"),
        )
        self.assertEqual(landed, ["transcription_metrics", "transcription_error"])

        sections = vm.render_sections(
            self.journal.validate().events, self.target,
            meeting_id=self.meeting_id,
        )

        rendered = "\n".join(sections.values())
        self.assertIn("改用新供应商", rendered)
        for leak in ("azure_speech", "retry_count_429",
                     "provider refused the upload", "transcription_metrics"):
            self.assertNotIn(leak, rendered,
                             f"fast-path telemetry leaked into the note: {leak}")


if __name__ == "__main__":
    unittest.main()
