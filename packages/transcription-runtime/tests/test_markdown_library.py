import io
import hashlib
import http.client
import json
import os
import re
import shutil
import sqlite3
import sqlite3
import stat
import struct
import unittest
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath
from unittest import mock

from transcription_queue import (
    journal_ingest,
    markdown_library,
    mcp_server,
    summary_ingest,
    vault_materializer,
)
from transcription_queue.control_api import start_control_server
from transcription_queue.core import QueueDB, compose_summary_input
from transcription_queue.meeting_journal import (
    JournalError,
    JournalValidationError,
    MeetingJournal,
)
from transcription_queue.note_targets import NoteTarget
from transcription_queue.timed_transcript import stable_meeting_id
from tests._scratch import scratch_dir

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = scratch_dir(ROOT / ".test-scratch")


class MarkdownLibraryTests(unittest.TestCase):
    def setUp(self):
        self.root = SCRATCH / uuid.uuid4().hex
        self.state = self.root / "state"
        self.state.mkdir(parents=True)
        self.config = {"state_dir": str(self.state)}
        self.meeting_id = str(uuid.uuid4())
        self.journal = MeetingJournal(self.state, self.meeting_id)
        self.journal.meeting_root.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def append(self, text, *, title="Product Sync"):
        key = str(uuid.uuid4())
        return self.journal.append_command({
            "version": 1,
            "meeting_id": self.meeting_id,
            "command_id": str(uuid.uuid4()),
            "idempotency_key": key,
            "event_type": "meeting_context",
            "payload": {
                "title": title,
                "kind": "quick_note",
                "payload": {"text": text},
            },
            "expected_seq": None,
        })["event"]["seq"]

    def test_default_root_and_collision_safe_relative_meeting_path(self):
        seq = self.append("Alpha")
        result = markdown_library.materialize_journal(
            self.config, self.journal, cutoff_seq=seq
        )
        self.assertTrue(result["note_path"].startswith("Meetings/"))
        self.assertIn(self.meeting_id, result["note_path"])
        self.assertNotIn(str(self.root), result["note_path"])
        self.assertTrue((self.state / "workbench" / result["note_path"]).is_file())

    def test_long_multibyte_title_stays_within_filesystem_component_limit(self):
        seq = self.append("Alpha", title="会" * 200)

        result = markdown_library.materialize_journal(
            self.config, self.journal, cutoff_seq=seq
        )

        name = PurePosixPath(result["note_path"]).name
        self.assertLessEqual(len(name.encode("utf-8")), 255)
        self.assertIn(self.meeting_id, name)

    def test_library_and_connector_keep_separate_merge_state(self):
        seq = self.append("Alpha")
        canonical = markdown_library.materialize_journal(
            self.config, self.journal, cutoff_seq=seq
        )
        vault = self.root / "vault"
        target = NoteTarget("default", "Vault", "folder", vault, dialect="plain")
        connector = vault_materializer.materialize(
            self.journal, cutoff_seq=seq, target=target, note_path="Sync.md"
        )
        canonical_path = self.state / "workbench" / canonical["note_path"]
        canonical_path.write_text(
            canonical_path.read_text(encoding="utf-8") + "\nCanonical edit\n",
            encoding="utf-8",
        )
        connector_path = Path(connector["note_path"])
        connector_path.write_text(
            connector_path.read_text(encoding="utf-8") + "\nConnector edit\n",
            encoding="utf-8",
        )
        seq = self.append("Beta")
        markdown_library.materialize_journal(
            self.config, self.journal, cutoff_seq=seq
        )
        vault_materializer.materialize(
            self.journal, cutoff_seq=seq, target=target, note_path="Sync.md"
        )
        self.assertIn("Canonical edit", canonical_path.read_text(encoding="utf-8"))
        self.assertIn("Connector edit", connector_path.read_text(encoding="utf-8"))
        record = self.journal.meeting_root / "materialization.library.json"
        self.assertTrue(record.is_file())
        self.assertFalse(Path(json.loads(record.read_text(encoding="utf-8"))["note_path"]).is_absolute())

    def test_connector_and_library_commit_independently_in_either_order(self):
        seq = self.append("Alpha")
        vault = self.root / "vault"
        target = NoteTarget("default", "Vault", "folder", vault, dialect="plain")
        connector = vault_materializer.materialize(
            self.journal, cutoff_seq=seq, target=target, note_path="Sync.md"
        )
        canonical = markdown_library.materialize_journal(
            self.config, self.journal, cutoff_seq=seq
        )
        self.assertTrue(Path(connector["note_path"]).is_file())
        self.assertTrue((self.state / "workbench" / canonical["note_path"]).is_file())
        self.assertEqual(2, len(self.journal.rebuild_commits()))

    def test_connector_and_library_concurrent_retry_reuses_their_commits(self):
        seq = self.append("Alpha")
        target = NoteTarget(
            "default", "Vault", "folder", self.root / "vault", dialect="plain"
        )

        def canonical():
            return markdown_library.materialize_journal(
                self.config, self.journal, cutoff_seq=seq
            )

        def connector():
            return vault_materializer.materialize(
                self.journal, cutoff_seq=seq, target=target, note_path="Sync.md"
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda operation: operation(), (canonical, connector)))
        self.assertEqual(2, len(self.journal.rebuild_commits()))
        canonical()
        connector()
        self.assertEqual(2, len(self.journal.rebuild_commits()))

    def test_meeting_path_stays_pinned_after_a_title_change(self):
        first = self.append("Alpha", title="Original")
        result = markdown_library.materialize_journal(
            self.config, self.journal, cutoff_seq=first
        )
        second = self.append("Beta", title="Renamed")
        again = markdown_library.materialize_journal(
            self.config, self.journal, cutoff_seq=second
        )
        self.assertEqual(result["note_path"], again["note_path"])

    def test_write_requires_current_hash_and_is_private(self):
        created = markdown_library.write_document(
            self.config, "Inbox/note.md", "# Note\nAlpha\n", ""
        )
        with self.assertRaises(markdown_library.LibraryConflictError):
            markdown_library.write_document(
                self.config, "Inbox/note.md", "stale", ""
            )
        updated = markdown_library.write_document(
            self.config, "Inbox/note.md", "# Note\nBeta\n", created["sha256"]
        )
        self.assertNotEqual(created["sha256"], updated["sha256"])
        path = self.state / "workbench" / "Inbox/note.md"
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_write_rechecks_hash_immediately_before_atomic_replace(self):
        created = markdown_library.write_document(
            self.config, "Inbox/race.md", "# Original\n", ""
        )
        path = self.state / "workbench" / "Inbox" / "race.md"
        digest = markdown_library._sha256_path

        def concurrent_edit(candidate):
            if candidate == path:
                path.write_text("# External edit\n", encoding="utf-8")
            return digest(candidate)

        with mock.patch.object(
            markdown_library, "_sha256_path", side_effect=concurrent_edit
        ), self.assertRaises(markdown_library.LibraryConflictError):
            markdown_library.write_document(
                self.config,
                "Inbox/race.md",
                "# Runtime replacement\n",
                created["sha256"],
            )

        self.assertEqual("# External edit\n", path.read_text(encoding="utf-8"))
        self.assertEqual([], list(path.parent.glob(".race.md.*.partial")))

    def test_paths_are_markdown_only_confined_and_not_symlinked(self):
        for path in ("../escape.md", "/absolute.md", "Inbox/data.txt"):
            with self.subTest(path=path):
                with self.assertRaises(markdown_library.LibraryValidationError):
                    markdown_library.write_document(self.config, path, "x", "")
        outside = self.root / "outside"
        outside.mkdir()
        library = self.state / "workbench"
        library.mkdir()
        (library / "linked").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(markdown_library.LibraryValidationError):
            markdown_library.write_document(
                self.config, "linked/escape.md", "x", ""
            )

    def test_atomic_write_does_not_follow_a_predictable_partial_symlink(self):
        library = self.state / "workbench"
        library.mkdir()
        outside = self.root / "outside.txt"
        outside.write_text("keep", encoding="utf-8")
        predictable = library / ".note.md.partial"
        predictable.symlink_to(outside)
        markdown_library.write_document(self.config, "note.md", "safe", "")
        self.assertEqual("keep", outside.read_text(encoding="utf-8"))
        self.assertTrue(predictable.is_symlink())
        generated = [
            path for path in library.iterdir()
            if path.name.startswith(".note.md.") and path.name.endswith(".partial")
            and path != predictable
        ]
        self.assertEqual([], generated)

    def test_reindex_searches_external_edits_and_removes_deleted_files(self):
        path = self.state / "workbench" / "Meetings" / "sync.md"
        path.parent.mkdir(parents=True)
        path.write_text("# Sync\nVendor contract Alpha\n", encoding="utf-8")
        found = markdown_library.search_documents(self.config, "Alpha")
        self.assertEqual(["Meetings/sync.md"], [d["path"] for d in found["documents"]])
        path.unlink()
        report = markdown_library.reindex(self.config)
        self.assertEqual(1, report["removed"])
        self.assertEqual([], markdown_library.list_documents(self.config)["documents"])

    def test_reindex_backfills_missing_fts_rows_for_unchanged_documents(self):
        path = self.state / "workbench" / "Meetings" / "sync.md"
        path.parent.mkdir(parents=True)
        path.write_text("# Sync\nVendor contract Alpha\n", encoding="utf-8")
        report = markdown_library.reindex(self.config)
        if not report["fts5"]:
            self.skipTest("SQLite build has no FTS5")
        index = markdown_library.settings(self.config).index_path
        with sqlite3.connect(index) as conn:
            conn.execute("DELETE FROM documents_fts")
        markdown_library.reindex(self.config)

        found = markdown_library.search_documents(self.config, "Alpha")

        self.assertEqual(
            ["Meetings/sync.md"],
            [document["path"] for document in found["documents"]],
        )

    def test_scope_prefix_escapes_sql_wildcards(self):
        config = {
            "state_dir": str(self.state),
            "library": {"meetings_dir": "Meetings_100%"},
        }
        owned = self.state / "workbench" / "Meetings_100%" / "owned.md"
        sibling = self.state / "workbench" / "MeetingsX100abc" / "sibling.md"
        owned.parent.mkdir(parents=True)
        sibling.parent.mkdir(parents=True)
        owned.write_text("# Owned\n", encoding="utf-8")
        sibling.write_text("# Sibling\n", encoding="utf-8")

        listed = markdown_library.list_documents(config, scope="meetings")

        self.assertEqual(
            ["Meetings_100%/owned.md"],
            [document["path"] for document in listed["documents"]],
        )

    def test_reindex_removes_stale_rows_for_invalid_or_oversized_documents(self):
        path = self.state / "workbench" / "Meetings" / "sync.md"
        path.parent.mkdir(parents=True)
        for replacement in (b"\xff\xfe", b"x" * (markdown_library.MAX_DOCUMENT_BYTES + 1)):
            path.write_text("# Sync\nstale searchable phrase\n", encoding="utf-8")
            self.assertEqual(
                1,
                len(markdown_library.search_documents(
                    self.config, "searchable"
                )["documents"]),
            )
            path.write_bytes(replacement)
            report = markdown_library.reindex(self.config)
            self.assertEqual(1, report["removed"])
            self.assertEqual(
                [], markdown_library.search_documents(
                    self.config, "searchable"
                )["documents"]
            )

    def test_empty_default_reindex_does_not_claim_the_legacy_search_corpus(self):
        self.assertFalse(markdown_library.is_owned_corpus(self.config))
        markdown_library.list_documents(self.config)
        markdown_library.reindex(self.config)
        self.assertFalse(markdown_library.is_owned_corpus(self.config))
        self.assertTrue(markdown_library.is_owned_corpus({
            **self.config, "library": {}
        }))

    def test_inbox_path_uses_configured_day_directory(self):
        config = {
            "state_dir": str(self.state),
            "library": {"inbox_dir": "Capture/Inbox"},
        }
        journal = MeetingJournal(self.state, str(uuid.uuid4()))
        journal.meeting_root.mkdir(parents=True)
        key = str(uuid.uuid4())
        event = journal.append_command({
            "version": 1,
            "meeting_id": journal.meeting_id,
            "command_id": str(uuid.uuid4()),
            "idempotency_key": key,
            "event_type": "quick_note_capture",
            "payload": {
                "note_id": key,
                "text": "Inbox",
                "source": "typed",
                "captured_at": "2026-09-03T10:00:00Z",
            },
            "expected_seq": None,
        })["event"]
        result = markdown_library.materialize_journal(
            config, journal, cutoff_seq=event["seq"], kind="inbox"
        )
        self.assertEqual("Capture/Inbox/2026-09-03.md", result["note_path"])

    def test_mcp_uses_the_same_document_validation(self):
        output = io.StringIO()
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "write_document",
                    "arguments": {
                        "path": "Inbox/mcp.md",
                        "text": "# MCP\n",
                        "expected_sha256": "",
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "read_document",
                    "arguments": {"path": urllib.parse.quote("../escape.md")},
                },
            },
        ]
        mcp_server.run(
            self.config,
            input_stream=io.StringIO("\n".join(json.dumps(r) for r in requests)),
            output_stream=output,
        )
        responses = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual("aimeetings-markdown-library",
                         responses[0]["result"]["serverInfo"]["name"])
        self.assertIn(
            "publish_document",
            {tool["name"] for tool in responses[1]["result"]["tools"]},
        )
        self.assertFalse(responses[2]["result"].get("isError", False))
        self.assertTrue(responses[3]["result"]["isError"])

    def test_mcp_ping_returns_an_empty_result(self):
        response = mcp_server.handle(
            self.config,
            {"jsonrpc": "2.0", "id": 1, "method": "ping"},
        )
        self.assertEqual({"jsonrpc": "2.0", "id": 1, "result": {}}, response)

    def test_mcp_sqlite_error_is_a_tool_error_not_a_server_failure(self):
        request = {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "list_documents", "arguments": {}},
        }
        with mock.patch.object(
            markdown_library,
            "list_documents",
            side_effect=sqlite3.OperationalError("index unavailable"),
        ):
            response = mcp_server.handle(self.config, request)
        self.assertEqual(7, response["id"])
        self.assertTrue(response["result"]["isError"])
        self.assertEqual(
            "library_index_failed",
            response["result"]["structuredContent"]["error"],
        )

    def test_mcp_publish_journal_error_is_returned_as_tool_error(self):
        request = {
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {
                "name": "publish_document",
                "arguments": {"path": "Meetings/note.md"},
            },
        }
        with mock.patch.object(
            markdown_library,
            "publish_document",
            side_effect=JournalError("journal unavailable"),
        ):
            response = mcp_server.handle(self.config, request)
        self.assertTrue(response["result"]["isError"])
        self.assertEqual(
            "journal_unavailable",
            response["result"]["structuredContent"]["error"],
        )

    def test_mcp_rejects_non_string_tool_name_without_crashing(self):
        response = mcp_server.handle(self.config, {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {"name": [], "arguments": {}},
        })

        self.assertTrue(response["result"]["isError"])
        self.assertEqual(
            "invalid_library_request",
            response["result"]["structuredContent"]["error"],
        )

    def test_partial_timing_publishes_only_final_timed_segments(self):
        segment = {
            "version": 1,
            "meeting_id": self.meeting_id,
            "segment_id": str(uuid.uuid4()),
            "authority": "authoritative",
            "source": "azure_speech_fast_transcription",
            "provider_id": "azure_speech",
            "start_ms": 2000,
            "end_ms": 3000,
            "text": "timed",
            "produced_at": "2026-09-03T10:00:00Z",
        }
        result = markdown_library.materialize_transcription(
            self.config,
            meeting_id=self.meeting_id,
            source_hash="a" * 64,
            transcript_text="timed\n\nuntimed must not be duplicated",
            provider="azure_speech",
            timed_segments=[segment],
        )
        events = self.journal.recover().events
        self.assertEqual(["final_transcript_segment"], [
            event["event_type"] for event in events
        ])
        text = (self.state / "workbench" / result["note_path"]).read_text(
            encoding="utf-8"
        )
        self.assertEqual(1, text.count("timed"))
        self.assertNotIn("untimed must not be duplicated", text)

    def test_partial_timed_ingest_fails_then_retries_missing_without_duplicates(self):
        segments = [
            {
                "version": 1,
                "meeting_id": self.meeting_id,
                "segment_id": str(uuid.uuid4()),
                "authority": "authoritative",
                "source": "azure_speech_fast_transcription",
                "provider_id": "azure_speech",
                "start_ms": index * 1000,
                "end_ms": index * 1000 + 900,
                "text": f"segment {index}",
                "produced_at": "2026-09-03T10:00:00Z",
            }
            for index in range(2)
        ]
        original = journal_ingest.ingest_final_transcript_segments

        def ingest_one(state_dir, meeting_id, missing):
            return original(state_dir, meeting_id, missing[:1])

        with mock.patch.object(
            journal_ingest,
            "ingest_final_transcript_segments",
            side_effect=ingest_one,
        ), self.assertRaises(markdown_library.LibraryAssetError):
            markdown_library.materialize_transcription(
                self.config,
                meeting_id=self.meeting_id,
                source_hash="f" * 64,
                transcript_text="segment 0\n\nsegment 1",
                provider="azure_speech",
                timed_segments=segments,
                expected_segments=2,
            )
        partial = [
            event for event in self.journal.recover().events
            if event["event_type"] == "final_transcript_segment"
        ]
        self.assertEqual([segments[0]["segment_id"]], [
            event["payload"]["segment_id"] for event in partial
        ])
        self.assertFalse(
            (self.journal.meeting_root / "materialization.library.json").exists()
        )

        result = markdown_library.materialize_transcription(
            self.config,
            meeting_id=self.meeting_id,
            source_hash="f" * 64,
            transcript_text="segment 0\n\nsegment 1",
            provider="azure_speech",
            timed_segments=segments,
            expected_segments=2,
        )

        events = [
            event for event in self.journal.recover().events
            if event["event_type"] == "final_transcript_segment"
        ]
        self.assertEqual(2, len(events))
        text = (self.state / "workbench" / result["note_path"]).read_text(encoding="utf-8")
        self.assertEqual(1, text.count("segment 0"))
        self.assertEqual(1, text.count("segment 1"))

    def test_untimed_transcript_is_one_event_without_an_invented_timestamp(self):
        result = markdown_library.materialize_transcription(
            self.config,
            meeting_id=self.meeting_id,
            source_hash="b" * 64,
            transcript_text="first paragraph\n\nsecond paragraph",
            provider="azure_speech",
            timed_segments=[],
        )
        events = self.journal.recover().events
        self.assertEqual(1, len(events))
        payload = events[0]["payload"]
        self.assertEqual(
            "first paragraph\n\nsecond paragraph", payload["text"]
        )
        self.assertNotIn("start_ms", payload)
        text = (self.state / "workbench" / result["note_path"]).read_text(
            encoding="utf-8"
        )
        self.assertNotIn("`00:00:00`", text)
        self.assertNotIn("`00:00:00.001`", text)

    def test_delayed_import_uses_recording_date_and_immutable_transcript_asset(self):
        result = markdown_library.materialize_transcription(
            self.config,
            meeting_id=self.meeting_id,
            source_hash="c" * 64,
            transcript_text="recorded earlier",
            provider="fake",
            title="Delayed Import",
            recorded_at="2024-02-03T23:30:00+08:00",
        )
        self.assertTrue(result["note_path"].startswith("Meetings/2024-02-03 "))
        transcript = self.state / "workbench" / result["transcript_asset"]["path"]
        self.assertEqual("recorded earlier\n", transcript.read_text())
        note = self.state / "workbench" / result["note_path"]
        note.write_text(note.read_text(encoding="utf-8") + "\nmutable edit\n", encoding="utf-8")
        self.assertEqual("recorded earlier\n", transcript.read_text())

    def _screenshot(self):
        name = f"aimeetings-screenshot-{uuid.uuid4()}.png"
        data = (
            b"\x89PNG\r\n\x1a\n"
            + struct.pack(">I", 13)
            + b"IHDR"
            + struct.pack(">II", 32, 24)
        )
        return data, {
            "name": name,
            "sha256": hashlib.sha256(data).hexdigest(),
            "media_type": "image/png",
            "byte_size": len(data),
            "width_px": 32,
            "height_px": 24,
        }

    def _append_screenshot(self, metadata):
        return self.journal.append_command({
            "version": 1,
            "meeting_id": self.meeting_id,
            "command_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "event_type": "meeting_context",
            "payload": {
                "title": "Screenshot",
                "kind": "ocr_note",
                "payload": {"text": "visible text", "attachment": metadata},
            },
            "expected_seq": None,
        })["event"]["seq"]

    def test_screenshot_is_verified_canonical_then_mirrored_to_connector(self):
        data, metadata = self._screenshot()
        source = self.root / "connector-source" / metadata["name"]
        source.parent.mkdir()
        source.write_bytes(data)
        canonical = markdown_library.publish_screenshot_asset(
            self.config, metadata, sources=[source]
        )
        self.assertEqual(data, canonical.read_bytes())
        source.unlink()
        seq = self._append_screenshot(metadata)
        markdown_library.materialize_journal(
            self.config, self.journal, cutoff_seq=seq
        )
        target = NoteTarget(
            "default", "Connector", "folder", self.root / "connector",
            dialect="plain",
        )
        copied = markdown_library.mirror_screenshot_assets(
            self.config, self.journal, target
        )
        self.assertEqual(data, copied[0].read_bytes())

    def test_missing_screenshot_fails_connector_without_rolling_back_canonical_note(self):
        data, metadata = self._screenshot()
        source = self.root / metadata["name"]
        source.write_bytes(data)
        canonical_asset = markdown_library.publish_screenshot_asset(
            self.config, metadata, sources=[source]
        )
        seq = self._append_screenshot(metadata)
        result = markdown_library.materialize_journal(
            self.config, self.journal, cutoff_seq=seq
        )
        note = self.state / "workbench" / result["note_path"]
        before = note.read_bytes()
        canonical_asset.unlink()
        target = NoteTarget(
            "default", "Connector", "folder", self.root / "connector",
            dialect="plain",
        )

        with self.assertRaises(markdown_library.LibraryAssetError):
            markdown_library.mirror_screenshot_assets(
                self.config, self.journal, target
            )

        self.assertEqual(before, note.read_bytes())

    def test_screenshot_sha_size_and_png_dimensions_are_all_verified(self):
        data, metadata = self._screenshot()
        source = self.root / metadata["name"]
        source.write_bytes(data)
        for field, value in (
            ("sha256", "0" * 64),
            ("byte_size", len(data) + 1),
            ("width_px", 31),
        ):
            broken = dict(metadata)
            broken[field] = value
            with self.subTest(field=field), self.assertRaises(
                markdown_library.LibraryAssetError
            ):
                markdown_library.publish_screenshot_asset(
                    self.config, broken, sources=[source]
                )

    def test_range_highlight_renders_in_canonical_and_connector_markdown(self):
        event = self.journal.append_command({
            "version": 1,
            "meeting_id": self.meeting_id,
            "command_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "event_type": "meeting_context",
            "payload": {
                "kind": "highlight",
                "payload": {"text": "review this range"},
                "range_start_ms": 12_000,
                "range_end_ms": 34_000,
            },
            "expected_seq": None,
        })["event"]
        canonical = markdown_library.materialize_journal(
            self.config, self.journal, cutoff_seq=event["seq"]
        )
        target = NoteTarget(
            "default", "Connector", "folder", self.root / "connector",
            dialect="plain",
        )
        connector = vault_materializer.materialize(
            self.journal,
            cutoff_seq=event["seq"],
            target=target,
            note_path="Meetings/range.md",
        )
        for text in (
            (self.state / "workbench" / canonical["note_path"]).read_text(encoding="utf-8"),
            Path(connector["note_path"]).read_text(encoding="utf-8"),
        ):
            self.assertIn("`00:00:12–00:00:34`", text)

    def test_range_validation_and_summary_evidence_never_invent_times(self):
        base = {
            "version": 1,
            "meeting_id": self.meeting_id,
            "command_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "event_type": "meeting_context",
            "payload": {
                "kind": "highlight",
                "payload": {"text": "bounded evidence"},
                "range_start_ms": 1_000,
                "range_end_ms": 2_500,
            },
            "expected_seq": None,
        }
        appended = self.journal.append_command(base)["event"]
        lines = summary_ingest.quick_note_lines([appended])
        self.assertEqual(
            ["[00:00:01–00:00:02] highlight: bounded evidence"], lines
        )
        self.assertIn(
            "[00:00:01–00:00:02] highlight: bounded evidence",
            compose_summary_input("transcript", lines),
        )
        for fields in (
            {"range_start_ms": 1},
            {"range_start_ms": -1, "range_end_ms": 2},
            {"range_start_ms": 3, "range_end_ms": 2},
            {"range_start_ms": True, "range_end_ms": 2},
        ):
            command = {
                **base,
                "command_id": str(uuid.uuid4()),
                "idempotency_key": str(uuid.uuid4()),
                "payload": {
                    "kind": "highlight",
                    "payload": {"text": "invalid"},
                    **fields,
                },
            }
            with self.subTest(fields=fields), self.assertRaises(
                JournalValidationError
            ):
                self.journal.append_command(command)


class MarkdownLibraryControlAPITests(unittest.TestCase):
    def setUp(self):
        self.root = SCRATCH / uuid.uuid4().hex
        self.state = self.root / "state"
        self.state.mkdir(parents=True)
        self.db_path = self.state / "queue.sqlite3"
        QueueDB(self.db_path).close()
        self.config = {
            "state_dir": str(self.state),
            "control_api": {"port": 0, "token_file": "token"},
        }
        self.server, self.thread = start_control_server(self.config, self.db_path)
        self.token = (self.state / "token").read_text(encoding="utf-8")

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        shutil.rmtree(self.root, ignore_errors=True)

    def request(self, method, path, body=None, *, authorized=True):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        headers = {"Authorization": "Bearer " + self.token} if authorized else {}
        raw = None
        if body is not None:
            raw = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=raw, headers=headers)
        response = conn.getresponse()
        payload = json.loads(response.read())
        conn.close()
        return response.status, payload

    def _configure_connectors(self, *roots):
        targets = [
            {
                "id": "default" if index == 0 else f"target-{index}",
                "kind": "folder",
                "location": str(root),
                "dialect": "plain",
            }
            for index, root in enumerate(roots)
        ]
        for root in roots:
            root.mkdir(parents=True, exist_ok=True)
        with self.server.config_lock:
            self.server.config["note_targets"] = targets
            self.server.config["default_note_target"] = "default"
        return targets

    def _owned_document(self, *, attachment=None):
        meeting_id = str(uuid.uuid4())
        journal = MeetingJournal(self.state, meeting_id)
        journal.meeting_root.mkdir(parents=True)
        body = {"text": "canonical sync body"}
        if attachment is not None:
            body["attachment"] = attachment
        event = journal.append_command({
            "version": 1,
            "meeting_id": meeting_id,
            "command_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "event_type": "meeting_context",
            "payload": {
                "title": "Explicit Sync",
                "kind": "ocr_note" if attachment else "quick_note",
                "payload": body,
            },
            "expected_seq": None,
        })["event"]
        result = markdown_library.materialize_journal(
            self.server.config, journal, cutoff_seq=event["seq"]
        )
        return journal, result["note_path"]

    def test_authenticated_crud_reindex_and_stale_hash(self):
        encoded = urllib.parse.quote("Inbox/API note.md", safe="")
        status, created = self.request(
            "PUT",
            f"/v1/library/documents/{encoded}",
            {"text": "# API\nsearchable phrase\n", "expected_sha256": ""},
        )
        self.assertEqual(200, status)
        self.assertEqual("Inbox/API note.md", created["path"])
        self.assertNotIn(str(self.root), json.dumps(created))

        status, read = self.request("GET", f"/v1/library/documents/{encoded}")
        self.assertEqual(200, status)
        self.assertEqual(created["sha256"], read["sha256"])

        status, listed = self.request(
            "GET", "/v1/library/documents?scope=inbox&query=searchable&limit=5"
        )
        self.assertEqual(200, status)
        self.assertEqual(["Inbox/API note.md"],
                         [item["path"] for item in listed["documents"]])

        status, conflict = self.request(
            "PUT",
            f"/v1/library/documents/{encoded}",
            {"text": "stale", "expected_sha256": ""},
        )
        self.assertEqual(409, status)
        self.assertEqual("document_conflict", conflict["error"])
        self.assertEqual(200, self.request("POST", "/v1/library/reindex")[0])
        self.assertEqual(
            401,
            self.request("GET", "/v1/library/documents", authorized=False)[0],
        )

    def test_put_accepts_documents_above_legacy_content_response_limit(self):
        text = "# Large\n" + ("x" * (1024 * 1024 + 1024))
        encoded = urllib.parse.quote("Inbox/large.md", safe="")
        status, result = self.request(
            "PUT",
            f"/v1/library/documents/{encoded}",
            {"text": text, "expected_sha256": ""},
        )
        self.assertEqual(200, status)
        self.assertEqual(hashlib.sha256(text.encode()).hexdigest(), result["sha256"])

    def test_explicit_publish_uses_default_inbox_and_private_sync_state(self):
        connector = self.root / "connector"
        self._configure_connectors(connector)
        _journal, relative = self._owned_document()
        encoded = urllib.parse.quote(relative, safe="")

        status, result = self.request(
            "POST", f"/v1/library/documents/{encoded}/publish"
        )

        self.assertEqual(200, status)
        self.assertEqual("published", result["status"])
        self.assertEqual(
            f"10 Inbox/AIMeetings/{Path(relative).name}", result["path"]
        )
        canonical = self.state / "workbench" / relative
        self.assertEqual(
            {
                "status": "published",
                "path": f"10 Inbox/AIMeetings/{Path(relative).name}",
                "target": "default",
                "sha256": hashlib.sha256(canonical.read_bytes()).hexdigest(),
            },
            result,
        )
        self.assertNotIn(str(self.root), json.dumps(result))
        published = connector / result["path"]
        self.assertEqual(canonical.read_bytes(), published.read_bytes())
        states = list(
            (self.state / markdown_library.PUBLICATION_DIR).glob("**/*.json")
        )
        self.assertEqual(1, len(states))
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(states[0].stat().st_mode), 0o600)

    def test_explicit_publish_honors_requested_connector(self):
        default = self.root / "default-connector"
        selected = self.root / "selected-connector"
        self._configure_connectors(default, selected)
        _journal, relative = self._owned_document()
        encoded = urllib.parse.quote(relative, safe="")

        status, result = self.request(
            "POST",
            f"/v1/library/documents/{encoded}/publish",
            {"target": "target-1"},
        )

        self.assertEqual(200, status)
        self.assertEqual({"status", "path", "target", "sha256"}, set(result))
        self.assertEqual("target-1", result["target"])
        self.assertFalse((default / result["path"]).exists())
        self.assertTrue((selected / result["path"]).is_file())

    def test_failed_explicit_publish_is_retryable_and_never_changes_canonical(self):
        connector = self.root / "retry-connector"
        self._configure_connectors(connector)
        _journal, relative = self._owned_document()
        canonical = self.state / "workbench" / relative
        before = canonical.read_bytes()
        encoded = urllib.parse.quote(relative, safe="")
        write_text = markdown_library._atomic_private_text

        def fail_connector(text, destination, **kwargs):
            if connector in destination.parents:
                raise OSError("connector offline")
            return write_text(text, destination, **kwargs)

        with mock.patch.object(
            markdown_library,
            "_atomic_private_text",
            side_effect=fail_connector,
        ):
            status, _body = self.request(
                "POST", f"/v1/library/documents/{encoded}/publish", {}
            )
        self.assertEqual(500, status)
        self.assertEqual(before, canonical.read_bytes())

        status, result = self.request(
            "POST", f"/v1/library/documents/{encoded}/publish", {}
        )

        self.assertEqual(200, status)
        self.assertEqual(before, (connector / result["path"]).read_bytes())

    def test_concurrent_connector_edit_after_asset_copy_causes_conflict(self):
        connector = self.root / "concurrent-connector"
        self._configure_connectors(connector)
        _journal, relative = self._owned_document()
        encoded = urllib.parse.quote(relative, safe="")
        destination = (
            connector / "10 Inbox" / "AIMeetings" / Path(relative).name
        )

        def concurrent_edit(*_args, **_kwargs):
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text("concurrent Obsidian edit", encoding="utf-8")
            return []

        with mock.patch.object(
            markdown_library,
            "_copy_referenced_assets",
            side_effect=concurrent_edit,
        ):
            status, body = self.request(
                "POST", f"/v1/library/documents/{encoded}/publish", {}
            )

        self.assertEqual(409, status)
        self.assertEqual("document_publish_conflict", body["error"])
        self.assertEqual("concurrent Obsidian edit", destination.read_text())

    def test_modified_published_asset_blocks_republication(self):
        connector = self.root / "modified-asset-connector"
        self._configure_connectors(connector)
        data, metadata = MarkdownLibraryTests._screenshot(self)
        source = self.root / metadata["name"]
        source.write_bytes(data)
        markdown_library.publish_screenshot_asset(
            self.server.config, metadata, sources=[source]
        )
        _journal, relative = self._owned_document(attachment=metadata)
        encoded = urllib.parse.quote(relative, safe="")
        status, _result = self.request(
            "POST", f"/v1/library/documents/{encoded}/publish", {}
        )
        self.assertEqual(200, status)
        asset = connector / "10 Inbox" / "_assets" / metadata["name"]
        asset.write_bytes(b"externally modified")

        status, body = self.request(
            "POST", f"/v1/library/documents/{encoded}/publish", {}
        )

        self.assertEqual(409, status)
        self.assertEqual("document_publish_conflict", body["error"])
        self.assertEqual(b"externally modified", asset.read_bytes())

    def test_concurrent_canonical_edit_after_asset_copy_causes_conflict(self):
        connector = self.root / "canonical-race-connector"
        self._configure_connectors(connector)
        _journal, relative = self._owned_document()
        encoded = urllib.parse.quote(relative, safe="")
        canonical = self.state / "workbench" / relative
        original_copy = markdown_library._copy_referenced_assets

        def concurrent_edit(*args, **kwargs):
            copied = original_copy(*args, **kwargs)
            canonical.write_text(
                canonical.read_text(encoding="utf-8") + "\nconcurrent canonical edit\n",
                encoding="utf-8",
            )
            return copied

        with mock.patch.object(
            markdown_library,
            "_copy_referenced_assets",
            side_effect=concurrent_edit,
        ):
            status, body = self.request(
                "POST", f"/v1/library/documents/{encoded}/publish", {}
            )

        destination = (
            connector / "10 Inbox" / "AIMeetings" / Path(relative).name
        )
        self.assertEqual(409, status)
        self.assertEqual("document_publish_conflict", body["error"])
        self.assertFalse(destination.exists())
        self.assertIn("concurrent canonical edit", canonical.read_text(encoding="utf-8"))

    def test_edit_during_atomic_publish_is_checked_immediately_before_replace(self):
        connector = self.root / "atomic-race-connector"
        self._configure_connectors(connector)
        _journal, relative = self._owned_document()
        encoded = urllib.parse.quote(relative, safe="")
        status, result = self.request(
            "POST", f"/v1/library/documents/{encoded}/publish", {}
        )
        self.assertEqual(200, status)
        destination = connector / result["path"]
        canonical = self.state / "workbench" / relative
        canonical.write_text(
            canonical.read_text(encoding="utf-8") + "\nnew canonical revision\n",
            encoding="utf-8",
        )
        digest = markdown_library._sha256_path
        reads = 0

        def edit_on_final_check(path):
            nonlocal reads
            if path == destination:
                reads += 1
                if reads == 3:
                    destination.write_text(
                        "edit during atomic write", encoding="utf-8"
                    )
            return digest(path)

        with mock.patch.object(
            markdown_library, "_sha256_path", side_effect=edit_on_final_check
        ):
            status, body = self.request(
                "POST", f"/v1/library/documents/{encoded}/publish", {}
            )

        self.assertEqual(409, status)
        self.assertEqual("document_publish_conflict", body["error"])
        self.assertEqual("edit during atomic write", destination.read_text(encoding="utf-8"))

    def test_publish_never_overwrites_the_materializers_managed_note(self):
        connector = self.root / "connector"
        self._configure_connectors(connector)
        journal, relative = self._owned_document()
        target = NoteTarget(
            "default", "Connector", "folder", connector, dialect="plain"
        )
        materialized = vault_materializer.materialize(
            journal,
            cutoff_seq=journal.recover().events[-1]["seq"],
            target=target,
            note_path="Meetings/pinned.md",
        )
        managed = Path(materialized["note_path"])
        managed_before = managed.read_bytes()
        managed_state = journal.meeting_root / "materialization.json"
        managed_state_before = managed_state.read_bytes()
        canonical = self.state / "workbench" / relative
        encoded = urllib.parse.quote(relative, safe="")

        status, result = self.request(
            "POST", f"/v1/library/documents/{encoded}/publish", {}
        )

        self.assertEqual(200, status)
        self.assertEqual(
            f"10 Inbox/AIMeetings/{Path(relative).name}", result["path"]
        )
        self.assertEqual(managed_before, managed.read_bytes())
        self.assertEqual(managed_state_before, managed_state.read_bytes())
        self.assertEqual(
            canonical.read_bytes(), (connector / result["path"]).read_bytes()
        )

    def test_first_and_later_publish_conflicts_preserve_canonical(self):
        for first_sync in (False, True):
            with self.subTest(first_sync=first_sync):
                connector = self.root / f"connector-{first_sync}"
                self._configure_connectors(connector)
                journal, relative = self._owned_document()
                encoded = urllib.parse.quote(relative, safe="")
                if first_sync:
                    status, result = self.request(
                        "POST", f"/v1/library/documents/{encoded}/publish", {}
                    )
                    self.assertEqual(200, status)
                    target_note = connector / result["path"]
                else:
                    target_note = (
                        connector / "10 Inbox" / "AIMeetings"
                        / Path(relative).name
                    )
                    target_note.parent.mkdir(parents=True)
                target_note.write_text("external connector edit", encoding="utf-8")
                canonical = self.state / "workbench" / relative
                before = canonical.read_bytes()

                status, body = self.request(
                    "POST", f"/v1/library/documents/{encoded}/publish", {}
                )

                self.assertEqual(409, status)
                self.assertEqual("document_publish_conflict", body["error"])
                self.assertEqual(before, canonical.read_bytes())
                self.assertEqual(
                    "external connector edit", target_note.read_text()
                )

    def test_explicit_publish_copies_verified_screenshots_for_exact_links(self):
        connector = self.root / "connector-assets"
        self._configure_connectors(connector)
        name = f"aimeetings-screenshot-{uuid.uuid4()}.png"
        data = (
            b"\x89PNG\r\n\x1a\n"
            + struct.pack(">I", 13)
            + b"IHDR"
            + struct.pack(">II", 16, 9)
        )
        metadata = {
            "name": name,
            "sha256": hashlib.sha256(data).hexdigest(),
            "media_type": "image/png",
            "byte_size": len(data),
            "width_px": 16,
            "height_px": 9,
        }
        source = self.root / name
        source.write_bytes(data)
        markdown_library.publish_screenshot_asset(
            self.server.config, metadata, sources=[source]
        )
        journal, relative = self._owned_document(attachment=metadata)
        newer_name = f"aimeetings-screenshot-{uuid.uuid4()}.png"
        newer = {**metadata, "name": newer_name}
        newer["sha256"] = hashlib.sha256(data).hexdigest()
        newer_source = self.root / newer_name
        newer_source.write_bytes(data)
        markdown_library.publish_screenshot_asset(
            self.server.config, newer, sources=[newer_source]
        )
        journal.append_command({
            "version": 1,
            "meeting_id": journal.meeting_id,
            "command_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "event_type": "meeting_context",
            "payload": {
                "kind": "ocr_note",
                "payload": {"text": "newer", "attachment": newer},
            },
            "expected_seq": None,
        })
        encoded = urllib.parse.quote(relative, safe="")

        status, _result = self.request(
            "POST", f"/v1/library/documents/{encoded}/publish", {}
        )

        self.assertEqual(200, status)
        self.assertEqual(
            data, (connector / "10 Inbox" / "_assets" / name).read_bytes()
        )
        self.assertFalse(
            (connector / "10 Inbox" / "_assets" / newer_name).exists()
        )
        self.assertFalse((connector / "_attachments" / name).exists())

    def test_publication_prunes_only_unmodified_uniquely_owned_stale_assets(self):
        connector = self.root / "connector-stale-assets"
        self._configure_connectors(connector)
        name = f"aimeetings-screenshot-{uuid.uuid4()}.png"
        data = (
            b"\x89PNG\r\n\x1a\n"
            + struct.pack(">I", 13)
            + b"IHDR"
            + struct.pack(">II", 20, 10)
        )
        metadata = {
            "name": name,
            "sha256": hashlib.sha256(data).hexdigest(),
            "media_type": "image/png",
            "byte_size": len(data),
            "width_px": 20,
            "height_px": 10,
        }
        source = self.root / name
        source.write_bytes(data)
        markdown_library.publish_screenshot_asset(
            self.server.config, metadata, sources=[source]
        )
        _journal_one, first = self._owned_document(attachment=metadata)
        _journal_two, second = self._owned_document(attachment=metadata)
        for relative in (first, second):
            encoded = urllib.parse.quote(relative, safe="")
            self.assertEqual(
                200,
                self.request(
                    "POST", f"/v1/library/documents/{encoded}/publish", {}
                )[0],
            )
        copied = connector / "10 Inbox" / "_assets" / name
        self.assertEqual(data, copied.read_bytes())

        first_note = self.state / "workbench" / first
        first_note.write_text(
            "\n".join(
                line for line in first_note.read_text(encoding="utf-8").splitlines()
                if name not in line
            )
            + "\n",
            encoding="utf-8",
        )
        encoded = urllib.parse.quote(first, safe="")
        self.assertEqual(
            200,
            self.request(
                "POST", f"/v1/library/documents/{encoded}/publish", {}
            )[0],
        )
        self.assertTrue(copied.exists(), "the second publication still owns it")

        second_note = self.state / "workbench" / second
        second_note.write_text(
            "\n".join(
                line for line in second_note.read_text(encoding="utf-8").splitlines()
                if name not in line
            )
            + "\n",
            encoding="utf-8",
        )
        copied.write_bytes(b"user replacement")
        encoded = urllib.parse.quote(second, safe="")
        self.assertEqual(
            200,
            self.request(
                "POST", f"/v1/library/documents/{encoded}/publish", {}
            )[0],
        )
        self.assertEqual(
            b"user replacement", copied.read_bytes(),
            "a user-modified asset is never deleted",
        )

    def test_publication_removes_unreferenced_uniquely_owned_asset(self):
        connector = self.root / "connector-unique-asset"
        self._configure_connectors(connector)
        data, metadata = MarkdownLibraryTests._screenshot(self)
        source = self.root / metadata["name"]
        source.write_bytes(data)
        markdown_library.publish_screenshot_asset(
            self.server.config, metadata, sources=[source]
        )
        _journal, relative = self._owned_document(attachment=metadata)
        encoded = urllib.parse.quote(relative, safe="")
        self.assertEqual(
            200,
            self.request(
                "POST", f"/v1/library/documents/{encoded}/publish", {}
            )[0],
        )
        copied = connector / "10 Inbox" / "_assets" / metadata["name"]
        self.assertTrue(copied.exists())
        note = self.state / "workbench" / relative
        note.write_text(
            "\n".join(
                line for line in note.read_text(encoding="utf-8").splitlines()
                if metadata["name"] not in line
            )
            + "\n",
            encoding="utf-8",
        )

        self.assertEqual(
            200,
            self.request(
                "POST", f"/v1/library/documents/{encoded}/publish", {}
            )[0],
        )

        self.assertFalse(copied.exists())

    def test_explicit_publish_copies_referenced_audio_with_working_link(self):
        connector = self.root / "connector-audio"
        self._configure_connectors(connector)
        meeting_id = str(uuid.uuid4())
        source_hash = "e" * 64
        prepared = self.root / "mobile.m4a"
        prepared.write_bytes(b"canonical-mobile-audio")
        assets = markdown_library.publish_audio_assets(
            self.server.config,
            meeting_id=meeting_id,
            source_hash=source_hash,
            prepared=[("mobile", prepared)],
        )
        result = markdown_library.materialize_transcription(
            self.server.config,
            meeting_id=meeting_id,
            source_hash=source_hash,
            transcript_text="audio transcript",
            provider="fake",
            audio_assets=assets,
        )
        encoded = urllib.parse.quote(result["note_path"], safe="")

        status, published = self.request(
            "POST", f"/v1/library/documents/{encoded}/publish", {}
        )

        self.assertEqual(200, status)
        note = connector / published["path"]
        text = note.read_text(encoding="utf-8")
        link = re.search(r"\]\(([^)]+mobile\.m4a)\)", text).group(1)
        copied = (note.parent / link).resolve()
        self.assertTrue(copied.is_relative_to(connector.resolve()))
        self.assertEqual(prepared.read_bytes(), copied.read_bytes())

    def test_connector_free_legacy_search_uses_the_empty_canonical_corpus(self):
        status, payload = self.request("GET", "/v1/search?q=missing")
        self.assertEqual(200, status)
        self.assertEqual([], payload["results"])
        self.assertTrue(payload["coverage"]["library"]["searched"])

    def test_empty_library_listing_does_not_hijack_configured_vault_search(self):
        vault = self.root / "vault"
        vault.mkdir()
        (vault / "legacy.md").write_text(
            "# Legacy\nconfigured vault phrase\n", encoding="utf-8"
        )
        with self.server.config_lock:
            self.server.config["vault_root"] = str(vault)
            self.server.config["note_targets"] = [{
                "id": "default",
                "kind": "obsidian",
                "location": str(vault),
            }]
        self.assertEqual(
            200, self.request("GET", "/v1/library/documents")[0]
        )
        status, payload = self.request("GET", "/v1/search?q=configured")
        self.assertEqual(200, status)
        self.assertEqual("vault_note", next(
            item["source"] for item in payload["results"]
            if item["notePath"] == "legacy.md"
        ))

    def test_canonical_only_legacy_tag_and_speaker_apis_are_controlled(self):
        created = markdown_library.write_document(
            self.config,
            "Meetings/canonical.md",
            "---\ntags: [alpha]\nspeakers: {}\n---\n\n# Canonical\n",
            "",
        )
        encoded = urllib.parse.quote(created["path"], safe="")
        status, tags = self.request(
            "GET", f"/v1/notes/tags?note_path={encoded}"
        )
        self.assertEqual(200, status)
        self.assertEqual(["alpha"], tags["tags"])
        status, speakers = self.request(
            "GET", f"/v1/notes/speakers?note_path={encoded}"
        )
        self.assertEqual(200, status)
        self.assertEqual({}, speakers["speakers"])
        status, all_tags = self.request("GET", "/v1/tags")
        self.assertEqual(200, status)
        self.assertEqual({"notes": {}, "tags": []}, all_tags)

    def test_canonical_job_transcript_and_ask_use_exact_immutable_asset(self):
        source_hash = "d" * 64
        materialized = markdown_library.materialize_transcription(
            self.config,
            meeting_id=stable_meeting_id(source_hash),
            source_hash=source_hash,
            transcript_text="canonical transcript text",
            provider="fake",
        )
        canonical = self.state / "workbench" / materialized["note_path"]
        canonical.write_text(
            canonical.read_text(encoding="utf-8") + "\nMUTABLE CANONICAL NOTE\n",
            encoding="utf-8",
        )
        db = QueueDB(self.db_path)
        try:
            db.enqueue(
                source_hash,
                "mobile",
                self.root / "manifest.json",
                {
                    "metadata": {"noteRelativePath": "Meetings/legacy.md"},
                    "audio": {"audio": str(self.root / "audio.m4a")},
                },
            )
            db.conn.execute("UPDATE jobs SET state='published'")
            db.conn.commit()
            job_id = db.jobs()[0]["id"]
        finally:
            db.close()

        status, payload = self.request(
            "GET", f"/v1/jobs/{job_id}/transcript"
        )
        self.assertEqual(200, status)
        self.assertEqual("canonical transcript text\n", payload["content"])
        self.assertEqual("transcript.md", payload["fileName"])
        captured = {}

        def answer(_config, transcript, question):
            captured.update({"transcript": transcript, "question": question})
            return "grounded"

        with mock.patch(
            "transcription_queue.control_api.ask_transcript",
            side_effect=answer,
        ):
            status, response = self.request(
                "POST",
                f"/v1/jobs/{job_id}/ask",
                {"question": "What happened?"},
            )
        self.assertEqual(200, status)
        self.assertEqual("grounded", response["answer"])
        self.assertEqual("canonical transcript text\n", captured["transcript"])
        self.assertNotIn("MUTABLE CANONICAL NOTE", captured["transcript"])

    def test_canonical_draft_content_uses_exact_summary_source_hash(self):
        source_hash = "a" * 64
        materialized = markdown_library.materialize_transcription(
            self.config,
            meeting_id=stable_meeting_id(source_hash),
            source_hash=source_hash,
            transcript_text="source transcript",
            provider="fake",
        )
        library = markdown_library.settings(self.config)
        note = library.root / materialized["note_path"]
        transcript = library.root / materialized["transcript_asset"]["path"]
        db = QueueDB(self.db_path)
        try:
            db.enqueue(
                source_hash,
                "mobile",
                self.root / "manifest.json",
                {
                    "metadata": {"noteRelativePath": "Meetings/legacy.md"},
                    "audio": {"audio": str(self.root / "audio.m4a")},
                },
            )
            transcription_id = db.conn.execute(
                "select id from jobs"
            ).fetchone()["id"]
            db.enqueue_summary(
                transcription_id,
                source_hash,
                materialized["note_path"],
                hashlib.sha256(transcript.read_bytes()).hexdigest(),
                "litellm",
                "summary",
                "general",
                "canonical-library",
                stable_meeting_id(source_hash),
            )
            db.conn.execute("update summary_jobs set state='published'")
            db.conn.commit()
            summary_id = db.conn.execute(
                "select id from summary_jobs"
            ).fetchone()["id"]
        finally:
            db.close()
        exact = (
            library.root / library.assets_dir / "ai-drafts" / source_hash
            / f"{note.stem}.ai-draft.md"
        )
        exact.parent.mkdir(parents=True)
        exact.write_text("exact draft", encoding="utf-8")
        decoy = (
            library.root / library.assets_dir / "ai-drafts" / ("b" * 64)
            / exact.name
        )
        decoy.parent.mkdir(parents=True)
        decoy.write_text("wrong same-stem draft", encoding="utf-8")

        status, payload = self.request(
            "GET", f"/v1/ai-drafts/{summary_id}/content"
        )

        self.assertEqual(200, status)
        self.assertEqual("exact draft", payload["content"])

    def test_canonical_ai_creation_scans_complete_job_rows_without_limit(self):
        source_hash = "9" * 64
        materialized = markdown_library.materialize_transcription(
            self.config,
            meeting_id=stable_meeting_id(source_hash),
            source_hash=source_hash,
            transcript_text="old exact transcript",
            provider="fake",
        )
        with self.server.config_lock:
            self.server.config["ai_draft"] = {
                "enabled": True,
                "provider": "litellm",
                "model": "summary",
            }
        db = QueueDB(self.db_path)
        try:
            db.enqueue(
                source_hash,
                "mobile",
                self.root / "wanted.json",
                {
                    "metadata": {"noteRelativePath": "Meetings/legacy.md"},
                    "audio": {"audio": str(self.root / "wanted.m4a")},
                },
            )
            for index in range(501):
                digest = hashlib.sha256(f"decoy-{index}".encode()).hexdigest()
                db.enqueue(
                    digest,
                    "mobile",
                    self.root / f"decoy-{index}.json",
                    {
                        "metadata": {
                            "noteRelativePath": f"Meetings/decoy-{index}.md"
                        },
                        "audio": {
                            "audio": str(self.root / f"decoy-{index}.m4a")
                        },
                    },
                )
            db.conn.execute("update jobs set state='published'")
            db.conn.commit()
        finally:
            db.close()

        status, body = self.request(
            "POST",
            "/v1/ai-drafts",
            {"noteRelativePath": materialized["note_path"]},
        )

        self.assertEqual(201, status)
        self.assertTrue(body["created"])


if __name__ == "__main__":
    unittest.main()
