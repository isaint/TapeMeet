"""The fast transcription path reporting its own health.

`transcription-metrics-v1` and `transcription-error-v1` had a macOS producer
for the realtime path and none at all for the fast one, so a queued job that
was throttled, rejected or dropped left nothing in the meeting it belonged to.
These tests pin the producer, and — more importantly — pin the three things
that make it safe to run on every job:

- it can never fail a job,
- it can never file one path's numbers under the other path's name, and
- it can never attribute a failure to a provider the contract does not name.

Every test writes into a scratch directory. No test may ever touch a real
Obsidian vault, recording, voiceprint or credential.
"""

from __future__ import annotations

import json
import shutil
import sys
import unittest
import uuid
from contextlib import contextmanager
from pathlib import Path

from transcription_queue import core, observability
from transcription_queue.meeting_journal import MeetingJournal
from tests._scratch import scratch_dir

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = scratch_dir(ROOT / ".test-scratch")

CONTRACTS_TESTS = ROOT.parents[0] / "contracts" / "tests"
if str(CONTRACTS_TESTS) not in sys.path:
    sys.path.insert(0, str(CONTRACTS_TESTS))

# The contract suite owns the canonical hand-written validator. Importing it
# rather than restating it means a schema change breaks this producer, which is
# the entire point of having a contract.
from test_transcription_contracts import (  # noqa: E402
    _validate_transcription_error,
    _validate_transcription_metrics,
)

MEETING = "4f1c8a52-6d31-4b0e-9c77-0e2a5b8d3f41"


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


def open_journal(state_dir: Path) -> MeetingJournal:
    """A journal that exists, the way `POST /v1/meetings` would have made it."""
    journal = MeetingJournal(state_dir, MEETING)
    journal.meeting_root.mkdir(parents=True, exist_ok=True)
    return journal


def events_of(journal: MeetingJournal) -> list[dict]:
    return journal.validate().events


def record(state_dir: Path, *, provider: str = "azure_speech",
           meeting_id: str | None = MEETING, attempt: int = 0,
           error: BaseException | None = None,
           tally: observability.FastPathTally | None = None) -> list[str]:
    return observability.record_fast_attempt(
        state_dir,
        meeting_id,
        provider,
        tally=tally or observability.FastPathTally(),
        attempt=attempt,
        started_at="2026-08-24T09:00:00+00:00",
        ended_at="2026-08-24T09:04:00+00:00",
        error=error,
    )


class WindowTests(unittest.TestCase):
    """Which failures a report is allowed to count."""

    def test_throttling_and_service_failures_are_counted_separately(self):
        with observability.fast_path_window() as tally:
            core.classify_http(429, "slow down")
            core.classify_http(429, "slow down")
            core.classify_http(503, "unavailable")
            core.classify_http(500, "boom")
        self.assertEqual((tally.retry_429, tally.retry_5xx), (2, 2))

    def test_a_rejected_credential_is_not_a_throttle_or_an_outage(self):
        with observability.fast_path_window() as tally:
            core.classify_http(401, "bad key")
            core.classify_http(404, "no such deployment")
        self.assertEqual((tally.retry_429, tally.retry_5xx), (0, 0))

    def test_failures_outside_a_job_belong_to_nobody(self):
        # A token minted for a *realtime* session goes through the same HTTP
        # funnel. Counting it would put realtime health in a fast report, which
        # is the one thing the schema exists to prevent.
        core.classify_http(429, "slow down")
        with observability.fast_path_window() as tally:
            pass
        self.assertEqual(tally.retry_429, 0)

    def test_one_window_cannot_see_another_windows_failures(self):
        with observability.fast_path_window() as outer:
            with observability.fast_path_window() as inner:
                core.classify_http(429, "slow down")
            core.classify_http(500, "boom")
        self.assertEqual((inner.retry_429, inner.retry_5xx), (1, 0))
        self.assertEqual((outer.retry_429, outer.retry_5xx), (0, 1))


class ErrorCodeTests(unittest.TestCase):
    """Attribution travels on the exception, never on its wording."""

    def test_http_statuses_map_onto_the_contracts_classes(self):
        for status, expected in [
            (401, "auth"), (403, "auth"), (408, "network"),
            (413, "audio_format"), (415, "audio_format"),
            (429, "rate_limited"), (500, "service"), (503, "service"),
        ]:
            with self.subTest(status=status):
                self.assertEqual(
                    observability.error_code_for(core.classify_http(status, "x")),
                    expected,
                )

    def test_an_unattributed_failure_says_so_rather_than_guessing(self):
        # `internal` is a true statement about this build. A plausible guess is
        # worse, because an operator would act on it.
        self.assertEqual(
            observability.error_code_for(core.PermanentError("audio is missing")),
            "internal",
        )
        self.assertEqual(observability.error_code_for(RuntimeError("?")), "internal")

    def test_a_credential_failure_is_attributed_wherever_it_was_raised(self):
        # Every failure inside `auth_headers` is about obtaining a credential,
        # whichever module raised it, so an operator reading the journal is
        # sent to the settings pane instead of to the logs.
        original = core._resolve_auth_headers
        core._resolve_auth_headers = lambda *a, **k: (_ for _ in ()).throw(
            core.PermanentError("azure_speech API key unavailable")
        )
        try:
            with self.assertRaises(core.PermanentError) as caught:
                core.auth_headers({}, "azure_speech", "azure_speech")
        finally:
            core._resolve_auth_headers = original
        self.assertEqual(observability.error_code_for(caught.exception), "auth")

    def test_a_specific_attribution_survives_the_credential_funnel(self):
        original = core._resolve_auth_headers
        core._resolve_auth_headers = lambda *a, **k: (_ for _ in ()).throw(
            core.classify_http(429, "slow down")
        )
        try:
            with self.assertRaises(core.ProviderError) as caught:
                core.auth_headers({}, "azure_speech", "azure_speech")
        finally:
            core._resolve_auth_headers = original
        self.assertEqual(observability.error_code_for(caught.exception), "rate_limited")


class RecordTests(unittest.TestCase):
    """What actually reaches the meeting journal."""

    def test_a_successful_job_reports_a_fast_only_window(self):
        with temp_dir() as root:
            journal = open_journal(root)
            tally = observability.FastPathTally()
            tally.retry_429 = 2
            tally.retry_5xx = 1
            self.assertEqual(record(root, tally=tally), ["transcription_metrics"])

            events = events_of(journal)
            self.assertEqual([e["event_type"] for e in events],
                             ["transcription_metrics"])
            payload = events[0]["payload"]
            _validate_transcription_metrics(payload, MEETING)
            self.assertEqual(payload["path"], "fast")
            # The schema forbids both blocks in one report so path health can
            # never be averaged together and used to justify a silent fallback.
            self.assertNotIn("realtime", payload)
            self.assertEqual(payload["fast"]["failure_rate"], 0.0)
            self.assertEqual(payload["fast"]["retry_count_429"], 2)
            self.assertEqual(payload["fast"]["retry_count_5xx"], 1)

    def test_a_failed_job_reports_the_failure_beside_the_window(self):
        with temp_dir() as root:
            journal = open_journal(root)
            landed = record(root, error=core.classify_http(429, "slow down"))
            self.assertEqual(landed,
                             ["transcription_metrics", "transcription_error"])

            events = events_of(journal)
            metrics, failure = events[0]["payload"], events[1]["payload"]
            _validate_transcription_metrics(metrics, MEETING)
            _validate_transcription_error(failure, MEETING)
            self.assertEqual(metrics["fast"]["failure_rate"], 1.0)
            self.assertEqual(failure["code"], "rate_limited")
            self.assertEqual(failure["path"], "fast")
            # The journal and the queue must never disagree about whether this
            # was worth another attempt.
            self.assertTrue(failure["retryable"])

    def test_a_permanent_failure_is_reported_as_not_retryable(self):
        with temp_dir() as root:
            journal = open_journal(root)
            record(root, error=core.classify_http(404, "no such deployment"))
            failure = events_of(journal)[1]["payload"]
            _validate_transcription_error(failure, MEETING)
            self.assertFalse(failure["retryable"])

    def test_an_imported_recording_has_no_meeting_to_report_to(self):
        with temp_dir() as root:
            self.assertEqual(record(root, meeting_id=None), [])
            self.assertFalse((root / "meeting-journal").exists())

    def test_a_stale_meeting_id_is_not_conjured_into_a_meeting(self):
        with temp_dir() as root:
            self.assertEqual(record(root), [])
            self.assertFalse((root / "meeting-journal" / MEETING).exists())

    def test_a_provider_the_contract_cannot_name_is_not_misfiled(self):
        # A self-hosted LiteLLM gateway is not one of the three Azure providers
        # the enum lists, and blaming Azure for it would be a false statement.
        with temp_dir() as root:
            journal = open_journal(root)
            self.assertEqual(record(root, provider="litellm_speech"), [])
            self.assertEqual(events_of(journal), [])

    def test_the_runtime_provider_names_map_onto_the_contract_vocabulary(self):
        self.assertEqual(observability.contract_provider_id("aoai_transcription"),
                         "azure_openai_audio")
        self.assertIsNone(observability.contract_provider_id("litellm_speech"))
        self.assertIsNone(observability.contract_provider_id(None))

    def test_replaying_one_attempt_does_not_accumulate_reports(self):
        with temp_dir() as root:
            journal = open_journal(root)
            record(root, attempt=1, error=core.classify_http(500, "boom"))
            self.assertEqual(record(root, attempt=1,
                                    error=core.classify_http(500, "boom")), [])
            self.assertEqual(len(events_of(journal)), 2)

    def test_the_next_attempts_success_is_not_swallowed_as_a_duplicate(self):
        with temp_dir() as root:
            journal = open_journal(root)
            record(root, attempt=1, error=core.classify_http(500, "boom"))
            self.assertEqual(record(root, attempt=2), ["transcription_metrics"])
            rates = [e["payload"]["fast"]["failure_rate"] for e in events_of(journal)
                     if e["event_type"] == "transcription_metrics"]
            self.assertEqual(rates, [1.0, 0.0])

    def test_a_broken_journal_costs_the_report_not_the_job(self):
        with temp_dir() as root:
            journal = open_journal(root)
            journal.events_path.write_bytes(b"{not json at all\n")
            self.assertEqual(record(root), [])

    def test_a_providers_response_body_cannot_flood_the_journal(self):
        # The message is whatever the provider said. An unbounded one would be
        # appended to the user's meeting timeline verbatim.
        with temp_dir() as root:
            journal = open_journal(root)
            record(root, error=core.classify_http(500, "x" * 50_000))
            message = events_of(journal)[1]["payload"]["message"]
            self.assertEqual(len(message), 1000)


class ProcessJobReportingTests(unittest.TestCase):
    """The wrapper around publication, which is where the window is opened."""

    def _job(self, root: Path, meeting_id: str | None) -> dict:
        metadata = {"meetingId": meeting_id} if meeting_id else {}
        return {
            "id": 1,
            "attempts": 0,
            "source_hash": "a" * 64,
            "kind": "capture",
            "payload": json.dumps({"metadata": metadata}),
        }

    @contextmanager
    def _publishing(self, outcome):
        original = core._publish_job
        core._publish_job = outcome
        try:
            yield
        finally:
            core._publish_job = original

    def test_a_job_that_fails_is_the_job_whose_health_is_worth_having(self):
        # The report cannot live at the end of publication, because failure is
        # exactly the case that never reaches the end.
        with temp_dir() as root:
            journal = open_journal(root)
            provider = type("P", (), {"name": "azure_speech"})()
            boom = core.classify_http(503, "unavailable")

            def fail(*a, **k):
                raise boom

            with self._publishing(fail):
                with self.assertRaises(core.RetryableError):
                    core.process_job(self._job(root, MEETING),
                                     {"state_dir": str(root)}, provider)

            events = events_of(journal)
            self.assertEqual([e["event_type"] for e in events],
                             ["transcription_metrics", "transcription_error"])
            self.assertEqual(events[1]["payload"]["code"], "service")
            self.assertEqual(events[0]["payload"]["fast"]["failure_rate"], 1.0)

    def test_a_report_that_cannot_be_written_does_not_fail_the_job(self):
        with temp_dir() as root:
            open_journal(root)
            provider = type("P", (), {"name": "azure_speech"})()
            original = observability.record_fast_attempt
            observability.record_fast_attempt = lambda *a, **k: (
                _ for _ in ()
            ).throw(OSError("read-only state directory"))
            try:
                with self._publishing(lambda *a, **k: None):
                    core.process_job(self._job(root, MEETING),
                                     {"state_dir": str(root)}, provider)
            finally:
                observability.record_fast_attempt = original

    def test_publication_happens_before_anything_is_reported(self):
        # Ordering matters: a report written first would claim a success the
        # user's note had not yet earned.
        with temp_dir() as root:
            journal = open_journal(root)
            provider = type("P", (), {"name": "azure_speech"})()
            seen: list[str] = []

            def publish(*a, **k):
                seen.append("published")
                seen.append(str(len(events_of(journal))))

            with self._publishing(publish):
                core.process_job(self._job(root, MEETING),
                                 {"state_dir": str(root)}, provider)
            self.assertEqual(seen, ["published", "0"])
            self.assertEqual(len(events_of(journal)), 1)


if __name__ == "__main__":
    unittest.main()
