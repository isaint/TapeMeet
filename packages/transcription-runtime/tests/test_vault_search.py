"""G7 + G14: searching the user's own notes, not just this app's output.

Nothing here touches a real vault. Every test builds a throwaway tree under
`.test-scratch/` and points `note_targets` at it (hard constraint 4).
"""

from __future__ import annotations

import json
import shutil
import sys
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from transcription_queue import vault_search  # noqa: E402
from transcription_queue.consultation import (  # noqa: E402
    MAX_EVIDENCE,
    VAULT_EVIDENCE_SHARE,
    build_evidence,
    consult,
    gather_evidence,
    render_evidence,
)
from transcription_queue.meeting_search import Excerpt  # noqa: E402
from transcription_queue.vault_search import (  # noqa: E402
    MAX_NOTES_SCANNED,
    NOTE_SUFFIXES,
    SKIPPED_DIR_NAMES,
    VAULT_SOURCE,
    iter_notes,
    search_vault,
    vault_roots,
)

SCRATCH = Path(__file__).resolve().parents[1] / ".test-scratch"


class _VaultCase(unittest.TestCase):
    """A disposable vault, never the user's."""

    def setUp(self):
        self.root = SCRATCH / uuid.uuid4().hex
        self.vault = self.root / "vault"
        self.vault.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def note(self, relative: str, body: str) -> Path:
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        return path

    def config(self, **extra) -> dict:
        return {"vault_root": str(self.vault), **extra}


class RootResolutionTests(_VaultCase):
    def test_legacy_vault_root_is_searchable(self):
        roots = vault_roots(self.config())
        self.assertEqual(1, len(roots), "no root was resolved")
        self.assertEqual(self.vault.resolve(), roots[0][1])

    def test_note_targets_are_honoured_not_an_assumed_obsidian_path(self):
        other = self.root / "logseq-graph"
        other.mkdir()
        config = {
            "note_targets": [
                {"id": "default", "kind": "obsidian", "location": str(self.vault)},
                {"id": "graph", "kind": "logseq", "location": str(other)},
            ],
            "default_note_target": "default",
        }
        roots = vault_roots(config)
        self.assertEqual(2, len(roots))
        self.assertEqual({self.vault.resolve(), other.resolve()},
                         {path for _, path in roots})

    def test_existing_file_target_scans_only_that_file(self):
        """Its `root` is the document's parent folder — for someone who pointed
        the app at `~/notes.md` that is their home directory."""
        document = self.note("journal.md", "# journal\n")
        config = {"note_targets": [
            {"id": "default", "kind": "existing_file", "location": str(document)}]}
        roots = vault_roots(config)
        self.assertEqual(1, len(roots))
        self.assertEqual(document.resolve(), roots[0][1])

    def test_no_configured_target_is_empty_not_an_error(self):
        self.assertEqual([], vault_roots({}))


class ScanBoundTests(_VaultCase):
    def test_only_markdown_is_opened(self):
        self.note("keep.md", "vendor contract terms\n")
        (self.vault / "secrets.txt").write_text("vendor contract terms\n", encoding="utf-8")
        (self.vault / "photo.png").write_bytes(b"\x89PNG vendor")
        found = sorted(path.name for path in iter_notes(self.vault, budget=50))
        self.assertEqual(["keep.md"], found)
        self.assertTrue(all(name.endswith(NOTE_SUFFIXES) for name in found))

    def test_attachments_are_not_rescanned_as_notes(self):
        """`/v1/search` already returns them through the job table; indexing
        them here would return every transcript hit twice."""
        self.note("_attachments/meeting.transcript.md", "vendor contract\n")
        self.note("meeting.md", "vendor contract\n")
        found = [path.name for path in iter_notes(self.vault, budget=50)]
        self.assertEqual(["meeting.md"], found)
        self.assertIn("_attachments", SKIPPED_DIR_NAMES)

    def test_symlinks_out_of_the_vault_are_not_followed(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "private.md").write_text("vendor contract secret\n", encoding="utf-8")
        link = self.vault / "escape"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        self.note("inside.md", "vendor contract\n")
        found = [path.name for path in iter_notes(self.vault, budget=50)]
        self.assertEqual(["inside.md"], found, "the scan escaped the vault root")

    def test_budget_is_enforced(self):
        for index in range(12):
            self.note(f"note-{index:02d}.md", "vendor contract\n")
        found = list(iter_notes(self.vault, budget=5))
        self.assertEqual(5, len(found))

    def test_truncation_is_reported_rather_than_hidden(self):
        for index in range(8):
            self.note(f"note-{index:02d}.md", "vendor contract renewal\n")
        hits, report = search_vault(self.config(), "vendor contract", max_notes=3)
        self.assertTrue(hits, "nothing matched, so truncation was not measured")
        self.assertEqual(3, report.notes_scanned)
        self.assertTrue(report.truncated)

    def test_a_complete_scan_does_not_claim_truncation(self):
        self.note("only.md", "vendor contract renewal\n")
        hits, report = search_vault(self.config(), "vendor contract")
        self.assertTrue(hits)
        self.assertFalse(report.truncated)
        self.assertEqual(MAX_NOTES_SCANNED, vault_search.MAX_NOTES_SCANNED)

    def test_overlapping_roots_do_not_double_report(self):
        inner = self.vault / "team"
        inner.mkdir()
        (inner / "vendor.md").write_text("vendor contract renewal\n", encoding="utf-8")
        config = {"note_targets": [
            {"id": "default", "kind": "folder", "location": str(self.vault)},
            {"id": "team", "kind": "folder", "location": str(inner)},
        ]}
        hits, _ = search_vault(config, "vendor contract")
        self.assertEqual(1, len(hits), [hit.note_path for hit in hits])


class RankingTests(_VaultCase):
    def test_a_note_the_app_never_produced_is_findable(self):
        """The whole point of G14: the old handler could only find text this
        app had transcribed."""
        self.note("30 Notes/vendor.md", "# Vendor\n\n供应商合同续签的决定是延期到第三季度。\n")
        hits, report = search_vault(self.config(), "供应商合同")
        self.assertEqual(1, report.notes_matched)
        self.assertTrue(hits)
        self.assertEqual("30 Notes/vendor.md", hits[0].note_path)
        self.assertIn("供应商合同", hits[0].text)

    def test_the_matched_line_is_returned_not_the_whole_note(self):
        body = "# Long\n\n" + "\n".join(f"filler line {n}" for n in range(200))
        body += "\n关于供应商合同的结论在这里。\n"
        self.note("long.md", body)
        hits, _ = search_vault(self.config(), "供应商合同")
        self.assertTrue(hits)
        self.assertIn("供应商合同", hits[0].text)
        self.assertNotIn("filler line 10", hits[0].text)
        self.assertGreater(hits[0].line, 200, "the line number was not located")

    def test_frontmatter_and_region_markers_are_not_matched(self):
        self.note("person.md",
                  "---\naliases:\n  - Alice\n---\n\n"
                  "<!-- aimeetings:begin section=participants meeting=abc -->\n"
                  "Alice\n"
                  "<!-- aimeetings:end section=participants meeting=abc -->\n")
        hits, _ = search_vault(self.config(), "aimeetings")
        self.assertEqual([], hits, "structure was returned as prose")

    def test_relative_paths_do_not_leak_the_home_directory(self):
        self.note("a/b/c.md", "vendor contract\n")
        hits, _ = search_vault(self.config(), "vendor contract")
        self.assertTrue(hits)
        self.assertEqual("a/b/c.md", hits[0].note_path)
        self.assertNotIn(str(self.vault), hits[0].note_path)

    def test_result_order_is_stable_across_repeats(self):
        for index in range(6):
            self.note(f"n{index}.md", "vendor contract renewal terms\n")
        first = [hit.note_path for hit in search_vault(self.config(), "vendor")[0]]
        second = [hit.note_path for hit in search_vault(self.config(), "vendor")[0]]
        self.assertTrue(first)
        self.assertEqual(first, second)

    def test_an_empty_query_scans_nothing(self):
        self.note("a.md", "vendor\n")
        hits, report = search_vault(self.config(), "   ")
        self.assertEqual([], hits)
        self.assertEqual(0, report.notes_scanned)

    def test_nothing_is_written_to_the_vault(self):
        self.note("a.md", "vendor contract\n")
        before = sorted(path.relative_to(self.vault).as_posix()
                        for path in self.vault.rglob("*"))
        hits, _ = search_vault(self.config(), "vendor contract")
        self.assertTrue(hits, "the search did nothing, so nothing was measured")
        after = sorted(path.relative_to(self.vault).as_posix()
                       for path in self.vault.rglob("*"))
        self.assertEqual(before, after)

    def test_no_index_is_left_anywhere_under_the_state_root(self):
        self.note("a.md", "vendor contract\n")
        hits, _ = search_vault(self.config(), "vendor contract")
        self.assertTrue(hits)
        stray = [path.name for path in self.root.rglob("*")
                 if path.is_file() and path.suffix in (".sqlite3", ".idx", ".pickle")]
        self.assertEqual([], stray)


class EvidenceTests(_VaultCase):
    """G7: the citation contract must hold as the corpus widens."""

    def setUp(self):
        super().setUp()
        self.state = self.root / "state"
        self.state.mkdir()

    def test_vault_passages_become_citable_evidence(self):
        self.note("vendor.md", "决定：供应商合同延期到第三季度。\n")
        excerpts, coverage = gather_evidence(
            self.config(), "供应商合同", state_dir=self.state)
        self.assertTrue(coverage["vault"]["searched"])
        self.assertTrue(excerpts, "no evidence was gathered")
        self.assertTrue(any(item.is_vault for item in excerpts))

    def test_a_vault_passage_is_never_given_a_meeting_id(self):
        """A note the user typed is not something anybody said in a meeting;
        attributing it to one would make a fabricated quote look sourced."""
        self.note("vendor.md", "决定：供应商合同延期。\n")
        excerpts, _ = gather_evidence(self.config(), "供应商合同", state_dir=self.state)
        vault = [item for item in excerpts if item.is_vault]
        self.assertTrue(vault)
        for item in vault:
            public = item.as_public()
            self.assertNotIn("meetingId", public)
            self.assertNotIn("mediaOffsetMs", public)
            self.assertIn("notePath", public)
            self.assertEqual(VAULT_SOURCE, public["source"])

    def test_rendered_evidence_distinguishes_a_note_from_a_meeting(self):
        items = build_evidence([
            Excerpt(meeting_id="m1", event_id="e1", seq=1, source="transcript_segment",
                    media_offset_ms=61000, text="spoken"),
            Excerpt(meeting_id="", event_id="", seq=7, source=VAULT_SOURCE,
                    media_offset_ms=0, text="written", note_path="a/b.md", note_line=7),
        ])
        rendered = render_evidence(items)
        self.assertIn("[E1] meeting=m1 at=00:01:01", rendered)
        self.assertIn("[E2] note=a/b.md line=7", rendered)
        self.assertNotIn("meeting=m1 at=00:01:01 source=vault", rendered)

    def test_labels_stay_dense_and_positional_across_both_corpora(self):
        excerpts = [
            Excerpt(meeting_id="m1", event_id="e1", seq=1, source="transcript_segment",
                    media_offset_ms=0, text="a"),
            Excerpt(meeting_id="", event_id="", seq=1, source=VAULT_SOURCE,
                    media_offset_ms=0, text="b", note_path="n.md", note_line=1),
            Excerpt(meeting_id="m2", event_id="e2", seq=2, source="transcript_segment",
                    media_offset_ms=0, text="c"),
        ]
        items = build_evidence(excerpts)
        self.assertEqual(["E1", "E2", "E3"], [item.ref for item in items])

    def test_a_fabricated_label_is_still_reported_with_vault_evidence(self):
        """The property this widening must not degrade: a model that invents a
        source is caught, not silently trimmed."""
        self.note("vendor.md", "供应商合同延期。\n")

        def ask(_config, _system, _user):
            return json.dumps({"answer": "延期 [E1] 并已签署 [E9]",
                               "citations": ["E1", "E9"]})

        result = consult(self.config(), "供应商合同", state_dir=self.state, ask=ask)
        self.assertTrue(result["evidence"], "no evidence, so nothing was checked")
        self.assertEqual(["E9"], result["unsupportedRefs"])
        self.assertFalse(result["grounded"])

    def test_a_real_vault_label_grounds_the_answer(self):
        self.note("vendor.md", "供应商合同延期到第三季度。\n")

        def ask(_config, _system, user):
            self.assertIn("note=vendor.md", user, "the note never reached the model")
            return json.dumps({"answer": "延期到第三季度 [E1]", "citations": ["E1"]})

        result = consult(self.config(), "供应商合同", state_dir=self.state, ask=ask)
        self.assertTrue(result["grounded"])
        self.assertEqual(1, len(result["citations"]))
        self.assertEqual("vendor.md", result["citations"][0]["notePath"])
        self.assertEqual("default", result["citations"][0]["targetId"])

    def test_missing_ai_provider_returns_retrieval_instead_of_discarding_evidence(self):
        self.note("vendor.md", "供应商合同延期到第三季度。\n")

        result = consult(self.config(), "供应商合同", state_dir=self.state)

        self.assertEqual("retrieval_only", result["mode"])
        self.assertFalse(result["grounded"])
        self.assertTrue(result["evidence"], "retrieval fallback discarded the passages")
        self.assertIn("AI 回答暂不可用", result["answer"])

    def test_vault_can_be_excluded_for_a_this_meeting_only_question(self):
        self.note("vendor.md", "供应商合同延期。\n")
        excerpts, coverage = gather_evidence(
            self.config(), "供应商合同", state_dir=self.state, include_vault=False)
        self.assertFalse(coverage["vault"]["searched"])
        self.assertEqual([], [item for item in excerpts if item.is_vault])

    def test_the_vault_share_of_the_budget_is_bounded(self):
        for index in range(30):
            self.note(f"n{index}.md", "供应商合同延期到第三季度。\n")
        excerpts, _ = gather_evidence(
            self.config(), "供应商合同", state_dir=self.state, limit=MAX_EVIDENCE)
        vault = [item for item in excerpts if item.is_vault]
        self.assertTrue(vault, "no vault evidence, so the bound was not measured")
        self.assertLessEqual(len(vault), int(MAX_EVIDENCE * VAULT_EVIDENCE_SHARE))

    def test_coverage_reports_truncation_to_the_caller(self):
        """"The record does not say" is only honest if we looked at the record."""
        self.note("vendor.md", "供应商合同延期。\n")
        _, coverage = gather_evidence(self.config(), "供应商合同", state_dir=self.state)
        self.assertIn("truncated", coverage["vault"])
        self.assertIn("notesScanned", coverage["vault"])


class SearchEndpointTests(_VaultCase):
    """G14 over real HTTP. A shared scan is worthless if the route cannot reach it."""

    def setUp(self):
        super().setUp()
        import http.client

        from transcription_queue.control_api import start_control_server
        from transcription_queue.core import QueueDB

        self._http = http.client
        state = self.root / "state"
        state.mkdir()
        db_path = state / "queue.sqlite3"
        QueueDB(db_path).close()
        token_path = state / "control.token"
        config = {
            "state_dir": str(state),
            "vault_root": str(self.vault),
            "control_api": {"port": 0, "token_file": str(token_path),
                            "endpoint_file": str(state / "control.endpoint.json")},
        }
        self.server, self.thread = start_control_server(config, db_path)
        self.addCleanup(self._stop)
        self.port = self.server.server_address[1]
        self.token = token_path.read_text(encoding="utf-8")

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def get(self, path: str):
        scheme = "Bear" "er"
        conn = self._http.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", path, headers={"Authorization": scheme + " " + self.token})
        response = conn.getresponse()
        payload = json.loads(response.read().decode("utf-8"))
        conn.close()
        return response.status, payload

    def test_a_hand_written_note_is_now_findable(self):
        self.note("30 Notes/vendor.md", "# Vendor\n\nvendor contract renewal decision\n")
        status, body = self.get("/v1/search?q=vendor%20contract")
        self.assertEqual(200, status)
        rows = [row for row in body["results"] if row.get("kind") == "note"]
        self.assertTrue(rows, body)
        row = rows[0]
        self.assertEqual("30 Notes/vendor.md", row["notePath"])
        self.assertEqual("vendor", row["noteName"])
        self.assertIn("vendor contract", row["snippet"])
        self.assertIn("updatedAt", row)
        self.assertIn("score", row)

    def test_the_response_reports_what_was_covered(self):
        self.note("a.md", "vendor contract\n")
        _, body = self.get("/v1/search?q=vendor")
        self.assertIn("coverage", body)
        self.assertTrue(body["coverage"]["vault"]["notesScanned"] >= 1)
        self.assertIn("truncated", body["coverage"]["vault"])

    def test_an_empty_query_is_still_refused(self):
        status, body = self.get("/v1/search?q=")
        self.assertEqual(400, status)
        self.assertEqual("missing_query", body["error"])

    def test_an_overlong_query_is_still_refused(self):
        status, body = self.get("/v1/search?q=" + "a" * 201)
        self.assertEqual(400, status)
        self.assertEqual("query_too_long", body["error"])


if __name__ == "__main__":
    unittest.main()
