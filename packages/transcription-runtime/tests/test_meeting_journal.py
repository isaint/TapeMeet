import hashlib
import json
import multiprocessing as mp
import shutil
import threading
import unittest
import uuid
from pathlib import Path

from transcription_queue import meeting_journal as mj
from transcription_queue.meeting_journal import (
    COMMIT_FILE,
    JOURNAL_FOLDER,
    LOCK_FILE,
    JournalConflictError,
    JournalCorruptionError,
    JournalError,
    JournalValidationError,
    MeetingJournal,
    canonical_json_bytes,
    canonical_json_text,
    compute_record_hash,
)
from tests._scratch import scratch_dir


ROOT = Path(__file__).resolve().parents[1]
SCRATCH = scratch_dir(ROOT / ".test-scratch")
CANONICAL_FIXTURE = (
    ROOT.parent / "contracts" / "fixtures" / "meeting-event-v1-canonical.json"
)


def _hold_meeting_lock(state_workspace: str, meeting_id: str, release, queue) -> None:
    from transcription_queue.io_lock import SingleInstanceLock

    lock_path = Path(state_workspace) / JOURNAL_FOLDER / meeting_id / LOCK_FILE
    try:
        with SingleInstanceLock(
            lock_path, error_message="meeting journal is locked by another process"
        ):
            queue.put(("locked", None))
            # Held until the parent has finished proving the conflict. A fixed
            # sleep would make the assertion a race against the clock: on a
            # loaded machine the lock can lapse before the parent gets to
            # append, and the test would then fail for having been slow rather
            # than for the lock having failed to exclude anyone.
            release.wait(60)
    except Exception as exc:  # pragma: no cover - worker safety path
        queue.put(("error", repr(exc)))


class MeetingJournalTests(unittest.TestCase):
    def setUp(self):
        self.root = SCRATCH / uuid.uuid4().hex
        self.state = self.root / "state"
        self.state.mkdir(parents=True)
        self.meeting_id = str(uuid.uuid4())
        self.journal = MeetingJournal(self.state, self.meeting_id)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        if SCRATCH.exists() and not any(SCRATCH.iterdir()):
            SCRATCH.rmdir()

    def command(self, **overrides):
        payload = {
            "version": 1,
            "meeting_id": self.meeting_id,
            "command_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "event_type": "meeting.updated",
            "payload": {"title": "Weekly Product Sync"},
            "submitted_at": "2026-08-29T10:00:00+00:00",
        }
        payload.update(overrides)
        return payload

    def _commit_path(self, staging_id: str) -> Path:
        return self.journal.staging_root / staging_id / COMMIT_FILE

    def test_multiprocess_lock_rejects_second_writer_without_corruption(self):
        context = mp.get_context("spawn")
        queue = context.Queue()
        release = context.Event()
        holder = context.Process(
            target=_hold_meeting_lock,
            args=(str(self.state), self.meeting_id, release, queue),
        )
        holder.start()
        try:
            # `spawn` starts a bare interpreter that re-imports the package, so
            # this is generous: it is waiting on process startup, not on the
            # lock, and a short budget here just turns a busy machine into a
            # failure.
            status, detail = queue.get(timeout=60)
            self.assertEqual(status, "locked", detail)

            with self.assertRaises(JournalConflictError):
                self.journal.append_command(self.command(payload={"from": "parent"}))
        finally:
            release.set()
        holder.join(timeout=30)
        self.assertEqual(holder.exitcode, 0)

        appended = self.journal.append_command(self.command(payload={"from": "parent"}))
        self.assertEqual(appended["event"]["seq"], 1)
        report = self.journal.validate()
        self.assertEqual(len(report.events), 1)
        self.assertEqual(report.events[0]["seq"], 1)

    def test_duplicate_idempotency_requires_exact_command_semantics(self):
        key = str(uuid.uuid4())
        first = self.journal.append_command(
            self.command(idempotency_key=key, event_type="meeting.updated", payload={"title": "A"})
        )
        second = self.journal.append_command(
            self.command(idempotency_key=key, event_type="meeting.updated", payload={"title": "A"})
        )
        self.assertEqual(first["status"], "appended")
        self.assertEqual(second["status"], "duplicate")
        self.assertEqual(first["event"]["event_id"], second["event"]["event_id"])

        with self.assertRaises(JournalConflictError):
            self.journal.append_command(
                self.command(idempotency_key=key, event_type="meeting.updated", payload={"title": "B"})
            )
        with self.assertRaises(JournalConflictError):
            self.journal.append_command(
                self.command(idempotency_key=key, event_type="meeting.renamed", payload={"title": "A"})
            )

    def test_only_expected_seq_is_supported_cas(self):
        self.journal.append_command(self.command())
        with self.assertRaises(JournalConflictError):
            self.journal.append_command(self.command(expected_seq=0))
        with self.assertRaises(JournalValidationError):
            self.journal.append_command(self.command(expected_revision=1))
        result = self.journal.append_command(self.command(expected_seq=1))
        self.assertNotIn("revision", result["event"])
        self.assertEqual(result["event"]["seq"], 2)

    def test_tail_partial_line_recovers_only_last_fragment(self):
        self.journal.append_command(self.command())
        with self.journal.events_path.open("ab") as stream:
            stream.write(b"{\"tail\":\"partial\"")
        report = self.journal.recover()
        self.assertTrue(report.recovered_tail)
        self.assertEqual(len(report.events), 1)
        body = self.journal.events_path.read_bytes()
        self.assertTrue(body.endswith(b"\n"))
        self.assertEqual(body.count(b"\n"), 1)

    def test_middle_bad_json_line_fails_loud_and_quarantines_raw(self):
        self.journal.append_command(self.command())
        with self.journal.events_path.open("ab") as stream:
            stream.write(b"{\"broken\":\n")
        with self.assertRaises(JournalCorruptionError):
            self.journal.recover()
        quarantined = sorted(self.journal.quarantine_root.glob("*.events.ndjson"))
        reasons = sorted(self.journal.quarantine_root.glob("*.reason.txt"))
        markers = sorted(self.journal.quarantine_root.glob("*.blocked.json"))
        self.assertTrue(quarantined)
        self.assertTrue(reasons)
        self.assertTrue(markers)
        self.assertEqual(quarantined[-1].read_bytes(), self.journal.events_path.read_bytes())

    def test_quarantine_dedupes_same_corruption_by_raw_hash(self):
        self.journal.append_command(self.command())
        with self.journal.events_path.open("ab") as stream:
            stream.write(b"{\"broken\":\n")
        for _ in range(2):
            with self.assertRaises(JournalCorruptionError):
                self.journal.validate()
        quarantined = list(self.journal.quarantine_root.glob("*.events.ndjson"))
        markers = list(self.journal.quarantine_root.glob("*.blocked.json"))
        self.assertEqual(len(quarantined), 1)
        self.assertEqual(len(markers), 1)

    def test_appended_events_form_monotonic_seq_and_hash_chain(self):
        self.journal.append_command(self.command(payload={"step": 1}))
        self.journal.append_command(self.command(payload={"step": 2}))
        self.journal.append_command(self.command(payload={"step": 3}))
        report = self.journal.validate()
        self.assertFalse(report.recovered_tail)
        seqs = [event["seq"] for event in report.events]
        self.assertEqual(seqs, [1, 2, 3])
        prev = ""
        for event in report.events:
            self.assertEqual(event["prev_hash"], prev)
            self.assertEqual(event["record_hash"], compute_record_hash(event))
            prev = event["record_hash"]

    def test_seq_gap_breaks_chain_and_triggers_quarantine(self):
        self.journal.append_command(self.command(payload={"step": 1}))
        self.journal.append_command(self.command(payload={"step": 2}))
        lines = self.journal.events_path.read_text(encoding="utf-8").splitlines()
        first = json.loads(lines[0])
        second = json.loads(lines[1])
        second["seq"] = 3
        second["record_hash"] = compute_record_hash(second)
        mutated = canonical_json_text(first) + "\n" + canonical_json_text(second) + "\n"
        self.journal.events_path.write_text(mutated, encoding="utf-8", newline="\n")
        with self.assertRaises(JournalCorruptionError):
            self.journal.validate()
        self.assertTrue(list(self.journal.quarantine_root.glob("*.events.ndjson")))

    def test_rebuild_ignores_staging_without_commit_marker(self):
        self.journal.append_command(self.command())
        self.journal.append_command(self.command())
        staged = self.journal.stage_cutoff(2, base_state={"state": "draft"})
        self.assertEqual(self.journal.rebuild_commits(), [])
        manifest = self.journal.commit_staging(staged["staging_id"])
        commits = self.journal.rebuild_commits()
        self.assertEqual(len(commits), 1)
        self.assertEqual(commits[0]["payload_sha256"], manifest["payload_sha256"])

    def test_rebuild_orders_by_cutoff_seq_then_commit_revision(self):
        self.journal.append_command(self.command(payload={"step": 1}))
        self.journal.append_command(self.command(payload={"step": 2}))
        newer = self.journal.stage_cutoff(2, base_state={"snapshot": "newer"})
        m_newer = self.journal.commit_staging(newer["staging_id"])
        older = self.journal.stage_cutoff(1, base_state={"snapshot": "older"})
        m_older = self.journal.commit_staging(older["staging_id"])

        commits = self.journal.rebuild_commits()
        ordered = [(item["cutoff_seq"], item["commit_revision"]) for item in commits]
        self.assertEqual(
            ordered,
            [
                (m_older["cutoff_seq"], m_older["commit_revision"]),
                (m_newer["cutoff_seq"], m_newer["commit_revision"]),
            ],
        )

    def test_same_cutoff_with_forked_payload_conflicts(self):
        self.journal.append_command(self.command(payload={"step": 1}))
        a = self.journal.stage_cutoff(1, base_state={"base": "A"})
        self.journal.commit_staging(a["staging_id"])
        b = self.journal.stage_cutoff(1, base_state={"base": "B"})
        with self.assertRaises(JournalConflictError):
            self.journal.commit_staging(b["staging_id"])

    def test_rebuild_fails_loud_on_manifest_snapshot_mismatch(self):
        self.journal.append_command(self.command(payload={"step": 1}))
        staged = self.journal.stage_cutoff(1)
        manifest = self.journal.commit_staging(staged["staging_id"])
        commit_path = self._commit_path(staged["staging_id"])

        def mutated_copy(**changes):
            updated = dict(manifest)
            updated.update(changes)
            return updated

        bad_cases = [
            mutated_copy(cutoff_seq=0),
            mutated_copy(event_count=9),
            mutated_copy(meeting_id=str(uuid.uuid4())),
            mutated_copy(payload_sha256="0" * 64),
            mutated_copy(head_hash="0" * 64),
        ]
        for bad in bad_cases:
            with self.subTest(field=sorted(set(bad.items()) - set(manifest.items()))):
                commit_path.write_text(
                    canonical_json_text(bad) + "\n",
                    encoding="utf-8",
                    newline="\n",
                )
                with self.assertRaises(JournalError):
                    self.journal.rebuild_commits()
                commit_path.write_text(
                    canonical_json_text(manifest) + "\n",
                    encoding="utf-8",
                    newline="\n",
                )

    def test_canonical_hash_fixture_matches_runtime_hashing(self):
        fixture = json.loads(CANONICAL_FIXTURE.read_text(encoding="utf-8"))
        expected = fixture["record_hash"]
        fixture.pop("record_hash")
        digest = compute_record_hash(fixture)
        self.assertEqual(digest, expected)
        encoded = canonical_json_bytes(fixture)
        self.assertFalse(encoded.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\n", encoded)

    def test_concurrent_append_commands_are_serialized_in_process(self):
        worker_count = 16
        barrier = threading.Barrier(worker_count)
        errors = []
        results = []
        guard = threading.Lock()

        def worker(index: int) -> None:
            try:
                barrier.wait(timeout=5)
                result = self.journal.append_command(
                    self.command(payload={"worker": index})
                )
                with guard:
                    results.append(result["event"]["seq"])
            except Exception as exc:  # pragma: no cover - assertion path
                with guard:
                    errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=(index,), daemon=True)
            for index in range(worker_count)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertEqual(errors, [])
        self.assertEqual(len(results), worker_count)
        report = self.journal.validate()
        self.assertEqual(
            [event["seq"] for event in report.events],
            list(range(1, worker_count + 1)),
        )


class JournalScratchTestCase(unittest.TestCase):
    """Scratch-dir journal fixture shared by the focused suites below."""

    def setUp(self):
        self.root = SCRATCH / uuid.uuid4().hex
        self.state = self.root / "state"
        self.state.mkdir(parents=True)
        self.meeting_id = str(uuid.uuid4())
        self.journal = MeetingJournal(self.state, self.meeting_id)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        if SCRATCH.exists() and not any(SCRATCH.iterdir()):
            SCRATCH.rmdir()

    def command(self, **overrides):
        payload = {
            "version": 1,
            "meeting_id": self.meeting_id,
            "command_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "event_type": "meeting.updated",
            "payload": {"title": "Weekly Product Sync"},
            "submitted_at": "2026-08-29T10:00:00+00:00",
        }
        payload.update(overrides)
        return payload


class NonFiniteNumberTests(JournalScratchTestCase):
    """NaN/Infinity must surface as JournalError, never a bare ValueError.

    canonical_json_text serialises with allow_nan=False, so a non-finite float
    that reaches serialisation raises ValueError -- which is not a JournalError
    and therefore escapes every caller's error handling. The HTTP surface
    rejects these on parse; these cover direct library callers and journals
    that were hand-edited on disk.
    """

    def test_append_command_rejects_non_finite_in_payload(self):
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value):
                with self.assertRaises(JournalValidationError):
                    self.journal.append_command(
                        self.command(payload={"nested": {"score": value}})
                    )

    def test_append_command_rejects_non_finite_inside_a_list(self):
        with self.assertRaises(JournalValidationError):
            self.journal.append_command(
                self.command(payload={"series": [1.0, 2.0, float("inf")]})
            )

    def test_finite_floats_are_still_accepted(self):
        result = self.journal.append_command(
            self.command(payload={"confidence": 0.5, "big": 1e308})
        )
        self.assertEqual(result["event"]["payload"]["confidence"], 0.5)

    def test_non_finite_rejection_leaves_the_journal_untouched(self):
        self.journal.append_command(self.command(payload={"n": 1}))
        before = self.journal.events_path.read_bytes()
        with self.assertRaises(JournalValidationError):
            self.journal.append_command(self.command(payload={"n": float("nan")}))
        self.assertEqual(self.journal.events_path.read_bytes(), before)

    def test_hand_edited_non_finite_on_disk_is_a_journal_error_not_valueerror(self):
        self.journal.append_command(self.command(payload={"n": 1}))
        raw = self.journal.events_path.read_text(encoding="utf-8")
        # Canonical JSON has no space after the colon.
        self.assertIn('"n":1', raw)
        self.journal.events_path.write_text(
            raw.replace('"n":1', '"n":NaN'), encoding="utf-8"
        )
        with self.assertRaises(JournalError):
            self.journal.validate()


class QuarantinePayloadIntegrityTests(JournalScratchTestCase):
    """A quarantine marker must never certify bytes the payload does not have.

    The payload is written first and the marker last, so a crash between the
    two leaves a payload with no marker (safe, retried next time). The danger
    is the reverse: a payload left truncated by an earlier crash being kept
    because it merely *exists*, while a fresh marker certifies the digest of
    the bytes we meant to write. The evidence would then silently disagree
    with its own checksum.
    """

    def _corrupt_bytes(self):
        self.journal.append_command(self.command(payload={"n": 1}))
        return self.journal.events_path.read_bytes()

    def test_truncated_payload_from_an_earlier_crash_is_repaired(self):
        raw = self._corrupt_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        token = digest[:24]
        self.journal.quarantine_root.mkdir(parents=True, exist_ok=True)
        payload_path = self.journal.quarantine_root / f"{token}.events.ndjson"
        payload_path.write_bytes(b"truncated-from-an-earlier-crash")

        self.journal.quarantine("corrupt journal")

        marker_path = self.journal.quarantine_root / f"{token}.blocked.json"
        recorded = json.loads(marker_path.read_text(encoding="utf-8"))["raw_sha256"]
        actual = hashlib.sha256(payload_path.read_bytes()).hexdigest()
        self.assertEqual(
            actual, recorded,
            "quarantine marker certifies a digest the payload does not have",
        )
        self.assertEqual(payload_path.read_bytes(), raw)

    def test_repeated_quarantine_of_identical_bytes_is_stable(self):
        raw = self._corrupt_bytes()
        first = self.journal.quarantine("corrupt journal")
        second = self.journal.quarantine("corrupt journal")
        self.assertEqual(first, second)
        self.assertEqual(second.read_bytes(), raw)

    def test_marker_is_absent_while_the_payload_is_being_replaced(self):
        raw = self._corrupt_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        token = digest[:24]
        self.journal.quarantine_root.mkdir(parents=True, exist_ok=True)
        payload_path = self.journal.quarantine_root / f"{token}.events.ndjson"
        marker_path = self.journal.quarantine_root / f"{token}.blocked.json"
        payload_path.write_bytes(b"stale")
        marker_path.write_text('{"raw_sha256": "stale"}', encoding="utf-8")

        seen = {}
        real = mj._atomic_write_bytes

        def spy(data, destination):
            seen["marker_present_during_payload_write"] = marker_path.exists()
            return real(data, destination)

        mj._atomic_write_bytes = spy
        try:
            self.journal.quarantine("corrupt journal")
        finally:
            mj._atomic_write_bytes = real
        self.assertFalse(
            seen.get("marker_present_during_payload_write", True),
            "a stale marker outlived the payload it certifies",
        )


if __name__ == "__main__":
    unittest.main()


class QuarantineFailureReportingTests(JournalScratchTestCase):
    """Corruption and a failed quarantine are two different facts.

    A quarantine failure must never replace the corruption signal: the client
    still has to enter manual recovery. But it must not be silent either --
    an operator told "this journal is untrustworthy, recover it by hand"
    needs to know whether the corrupt bytes were actually preserved for them
    to look at, or lost. Losing the evidence is exactly the case where a
    human most needs to be told before they start deleting things.
    """

    def _corrupt_the_journal(self):
        self.journal.append_command(self.command(payload={"n": 1}))
        raw = self.journal.events_path.read_bytes()
        self.journal.events_path.write_bytes(raw.replace(b'"n":1', b'"n":2'))

    def test_successful_quarantine_reports_evidence_preserved(self):
        self._corrupt_the_journal()
        with self.assertRaises(JournalCorruptionError) as ctx:
            self.journal.validate()
        self.assertFalse(
            ctx.exception.quarantine_failed,
            "a working quarantine must not claim the evidence was lost",
        )

    def test_failed_quarantine_still_raises_corruption(self):
        self._corrupt_the_journal()
        self.journal.quarantine_root.parent.mkdir(parents=True, exist_ok=True)
        self.journal.quarantine_root.write_bytes(b"not-a-directory")
        with self.assertRaises(JournalCorruptionError) as ctx:
            self.journal.validate()
        self.assertTrue(
            ctx.exception.quarantine_failed,
            "a failed quarantine must be reported, not swallowed",
        )

    def test_quarantine_failure_does_not_leak_the_path(self):
        self._corrupt_the_journal()
        self.journal.quarantine_root.parent.mkdir(parents=True, exist_ok=True)
        self.journal.quarantine_root.write_bytes(b"not-a-directory")
        with self.assertRaises(JournalCorruptionError) as ctx:
            self.journal.validate()
        self.assertNotIn(str(self.root), str(ctx.exception))
