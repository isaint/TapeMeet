import contextlib
import hashlib
import http.client
import json
import os
import shutil
import stat
import tempfile
import time
import unittest
import urllib.parse
import uuid
from pathlib import Path, PurePosixPath
from unittest import mock

from transcription_queue import control_api
from transcription_queue.control_api import (
    MEETING_CREATION_REGISTRY_FILE,
    _valid_keychain_id,
    _validate_config_update,
    _zh_test_hint,
    apply_config_update,
    delete_keychain_key,
    keychain_key_status,
    public_config,
    start_control_server,
    terminal_events,
    write_keychain_key,
)
from transcription_queue.core import (
    QueueDB, PermanentError, RetryableError, normalized_config,
    people_source_signature,
)
from transcription_queue.core import _person_ref
from transcription_queue.io_lock import SingleInstanceLock
from transcription_queue.meeting_journal import (
    EVENTS_FILE,
    JOURNAL_FOLDER,
    LOCK_FILE,
    JournalCorruptionError,
    JournalValidationError,
    MeetingJournal,
)
from transcription_queue.people_store import (
    _wikilink,
    apply_person_note_update,
    clear_person_note_voiceprint,
    configured_people_extra_dirs,
    normalize_voiceprint,
    replace_managed_block,
    stem_candidates,
    validate_person_name,
)
from transcription_queue.person_identity import (
    PERSON_ID_KEY,
    is_person_id,
    read_person_id,
)
from tests._scratch import scratch_dir

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = scratch_dir(ROOT / ".test-scratch")


class ControlAPITests(unittest.TestCase):
    def setUp(self):
        self.root = SCRATCH / uuid.uuid4().hex
        self.state = self.root / "state"
        self.vault = self.root / "vault"
        self.state.mkdir(parents=True)
        self.vault.mkdir(parents=True)
        self.db_path = self.state / "queue.sqlite3"
        db = QueueDB(self.db_path)
        db.enqueue("a" * 64, "capture", self.root / "private-manifest.json", {
            "noteRelativePath": "Customers/Secret Weekly.md",
            "endpoint": "https://must-not-leak.example",
            "transcript": "must not leak",
        })
        db.conn.execute(
            "UPDATE jobs SET state='dead',attempts=3,error=? WHERE id=1",
            ("Bearer super-secret failed at https://private.example/path",),
        )
        db.conn.commit()
        db.close()
        self.token_path = self.state / "control.token"
        self.endpoint_path = self.state / "control.endpoint.json"
        self.config = {
            "state_dir": str(self.state),
            "vault_root": str(self.vault),
            "control_api": {
                "port": 0,
                "token_file": str(self.token_path),
                "endpoint_file": str(self.endpoint_path),
            },
            "ai_draft": {
                "enabled": False,
                "provider": "litellm",
                "endpoint": "https://gateway.example/v1/chat/completions",
                "model": "summary-v1",
                "key_service": "meeting-ai-draft",
                "key_account": "litellm",
            },
        }
        self.server, self.thread = start_control_server(self.config, self.db_path)
        self.port = self.server.server_address[1]
        self.token = self.token_path.read_text(encoding="utf-8")

    def tearDown(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=5)
        shutil.rmtree(self.root, ignore_errors=True)
        if SCRATCH.exists() and not any(SCRATCH.iterdir()):
            SCRATCH.rmdir()

    def request(self, method, path, token=None, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        request_headers = {"Authorization": f"Bearer {token or self.token}"}
        request_headers.update(headers or {})
        conn.request(method, path, body=body, headers=request_headers)
        response = conn.getresponse()
        payload = json.loads(response.read().decode("utf-8"))
        conn.close()
        return response.status, payload

    def test_dynamic_endpoint_is_private_and_removed_on_close(self):
        endpoint = json.loads(self.endpoint_path.read_text(encoding="utf-8"))
        self.assertEqual(endpoint["host"], "127.0.0.1")
        self.assertEqual(endpoint["port"], self.port)
        self.assertEqual(endpoint["pid"], os.getpid())
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(self.endpoint_path.stat().st_mode), 0o600)

        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.server = None
        self.assertFalse(self.endpoint_path.exists())

    def publish_transcript(self, note="Meetings/AI Test.md"):
        db = QueueDB(self.db_path)
        try:
            payload = {
                "noteRelativePath": note,
                "metadata": {"noteRelativePath": note},
            }
            db.enqueue("c" * 64, "mobile", self.root / "manifest.json", payload)
            job_id = db.conn.execute(
                "SELECT id FROM jobs WHERE source_hash=?", ("c" * 64,)
            ).fetchone()["id"]
            db.conn.execute("UPDATE jobs SET state='published' WHERE id=?", (job_id,))
            db.conn.commit()
        finally:
            db.close()
        note_path = self.vault / note
        note_path.parent.mkdir(parents=True, exist_ok=True)
        note_path.write_text("# AI Test\n", encoding="utf-8")
        attachments = note_path.parent / "_attachments"
        attachments.mkdir(exist_ok=True)
        (attachments / f"{note_path.stem}.transcript.md").write_text(
            "# Transcript\n\nLaunch discussion.\n", encoding="utf-8"
        )
        return job_id

    def publish_summary(self, note="Meetings/AI Test.md"):
        """Creates a published summary job plus its on-disk ai-draft file,
        returning the summary job id."""
        job_id = self.publish_transcript(note)
        db = QueueDB(self.db_path)
        try:
            db.enqueue_summary(job_id, "c" * 64, note, "d" * 64, "litellm", "summary-v1")
            summary_id = db.conn.execute(
                "SELECT id FROM summary_jobs WHERE transcription_job_id=?", (job_id,)
            ).fetchone()["id"]
            db.conn.execute(
                "UPDATE summary_jobs SET state='published' WHERE id=?", (summary_id,)
            )
            db.conn.commit()
        finally:
            db.close()
        note_path = self.vault / note
        draft = note_path.parent / "_attachments" / f"{note_path.stem}.ai-draft.md"
        draft.write_text(
            "---\ntype: meeting-ai-draft\nstatus: unreviewed\n---\n\n"
            "# AI Draft - Unreviewed\n\n"
            "> [!warning] Review required\n> Machine-generated.\n\n"
            "## Draft Summary\n\nWe agreed to ship v1.\n\n"
            "## Decisions\n\n- Ship v1 next week.\n",
            encoding="utf-8",
        )
        return summary_id

    def test_ask_answers_question_from_transcript(self):
        job_id = self.publish_transcript()
        with self.server.config_lock:
            self.server.config["ai_draft"]["language"] = "中文"
        with mock.patch(
            "transcription_queue.core.auth_headers", return_value={},
        ), mock.patch(
            "transcription_queue.core.request_json",
            return_value={"choices": [{"message": {"content": "聊了发布计划。"}}]},
        ) as request:
            status, body = self.request(
                "POST", f"/v1/jobs/{job_id}/ask",
                body=json.dumps({"question": "他们聊了什么?"}),
            )
        self.assertEqual(status, 200)
        self.assertEqual(body["answer"], "聊了发布计划。")
        self.assertEqual(body["jobId"], job_id)
        _, _, sent, _ = request.call_args.args
        payload = json.loads(sent.decode("utf-8"))
        self.assertEqual(payload["model"], "summary-v1")
        self.assertIn("中文", payload["messages"][0]["content"])
        self.assertIn("Launch discussion", payload["messages"][1]["content"])

    def test_ask_rejects_empty_question_and_unknown_job(self):
        job_id = self.publish_transcript()
        status, body = self.request(
            "POST", f"/v1/jobs/{job_id}/ask", body=json.dumps({"question": "  "})
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "invalid_question")

        status, body = self.request(
            "POST", "/v1/jobs/9999/ask", body=json.dumps({"question": "hi"})
        )
        self.assertEqual(status, 404)
        self.assertEqual(body["error"], "job_not_found")

    def test_ask_reports_provider_failure_without_leaking_secrets(self):
        job_id = self.publish_transcript()
        with mock.patch(
            "transcription_queue.core.auth_headers", return_value={},
        ), mock.patch(
            "transcription_queue.core.request_json",
            side_effect=RetryableError("gateway down at https://private.example"),
        ):
            status, body = self.request(
                "POST", f"/v1/jobs/{job_id}/ask",
                body=json.dumps({"question": "hi"}),
            )
        self.assertEqual(status, 503)
        self.assertEqual(body["error"], "ask_unavailable")
        self.assertNotIn("private.example", json.dumps(body))

    # --- /v1/consult ------------------------------------------------------
    #
    # The endpoint's job is not "produce an answer" — `/v1/jobs/{id}/ask`
    # already did that. It is to produce an answer the caller can *check*, so
    # what is pinned here is the citation contract, not the prose.

    def seed_meeting(self, meeting_id, lines):
        """A meeting journal with spoken lines, as a real recording leaves it."""
        journal = MeetingJournal(self.state, meeting_id)
        journal.meeting_root.mkdir(parents=True, exist_ok=True)
        for offset, text in lines:
            journal.append_command({
                "version": 1,
                "meeting_id": meeting_id,
                "command_id": str(uuid.uuid4()),
                "idempotency_key": str(uuid.uuid4()),
                "event_type": "final_transcript_segment",
                "payload": {
                    "version": 1,
                    "segment_id": str(uuid.uuid4()),
                    "start_ms": offset,
                    "end_ms": offset + 2000,
                    "text": text,
                },
                "expected_seq": None,
            })
        return meeting_id

    def test_consult_answers_with_a_playable_citation(self):
        meeting = self.seed_meeting(
            "9d2b6f14-5c83-4a17-9f0e-2c7b1d4a6e58",
            [(125000, "我们决定改用新的供应商")],
        )
        with mock.patch(
            "transcription_queue.core.auth_headers", return_value={},
        ), mock.patch(
            "transcription_queue.core.request_json",
            return_value={"choices": [{"message": {"content":
                '{"answer": "改用了新供应商 [E1]", "citations": ["E1"]}'}}]},
        ):
            status, body = self.request(
                "POST", "/v1/consult",
                body=json.dumps({"question": "供应商定了吗"}),
            )
        self.assertEqual(status, 200)
        self.assertTrue(body["grounded"])
        citation = body["citations"][0]
        self.assertEqual(citation["meetingId"], meeting)
        self.assertEqual(citation["mediaOffsetMs"], 125000)

    def test_consult_reports_a_citation_the_model_invented(self):
        self.seed_meeting(
            "9d2b6f14-5c83-4a17-9f0e-2c7b1d4a6e58",
            [(1000, "我们讨论了供应商")],
        )
        with mock.patch(
            "transcription_queue.core.auth_headers", return_value={},
        ), mock.patch(
            "transcription_queue.core.request_json",
            return_value={"choices": [{"message": {"content":
                '{"answer": "上季度已批准 [E9]", "citations": ["E9"]}'}}]},
        ):
            status, body = self.request(
                "POST", "/v1/consult",
                body=json.dumps({"question": "供应商定了吗"}),
            )
        self.assertEqual(status, 200)
        self.assertFalse(body["grounded"])
        self.assertEqual(body["unsupportedRefs"], ["E9"])

    def test_consult_without_any_matching_record_answers_without_a_provider(self):
        # No provider is patched: reaching one would be the bug.
        status, body = self.request(
            "POST", "/v1/consult",
            body=json.dumps({"question": "完全没有提到过的话题"}),
        )
        self.assertEqual(status, 200)
        self.assertFalse(body["grounded"])
        self.assertEqual(body["citations"], [])

    def test_consult_can_be_scoped_to_one_meeting(self):
        first = self.seed_meeting(
            "9d2b6f14-5c83-4a17-9f0e-2c7b1d4a6e58", [(1000, "供应商合同已签")],
        )
        self.seed_meeting(
            "1f7c3a90-6b24-4d51-8e3a-7d6b2c4f1a09", [(1000, "供应商还没回复")],
        )
        with mock.patch(
            "transcription_queue.core.auth_headers", return_value={},
        ), mock.patch(
            "transcription_queue.core.request_json",
            return_value={"choices": [{"message": {"content":
                '{"answer": "已签 [E1]", "citations": ["E1"]}'}}]},
        ):
            status, body = self.request(
                "POST", "/v1/consult",
                body=json.dumps({"question": "供应商", "meetingIds": [first]}),
            )
        self.assertEqual(status, 200)
        self.assertEqual({item["meetingId"] for item in body["evidence"]}, {first})

    def test_consult_current_meeting_scope_can_exclude_vault_background(self):
        meeting = self.seed_meeting(
            "9d2b6f14-5c83-4a17-9f0e-2c7b1d4a6e58", [(1000, "当前会议供应商")],
        )
        with mock.patch(
            "transcription_queue.control_api.consult",
            return_value={
                "question": "供应商", "answer": "x", "grounded": False,
                "citations": [], "unsupportedRefs": [], "evidence": [],
            },
        ) as consult_mock:
            status, _ = self.request(
                "POST", "/v1/consult",
                body=json.dumps({
                    "question": "供应商",
                    "meetingIds": [meeting],
                    "includeVault": False,
                }),
            )
        self.assertEqual(status, 200)
        self.assertFalse(consult_mock.call_args.kwargs["include_vault"])

    def test_consult_rejects_a_non_boolean_vault_scope(self):
        status, body = self.request(
            "POST", "/v1/consult",
            body=json.dumps({"question": "供应商", "includeVault": "no"}),
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "invalid_include_vault")

    def test_consult_rejects_an_empty_question_and_a_bad_scope(self):
        status, body = self.request(
            "POST", "/v1/consult", body=json.dumps({"question": "   "}),
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "invalid_question")

        status, body = self.request(
            "POST", "/v1/consult",
            body=json.dumps({"question": "供应商", "meetingIds": ["../../etc"]}),
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "invalid_meeting_ids")

    def test_consult_provider_failure_falls_back_to_retrieval_without_leaking_secrets(self):
        self.seed_meeting(
            "9d2b6f14-5c83-4a17-9f0e-2c7b1d4a6e58", [(1000, "供应商合同")],
        )
        with mock.patch(
            "transcription_queue.core.auth_headers", return_value={},
        ), mock.patch(
            "transcription_queue.core.request_json",
            side_effect=RetryableError("gateway down at https://private.example"),
        ):
            status, body = self.request(
                "POST", "/v1/consult", body=json.dumps({"question": "供应商"}),
            )
        self.assertEqual(status, 200)
        self.assertEqual(body["mode"], "retrieval_only")
        self.assertTrue(body["evidence"], "provider failure discarded the retrieved meeting")
        self.assertIn("AI 回答暂不可用", body["answer"])
        self.assertNotIn("private.example", json.dumps(body))

    def test_search_matches_transcript_and_draft_bodies(self):
        self.publish_summary()
        status, body = self.request("GET", "/v1/search?q=Launch")
        self.assertEqual(status, 200)
        self.assertEqual(body["query"], "Launch")
        kinds = {item["kind"] for item in body["results"]}
        self.assertIn("transcript", kinds)
        hit = next(i for i in body["results"] if i["kind"] == "transcript")
        self.assertIn("Launch discussion", hit["snippet"])
        self.assertEqual(hit["notePath"], "Meetings/AI Test.md")

        status, body = self.request("GET", "/v1/search?q=ship%20v1")
        self.assertEqual(status, 200)
        self.assertIn("draft", {item["kind"] for item in body["results"]})

    def test_search_rejects_empty_query_and_misses_cleanly(self):
        self.publish_transcript()
        status, body = self.request("GET", "/v1/search?q=")
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "missing_query")

        status, body = self.request("GET", "/v1/search?q=" + "x" * 201)
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "query_too_long")

        status, body = self.request("GET", "/v1/search?q=nothingmatcheshere")
        self.assertEqual(status, 200)
        self.assertEqual(body["results"], [])


    def test_srt_endpoint_serves_published_subtitles(self):
        job_id = self.publish_transcript()
        subtitle = self.vault / "Meetings" / "_attachments" / "AI Test.srt"
        subtitle.write_text(
            "1\n00:00:00,000 --> 00:00:01,000\nLaunch discussion.\n",
            encoding="utf-8",
        )

        status, body = self.request("GET", f"/v1/jobs/{job_id}/srt")

        self.assertEqual(status, 200)
        self.assertEqual(body["fileName"], "AI Test.srt")
        self.assertEqual(body["content"], subtitle.read_text(encoding="utf-8"))

    def test_srt_endpoint_misses_cleanly(self):
        job_id = self.publish_transcript()

        status, body = self.request("GET", f"/v1/jobs/{job_id}/srt")

        self.assertEqual(status, 404)
        self.assertEqual(body["error"], "content_not_available")

    def test_templates_endpoint_lists_builtins_and_configured(self):
        with self.server.config_lock:
            self.server.config["ai_draft"]["default_template"] = "customer"
            self.server.config["ai_draft"]["templates"] = {"standup": {
                "label": "每日站会",
                "sections": [{"key": "today", "title": "今日计划"}],
            }}
        status, body = self.request("GET", "/v1/templates")
        self.assertEqual(status, 200)
        self.assertEqual(body["default"], "customer")
        keys = [t["key"] for t in body["templates"]]
        self.assertIn("general", keys)
        self.assertIn("weekly", keys)
        self.assertIn("standup", keys)
        standup = next(t for t in body["templates"] if t["key"] == "standup")
        self.assertEqual(standup["label"], "每日站会")
        self.assertEqual(standup["sections"],
                         [{"key": "today", "title": "今日计划",
                           "style": "list", "hint": ""}])

    def test_templates_endpoint_requires_a_token(self):
        status, _ = self.request("GET", "/v1/templates", token="wrong")
        self.assertEqual(status, 401)

    def test_create_ai_draft_honours_requested_template(self):
        self.publish_transcript()
        with self.server.config_lock:
            self.server.config["ai_draft"]["enabled"] = True
        status, body = self.request(
            "POST", "/v1/ai-drafts",
            headers={"Content-Type": "application/json"},
            body=json.dumps({"noteRelativePath": "Meetings/AI Test.md",
                             "template": "weekly"}),
        )
        self.assertEqual(status, 201)
        self.assertEqual(body["template"], "weekly")
        status, listing = self.request("GET", "/v1/ai-drafts")
        self.assertEqual(listing["jobs"][0]["template"], "weekly")

    def test_create_ai_draft_rejects_a_blank_template(self):
        self.publish_transcript()
        with self.server.config_lock:
            self.server.config["ai_draft"]["enabled"] = True
        status, body = self.request(
            "POST", "/v1/ai-drafts",
            headers={"Content-Type": "application/json"},
            body=json.dumps({"noteRelativePath": "Meetings/AI Test.md",
                             "template": "  "}),
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "invalid_template")

    def test_approve_ai_draft_merges_into_note_idempotently(self):
        summary_id = self.publish_summary()
        status, body = self.request("POST", f"/v1/ai-drafts/{summary_id}/approve")
        self.assertEqual(status, 200)
        self.assertTrue(body["approved"])
        self.assertFalse(body["already"])
        note_text = (self.vault / "Meetings/AI Test.md").read_text(encoding="utf-8")
        self.assertIn("## AI 纪要", note_text)
        self.assertIn("### Decisions", note_text)
        self.assertIn("- Ship v1 next week.", note_text)
        # The summary must land inside a runtime region, not as loose text
        # after a heading: outside the markers there is no base to merge
        # against, so a user edit to the summary is destroyed on the next
        # materialization instead of being preserved as a conflict.
        self.assertIn("<!-- aimeetings:begin section=summary ", note_text)
        self.assertIn("<!-- aimeetings:end section=summary ", note_text)
        self.assertNotIn("[!warning]", note_text)
        self.assertNotIn("# AI Draft - Unreviewed", note_text)
        draft_text = (
            self.vault / "Meetings/_attachments/AI Test.ai-draft.md"
        ).read_text(encoding="utf-8")
        self.assertIn("status: reviewed", draft_text)
        # Second approval is a no-op reporting already=true.
        status, body = self.request("POST", f"/v1/ai-drafts/{summary_id}/approve")
        self.assertEqual(status, 200)
        self.assertTrue(body["already"])
        merged = (self.vault / "Meetings/AI Test.md").read_text(encoding="utf-8")
        self.assertEqual(merged.count("## AI 纪要"), 1)

    def test_approve_after_retemplate_merges_the_reshaped_draft(self):
        summary_id = self.publish_summary()
        self.assertFalse(
            self.request("POST", f"/v1/ai-drafts/{summary_id}/approve")[1]["already"]
        )
        # Retemplating reshapes the draft without changing the transcript, so
        # the reshaped draft must still be approvable.
        db = QueueDB(self.db_path)
        try:
            db.conn.execute(
                "UPDATE summary_jobs SET template='weekly',state='published' WHERE id=?",
                (summary_id,),
            )
            db.conn.commit()
        finally:
            db.close()
        draft = self.vault / "Meetings/_attachments/AI Test.ai-draft.md"
        draft.write_text(
            "---\ntype: meeting-ai-draft\nstatus: unreviewed\n---\n\n"
            "## Weekly Recap\n\nShipped the panel.\n",
            encoding="utf-8",
        )
        status, body = self.request("POST", f"/v1/ai-drafts/{summary_id}/approve")
        self.assertEqual(status, 200)
        self.assertFalse(body["already"])
        note_text = (self.vault / "Meetings/AI Test.md").read_text(encoding="utf-8")
        # One heading, not one per approval. This used to assert 2, which
        # pinned the defect as the contract: the append's only guard was a
        # marker derived from the source hash and template, so retemplating
        # minted a new marker and stacked another identically named section,
        # with no bound on how many a note could accumulate.
        self.assertEqual(note_text.count("## AI 纪要"), 1)
        self.assertIn("Shipped the panel.", note_text)
        self.assertNotIn("Ship v1 next week.", note_text,
                         "the newer revision replaces the old body in place")

    def _tagged_note(self, body="---\ntype: meeting\n---\n\n# AI Test\n"):
        note = self.vault / "Meetings/AI Test.md"
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(body, encoding="utf-8")
        return note

    def test_note_tags_round_trip(self):
        note = self._tagged_note()
        status, body = self.request(
            "POST", "/v1/notes/tags",
            headers={"Content-Type": "application/json"},
            body=json.dumps({"note_path": "Meetings/AI Test.md",
                             "tags": ["#Client Sync", "roadmap", "roadmap", " "]}),
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["tags"], ["Client-Sync", "roadmap"])
        self.assertIn("type: meeting", note.read_text(encoding="utf-8"))
        status, body = self.request(
            "GET", "/v1/notes/tags?note_path=Meetings/AI%20Test.md")
        self.assertEqual(status, 200)
        self.assertEqual(body["tags"], ["Client-Sync", "roadmap"])

    def test_note_tags_replace_block_style_list(self):
        self._tagged_note("---\ntype: meeting\ntags:\n  - old\n  - stale\n---\n\n# AI Test\n")
        self.request(
            "POST", "/v1/notes/tags",
            headers={"Content-Type": "application/json"},
            body=json.dumps({"note_path": "Meetings/AI Test.md", "tags": ["fresh"]}),
        )
        status, body = self.request(
            "GET", "/v1/notes/tags?note_path=Meetings/AI%20Test.md")
        self.assertEqual(body["tags"], ["fresh"])

    def test_note_tags_reject_bad_input_and_escape_attempts(self):
        self._tagged_note()
        status, body = self.request(
            "POST", "/v1/notes/tags",
            headers={"Content-Type": "application/json"},
            body=json.dumps({"note_path": "Meetings/AI Test.md", "tags": "roadmap"}),
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "invalid_tags")
        status, _ = self.request(
            "POST", "/v1/notes/tags",
            headers={"Content-Type": "application/json"},
            body=json.dumps({"note_path": "../outside.md", "tags": []}),
        )
        self.assertEqual(status, 400)
        status, _ = self.request(
            "GET", "/v1/notes/tags?note_path=Meetings/Missing.md")
        self.assertEqual(status, 404)

    def test_all_tags_endpoint_aggregates_across_notes(self):
        self.publish_transcript()
        note = self.vault / "Meetings/AI Test.md"
        note.write_text("---\ntype: meeting\ntags: [\"roadmap\"]\n---\n\n# AI Test\n",
                        encoding="utf-8")
        status, body = self.request("GET", "/v1/tags")
        self.assertEqual(status, 200)
        self.assertEqual(body["tags"], ["roadmap"])
        self.assertEqual(body["notes"]["Meetings/AI Test.md"], ["roadmap"])

    def test_approve_requires_published_state(self):
        self.assertEqual(
            self.request("POST", "/v1/ai-drafts/999/approve")[0], 404,
        )
        summary_id = self.publish_summary()
        db = QueueDB(self.db_path)
        try:
            db.conn.execute(
                "UPDATE summary_jobs SET state='pending' WHERE id=?", (summary_id,)
            )
            db.conn.commit()
        finally:
            db.close()
        status, body = self.request("POST", f"/v1/ai-drafts/{summary_id}/approve")
        self.assertEqual(status, 409)
        self.assertEqual(body["error"], "draft_not_published")
        self.assertEqual(body["state"], "pending")

    def test_approve_missing_draft_file_is_conflict(self):
        summary_id = self.publish_summary()
        (self.vault / "Meetings/_attachments/AI Test.ai-draft.md").unlink()
        status, body = self.request("POST", f"/v1/ai-drafts/{summary_id}/approve")
        self.assertEqual(status, 409)
        self.assertEqual(body["error"], "approve_failed")

    def test_health_requires_bearer_and_host(self):
        self.assertEqual(self.request("GET", "/healthz")[0], 200)
        self.assertEqual(self.request("GET", "/healthz", token="wrong")[0], 401)
        self.assertEqual(self.request("GET", "/healthz", headers={"Host": "evil.test"})[0], 403)
        self.assertEqual(self.request("GET", "/healthz", headers={"Origin": "null"})[0], 403)

    def test_jobs_are_minimal_and_redacted(self):
        status, body = self.request("GET", "/v1/jobs?limit=20")
        self.assertEqual(status, 200)
        self.assertEqual(len(body["jobs"]), 1)
        job = body["jobs"][0]
        self.assertEqual(job["noteName"], "Secret Weekly.md")
        self.assertEqual(job["state"], "dead")
        wire = json.dumps(body)
        self.assertNotIn("must not leak", wire)
        self.assertNotIn("private-manifest", wire)
        self.assertNotIn("super-secret", wire)
        self.assertNotIn("private.example", wire)
        self.assertIn("[redacted]", job["error"])

    def test_job_lookup_retry_and_conflict(self):
        status, body = self.request("GET", "/v1/jobs/1")
        self.assertEqual((status, body["job"]["id"]), (200, 1))
        status, body = self.request("POST", "/v1/jobs/1/retry")
        self.assertEqual((status, body["retried"]), (200, True))
        status, body = self.request("POST", "/v1/jobs/1/retry")
        self.assertEqual((status, body["retried"]), (200, True))
        db = QueueDB(self.db_path)
        db.conn.execute("UPDATE jobs SET state='processing' WHERE id=1")
        db.conn.commit()
        db.close()
        self.assertEqual(self.request("POST", "/v1/jobs/1/retry")[0], 409)
        self.assertEqual(self.request("GET", "/v1/jobs/999")[0], 404)

    def test_request_limit_and_method_guard(self):
        self.assertEqual(
            self.request("POST", "/v1/jobs/1/retry", headers={"Content-Length": "5000"})[0],
            413,
        )
        self.assertEqual(self.request("PATCH", "/v1/jobs/1")[0], 405)

    def test_ai_draft_create_list_lookup_and_retry(self):
        self.publish_transcript()
        self.config["ai_draft"]["enabled"] = True
        status, body = self.request(
            "POST", "/v1/ai-drafts",
            body=json.dumps({"noteRelativePath": "Meetings/AI Test.md"}),
        )
        self.assertEqual(status, 201)
        job_id = body["jobId"]
        self.assertTrue(body["created"])

        status, listed = self.request("GET", "/v1/ai-drafts?limit=20")
        self.assertEqual(status, 200)
        self.assertEqual(listed["jobs"][0]["kind"], "ai_draft")
        self.assertEqual(listed["jobs"][0]["noteName"], "AI Test.md")
        status, found = self.request("GET", f"/v1/ai-drafts/{job_id}")
        self.assertEqual((status, found["job"]["id"]), (200, job_id))

        db = QueueDB(self.db_path)
        db.conn.execute(
            "UPDATE summary_jobs SET state='dead',attempts=2,error=? WHERE id=?",
            ("Bearer ai-secret failed at https://private.example/path", job_id),
        )
        db.conn.commit()
        db.close()
        status, found = self.request("GET", f"/v1/ai-drafts/{job_id}")
        wire = json.dumps(found)
        self.assertEqual(status, 200)
        self.assertNotIn("ai-secret", wire)
        self.assertNotIn("private.example", wire)
        self.assertIn("[redacted]", found["job"]["error"])
        status, retried = self.request("POST", f"/v1/ai-drafts/{job_id}/retry")
        self.assertEqual((status, retried["retried"]), (200, True))
        self.assertEqual(self.request("GET", "/v1/ai-drafts/999")[0], 404)

    def test_ai_draft_create_requires_enabled_and_published_transcript(self):
        body = json.dumps({"noteRelativePath": "Meetings/AI Test.md"})
        self.assertEqual(self.request("POST", "/v1/ai-drafts", body=body)[0], 409)
        self.config["ai_draft"]["enabled"] = True
        status, response = self.request("POST", "/v1/ai-drafts", body=body)
        self.assertEqual(status, 409)
        self.assertEqual(response["error"], "transcript_not_published")

    def test_ai_draft_create_is_idempotent(self):
        self.publish_transcript()
        self.config["ai_draft"]["enabled"] = True
        body = json.dumps({"noteRelativePath": "Meetings/AI Test.md"})
        first = self.request("POST", "/v1/ai-drafts", body=body)
        second = self.request("POST", "/v1/ai-drafts", body=body)
        self.assertEqual(first[0], 201)
        self.assertEqual(second[0], 200)
        self.assertFalse(second[1]["created"])
        self.assertEqual(first[1]["jobId"], second[1]["jobId"])

    def test_ai_draft_retemplate_requeues_under_new_template(self):
        self.publish_transcript()
        self.config["ai_draft"]["enabled"] = True
        status, created = self.request(
            "POST", "/v1/ai-drafts",
            body=json.dumps({"noteRelativePath": "Meetings/AI Test.md"}),
        )
        self.assertEqual(status, 201)
        job_id = created["jobId"]

        db = QueueDB(self.db_path)
        db.conn.execute(
            "UPDATE summary_jobs SET state='published',attempts=3 WHERE id=?", (job_id,)
        )
        db.conn.commit()
        db.close()

        status, body = self.request(
            "POST", f"/v1/ai-drafts/{job_id}/retemplate",
            body=json.dumps({"template": "one_on_one"}),
        )
        self.assertEqual((status, body["requeued"]), (200, True))
        self.assertEqual(body["template"], "one_on_one")

        status, found = self.request("GET", f"/v1/ai-drafts/{job_id}")
        self.assertEqual(status, 200)
        self.assertEqual(found["job"]["template"], "one_on_one")
        self.assertEqual(found["job"]["state"], "pending")
        self.assertEqual(found["job"]["attempts"], 0)

    def test_ai_draft_retemplate_rejects_unknown_template_and_job(self):
        self.publish_transcript()
        self.config["ai_draft"]["enabled"] = True
        status, created = self.request(
            "POST", "/v1/ai-drafts",
            body=json.dumps({"noteRelativePath": "Meetings/AI Test.md"}),
        )
        job_id = created["jobId"]
        status, body = self.request(
            "POST", f"/v1/ai-drafts/{job_id}/retemplate",
            body=json.dumps({"template": "does_not_exist"}),
        )
        self.assertEqual((status, body["error"]), (404, "template_not_found"))
        status, body = self.request(
            "POST", f"/v1/ai-drafts/{job_id}/retemplate",
            body=json.dumps({"template": "   "}),
        )
        self.assertEqual((status, body["error"]), (400, "invalid_template"))
        status, body = self.request(
            "POST", "/v1/ai-drafts/999/retemplate",
            body=json.dumps({"template": "general"}),
        )
        self.assertEqual((status, body["error"]), (404, "job_not_found"))

    def test_ai_draft_retemplate_conflicts_while_processing(self):
        self.publish_transcript()
        self.config["ai_draft"]["enabled"] = True
        _, created = self.request(
            "POST", "/v1/ai-drafts",
            body=json.dumps({"noteRelativePath": "Meetings/AI Test.md"}),
        )
        job_id = created["jobId"]
        db = QueueDB(self.db_path)
        db.conn.execute(
            "UPDATE summary_jobs SET state='processing' WHERE id=?", (job_id,)
        )
        db.conn.commit()
        db.close()
        status, body = self.request(
            "POST", f"/v1/ai-drafts/{job_id}/retemplate",
            body=json.dumps({"template": "one_on_one"}),
        )
        self.assertEqual((status, body["error"]), (409, "job_not_retemplatable"))
        self.assertEqual(body["state"], "processing")

    @unittest.skipIf(os.name == "nt", "POSIX mode bits are not authoritative on Windows")
    def test_token_is_owner_only(self):
        self.assertEqual(self.token_path.stat().st_mode & 0o777, 0o600)

    def _sse_open(self, path, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", path, headers=headers or {})
        return conn, conn.getresponse()

    def _read_sse_event(self, response):
        # Read the stream line by line until a `data:` payload arrives.
        deadline_lines = 0
        while deadline_lines < 50:
            line = response.readline()
            deadline_lines += 1
            if not line:
                break
            text = line.decode("utf-8").strip()
            if text.startswith("data:"):
                return json.loads(text[len("data:"):].strip())
        raise AssertionError("no SSE data event received")

    def _read_named_event(self, response, name, max_lines=400):
        # Read until a `event: <name>` block with its `data:` payload arrives,
        # skipping interleaved unnamed status snapshots.
        current = None
        for _ in range(max_lines):
            line = response.readline()
            if not line:
                break
            text = line.decode("utf-8").rstrip("\n")
            if text.startswith("event:"):
                current = text[len("event:"):].strip()
            elif text.startswith("data:") and current == name:
                return json.loads(text[len("data:"):].strip())
            elif text == "":
                current = None
        raise AssertionError(f"no SSE '{name}' event received")

    def test_sse_stream_with_query_token(self):
        self.server.sse_interval = 0.05
        conn, response = self._sse_open(f"/v1/events?token={self.token}")
        try:
            self.assertEqual(response.status, 200)
            self.assertTrue(
                response.getheader("Content-Type", "").startswith("text/event-stream")
            )
            snapshot = self._read_sse_event(response)
            self.assertIn("jobs", snapshot)
            self.assertIn("aiDrafts", snapshot)
            # The seeded dead job is reflected in the counts.
            self.assertEqual(snapshot["jobs"].get("dead"), 1)
        finally:
            conn.close()

    def test_sse_stream_with_bearer_header(self):
        self.server.sse_interval = 0.05
        conn, response = self._sse_open(
            "/v1/events", headers={"Authorization": "Bearer " + self.token}
        )
        try:
            self.assertEqual(response.status, 200)
            snapshot = self._read_sse_event(response)
            self.assertIn("jobs", snapshot)
        finally:
            conn.close()

    def test_closing_the_server_ends_streams_before_its_state_is_removed(self):
        # A stream whose only exit is a write failing on an already-closed
        # client socket keeps polling the queue database after the server is
        # gone, and every poll re-creates the sqlite file it just read. A
        # caller that closes the server and then removes its state directory
        # therefore finds the directory back. Closing has to mean that nothing
        # is still reading -- so this leaves the client connected, which is the
        # case a broken socket would never resolve.
        self.server.sse_interval = 0.05
        conn, response = self._sse_open(f"/v1/events?token={self.token}")
        try:
            self.assertEqual(response.status, 200)
            self.assertIn("jobs", self._read_sse_event(response))

            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=5)
            self.server = None

            shutil.rmtree(self.root)
            time.sleep(20 * 0.05)
            self.assertFalse(
                self.root.exists(),
                "an SSE stream re-created the state directory after server_close()",
            )
        finally:
            conn.close()

    def test_sse_stream_rejects_missing_and_wrong_token(self):
        status, _ = self.request("GET", "/v1/events", token="wrong")
        self.assertEqual(status, 401)
        # No token at all (neither header nor query param) is unauthorized.
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/v1/events", headers={})
        response = conn.getresponse()
        self.assertEqual(response.status, 401)
        conn.close()
        # A wrong query token is unauthorized even without a header.
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/v1/events?token=nope", headers={})
        response = conn.getresponse()
        self.assertEqual(response.status, 401)
        conn.close()

    def test_sse_stream_enforces_host_guard(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", f"/v1/events?token={self.token}", headers={"Host": "evil.test"})
        response = conn.getresponse()
        self.assertEqual(response.status, 403)
        conn.close()

    def test_sse_emits_terminal_event_on_completion(self):
        self.server.sse_interval = 0.05
        conn, response = self._sse_open(f"/v1/events?token={self.token}")
        try:
            # Drain the initial status snapshot; the pre-seeded dead job (id 1)
            # existed before the stream opened, so it must NOT be re-notified.
            self._read_sse_event(response)
            db = QueueDB(self.db_path)
            db.enqueue("d" * 64, "mobile", self.root / "m2.json",
                       {"noteRelativePath": "Meetings/Weekly Sync.md"})
            job_id = db.conn.execute(
                "SELECT id FROM jobs WHERE source_hash=?", ("d" * 64,)
            ).fetchone()["id"]
            db.conn.execute("UPDATE jobs SET state='published' WHERE id=?", (job_id,))
            db.conn.commit()
            db.close()
            event = self._read_named_event(response, "terminal")
            self.assertEqual(event["route"], "jobs")
            self.assertEqual(event["state"], "published")
            self.assertEqual(event["id"], job_id)
            self.assertEqual(event["noteName"], "Weekly Sync.md")
        finally:
            conn.close()


class TerminalEventsTests(unittest.TestCase):
    def test_filters_terminal_states_and_builds_routes(self):
        jobs = [
            {"id": 1, "state": "published",
             "payload": json.dumps({"noteRelativePath": "A/One.md"})},
            {"id": 2, "state": "processing",
             "payload": json.dumps({"noteRelativePath": "A/Two.md"})},
            {"id": 3, "state": "dead",
             "payload": json.dumps({"noteRelativePath": "A/Three.md"})},
        ]
        drafts = [
            {"id": 5, "state": "published", "note_relative_path": "A/Draft.md"},
            {"id": 6, "state": "retry", "note_relative_path": "A/Skip.md"},
        ]
        events = terminal_events(jobs, drafts)
        self.assertEqual(
            [(e["route"], e["id"], e["state"], e["noteName"]) for e in events],
            [
                ("jobs", 1, "published", "One.md"),
                ("jobs", 3, "dead", "Three.md"),
                ("drafts", 5, "published", "Draft.md"),
            ],
        )

    def test_empty_when_nothing_terminal(self):
        jobs = [{"id": 1, "state": "pending",
                 "payload": json.dumps({"noteRelativePath": "A/One.md"})}]
        self.assertEqual(terminal_events(jobs, []), [])


class KeychainIdWhitelistTests(unittest.TestCase):
    def test_valid_and_invalid_ids(self):
        for good in ("meeting-ai-draft", "litellm", "a", "A0._-", "x" * 64):
            self.assertTrue(_valid_keychain_id(good), good)
        for bad in ("", "x" * 65, "has space", "semi;colon", "back`tick",
                    "quote'", 'dq"', "$(id)", "a/b", None, 123):
            self.assertFalse(_valid_keychain_id(bad), repr(bad))

    def test_status_rejects_injection_ids(self):
        status = keychain_key_status({"key_service": "a;b", "key_account": "litellm"})
        self.assertFalse(status["configured"])
        self.assertFalse(status["present"])
        self.assertEqual(status["detail"], "invalid key_service/key_account")

    def test_status_unset_ids(self):
        status = keychain_key_status({})
        self.assertFalse(status["configured"])

    def test_windows_credential_manager_status_write_delete(self):
        fake_keyring = mock.Mock()
        fake_keyring.get_password.return_value = "present"
        settings = {"key_service": "meeting-transcription", "key_account": "litellm"}
        with (
            mock.patch("transcription_queue.control_api.sys.platform", "win32"),
            mock.patch.dict("sys.modules", {"keyring": fake_keyring}),
        ):
            self.assertEqual(
                keychain_key_status(settings),
                {"configured": True, "present": True, "detail": None},
            )
            write_keychain_key(settings, "secret")
            self.assertTrue(delete_keychain_key(settings))
        fake_keyring.get_password.assert_called_once_with(
            "meeting-transcription", "litellm")
        fake_keyring.set_password.assert_called_once_with(
            "meeting-transcription", "litellm", "secret")
        fake_keyring.delete_password.assert_called_once_with(
            "meeting-transcription", "litellm")


class ConfigUpdateValidationTests(unittest.TestCase):
    def test_rejects_unknown_section_and_field(self):
        with self.assertRaises(ValueError):
            _validate_config_update({"unknown": {"x": 1}})
        with self.assertRaises(ValueError):
            _validate_config_update({"azure_speech": {"bogus": 1}})

    def test_topics_dir_must_stay_inside_the_vault(self):
        """A path that can never link anything must fail visibly, in the
        settings pane, rather than look configured and quietly do nothing."""
        for bad in ("/Users/me/Projects", "../Projects", "Projects/../..", "  ../x"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                _validate_config_update({"topics_dir": bad})

    def test_topics_dir_accepts_a_relative_folder_and_an_empty_opt_out(self):
        self.assertEqual(
            _validate_config_update({"topics_dir": "Projects"})["topics_dir"],
            "Projects",
        )
        self.assertEqual(_validate_config_update({"topics_dir": ""})["topics_dir"], "")

    def test_rejects_injection_key_service(self):
        for bad in ("a;rm -rf", "svc space", "a`b`", "a" * 65, "a/b/c"):
            with self.assertRaises(ValueError):
                _validate_config_update({"ai_draft": {"key_service": bad}})

    def test_accepts_valid_key_ids(self):
        clean = _validate_config_update({"ai_draft": {"key_service": "meeting-ai-draft"}})
        self.assertEqual(clean["ai_draft"]["key_service"], "meeting-ai-draft")

    def test_locales_must_be_nonempty_string_list(self):
        with self.assertRaises(ValueError):
            _validate_config_update({"azure_speech": {"locales": "zh-CN"}})
        with self.assertRaises(ValueError):
            _validate_config_update({"azure_speech": {"locales": []}})
        with self.assertRaises(ValueError):
            _validate_config_update({"azure_speech": {"locales": ["zh-CN", ""]}})
        clean = _validate_config_update({"azure_speech": {"locales": ["zh-CN", "en-US"]}})
        self.assertEqual(clean["azure_speech"]["locales"], ["zh-CN", "en-US"])

    def test_ai_draft_temperature_bounds(self):
        for good in (0, 0.7, 2, 1):
            clean = _validate_config_update({"ai_draft": {"temperature": good}})
            self.assertEqual(clean["ai_draft"]["temperature"], good)
        for bad in (-0.1, 2.1, "0.5", True):
            with self.assertRaises(ValueError):
                _validate_config_update({"ai_draft": {"temperature": bad}})

    def test_ai_draft_language_is_optional_string(self):
        # Empty string is valid: it means "follow the transcript / model default".
        clean = _validate_config_update({"ai_draft": {"language": ""}})
        self.assertEqual(clean["ai_draft"]["language"], "")
        clean = _validate_config_update({"ai_draft": {"language": "简体中文"}})
        self.assertEqual(clean["ai_draft"]["language"], "简体中文")
        with self.assertRaises(ValueError):
            _validate_config_update({"ai_draft": {"language": "x" * 101}})
        with self.assertRaises(ValueError):
            _validate_config_update({"ai_draft": {"language": 123}})

    def test_transcription_language_is_settable_as_a_tag(self):
        # Without this the panel cannot pick a transcription language at all,
        # the provider omits the OpenAI `language` field, and the model guesses
        # — which fails by returning a confident transcript in the wrong
        # language rather than by erroring.
        for section in ("litellm_speech", "aoai_transcription"):
            for tag in ("zh", "zh-CN", "en", "yue-Hant-HK"):
                clean = _validate_config_update({section: {"language": tag}})
                self.assertEqual(clean[section]["language"], tag)
            # Empty means "let the model decide", i.e. the previous behaviour.
            clean = _validate_config_update({section: {"language": ""}})
            self.assertEqual(clean[section]["language"], "")
            # Prose is valid for ai_draft but would be rejected by the
            # transcription API, so catch it at configuration time.
            for bad in ("简体中文", "Chinese please", "zh_CN", "x" * 101, 123):
                with self.assertRaises(ValueError):
                    _validate_config_update({section: {"language": bad}})

    def test_ai_draft_prompt_length_and_type(self):
        # Empty string is valid: restores the built-in prompt.
        clean = _validate_config_update({"ai_draft": {"prompt": ""}})
        self.assertEqual(clean["ai_draft"]["prompt"], "")
        clean = _validate_config_update({"ai_draft": {"prompt": "你是会议记录员"}})
        self.assertEqual(clean["ai_draft"]["prompt"], "你是会议记录员")
        clean = _validate_config_update({"ai_draft": {"prompt": "a" * 20000}})
        self.assertEqual(len(clean["ai_draft"]["prompt"]), 20000)
        with self.assertRaises(ValueError):
            _validate_config_update({"ai_draft": {"prompt": "a" * 20001}})
        with self.assertRaises(ValueError):
            _validate_config_update({"ai_draft": {"prompt": ["not", "a", "string"]}})

    def test_ai_draft_max_input_chars_positive_int(self):
        clean = _validate_config_update({"ai_draft": {"max_input_chars": 50000}})
        self.assertEqual(clean["ai_draft"]["max_input_chars"], 50000)
        for bad in (0, -1, 1.5, "1000", True):
            with self.assertRaises(ValueError):
                _validate_config_update({"ai_draft": {"max_input_chars": bad}})

    def test_templates_update_is_parsed_and_validated(self):
        good = {"standup": {"label": "站会",
                            "sections": [{"key": "today", "title": "今日计划"}]}}
        clean = _validate_config_update({"ai_draft": {"templates": good}})
        self.assertEqual(clean["ai_draft"]["templates"], good)
        bad = [
            [],
            "nope",
            {"Bad Key": {"sections": [{"key": "a", "title": "A"}]}},
            {"ok": {"sections": []}},
            {"ok": {"sections": [{"key": "a", "title": ""}]}},
            {"ok": {"sections": [{"key": "a", "title": "A", "style": "table"}]}},
            {f"t{i}": {"sections": [{"key": "a", "title": "A"}]} for i in range(51)},
        ]
        for value in bad:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    _validate_config_update({"ai_draft": {"templates": value}})

    def test_default_template_update_is_validated(self):
        clean = _validate_config_update({"ai_draft": {"default_template": "customer"}})
        self.assertEqual(clean["ai_draft"]["default_template"], "customer")
        for bad in ("Bad Key", "a b", 7):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    _validate_config_update({"ai_draft": {"default_template": bad}})

    def test_azure_diarization_must_be_bool(self):
        for good in (True, False):
            clean = _validate_config_update({"azure_speech": {"diarization": good}})
            self.assertEqual(clean["azure_speech"]["diarization"], good)
        for bad in ("true", 1, 0, None):
            with self.assertRaises(ValueError):
                _validate_config_update({"azure_speech": {"diarization": bad}})

    def test_litellm_response_format_enum(self):
        for good in ("diarized_json", "json", "text", "verbose_json"):
            clean = _validate_config_update({"litellm_speech": {"response_format": good}})
            self.assertEqual(clean["litellm_speech"]["response_format"], good)
        for bad in ("srt", "", "JSON", 1, None):
            with self.assertRaises(ValueError):
                _validate_config_update({"litellm_speech": {"response_format": bad}})

    def test_litellm_chunking_strategy_string(self):
        clean = _validate_config_update({"litellm_speech": {"chunking_strategy": "auto"}})
        self.assertEqual(clean["litellm_speech"]["chunking_strategy"], "auto")
        for bad in ("", "x" * 65, 5, None):
            with self.assertRaises(ValueError):
                _validate_config_update({"litellm_speech": {"chunking_strategy": bad}})

    def test_aad_token_command_argv_list(self):
        cmd = ["az", "account", "get-access-token", "--resource",
               "https://cognitiveservices.azure.com", "--query", "accessToken", "-o", "tsv"]
        for section in ("azure_speech", "aoai_transcription"):
            clean = _validate_config_update({section: {"token_command": cmd}})
            self.assertEqual(clean[section]["token_command"], cmd)
        for bad in ([], "az account", ["ok", ""], ["ok", 5], ["x" * 513], [str(i) for i in range(33)]):
            with self.assertRaises(ValueError):
                _validate_config_update({"azure_speech": {"token_command": bad}})

    def test_aad_token_timeout_bounds(self):
        clean = _validate_config_update({"azure_speech": {"token_timeout_seconds": 30}})
        self.assertEqual(clean["azure_speech"]["token_timeout_seconds"], 30)
        for bad in (0, 301, -1, True, "30", None):
            with self.assertRaises(ValueError):
                _validate_config_update({"azure_speech": {"token_timeout_seconds": bad}})

    def test_zh_test_hint_messages(self):
        # AAD credential failure → az login guidance
        self.assertIn("az login", _zh_test_hint("azure_speech", "missing", True, "boom"))
        # AAD timeout → timeout guidance mentions token_timeout_seconds
        self.assertIn("token_timeout_seconds",
                      _zh_test_hint("azure_speech", "missing", True, "command timed out"))
        # Guidance follows the *auth mode*, not the provider name: any provider
        # can be on either credential now.
        self.assertIn("Keychain",
                      _zh_test_hint("litellm_speech", "missing", True, None,
                                    auth_mode="api_key"))
        self.assertIn("Keychain",
                      _zh_test_hint("azure_speech", "missing", True, None,
                                    auth_mode="api_key"))
        self.assertIn("az login",
                      _zh_test_hint("litellm_speech", "missing", True, "boom",
                                    auth_mode="aad"))
        # Credential ok but endpoint unreachable
        self.assertIn("不可达", _zh_test_hint("azure_speech", "ok", False, None))
        # All good
        self.assertEqual("连接正常", _zh_test_hint("azure_speech", "ok", True, None))

    def test_azure_api_path_must_be_rooted(self):
        clean = _validate_config_update({"azure_speech": {"api_path": "/speechtotext/x"}})
        self.assertEqual(clean["azure_speech"]["api_path"], "/speechtotext/x")
        for bad in ("relative", "", "/" + "x" * 256, 5):
            with self.assertRaises(ValueError):
                _validate_config_update({"azure_speech": {"api_path": bad}})


def _write_config(root: Path) -> Path:
    state = root / "state"
    vault = root / "vault"
    intake_local = root / "intake" / "local"
    intake_mobile = root / "intake" / "mobile"
    for path in (state, vault, intake_local, intake_mobile):
        path.mkdir(parents=True, exist_ok=True)
    config = {
        "state_dir": str(state),
        "vault_root": str(vault),
        "intake": {"local": str(intake_local), "mobile": str(intake_mobile)},
        "provider": "litellm_speech",
        "azure_speech": {
            "endpoint": "https://res.cognitiveservices.azure.com",
            "api_version": "2024-11-15",
            "locales": ["en-US"],
        },
        "litellm_speech": {
            "endpoint": "https://gw.example/v1/audio/transcriptions",
            "model": "transcribe-v1",
            "key_service": "meeting-transcription",
            "key_account": "litellm",
        },
        "aoai_transcription": {
            "endpoint": "https://res.cognitiveservices.azure.com",
            "deployment": "dep",
            "model": "transcribe-v1",
            "api_version": "2025-03-01-preview",
        },
        "ai_draft": {
            "enabled": False,
            "provider": "litellm",
            "endpoint": "https://gw.example/v1/chat/completions",
            "model": "summary-v1",
            "key_service": "meeting-ai-draft",
            "key_account": "litellm",
        },
        "control_api": {"port": 0, "token_file": str(state / "control.token")},
    }
    config_path = root / "config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    return config_path


class ConfigWriteAPITests(unittest.TestCase):
    def setUp(self):
        self.root = SCRATCH / uuid.uuid4().hex
        self.root.mkdir(parents=True)
        self.config_path = _write_config(self.root)
        self.config = normalized_config(self.config_path)
        self.db_path = Path(self.config["state_dir"]) / "queue.sqlite3"
        QueueDB(self.db_path).close()
        # On Windows the provider routes look keys up through `keyring`, which is
        # the real Credential Manager of whoever runs the suite, under the
        # service names the app itself uses. Stub it as an empty store so no
        # real key is read or written and the result does not depend on the
        # machine. (Without `keyring` the runtime reaches no store either.)
        try:
            import keyring
        except ImportError:
            pass
        else:
            self.enterContext(mock.patch.object(keyring, "get_password", return_value=None))
            self.enterContext(mock.patch.object(keyring, "set_password"))
            self.enterContext(mock.patch.object(keyring, "delete_password"))
        self.server, self.thread = start_control_server(
            self.config, self.db_path, config_path=self.config_path
        )
        self.port = self.server.server_address[1]
        self.token = Path(self.config["control_api"]["token_file"]).read_text(encoding="utf-8")

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        shutil.rmtree(self.root, ignore_errors=True)
        if SCRATCH.exists() and not any(SCRATCH.iterdir()):
            SCRATCH.rmdir()

    def request(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Authorization": f"Bearer {self.token}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        payload = json.loads(response.read().decode("utf-8"))
        conn.close()
        return response.status, payload

    def test_config_view_is_writable_and_whitelisted(self):
        status, body = self.request("GET", "/v1/config")
        self.assertEqual(status, 200)
        self.assertTrue(body["configWritable"])
        self.assertEqual(body["azure_speech"]["api_version"], "2024-11-15")
        self.assertEqual(body["azure_speech"]["locales"], ["en-US"])
        # secrets/paths are never exposed
        self.assertNotIn("token_command", json.dumps(body))

    def test_config_exposes_vault_location(self):
        status, body = self.request("GET", "/v1/config")
        self.assertEqual(status, 200)
        vault_root = self.config["vault_root"]
        self.assertEqual(body["vaultRoot"], vault_root)
        self.assertEqual(body["vaultName"], Path(vault_root).name)
        # still no secrets leaked alongside the vault fields
        self.assertNotIn("control.token", json.dumps(body))

    def test_put_api_version_and_locales_round_trip(self):
        update = {
            "azure_speech": {"api_version": "2025-05-15", "locales": ["zh-CN", "en-US"]},
            "aoai_transcription": {"api_version": "2025-06-01"},
        }
        status, body = self.request("PUT", "/v1/config", json.dumps(update))
        self.assertEqual(status, 200)
        self.assertTrue(body["updated"])
        self.assertFalse(body["restartRequired"])
        # persisted to disk
        on_disk = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(on_disk["azure_speech"]["api_version"], "2025-05-15")
        self.assertEqual(on_disk["azure_speech"]["locales"], ["zh-CN", "en-US"])
        self.assertEqual(on_disk["aoai_transcription"]["api_version"], "2025-06-01")
        # hot reloaded in memory
        self.assertEqual(self.server.config["azure_speech"]["locales"], ["zh-CN", "en-US"])
        # untouched fields preserved
        self.assertEqual(on_disk["litellm_speech"]["model"], "transcribe-v1")

    def test_put_rejects_injection_key_service(self):
        status, body = self.request(
            "PUT", "/v1/config", json.dumps({"ai_draft": {"key_service": "a;rm -rf /"}})
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "invalid_config")
        # config file unchanged
        on_disk = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(on_disk["ai_draft"]["key_service"], "meeting-ai-draft")

    def test_put_rejects_bad_locales(self):
        status, body = self.request(
            "PUT", "/v1/config", json.dumps({"azure_speech": {"locales": "zh-CN"}})
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "invalid_config")

    def test_provider_change_hot_reload(self):
        status, _ = self.request(
            "PUT", "/v1/config", json.dumps({"provider": "aoai_transcription"})
        )
        self.assertEqual(status, 200)
        self.assertEqual(self.server.config["provider"], "aoai_transcription")

    def test_control_api_change_requires_restart(self):
        status, body = self.request(
            "PUT", "/v1/config", json.dumps({"control_api": {"host": "0.0.0.0"}})
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["restartRequired"])

    def test_providers_listing_reports_key_status(self):
        status, body = self.request("GET", "/v1/providers")
        self.assertEqual(status, 200)
        names = {provider["name"] for provider in body["providers"]}
        self.assertEqual(names, {"azure_speech", "litellm_speech",
                                 "aoai_transcription", "ai_draft"})
        for provider in body["providers"]:
            if provider["auth"] == "keychain":
                self.assertIn("configured", provider["key"])
                self.assertIn("present", provider["key"])
            else:
                # AAD providers expose the (non-secret) token-command status so
                # the panel can show whether an auth command is configured.
                self.assertIn("aad", provider)
                self.assertIn("configured", provider["aad"])
                self.assertIn("tokenCommand", provider["aad"])
            # no plaintext secret is ever present
        self.assertNotIn("-w", json.dumps(body))

    def test_test_connection_reports_structured_result_without_secret(self):
        status, body = self.request(
            "POST", "/v1/providers/ai_draft/test-connection", json.dumps({})
        )
        self.assertEqual(status, 200)
        self.assertIn("ok", body)
        self.assertIn("credential", body)
        self.assertIn("endpoint", body)
        self.assertNotIn("gw.example", json.dumps(body))
        status, _ = self.request(
            "POST", "/v1/providers/bogus/test-connection", json.dumps({})
        )
        self.assertEqual(status, 404)

    # --- Speaker ↔ people mapping ------------------------------------------

    def _seed_people(self):
        vault = Path(self.config["vault_root"])
        people = vault / "02 Microsoft" / "01 People & Org"
        people.mkdir(parents=True)
        (people / "Aki Liu.md").write_text(
            "---\ntype: person\naliases: [\"Aki\", \"刘\"]\n---\n# Aki\n", encoding="utf-8")
        (people / "_template.md").write_text("---\ntype: person\n---\n", encoding="utf-8")
        cust = vault / "01 Customers" / "20 Acme" / "People"
        cust.mkdir(parents=True)
        (cust / "Bob Smith.md").write_text(
            "---\ntype: person\n---\n# Bob\n", encoding="utf-8")

    def _seed_diarized_transcript(self, note="Meetings/Diarized.md"):
        vault = Path(self.config["vault_root"])
        note_path = vault / note
        note_path.parent.mkdir(parents=True, exist_ok=True)
        note_path.write_text("# Note\n", encoding="utf-8")
        attach = note_path.parent / "_attachments"
        attach.mkdir(exist_ok=True)
        (attach / f"{note_path.stem}.transcript.md").write_text(
            "---\nspeakers: {\"1\": \"\", \"2\": \"\"}\nspeakers_confirmed: false\n---\n\n"
            "**Speaker 1:** Hello.\n\n**Speaker 2:** Hi.\n\n**Speaker 1:** Bye.\n",
            encoding="utf-8")
        return f"{PurePosixPath(note).parent}/_attachments/{note_path.stem}.transcript.md"

    def test_people_index_lists_org_notes(self):
        self._seed_people()
        status, body = self.request("GET", "/v1/people")
        self.assertEqual(status, 200)
        names = [p["name"] for p in body["people"]]
        self.assertIn("Aki Liu", names)
        self.assertIn("Bob Smith", names)
        self.assertNotIn("_template", names)
        aki = next(p for p in body["people"] if p["name"] == "Aki Liu")
        self.assertEqual(aki["aliases"], ["Aki", "刘"])

    def test_people_index_includes_person_id_and_invalidates_on_write(self):
        self._seed_people()
        # A note the app has never owned has no durable id yet.
        _, body = self.request("GET", "/v1/people")
        aki = next(p for p in body["people"] if p["name"] == "Aki Liu")
        self.assertEqual(aki["person_id"], "")
        # Storing a voiceprint takes ownership and mints one; the cache is
        # invalidated on the write, so the very next scan reflects it.
        status, _ = self.request(
            "POST", "/v1/people/Aki%20Liu/voiceprint", self._voiceprint_body())
        self.assertEqual(status, 200)
        _, body = self.request("GET", "/v1/people")
        aki = next(p for p in body["people"] if p["name"] == "Aki Liu")
        self.assertTrue(is_person_id(aki["person_id"]))

    def test_configured_people_dir_is_indexed(self):
        with self.server.config_lock:
            self.server.config["people_dir"] = "Team/People"
        person_id = str(uuid.uuid4())
        team = Path(self.config["vault_root"]) / "Team" / "People"
        team.mkdir(parents=True)
        (team / "Carol Ng.md").write_text(
            f"---\ntype: person\nperson_id: \"{person_id}\"\n---\n# Carol\n",
            encoding="utf-8")
        status, body = self.request("GET", "/v1/people")
        self.assertEqual(status, 200)
        carol = next((p for p in body["people"] if p["name"] == "Carol Ng"), None)
        self.assertIsNotNone(carol)
        self.assertEqual(carol["person_id"], person_id)

    def test_voiceprint_metadata_carries_person_id_and_no_vector(self):
        self.request("POST", "/v1/people/Aki%20Liu/voiceprint", self._voiceprint_body())
        status, body = self.request(
            "GET", "/v1/people/Aki%20Liu/voiceprint/metadata")
        self.assertEqual(status, 200)
        self.assertTrue(is_person_id(body["personId"]))
        # No embedding vector ever appears: the summary carries only scalars,
        # and the known vector components are absent.
        self.assertFalse(any(isinstance(v, list) for v in body.values()))
        blob = json.dumps(body)
        for leaked in ("embeddings", "0.19", "0.11"):
            self.assertNotIn(leaked, blob)

    def test_get_note_speakers_reads_frontmatter(self):
        rel = self._seed_diarized_transcript()
        status, body = self.request(
            "GET", "/v1/notes/speakers?note_path=" + urllib.parse.quote(rel))
        self.assertEqual(status, 200)
        self.assertEqual(body["speakerIds"], ["1", "2"])
        self.assertFalse(body["speakersConfirmed"])

    def test_post_note_speakers_replaces_and_confirms(self):
        rel = self._seed_diarized_transcript()
        status, body = self.request(
            "POST", "/v1/notes/speakers",
            json.dumps({"note_path": rel, "mapping": {"1": "Aki Liu"}}))
        self.assertEqual(status, 200)
        self.assertEqual(body["replacements"], 2)
        self.assertTrue(body["speakersConfirmed"])
        text = (Path(self.config["vault_root"]) / rel).read_text(encoding="utf-8")
        self.assertIn("**[[Aki Liu]]:**", text)
        self.assertIn("**Speaker 2:**", text)
        self.assertIn("\"1\": \"Aki Liu\"", text)

    def test_post_note_speakers_rejects_traversal(self):
        status, body = self.request(
            "POST", "/v1/notes/speakers",
            json.dumps({"note_path": "../evil.md", "mapping": {"1": "X"}}))
        self.assertEqual(status, 400)

    def test_post_note_speakers_rejects_non_md(self):
        status, _ = self.request(
            "POST", "/v1/notes/speakers",
            json.dumps({"note_path": "Meetings/x.txt", "mapping": {}}))
        self.assertEqual(status, 400)

    # --- Voiceprint sidecars + meeting footprint ----------------------------

    VOICEPRINT = {
        "model_version": "wespeaker-v2",
        "centroid": [0.1, 0.2, 0.3, 0.4],
        "centroid_sample_count": 3,
        "embeddings": [[0.1, 0.2, 0.3, 0.4], [0.11, 0.19, 0.31, 0.39]],
        "use_count": 17,
        "last_used": "2026-08-20T14:00:00Z",
        # Every well-behaved caller asserts consent_asserted explicitly; see
        # test_post_voiceprint_requires_consent_asserted* below for the
        # rejection path an old client (or one that forgot the flag) hits
        # instead. Note this is a caller-side assertion the server cannot
        # independently verify, not proof of real consent.
        "consent_asserted": True,
    }

    def _voiceprint_body(self, **overrides):
        payload = dict(self.VOICEPRINT)
        payload.update(overrides)
        return json.dumps(payload)

    def _person_note(self, name="Aki Liu"):
        return Path(self.config["vault_root"]) / "02 Microsoft" / "01 People & Org" / f"{name}.md"

    def _seed_footprint_meeting(self, name="Aki Liu", stem="20260820_1400 渠道周会"):
        vault = Path(self.config["vault_root"])
        attach = vault / "Meetings" / "_attachments"
        attach.mkdir(parents=True, exist_ok=True)
        (vault / "Meetings" / f"{stem}.md").write_text("# note\n", encoding="utf-8")
        (attach / f"{stem}.transcript.md").write_text(
            "---\n"
            "recorded_at: \"2026-08-20T14:00:00Z\"\n"
            "audio_metrics: {\"mix\": {\"duration_seconds\": 600}}\n"
            "speakers: {\"1\": \"" + name + "\", \"2\": \"Bob Smith\"}\n"
            "---\n\n"
            "**Speaker 1:** aaaa\n\n**Speaker 2:** bbbb\n",
            encoding="utf-8")
        (attach / f"{stem}.ai-draft.md").write_text(
            f"## 观点\n\n### [[{name}]]\n\n- one\n- two\n\n### [[Bob Smith]]\n\n- three\n",
            encoding="utf-8")

    def test_post_voiceprint_creates_sidecar_and_person_note(self):
        status, body = self.request(
            "POST", "/v1/people/Aki%20Liu/voiceprint", self._voiceprint_body())
        self.assertEqual(status, 200)
        self.assertTrue(body["written"])
        self.assertTrue(body["createdNote"])
        self.assertEqual(body["voiceprint"], ".voiceprints/Aki Liu.vpr.json")
        sidecar = Path(self.config["vault_root"]) / body["voiceprintPath"]
        self.assertTrue(sidecar.is_file())
        if os.name != "nt":
            self.assertEqual(oct(sidecar.stat().st_mode & 0o777), "0o600")
        stored = json.loads(sidecar.read_text(encoding="utf-8"))
        self.assertEqual(stored["model_version"], "wespeaker-v2")
        self.assertEqual(stored["name"], "Aki Liu")
        self.assertEqual(stored["schema_version"], 1)
        note = self._person_note().read_text(encoding="utf-8")
        self.assertIn("voiceprint: \".voiceprints/Aki Liu.vpr.json\"", note)
        self.assertIn("voice_confirmed_count: 17", note)
        # Vectors never reach the acknowledgement.
        self.assertNotIn("0.19", json.dumps(body))

    def test_get_voiceprint_metadata_route_returns_summary_only(self):
        """The versioned metadata sub-route is the sanctioned way for any
        caller — local or not — to get the vector-free summary. This is the
        API-level enforcement of the same rule the macOS control-API
        boundary docs describe: a bearer token is not a license to
        exfiltrate biometric vectors, only to see that a voiceprint exists
        and its shape."""
        self.request("POST", "/v1/people/Aki%20Liu/voiceprint", self._voiceprint_body())
        status, body = self.request(
            "GET", "/v1/people/Aki%20Liu/voiceprint/metadata")
        self.assertEqual(status, 200)
        self.assertNotIn("centroid", body)
        self.assertNotIn("embeddings", body)
        self.assertNotIn("0.19", json.dumps(body))
        self.assertEqual(body["dimension"], 4)
        self.assertEqual(body["sampleCount"], 2)
        self.assertEqual(body["centroidSampleCount"], 3)
        self.assertEqual(body["useCount"], 17)
        self.assertEqual(body["modelVersion"], "wespeaker-v2")
        self.assertEqual(body["notePath"], "02 Microsoft/01 People & Org/Aki Liu.md")

    def test_get_voiceprint_metadata_route_ignores_include_vectors(self):
        """The metadata route never gates on ``include`` — unlike the bare
        legacy route, an ``?include=vectors`` on this path changes nothing;
        it is not a way to smuggle vectors out of the versioned route."""
        self.request("POST", "/v1/people/Aki%20Liu/voiceprint", self._voiceprint_body())
        status, body = self.request(
            "GET", "/v1/people/Aki%20Liu/voiceprint/metadata?include=vectors")
        self.assertEqual(status, 200)
        self.assertNotIn("centroid", body)
        self.assertNotIn("embeddings", body)

    def test_get_voiceprint_bare_route_without_include_is_migration_error(self):
        """The bare legacy route must never silently answer 200 with a
        different schema than its historical full-vector contract: an
        un-migrated caller that still expects the old shape gets an
        explicit, versioned rejection instead of a 200 it would fail to
        decode. The rejection names the metadata route so a caller that
        only ever wanted a summary has a documented way to fix itself."""
        self.request("POST", "/v1/people/Aki%20Liu/voiceprint", self._voiceprint_body())
        status, body = self.request("GET", "/v1/people/Aki%20Liu/voiceprint")
        self.assertEqual(status, 426)
        self.assertEqual(body["error"], "voiceprint_endpoint_migrated")
        self.assertEqual(
            body["metadataRoute"], "/v1/people/Aki%20Liu/voiceprint/metadata")
        self.assertNotIn("centroid", body)
        self.assertNotIn("embeddings", body)

    def test_get_voiceprint_full_vectors_opt_in_from_loopback(self):
        """The one consumer of full vectors today — this machine's own
        macOS<->vault sync — opts in with ?include=vectors. This is a
        same-user, same-machine trusted-boundary carve-out (a loopback
        caller is presumed to already have local Vault access), not a claim
        that the server is hardened against a hostile caller; it is meant to
        go away once local voiceprint sync uses a local encrypted store
        instead of round-tripping vectors through this API. The test harness
        always connects over 127.0.0.1, so this exercises the same path
        VoiceprintVaultClient.fetch(name:) uses."""
        self.request("POST", "/v1/people/Aki%20Liu/voiceprint", self._voiceprint_body())
        status, body = self.request(
            "GET", "/v1/people/Aki%20Liu/voiceprint?include=vectors")
        self.assertEqual(status, 200)
        self.assertEqual(body["centroid"], [0.1, 0.2, 0.3, 0.4])
        self.assertEqual(len(body["embeddings"]), 2)
        self.assertEqual(body["use_count"], 17)

    def test_get_voiceprint_full_vectors_denied_off_loopback(self):
        """A request that asks for ?include=vectors but did not actually
        arrive over the loopback socket must not receive a 200 at all —
        neither the old full payload nor a downgraded summary. It gets the
        same explicit migration error as any other bare-route caller, so a
        server opted into a LAN bind (still permitted by _host_allowed's
        Host-header check) never lets a remote peer read raw vectors, and
        never lets it silently decode a 200 as the wrong shape either."""
        self.request("POST", "/v1/people/Aki%20Liu/voiceprint", self._voiceprint_body())
        with mock.patch.object(
                control_api.QueueControlHandler, "_is_loopback_peer",
                return_value=False):
            status, body = self.request(
                "GET", "/v1/people/Aki%20Liu/voiceprint?include=vectors")
        self.assertEqual(status, 426)
        self.assertEqual(body["error"], "voiceprint_endpoint_migrated")
        self.assertNotIn("centroid", body)
        self.assertNotIn("embeddings", body)

    def test_get_voiceprint_metadata_missing_is_404(self):
        status, _ = self.request(
            "GET", "/v1/people/Nobody/voiceprint/metadata")
        self.assertEqual(status, 404)

    def test_get_voiceprint_bare_route_missing_is_still_migration_error(self):
        """The bare route's migration rejection fires before existence is
        even checked — a caller using the wrong (legacy) route for a
        nonexistent person still gets pointed at the metadata route, not a
        404 that would suggest the route itself was otherwise fine."""
        status, body = self.request("GET", "/v1/people/Nobody/voiceprint")
        self.assertEqual(status, 426)
        self.assertEqual(body["error"], "voiceprint_endpoint_migrated")

    def test_post_voiceprint_requires_consent_asserted(self):
        """A client that omits the consent_asserted flag entirely — e.g. an
        old build predating this contract — gets an explicit, unambiguous
        rejection instead of a silent write. This is a contract guard, not
        independent server-side consent verification: the server still
        cannot tell whether the caller's assertion is true."""
        payload = dict(self.VOICEPRINT)
        del payload["consent_asserted"]
        status, body = self.request(
            "POST", "/v1/people/Aki%20Liu/voiceprint", json.dumps(payload))
        self.assertEqual(status, 403)
        self.assertEqual(body["error"], "consent_not_asserted")
        self.assertFalse(
            (Path(self.config["vault_root"]) / "02 Microsoft" / "01 People & Org"
             / ".voiceprints").exists())

    def test_post_voiceprint_rejects_explicit_consent_asserted_false(self):
        status, body = self.request(
            "POST", "/v1/people/Aki%20Liu/voiceprint",
            self._voiceprint_body(consent_asserted=False))
        self.assertEqual(status, 403)
        self.assertEqual(body["error"], "consent_not_asserted")

    def test_post_voiceprint_rejects_bad_payloads(self):
        for payload in (
            self._voiceprint_body(model_version=""),
            self._voiceprint_body(centroid=[0.1, "x", 0.3, 0.4]),
            self._voiceprint_body(centroid=[0.1, 0.2], embeddings=[[0.1, 0.2, 0.3, 0.4]]),
            self._voiceprint_body(centroid=None, embeddings=[]),
        ):
            status, _ = self.request("POST", "/v1/people/Aki%20Liu/voiceprint", payload)
            self.assertEqual(status, 400, payload)

    def test_voiceprint_path_rejects_traversal(self):
        for raw in ("..%2F..%2Fetc%2Fpasswd", "%2E%2E", ".hidden", "a%00b"):
            status, _ = self.request(
                "POST", f"/v1/people/{raw}/voiceprint", self._voiceprint_body())
            self.assertEqual(status, 400, raw)
        outside = Path(self.config["vault_root"]).parent / "passwd.vpr.json"
        self.assertFalse(outside.exists())

    def test_post_voiceprint_preserves_user_note_content(self):
        note = self._person_note()
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(
            "---\ntype: person\ncustomer: Acme\ntags: [vip]\n---\n\n"
            "# Aki Liu\n\n手写笔记，不能被覆盖。\n",
            encoding="utf-8")
        self._seed_footprint_meeting()
        status, _ = self.request(
            "POST", "/v1/people/Aki%20Liu/voiceprint", self._voiceprint_body())
        self.assertEqual(status, 200)
        first = note.read_text(encoding="utf-8")
        self.assertIn("手写笔记，不能被覆盖。", first)
        self.assertIn("customer: Acme", first)
        self.assertIn("tags: [vip]", first)
        self.assertIn("## 会议足迹", first)
        self.assertIn("[[20260820_1400 渠道周会]]", first)
        self.assertIn("观点 2 条", first)
        # Second write is byte-identical: the managed block is replaced, never
        # appended a second time.
        self.request("POST", "/v1/people/Aki%20Liu/voiceprint", self._voiceprint_body())
        self.assertEqual(note.read_text(encoding="utf-8"), first)
        self.assertEqual(first.count("<!-- aimeetings:begin footprint -->"), 1)

    def test_footprint_reports_meetings_and_estimated_time(self):
        self._seed_footprint_meeting()
        status, body = self.request("GET", "/v1/people/Aki%20Liu/footprint")
        self.assertEqual(status, 200)
        self.assertEqual(len(body["meetings"]), 1)
        row = body["meetings"][0]
        self.assertEqual(row["meeting"], "20260820_1400 渠道周会")
        self.assertEqual(row["utterances"], 1)
        self.assertEqual(row["viewpoints"], 2)
        self.assertAlmostEqual(row["spoken_seconds"], 300.0, places=1)

    def test_footprint_rejects_bad_limit(self):
        status, _ = self.request("GET", "/v1/people/Aki%20Liu/footprint?limit=0")
        self.assertEqual(status, 400)

    def test_delete_voiceprint_clears_sidecar_and_note_keys(self):
        self._seed_footprint_meeting()
        self.request("POST", "/v1/people/Aki%20Liu/voiceprint", self._voiceprint_body())
        note = self._person_note()
        with note.open("a", encoding="utf-8") as stream:
            stream.write("\n用户补充内容。\n")
        status, body = self.request("DELETE", "/v1/people/Aki%20Liu/voiceprint")
        self.assertEqual(status, 200)
        self.assertTrue(body["deleted"])
        text = note.read_text(encoding="utf-8")
        self.assertNotIn("voiceprint:", text)
        self.assertNotIn("voice_confirmed_count:", text)
        self.assertNotIn("aimeetings:begin footprint", text)
        self.assertIn("用户补充内容。", text)
        self.assertFalse(
            (Path(self.config["vault_root"]) / "02 Microsoft" / "01 People & Org"
             / ".voiceprints").exists())
        status, _ = self.request("DELETE", "/v1/people/Aki%20Liu/voiceprint")
        self.assertEqual(status, 404)

    def test_list_and_purge_voiceprints(self):
        self.request("POST", "/v1/people/Aki%20Liu/voiceprint", self._voiceprint_body())
        self.request("POST", "/v1/people/Bob%20Smith/voiceprint", self._voiceprint_body())
        status, body = self.request("GET", "/v1/people/voiceprints")
        self.assertEqual(status, 200)
        names = sorted(entry["name"] for entry in body["voiceprints"])
        self.assertEqual(names, ["Aki Liu", "Bob Smith"])
        self.assertEqual(body["voiceprints"][0]["dimension"], 4)
        self.assertNotIn("\"centroid\"", json.dumps(body))
        self.assertNotIn("\"embeddings\"", json.dumps(body))
        status, body = self.request("DELETE", "/v1/people/voiceprints")
        self.assertEqual(status, 200)
        self.assertEqual(body["deleted"], 2)
        status, body = self.request("GET", "/v1/people/voiceprints")
        self.assertEqual(body["voiceprints"], [])

    def test_unknown_people_subroute_is_404(self):
        status, _ = self.request("GET", "/v1/people/Aki%20Liu/unknown")
        self.assertEqual(status, 404)


class ConfiguredPeopleDirAPITests(unittest.TestCase):
    """End-to-end cover for a vault whose ``people_dir`` is configured away
    from the built-in globs.

    The unit tests prove the scan widens; these prove it reaches the two routes
    a user actually feels — the speaker picker, and the privacy purge.
    """

    PEOPLE_DIR = "Team/Humans"

    def setUp(self):
        self.root = SCRATCH / uuid.uuid4().hex
        self.root.mkdir(parents=True)
        self.config_path = _write_config(self.root)
        raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        raw["people_dir"] = self.PEOPLE_DIR
        self.config_path.write_text(json.dumps(raw), encoding="utf-8")
        self.config = normalized_config(self.config_path)
        self.db_path = Path(self.config["state_dir"]) / "queue.sqlite3"
        QueueDB(self.db_path).close()
        vault = Path(self.config["vault_root"])
        custom = vault / self.PEOPLE_DIR
        custom.mkdir(parents=True, exist_ok=True)
        (custom / "Zoe Custom.md").write_text(
            "---\ntype: person\n---\n# Zoe\n", encoding="utf-8")
        self.server, self.thread = start_control_server(
            self.config, self.db_path, config_path=self.config_path
        )
        self.port = self.server.server_address[1]
        self.token = Path(
            self.config["control_api"]["token_file"]).read_text(encoding="utf-8")

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        shutil.rmtree(self.root, ignore_errors=True)
        if SCRATCH.exists() and not any(SCRATCH.iterdir()):
            SCRATCH.rmdir()

    def request(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Authorization": "Bearer " + self.token}
        if body is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        payload = json.loads(response.read().decode("utf-8"))
        conn.close()
        return response.status, payload

    def test_people_route_sees_the_configured_directory(self):
        status, body = self.request("GET", "/v1/people")
        self.assertEqual(status, 200)
        self.assertIn("Zoe Custom", [p["name"] for p in body["people"]])

    def test_purge_erases_a_voiceprint_in_the_configured_directory(self):
        """A privacy control that cannot see the directory would report success
        while the biometric data it promised to erase stayed on disk."""
        body = json.dumps({
            "model_version": "wespeaker-v2",
            "centroid": [0.1, 0.2, 0.3, 0.4],
            "centroid_sample_count": 3,
            "use_count": 1,
            "last_used": "2026-08-20T14:00:00Z",
            # Required since the voiceprint consent gate landed; this test is
            # about directory visibility, not the gate itself.
            "consent_asserted": True,
        })
        status, _ = self.request(
            "POST", "/v1/people/Zoe%20Custom/voiceprint", body)
        self.assertEqual(status, 200)
        status, listed = self.request("GET", "/v1/people/voiceprints")
        self.assertEqual(
            [entry["name"] for entry in listed["voiceprints"]], ["Zoe Custom"])
        status, purged = self.request("DELETE", "/v1/people/voiceprints")
        self.assertEqual(status, 200)
        self.assertEqual(purged["deleted"], 1)
        vault = Path(self.config["vault_root"])
        survivors = [
            path for path in (vault / self.PEOPLE_DIR).rglob("*.vpr.json")]
        self.assertEqual(survivors, [])


class PeopleStoreTests(unittest.TestCase):
    def test_managed_block_is_idempotent_and_bounded(self):
        body = "# Title\n\n用户段落\n"
        once = replace_managed_block(body, "footprint", "## 会议足迹\n\n- [[A]]")
        twice = replace_managed_block(once, "footprint", "## 会议足迹\n\n- [[A]]")
        self.assertEqual(once, twice)
        self.assertIn("用户段落", once)
        changed = replace_managed_block(once, "footprint", "## 会议足迹\n\n- [[B]]")
        self.assertIn("- [[B]]", changed)
        self.assertNotIn("- [[A]]", changed)
        self.assertIn("用户段落", changed)

    def test_unbalanced_marker_never_swallows_user_content(self):
        body = "# T\n\n<!-- aimeetings:begin footprint -->\n重要内容\n"
        result = replace_managed_block(body, "footprint", "## 会议足迹")
        self.assertIn("重要内容", result)

    def test_person_name_validation_blocks_traversal(self):
        for bad in ("../x", "a/b", "a\\b", "", " ", ".", "..", ".hidden", "x" * 200,
                    "a\x00b", "tail.", 42, None):
            with self.assertRaises(PermanentError, msg=repr(bad)):
                validate_person_name(bad)
        self.assertEqual(validate_person_name("  张三 "), "张三")

    def test_stem_candidates_isolate_unsafe_names(self):
        self.assertEqual(stem_candidates("张三")[0], "张三")
        unsafe = stem_candidates("A:B")
        self.assertEqual(len(unsafe), 1)
        self.assertTrue(unsafe[0].startswith("A_B-"))
        # Deterministic across calls so every device resolves the same file.
        self.assertEqual(unsafe, stem_candidates("A:B"))

    def test_normalize_voiceprint_requires_model_version(self):
        with self.assertRaises(PermanentError):
            normalize_voiceprint({"centroid": [0.1, 0.2]}, "Aki")
        record = normalize_voiceprint(
            {"model_version": "m1", "centroid": [0.1, 0.2], "use_count": -3}, "Aki")
        self.assertEqual(record["schema_version"], 1)
        self.assertEqual(record["use_count"], 0)
        self.assertEqual(record["name"], "Aki")

    # --- durable person_id on the person note -------------------------------

    def _apply(self, text, *, voiceprint_ref="ref/x.vpr.json"):
        return apply_person_note_update(
            text,
            voiceprint_ref=voiceprint_ref,
            confirmed_count=1,
            last_meeting=None,
            footprint=None,
        )

    def test_person_id_minted_once_and_stable_across_updates(self):
        original = "---\ntype: person\naliases: [\"Aki\"]\n---\n# Aki\n\n手写段落\n"
        first = self._apply(original)
        person_id = read_person_id(first)
        self.assertTrue(is_person_id(person_id))
        # A second store must not re-mint: the identity is durable.
        second = self._apply(first, voiceprint_ref="ref/y.vpr.json")
        self.assertEqual(read_person_id(second), person_id)
        # Exactly one person_id line ever exists.
        self.assertEqual(second.count(f"{PERSON_ID_KEY}:"), 1)

    def test_person_id_preserves_every_other_byte(self):
        original = "---\ntype: person\naliases: [\"Aki\", \"刘\"]\nrole: PM\n---\n# Aki\n\n手写段落\n"
        updated = self._apply(original)
        # Every original line survives verbatim; only the id line is added.
        for line in ("type: person", "aliases: [\"Aki\", \"刘\"]", "role: PM"):
            self.assertIn(line, updated)
        self.assertIn("# Aki\n\n手写段落\n", updated)
        person_id = read_person_id(updated)
        # Removing exactly the app-owned lines returns the original note byte
        # for byte: the user's keys, their order, and the body are untouched.
        without = updated
        for line in (f'{PERSON_ID_KEY}: "{person_id}"\n',
                     'voiceprint: "ref/x.vpr.json"\n',
                     'voice_confirmed_count: 1\n'):
            without = without.replace(line, "", 1)
        self.assertEqual(without, original)

    def test_person_id_survives_voiceprint_deletion(self):
        original = "---\ntype: person\n---\n# Aki\n"
        stored = self._apply(original)
        person_id = read_person_id(stored)
        self.assertTrue(is_person_id(person_id))
        cleared = clear_person_note_voiceprint(stored)
        # Deleting a voiceprint withdraws biometric data, not the person.
        self.assertEqual(read_person_id(cleared), person_id)
        self.assertNotIn("voiceprint:", cleared)

    def test_person_id_minted_for_note_without_frontmatter(self):
        stored = self._apply("# Aki\n\n只有正文\n")
        self.assertTrue(is_person_id(read_person_id(stored)))
        self.assertIn("只有正文", stored)

    def test_no_mint_when_app_does_not_take_ownership(self):
        # A footprint-only update (no voiceprint stored) must not mint an id.
        text = apply_person_note_update(
            "---\ntype: person\n---\n# Aki\n",
            voiceprint_ref=None, confirmed_count=None,
            last_meeting=None, footprint="## 会议足迹\n\n_暂无_")
        self.assertEqual(read_person_id(text), "")
        # The deletion sentinel must not mint one either.
        deleted = apply_person_note_update(
            "---\ntype: person\n---\n# Aki\n",
            voiceprint_ref="", confirmed_count=None,
            last_meeting=None, footprint=None)
        self.assertEqual(read_person_id(deleted), "")

    def test_people_signature_covers_the_configured_dir_it_scans(self):
        """The cache fingerprint has to watch every file the index reads.

        ``build_people_index`` gained ``extra_dirs`` so a configured
        ``people_dir`` is indexed; if the signature kept watching only the
        built-in globs, an external edit there (the user renaming a person in
        Obsidian) would never invalidate the cache and ``/v1/people`` would
        serve a stale name indefinitely.
        """
        SCRATCH.mkdir(parents=True, exist_ok=True)
        root = Path(tempfile.mkdtemp(dir=str(SCRATCH)))
        self.addCleanup(shutil.rmtree, root, True)
        team = root / "Team" / "People"
        team.mkdir(parents=True)
        note = team / "Carol Ng.md"
        note.write_text("---\ntype: person\n---\n# Carol\n", encoding="utf-8")

        bare = people_source_signature(root)
        watched = people_source_signature(root, extra_dirs=("Team/People",))
        self.assertEqual(bare, ())
        self.assertEqual(len(watched), 1)

        note.write_text("---\ntype: person\naliases: [C]\n---\n# Carol\n",
                        encoding="utf-8")
        self.assertNotEqual(people_source_signature(root, extra_dirs=("Team/People",)),
                            watched)

    def test_configured_people_extra_dirs_guards_unsafe_values(self):
        self.assertEqual(configured_people_extra_dirs({"people_dir": "People"}), ("People",))
        self.assertEqual(configured_people_extra_dirs({"people_dir": "  Team/People  "}),
                         ("Team/People",))
        for unsafe in ("/abs/People", "../People", "a/../../etc"):
            self.assertEqual(configured_people_extra_dirs({"people_dir": unsafe}), (),
                             msg=unsafe)


class WikilinkConsistencyTests(unittest.TestCase):
    """A wikilink resolves by name, so the person profile and the AI draft have
    to render the same name identically or they address two different notes and
    the backlink that makes a profile a cross-meeting hub does not exist.

    These assertions exist to fail the moment either side drifts again.
    """

    # Names that actually exercise the sanitiser: brackets, pipes, headings,
    # block refs, newlines, and runs of whitespace.
    NAMES = [
        "Aki Liu", "Aki[Liu]", "A|B", "X#Y", "Z^1", "张三",
        "Multi  Space", "Line\r\nBreak", "  Padded  ", "[[Nested]]",
    ]

    def test_wikilink_target_matches_person_ref(self):
        for name in self.NAMES:
            with self.subTest(name=name):
                self.assertEqual(_wikilink(name), _person_ref(name), name)

    def test_deleting_instead_of_spacing_would_be_caught(self):
        # The concrete regression this guards: substituting "" instead of " "
        # yields [[AkiLiu]] against the draft's [[Aki Liu]].
        self.assertEqual(_wikilink("Aki[Liu]"), "[[Aki Liu]]")
        self.assertEqual(_wikilink("A|B"), "[[A B]]")

    def test_meeting_names_keep_person_specific_branches_out(self):
        # A meeting is not a person: these must stay real links even though
        # _person_ref would rewrite or unlink them.
        self.assertEqual(_wikilink("Unknown"), "[[Unknown]]")
        self.assertEqual(_wikilink("待定"), "[[待定]]")
        self.assertEqual(_wikilink("Speaker training"), "[[Speaker training]]")


class PlaceholderPersonNameTests(unittest.TestCase):
    def test_placeholder_names_are_rejected(self):
        for bad in ["TBD", "tbd", "待定", "未知", "无", "unassigned",
                    "Speaker 2", "speaker A", "说话人3", "发言人 1"]:
            with self.subTest(name=bad):
                with self.assertRaises(PermanentError):
                    validate_person_name(bad)

    def test_real_names_still_pass(self):
        for good in ["Aki Liu", "张三", "Speaker Institute Ltd", "Bob"]:
            with self.subTest(name=good):
                self.assertEqual(validate_person_name(good), good)


class ConfigReadOnlyTests(unittest.TestCase):
    def test_apply_config_update_is_atomic_and_whitelisted(self):
        root = SCRATCH / uuid.uuid4().hex
        root.mkdir(parents=True)
        try:
            config_path = _write_config(root)
            normalized = apply_config_update(
                config_path, {"azure_speech": {"locales": ["zh-CN"]}}
            )
            self.assertEqual(normalized["azure_speech"]["locales"], ["zh-CN"])
            # no partial file left behind
            partial = config_path.with_name("." + config_path.name + ".partial")
            self.assertFalse(partial.exists())
            snapshot = public_config(normalized)
            self.assertNotIn("token_command", json.dumps(snapshot))
        finally:
            shutil.rmtree(root, ignore_errors=True)
            if SCRATCH.exists() and not any(SCRATCH.iterdir()):
                SCRATCH.rmdir()


class ExtractAiDraftBodyTests(unittest.TestCase):
    def test_strips_wrapper_and_demotes_headings(self):
        from transcription_queue.core import extract_ai_draft_body
        body = extract_ai_draft_body(
            "---\nstatus: unreviewed\n---\n\n# AI Draft - Unreviewed\n\n"
            "> [!warning] Review required\n> Machine-generated.\n\n"
            "## Draft Summary\n\nShipped.\n\n## Risks\n\n- None identified.\n"
        )
        self.assertTrue(body.startswith("### Draft Summary"))
        self.assertIn("### Risks", body)
        self.assertNotIn("unreviewed", body)
        self.assertNotIn("[!warning]", body)

    def test_keeps_blockquotes_inside_sections(self):
        from transcription_queue.core import extract_ai_draft_body
        body = extract_ai_draft_body("## Notes\n\n> verbatim quote\n")
        self.assertIn("> verbatim quote", body)

    def test_empty_input_yields_empty_body(self):
        from transcription_queue.core import extract_ai_draft_body
        self.assertEqual(extract_ai_draft_body("---\nx: y\n---\n"), "")


if __name__ == "__main__":
    unittest.main()


class GatewayModelClassificationTests(unittest.TestCase):
    """list_gateway_models 的音频/文本分类规则。"""

    def test_buckets(self):
        from unittest import mock
        from transcription_queue import control_api

        ids = [
            "whisper", "gpt-4o-transcribe-diarize", "gpt-4o-mini-tts",
            "gpt-4o", "claude-opus-4.8", "gpt-image-2", "text-embedding-3-large",
        ]
        payload = json.dumps({"data": [{"id": i} for i in ids]}).encode()
        response = mock.MagicMock()
        response.read.return_value = payload
        response.__enter__ = lambda s: s
        response.__exit__ = mock.MagicMock(return_value=False)
        config = {"litellm_speech": {
            "endpoint": "https://gw.example/v1/audio/transcriptions",
            "key_service": "svc", "key_account": "acct",
        }}
        with mock.patch.object(control_api, "_MODELS_CACHE", {"at": 0.0, "data": None}), \
             mock.patch("transcription_queue.core.KeychainSecretSource") as source, \
             mock.patch("urllib.request.urlopen", return_value=response):
            source.return_value.get.return_value = "k"
            result = control_api.list_gateway_models(config)
        self.assertEqual(result["transcription"], ["gpt-4o-transcribe-diarize", "whisper"])
        self.assertEqual(result["text"], ["claude-opus-4.8", "gpt-4o"])
        self.assertNotIn("gpt-4o-mini-tts", result["transcription"])
        self.assertNotIn("gpt-image-2", result["text"])

    def test_falls_back_to_azure_speech_gateway_or_ai_draft_for_models(self):
        from unittest import mock
        from transcription_queue import control_api

        payload = json.dumps({"data": [{"id": "mai-transcribe-2.5"}, {"id": "claude-sonnet-5"}]}).encode()
        response = mock.MagicMock()
        response.read.return_value = payload
        response.__enter__ = lambda s: s
        response.__exit__ = mock.MagicMock(return_value=False)
        config = {
            "azure_speech": {
                "endpoint": "https://your-gateway.example.com",
                "model": "mai-transcribe-2.5",
                "key_service": "svc", "key_account": "acct",
            }
        }
        with mock.patch.object(control_api, "_MODELS_CACHE", {"at": 0.0, "data": None}), \
             mock.patch("transcription_queue.core.KeychainSecretSource") as source, \
             mock.patch("urllib.request.urlopen", return_value=response) as opener:
            source.return_value.get.return_value = "k"
            result = control_api.list_gateway_models(config)
        self.assertEqual(opener.call_args.args[0].full_url, "https://your-gateway.example.com/v1/models")
        self.assertEqual(result["transcription"], ["mai-transcribe-2.5"])
        self.assertEqual(result["text"], ["claude-sonnet-5"])

    def test_ai_draft_probe_follows_claude_messages_route(self):
        from transcription_queue import control_api

        self.assertEqual(
            control_api._provider_probe_url("ai_draft", {
                "endpoint": "https://your-gateway.example.com/v1/chat/completions",
                "model": "claude-sonnet-5",
            }),
            "https://your-gateway.example.com/v1/messages",
        )
        self.assertEqual(
            control_api._provider_probe_url("ai_draft", {
                "endpoint": "https://your-gateway.example.com",
                "model": "gpt-5.6",
            }),
            "https://your-gateway.example.com/v1/chat/completions",
        )


class AzureCliAuthTests(unittest.TestCase):
    def test_azure_cli_status_parses_logged_in_account(self):
        from unittest import mock
        from transcription_queue import control_api, core

        completed = mock.Mock(
            returncode=0,
            stdout=json.dumps({
                "name": "Synthetic Sub",
                "tenantId": "00000000-0000-0000-0000-000000000001",
                "user": {"name": "davidzhang@contoso.com"},
            }),
            stderr="",
        )
        with mock.patch.object(core.AADTokenSource, "resolve_executable", return_value="C:/Tools/az.cmd"), \
             mock.patch("subprocess.run", return_value=completed):
            st = control_api.azure_cli_status()
        self.assertTrue(st["installed"])
        self.assertTrue(st["loggedIn"])
        self.assertEqual(st["account"], "davidzhang@contoso.com")
        self.assertEqual(st["subscription"], "Synthetic Sub")

    def test_azure_cli_status_reports_missing_cli(self):
        from unittest import mock
        from transcription_queue import control_api, core

        with mock.patch.object(core.AADTokenSource, "resolve_executable", return_value="az"), \
             mock.patch("shutil.which", return_value=None):
            st = control_api.azure_cli_status()
        self.assertFalse(st["installed"])
        self.assertFalse(st["loggedIn"])

    def test_resolve_executable_prefers_which_result(self):
        from unittest import mock
        from transcription_queue import core

        with mock.patch("shutil.which", return_value=r"C:\Program Files\Azure\az.CMD"):
            self.assertEqual(core.AADTokenSource.resolve_executable("az"), r"C:\Program Files\Azure\az.CMD")


class EndpointReachabilityTests(unittest.TestCase):
    """探测必须与转录路径一样容忍丢连接，否则它比它所描述的东西更严格。"""

    def _probe(self, side_effect):
        from unittest import mock
        from transcription_queue import control_api

        with mock.patch("urllib.request.urlopen", side_effect=side_effect) as opener, \
             mock.patch.object(control_api.time, "sleep") as sleeper:
            ok, detail = control_api._endpoint_reachable("https://gw.example/v1")
        return ok, detail, opener.call_count, sleeper.call_count

    def test_fast_transcription_route_is_probed_with_post(self):
        # Azure answers GET on `:transcribe` with 404 although the route exists
        # (POST gets 400 "Audio data must be provided"), so a GET probe flagged
        # every healthy Azure Speech resource as missing its route.
        import io
        import urllib.error
        from unittest import mock
        from transcription_queue import control_api

        methods = []

        def opener(request, timeout=None):
            methods.append(request.get_method())
            code = 404 if request.get_method() == "GET" else 400
            raise urllib.error.HTTPError(request.full_url, code, "x", {}, io.BytesIO(b""))

        settings = {"endpoint": "https://contoso-speech.cognitiveservices.azure.com",
                    "api_path": "/speechtotext/transcriptions:transcribe", "auth_mode": "aad"}
        with mock.patch("urllib.request.urlopen", side_effect=opener), \
             mock.patch("transcription_queue.core.AADTokenSource.get", return_value="t"):
            result = control_api.test_provider_connection({"azure_speech": settings}, "azure_speech")
        self.assertEqual(methods, ["POST"])
        self.assertTrue(result["ok"], result)

    @staticmethod
    def _response(status):
        from unittest import mock

        response = mock.MagicMock()
        response.status = status
        response.__enter__ = lambda s: s
        response.__exit__ = mock.MagicMock(return_value=False)
        return response

    def test_missing_route_is_not_reported_as_reachable(self):
        """404 说明主机在，但请求要走的路由不在。把它算作健康，用户就只能
        从死信里发现真相。"""
        import io, urllib.error

        ok, detail, calls, _ = self._probe([
            urllib.error.HTTPError("https://gw.example/v1", 404, "Not Found", {},
                                   io.BytesIO(b'{"detail":"Not Found"}')),
        ])
        self.assertFalse(ok)
        self.assertEqual(detail, "HTTP 404")
        self.assertEqual(calls, 1)

    def test_method_not_allowed_still_counts_as_reachable(self):
        """405 与 404 不同：路由存在，只是不接受探测用的 GET。"""
        import io, urllib.error

        ok, detail, _, _ = self._probe([
            urllib.error.HTTPError("https://gw.example/v1", 405, "Nope", {},
                                   io.BytesIO(b"")),
        ])
        self.assertTrue(ok)
        self.assertEqual(detail, "HTTP 405")

    def test_azure_speech_probe_targets_the_transcription_route(self):
        from transcription_queue import control_api, core

        url = control_api._provider_probe_url("azure_speech", {
            "endpoint": "https://gw.example/",
            "api_path": "/speechtotext/transcriptions:transcribe",
        })
        # With the same api-version the upload sends: Azure answers 404 without it.
        self.assertEqual(
            url, "https://gw.example/speechtotext/transcriptions:transcribe"
                 f"?api-version={core.FAST_TRANSCRIPTION_API_VERSION}")
        url = control_api._provider_probe_url("azure_speech", {
            "endpoint": "https://gw.example", "api_path": "/v1/audio/fast-transcriptions",
            "api_version": "2025-10-15"})
        self.assertTrue(url.endswith("/v1/audio/fast-transcriptions?api-version=2025-10-15"), url)

    def test_missing_provider_selects_litellm_in_status(self):
        from unittest import mock
        from transcription_queue import control_api

        with mock.patch.object(
            control_api,
            "keychain_key_status",
            return_value={"configured": False, "present": False},
        ):
            statuses = control_api.provider_status({})
        active = [status["name"] for status in statuses if status["active"]]
        self.assertEqual(active, ["litellm_speech"])

    def test_transient_connection_drop_is_retried(self):
        import urllib.error

        ok, detail, calls, sleeps = self._probe([
            urllib.error.URLError("connection reset"),
            self._response(200),
        ])
        self.assertTrue(ok)
        self.assertEqual(detail, "HTTP 200")
        self.assertEqual(calls, 2)
        self.assertEqual(sleeps, 1)

    def test_http_status_answers_immediately_without_retry(self):
        """401 说的是「凭据不对」，不是「端点不可达」——重试它只会拖慢结论。"""
        import urllib.error

        ok, detail, calls, sleeps = self._probe(
            urllib.error.HTTPError("https://gw.example/v1", 401, "Unauthorized", {}, None)
        )
        self.assertTrue(ok)
        self.assertEqual(detail, "HTTP 401")
        self.assertEqual(calls, 1)
        self.assertEqual(sleeps, 0)

    def test_persistent_failure_reports_attempt_count(self):
        import urllib.error
        from transcription_queue import control_api

        ok, detail, calls, sleeps = self._probe(urllib.error.URLError("no route"))
        self.assertFalse(ok)
        self.assertIn(str(control_api._REACHABILITY_ATTEMPTS), detail)
        self.assertEqual(calls, control_api._REACHABILITY_ATTEMPTS)
        self.assertEqual(sleeps, control_api._REACHABILITY_ATTEMPTS - 1)

    def test_non_http_scheme_never_opens_a_connection(self):
        from unittest import mock
        from transcription_queue import control_api

        with mock.patch("urllib.request.urlopen", side_effect=AssertionError) as opener:
            ok, detail = control_api._endpoint_reachable("ftp://gw.example")
        self.assertFalse(ok)
        self.assertIn("HTTP(S)", detail)
        self.assertEqual(opener.call_count, 0)


class MeetingJournalControlAPITests(unittest.TestCase):
    """HTTP-level coverage for the Vault-first P0 slice-2 meeting endpoints.

    These endpoints wrap the durable MeetingJournal core with a minimal
    loopback control-plane surface: create meeting, append command, read
    timeline, read status. No real Vault/Azure calls happen here.
    """

    def setUp(self):
        self.root = SCRATCH / uuid.uuid4().hex
        self.state = self.root / "state"
        self.vault = self.root / "vault"
        self.state.mkdir(parents=True)
        self.vault.mkdir(parents=True)
        self.db_path = self.state / "queue.sqlite3"
        self.token_path = self.state / "control.token"
        self.endpoint_path = self.state / "control.endpoint.json"
        self.config = {
            "state_dir": str(self.state),
            "vault_root": str(self.vault),
            "control_api": {
                "port": 0,
                "token_file": str(self.token_path),
                "endpoint_file": str(self.endpoint_path),
            },
        }
        self.server, self.thread = start_control_server(self.config, self.db_path)
        self.port = self.server.server_address[1]
        self.token = self.token_path.read_text(encoding="utf-8")

    def tearDown(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=5)
        shutil.rmtree(self.root, ignore_errors=True)
        if SCRATCH.exists() and not any(SCRATCH.iterdir()):
            SCRATCH.rmdir()

    # --- helpers -------------------------------------------------------

    def request(self, method, path, token=None, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        request_headers = {"Authorization": "Bearer " + (token if token is not None else self.token)}
        request_headers.update(headers or {})
        conn.request(method, path, body=body, headers=request_headers)
        response = conn.getresponse()
        raw = response.read()
        payload = None
        if raw:
            try:
                payload = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                payload = None
        conn.close()
        return response, payload

    def create_meeting(self, idempotency_key=None, via_header=True, body_extra=None):
        headers = {}
        body_dict = dict(body_extra or {})
        if idempotency_key is not None:
            if via_header:
                headers["Idempotency-Key"] = idempotency_key
            else:
                body_dict["idempotency_key"] = idempotency_key
        response, payload = self.request(
            "POST", "/v1/meetings", headers=headers,
            body=json.dumps(body_dict).encode("utf-8"),
        )
        return response.status, payload

    def command(self, meeting_id, **overrides):
        payload = {
            "version": 1,
            "meeting_id": meeting_id,
            "command_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "event_type": "meeting.updated",
            "payload": {"title": "Weekly Product Sync"},
            "submitted_at": "2026-08-29T10:00:00+00:00",
        }
        payload.update(overrides)
        return payload

    def append(self, meeting_id, **overrides):
        response, payload = self.request(
            "POST", f"/v1/meetings/{meeting_id}/events",
            body=json.dumps(self.command(meeting_id, **overrides)).encode("utf-8"),
        )
        return response.status, payload

    def events_path(self, meeting_id):
        return self.state / JOURNAL_FOLDER / meeting_id / EVENTS_FILE

    def lock_path(self, meeting_id):
        return self.state / JOURNAL_FOLDER / meeting_id / LOCK_FILE

    def registry_path(self):
        return self.state / JOURNAL_FOLDER / MEETING_CREATION_REGISTRY_FILE

    # --- auth ------------------------------------------------------------

    def test_meeting_endpoints_require_bearer_auth(self):
        status, created = self.create_meeting()
        meeting_id = created["meetingId"]
        cases = [
            ("POST", "/v1/meetings", json.dumps({}).encode("utf-8")),
            ("POST", f"/v1/meetings/{meeting_id}/events",
             json.dumps(self.command(meeting_id)).encode("utf-8")),
            ("GET", f"/v1/meetings/{meeting_id}/timeline", None),
            ("GET", f"/v1/meetings/{meeting_id}/status", None),
        ]
        for method, path, body in cases:
            response, payload = self.request(method, path, token="wrong-token", body=body)
            self.assertEqual(response.status, 401, path)
            self.assertEqual(payload["error"], "unauthorized")
            response, payload = self.request(
                method, path, headers={"Authorization": ""}, body=body
            )
            self.assertEqual(response.status, 401, path)
            self.assertEqual(payload["error"], "unauthorized")

    # --- meeting id validation / traversal --------------------------------

    def test_meeting_id_path_rejects_bad_uuid_and_traversal(self):
        bad_ids = [
            "not-a-uuid",
            "..",
            "%2e%2e",
            "..%2f..%2fetc%2fpasswd",
            "a%00b",
            "11111111-1111-1111-1111-111111111111",  # valid UUID, not v4
        ]
        for bad_id in bad_ids:
            response, payload = self.request("GET", f"/v1/meetings/{bad_id}/status")
            self.assertEqual(response.status, 400, bad_id)
            self.assertEqual(payload["error"], "invalid_meeting_id")

            response, payload = self.request("GET", f"/v1/meetings/{bad_id}/timeline")
            self.assertEqual(response.status, 400, bad_id)
            self.assertEqual(payload["error"], "invalid_meeting_id")

            response, payload = self.request(
                "POST", f"/v1/meetings/{bad_id}/events",
                body=json.dumps(self.command(str(uuid.uuid4()))).encode("utf-8"),
            )
            self.assertEqual(response.status, 400, bad_id)
            self.assertEqual(payload["error"], "invalid_meeting_id")

    def test_multi_segment_traversal_never_matches_a_route(self):
        response, _ = self.request("GET", "/v1/meetings/../../etc/passwd/status")
        self.assertEqual(response.status, 404)
        response, _ = self.request("GET", "/v1/meetings/../../etc/passwd/timeline")
        self.assertEqual(response.status, 404)

    def test_unknown_meeting_id_is_404(self):
        unknown = str(uuid.uuid4())
        status, body = self.append(unknown)
        self.assertEqual((status, body["error"]), (404, "meeting_not_found"))
        response, body = self.request("GET", f"/v1/meetings/{unknown}/timeline")
        self.assertEqual((response.status, body["error"]), (404, "meeting_not_found"))
        response, body = self.request("GET", f"/v1/meetings/{unknown}/status")
        self.assertEqual((response.status, body["error"]), (404, "meeting_not_found"))

    # --- body size ---------------------------------------------------------

    def test_oversize_meeting_body_returns_413(self):
        meeting_id = str(uuid.uuid4())
        for path in ("/v1/meetings", f"/v1/meetings/{meeting_id}/events"):
            response, payload = self.request(
                "POST", path, headers={"Content-Length": "5000"}
            )
            self.assertEqual(response.status, 413, path)
            self.assertEqual(payload["error"], "request_too_large")

    # --- create meeting / idempotency --------------------------------------

    def test_create_meeting_idempotent_via_header(self):
        key = "header-key-1"
        status1, created1 = self.create_meeting(idempotency_key=key, via_header=True)
        status2, created2 = self.create_meeting(idempotency_key=key, via_header=True)
        self.assertEqual(status1, 201)
        self.assertEqual(created1["status"], "created")
        self.assertEqual(status2, 200)
        self.assertEqual(created2["status"], "duplicate")
        self.assertEqual(created1["meetingId"], created2["meetingId"])

    def test_create_meeting_idempotent_via_body_key(self):
        key = "body-key-1"
        status1, created1 = self.create_meeting(idempotency_key=key, via_header=False)
        status2, created2 = self.create_meeting(idempotency_key=key, via_header=False)
        self.assertEqual((status1, created1["status"]), (201, "created"))
        self.assertEqual((status2, created2["status"]), (200, "duplicate"))
        self.assertEqual(created1["meetingId"], created2["meetingId"])

    def test_header_idempotency_key_wins_over_body_key(self):
        response1, created1 = self.request(
            "POST", "/v1/meetings",
            headers={"Idempotency-Key": "header-wins"},
            body=json.dumps({"idempotency_key": "body-loses"}).encode("utf-8"),
        )
        response2, created2 = self.request(
            "POST", "/v1/meetings",
            headers={"Idempotency-Key": "header-wins"},
            body=json.dumps({"idempotency_key": "different-body-value"}).encode("utf-8"),
        )
        self.assertEqual(response1.status, 201)
        self.assertEqual(response2.status, 200)
        self.assertEqual(created1["meetingId"], created2["meetingId"])

    def test_create_meeting_without_key_always_creates_new(self):
        status1, created1 = self.create_meeting()
        status2, created2 = self.create_meeting()
        self.assertEqual(status1, 201)
        self.assertEqual(status2, 201)
        self.assertNotEqual(created1["meetingId"], created2["meetingId"])

    def test_create_meeting_rejects_invalid_idempotency_key(self):
        status, body = self.create_meeting(idempotency_key="", via_header=False)
        self.assertEqual((status, body.get("error")), (400, "invalid_idempotency_key"))
        status, body = self.create_meeting(idempotency_key="x" * 201, via_header=True)
        self.assertEqual((status, body.get("error")), (400, "invalid_idempotency_key"))

    def test_create_meeting_never_creates_a_vault_note(self):
        status, created = self.create_meeting()
        self.assertEqual(status, 201)
        # No files should ever appear under the vault root for this slice.
        self.assertEqual(list(self.vault.rglob("*")), [])
        meeting_root = self.state / JOURNAL_FOLDER / created["meetingId"]
        self.assertTrue(meeting_root.is_dir())
        self.assertFalse((meeting_root / EVENTS_FILE).exists())

    def test_create_meeting_returns_zero_content_status(self):
        status, created = self.create_meeting()
        self.assertEqual(status, 201)
        self.assertEqual(
            set(created.keys()),
            {"meetingId", "status", "headSeq", "headHash", "quarantined", "locked"},
        )
        meeting_id = created["meetingId"]
        response, body = self.request("GET", f"/v1/meetings/{meeting_id}/status")
        self.assertEqual(response.status, 200)
        self.assertEqual(body, {
            "meetingId": meeting_id,
            "headSeq": 0,
            "headHash": "",
            "quarantined": False,
            "locked": False,
        })

    # --- creation registry corruption / I/O failure -------------------------

    def test_corrupted_creation_registry_blocks_second_create_and_preserves_state(self):
        key = "dup-key-corruption"
        status, created = self.create_meeting(idempotency_key=key, via_header=True)
        self.assertEqual(status, 201)
        meeting_id = created["meetingId"]
        meeting_root = self.state / JOURNAL_FOLDER / meeting_id
        self.assertTrue(meeting_root.is_dir())

        registry_path = self.registry_path()
        self.assertTrue(registry_path.is_file())
        corrupt_bytes = b'{"version": 1, "by_key": {"dup-key-corruption": '  # truncated JSON
        registry_path.write_bytes(corrupt_bytes)

        status, body = self.create_meeting(idempotency_key=key, via_header=True)
        self.assertEqual(status, 423)
        self.assertEqual(body["error"], "registry_quarantined")
        self.assertIn("detail", body)

        # The corrupt file on disk must never be silently overwritten/repaired.
        self.assertEqual(registry_path.read_bytes(), corrupt_bytes)
        # No second meeting was minted, and the first meeting is untouched.
        self.assertTrue(meeting_root.is_dir())
        self.assertFalse((meeting_root / EVENTS_FILE).exists())
        meeting_dirs = [
            entry for entry in (self.state / JOURNAL_FOLDER).iterdir() if entry.is_dir()
        ]
        meeting_dirs = [entry for entry in meeting_dirs if entry.name != "_creation_registry.quarantine"]
        self.assertEqual([entry.name for entry in meeting_dirs], [meeting_id])

        # A best-effort quarantine copy is archived, deduped by content hash.
        quarantine_dir = self.state / JOURNAL_FOLDER / "_creation_registry.quarantine"
        self.assertTrue(list(quarantine_dir.glob("*.registry.json")))

    def test_registry_with_invalid_meeting_id_returns_structured_423(self):
        registry_path = self.registry_path()
        registry_path.parent.mkdir(parents=True, exist_ok=True)
        registry_path.write_text(
            json.dumps({"version": 1, "by_key": {"bad-id-key": "not-a-uuid4"}}),
            encoding="utf-8",
        )
        # Must respond with a well-formed error, never drop the connection
        # (e.g. an unhandled exception producing a RemoteDisconnected).
        status, body = self.create_meeting(idempotency_key="bad-id-key", via_header=True)
        self.assertEqual(status, 423)
        self.assertEqual(body["error"], "registry_quarantined")
        self.assertIn("detail", body)
        # No meeting directory should have been created off the back of this.
        journal_dir = self.state / JOURNAL_FOLDER
        meeting_dirs = [
            entry.name for entry in journal_dir.iterdir()
            if entry.is_dir() and entry.name != "_creation_registry.quarantine"
        ]
        self.assertEqual(meeting_dirs, [])

    def test_unreadable_registry_is_not_treated_as_empty(self):
        key = "io-error-key"
        status, created = self.create_meeting(idempotency_key=key, via_header=True)
        self.assertEqual(status, 201)
        meeting_id = created["meetingId"]

        with mock.patch(
            "transcription_queue.control_api._read_meeting_creation_registry_bytes",
            side_effect=OSError("simulated disk failure"),
        ):
            status, body = self.create_meeting(idempotency_key=key, via_header=True)
        self.assertEqual(status, 500)
        self.assertEqual(body["error"], "registry_unavailable")

        # A read failure must never be treated as "registry empty" -- no
        # second meeting should have been minted for the same key.
        journal_dir = self.state / JOURNAL_FOLDER
        meeting_dirs = [
            entry.name for entry in journal_dir.iterdir()
            if entry.is_dir() and entry.name != "_creation_registry.quarantine"
        ]
        self.assertEqual(meeting_dirs, [meeting_id])

    def test_registry_corruption_detail_never_echoes_raw_idempotency_key(self):
        # Idempotency keys are opaque caller-supplied strings and can carry
        # PII (e.g. an email address used as a dedup key). A corrupt entry
        # naming that key must never leak it back to the HTTP caller.
        email_key = "alice@example.com"
        registry_path = self.registry_path()
        registry_path.parent.mkdir(parents=True, exist_ok=True)
        registry_path.write_text(
            json.dumps({"version": 1, "by_key": {email_key: "not-a-uuid4"}}),
            encoding="utf-8",
        )
        status, body = self.create_meeting(idempotency_key=email_key, via_header=True)
        self.assertEqual(status, 423)
        self.assertEqual(body["error"], "registry_quarantined")
        response_text = json.dumps(body)
        self.assertNotIn(email_key, response_text)
        self.assertNotIn("alice", response_text)
        # The external detail is a fixed, generic message -- not derived
        # from the specific validation failure.
        self.assertEqual(body["detail"], "meeting creation registry failed integrity check")

        # The specific reason (including the raw key) is only ever written
        # to the local quarantine reason file, never returned over HTTP.
        quarantine_dir = self.state / JOURNAL_FOLDER / "_creation_registry.quarantine"
        reason_files = list(quarantine_dir.glob("*.reason.txt"))
        self.assertTrue(reason_files)
        local_reasons = "\n".join(f.read_text(encoding="utf-8") for f in reason_files)
        self.assertIn(email_key, local_reasons)

    def test_registry_quarantine_write_failure_is_structured(self):
        registry_path = self.registry_path()
        registry_path.parent.mkdir(parents=True, exist_ok=True)
        registry_path.write_bytes(b"{broken-json")

        with mock.patch(
            "transcription_queue.control_api._atomic_bytes",
            side_effect=OSError("simulated quarantine failure"),
        ):
            status, body = self.create_meeting(
                idempotency_key="quarantine-failure", via_header=True
            )

        self.assertEqual(status, 500)
        self.assertEqual(body, {
            "error": "registry_unavailable",
            "detail": "meeting creation registry is unavailable",
        })
        self.assertEqual(registry_path.read_bytes(), b"{broken-json")

    def test_registry_quarantine_replaces_stale_uncommitted_payload(self):
        corrupt_bytes = b'{"version":1,"by_key":{"key":"not-a-uuid"}}'
        registry_path = self.registry_path()
        registry_path.parent.mkdir(parents=True, exist_ok=True)
        registry_path.write_bytes(corrupt_bytes)

        digest = hashlib.sha256(corrupt_bytes).hexdigest()
        token = digest[:24]
        quarantine_dir = self.state / JOURNAL_FOLDER / "_creation_registry.quarantine"
        quarantine_dir.mkdir(parents=True, exist_ok=True)
        payload_path = quarantine_dir / f"{token}.registry.json"
        payload_path.write_bytes(b"PARTIAL")

        status, body = self.create_meeting(idempotency_key="key", via_header=True)

        self.assertEqual(status, 423)
        self.assertEqual(body["error"], "registry_quarantined")
        self.assertEqual(payload_path.read_bytes(), corrupt_bytes)
        marker = json.loads(
            (quarantine_dir / f"{token}.blocked.json").read_text(encoding="utf-8")
        )
        self.assertEqual(marker["raw_sha256"], digest)

    def test_registry_quarantine_replaces_malformed_marker_without_disconnect(self):
        corrupt_bytes = b'{"version":1,"by_key":{"key":"not-a-uuid"}}'
        registry_path = self.registry_path()
        registry_path.parent.mkdir(parents=True, exist_ok=True)
        registry_path.write_bytes(corrupt_bytes)
        digest = hashlib.sha256(corrupt_bytes).hexdigest()
        token = digest[:24]
        quarantine_dir = (
            self.state / JOURNAL_FOLDER / "_creation_registry.quarantine"
        )

        for marker_bytes, existing_payload in (
            (b"[]", corrupt_bytes),
            (b"\xff", b"PARTIAL"),
        ):
            with self.subTest(marker_bytes=marker_bytes):
                shutil.rmtree(quarantine_dir, ignore_errors=True)
                quarantine_dir.mkdir(parents=True)
                payload_path = quarantine_dir / f"{token}.registry.json"
                marker_path = quarantine_dir / f"{token}.blocked.json"
                payload_path.write_bytes(existing_payload)
                marker_path.write_bytes(marker_bytes)

                status, body = self.create_meeting(
                    idempotency_key="key", via_header=True
                )

                self.assertEqual(status, 423)
                self.assertEqual(body["error"], "registry_quarantined")
                self.assertEqual(payload_path.read_bytes(), corrupt_bytes)
                marker = json.loads(marker_path.read_text(encoding="utf-8"))
                self.assertEqual(marker["raw_sha256"], digest)

    # --- create transaction ordering (root-then-registry-commit) -----------

    def test_new_meeting_root_failure_is_structured_and_skips_registry(self):
        # Simulate the target meeting-root path already being occupied by a
        # non-directory (e.g. a leftover file) so mkdir fails.
        fixed_id = "11111111-1111-4111-8111-111111111111"
        meeting_root = self.state / JOURNAL_FOLDER / fixed_id
        meeting_root.parent.mkdir(parents=True, exist_ok=True)
        meeting_root.write_bytes(b"occupied")

        with mock.patch("uuid.uuid4", return_value=uuid.UUID(fixed_id)):
            status, body = self.create_meeting(idempotency_key="root-fail-key", via_header=True)
        self.assertEqual(status, 500)
        self.assertEqual(body["error"], "meeting_root_unavailable")
        self.assertIn("detail", body)
        self.assertNotIn(str(meeting_root), json.dumps(body))

        # A failed root creation must never be committed to the registry --
        # no dangling idempotency mapping is left pointing at a meeting that
        # was never actually created.
        registry_path = self.registry_path()
        if registry_path.is_file():
            registry = json.loads(registry_path.read_text(encoding="utf-8"))
            self.assertNotIn("root-fail-key", registry.get("by_key", {}))
        # The pre-existing occupying file itself is left untouched.
        self.assertTrue(meeting_root.is_file())

    def test_create_meeting_without_key_also_reports_root_failure(self):
        fixed_id = "22222222-2222-4222-8222-222222222222"
        meeting_root = self.state / JOURNAL_FOLDER / fixed_id
        meeting_root.parent.mkdir(parents=True, exist_ok=True)
        meeting_root.write_bytes(b"occupied")

        with mock.patch("uuid.uuid4", return_value=uuid.UUID(fixed_id)):
            status, body = self.create_meeting()  # no idempotency key at all
        self.assertEqual(status, 500)
        self.assertEqual(body["error"], "meeting_root_unavailable")

    def test_registry_commit_failure_cleans_up_uncommitted_root_and_retry_succeeds(self):
        with mock.patch(
            "transcription_queue.control_api._save_meeting_creation_registry",
            side_effect=OSError(28, "No space left on device"),
        ):
            status, body = self.create_meeting(idempotency_key="disk-full-key", via_header=True)
        self.assertEqual(status, 500)
        self.assertEqual(body["error"], "registry_unavailable")
        self.assertIn("detail", body)
        self.assertNotIn("No space left on device", json.dumps(body))

        # No half-created meeting root and no registry file (and thus no
        # dangling mapping) should remain after a failed commit.
        journal_dir = self.state / JOURNAL_FOLDER
        meeting_dirs = []
        if journal_dir.is_dir():
            meeting_dirs = [
                entry.name for entry in journal_dir.iterdir()
                if entry.is_dir() and entry.name != "_creation_registry.quarantine"
            ]
        self.assertEqual(meeting_dirs, [])
        self.assertFalse(self.registry_path().exists())

    def test_registry_commit_failure_never_deletes_event_bearing_root(self):
        fixed_id = "33333333-3333-4333-8333-333333333333"
        meeting_root = self.state / JOURNAL_FOLDER / fixed_id
        event_bytes = b'{"event":"must-survive"}\n'

        def fail_after_event(*_args):
            meeting_root.mkdir(parents=True, exist_ok=True)
            (meeting_root / EVENTS_FILE).write_bytes(event_bytes)
            raise OSError("simulated registry failure")

        with (
            mock.patch("uuid.uuid4", return_value=uuid.UUID(fixed_id)),
            mock.patch(
                "transcription_queue.control_api._save_meeting_creation_registry",
                side_effect=fail_after_event,
            ),
        ):
            status, body = self.create_meeting(
                idempotency_key="event-bearing-failure", via_header=True
            )

        self.assertEqual(status, 500)
        self.assertEqual(body["error"], "registry_unavailable")
        self.assertEqual((meeting_root / EVENTS_FILE).read_bytes(), event_bytes)
        self.assertFalse(self.registry_path().exists())

        # Retry semantics stay stable: the same key on a later request (once
        # the transient failure is gone) mints a clean new meeting rather
        # than tripping over any half-committed leftovers.
        status, body = self.create_meeting(idempotency_key="disk-full-key", via_header=True)
        self.assertEqual(status, 201)

    def test_existing_mapping_retry_recreates_missing_root(self):
        # Documents the narrow, best-effort nature of the create
        # transaction: if the meeting root disappears out from under an
        # existing mapping (e.g. a crash/cleanup race), a retry for the same
        # key must deterministically recreate it rather than erroring or
        # minting a second meeting.
        status, created = self.create_meeting(idempotency_key="retry-key", via_header=True)
        self.assertEqual(status, 201)
        meeting_id = created["meetingId"]
        meeting_root = self.state / JOURNAL_FOLDER / meeting_id
        shutil.rmtree(meeting_root)
        self.assertFalse(meeting_root.exists())

        status, body = self.create_meeting(idempotency_key="retry-key", via_header=True)
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "duplicate")
        self.assertEqual(body["meetingId"], meeting_id)
        self.assertTrue(meeting_root.is_dir())

    def test_existing_mapping_retry_root_failure_leaves_registry_untouched(self):
        status, created = self.create_meeting(idempotency_key="retry-fail-key", via_header=True)
        self.assertEqual(status, 201)
        meeting_id = created["meetingId"]
        meeting_root = self.state / JOURNAL_FOLDER / meeting_id
        shutil.rmtree(meeting_root)
        meeting_root.write_bytes(b"blocked")  # occupy the path with a non-directory

        registry_before = self.registry_path().read_bytes()
        status, body = self.create_meeting(idempotency_key="retry-fail-key", via_header=True)
        self.assertEqual(status, 500)
        self.assertEqual(body["error"], "meeting_root_unavailable")
        # The existing mapping must never be rewritten just because its
        # root needed to be (re)created.
        self.assertEqual(self.registry_path().read_bytes(), registry_before)

    # --- append events -------------------------------------------------------

    # --- speaker identity evidence route ---------------------------------

    # The contract's full property set; a stored payload must not exceed it.
    _IDENTITY_CONTRACT_KEYS = {
        "version", "meeting_id", "evidence_id", "speaker_tag", "person_id",
        "method", "confidence", "confirmed_by_human", "observed_at", "note",
    }

    def identity_body(self, **overrides):
        body = {
            "speaker_tag": "1",
            "person_id": str(uuid.uuid4()),
            "method": "manual",
            "confidence": 0.92,
            "confirmed_by_human": True,
        }
        body.update(overrides)
        return body

    def post_identity(self, meeting_id, body, headers=None):
        response, payload = self.request(
            "POST", f"/v1/meetings/{meeting_id}/identities",
            headers=headers, body=json.dumps(body).encode("utf-8"))
        return response.status, payload

    def _new_meeting_id(self):
        _, created = self.create_meeting()
        return created["meetingId"]

    def test_identity_evidence_appends_and_is_readable_on_timeline(self):
        meeting_id = self._new_meeting_id()
        person_id = str(uuid.uuid4())
        status, body = self.post_identity(
            meeting_id, self.identity_body(person_id=person_id, note="user confirmed"))
        self.assertEqual(status, 201)
        self.assertEqual(body["status"], "appended")
        event = body["event"]
        self.assertEqual(event["event_type"], "speaker_identity_evidence")
        ev = event["payload"]
        # The server owns the envelope and produces a contract-valid document.
        self.assertLessEqual(set(ev), self._IDENTITY_CONTRACT_KEYS)
        self.assertEqual(ev["version"], 1)
        self.assertEqual(ev["meeting_id"], meeting_id)
        self.assertTrue(is_person_id(ev["evidence_id"]))
        self.assertEqual(ev["person_id"], person_id)
        self.assertEqual(ev["method"], "manual")
        self.assertEqual(ev["confidence"], 0.92)
        self.assertTrue(ev["confirmed_by_human"])
        self.assertEqual(ev["note"], "user confirmed")
        self.assertIn("observed_at", ev)
        # And it is durable: readable back through the timeline.
        response, timeline = self.request(
            "GET", f"/v1/meetings/{meeting_id}/timeline")
        self.assertEqual(response.status, 200)
        stored = next(e for e in timeline["events"]
                      if e["event_type"] == "speaker_identity_evidence")
        self.assertEqual(stored["payload"]["person_id"], person_id)
        self.assertEqual(stored["payload"]["evidence_id"], ev["evidence_id"])

    def test_identity_evidence_rejects_invalid_bodies(self):
        meeting_id = self._new_meeting_id()
        cases = [
            (self.identity_body(speaker_tag="has space"), "invalid_speaker_tag"),
            (self.identity_body(speaker_tag=""), "invalid_speaker_tag"),
            (self.identity_body(person_id="not-a-uuid"), "invalid_person_id"),
            (self.identity_body(
                person_id="11111111-1111-1111-1111-111111111111"),
             "invalid_person_id"),
            (self.identity_body(method="clustering"), "invalid_method"),
            (self.identity_body(confidence=1.5), "invalid_confidence"),
            (self.identity_body(confidence=-0.1), "invalid_confidence"),
            (self.identity_body(confidence=True), "invalid_confidence"),
            (self.identity_body(confidence="0.9"), "invalid_confidence"),
            (self.identity_body(confirmed_by_human="yes"),
             "invalid_confirmed_by_human"),
            (self.identity_body(note=42), "invalid_note"),
            (self.identity_body(person_name="张三"), "unknown_property"),
        ]
        for body, expected in cases:
            status, payload = self.post_identity(meeting_id, body)
            self.assertEqual(status, 400, expected)
            self.assertEqual(payload["error"], expected, body)

    def test_identity_evidence_missing_required_field_is_400(self):
        meeting_id = self._new_meeting_id()
        body = self.identity_body()
        del body["speaker_tag"]
        status, payload = self.post_identity(meeting_id, body)
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "invalid_speaker_tag")

    def test_identity_evidence_diarization_cannot_be_confirmed(self):
        meeting_id = self._new_meeting_id()
        status, payload = self.post_identity(
            meeting_id,
            self.identity_body(method="diarization", confirmed_by_human=True))
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "diarization_cannot_be_confirmed")
        # Unconfirmed diarization evidence is legitimate and is accepted.
        status, _ = self.post_identity(
            meeting_id,
            self.identity_body(method="diarization", confirmed_by_human=False,
                               confidence=0.4))
        self.assertEqual(status, 201)

    def test_identity_evidence_oversize_body_is_413(self):
        meeting_id = self._new_meeting_id()
        response, payload = self.request(
            "POST", f"/v1/meetings/{meeting_id}/identities",
            headers={"Content-Length": "5000"})
        self.assertEqual(response.status, 413)
        self.assertEqual(payload["error"], "request_too_large")

    def test_identity_evidence_unknown_meeting_is_404(self):
        status, payload = self.post_identity(str(uuid.uuid4()), self.identity_body())
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"], "meeting_not_found")

    def test_identity_evidence_bad_meeting_id_is_400(self):
        status, payload = self.post_identity("not-a-uuid", self.identity_body())
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "invalid_meeting_id")

    def test_identity_evidence_idempotency_key_replay_is_idempotent(self):
        meeting_id = self._new_meeting_id()
        key = str(uuid.uuid4())
        body = self.identity_body()
        status1, first = self.post_identity(
            meeting_id, body, headers={"Idempotency-Key": key})
        status2, dup = self.post_identity(
            meeting_id, body, headers={"Idempotency-Key": key})
        self.assertEqual(status1, 201)
        self.assertEqual(first["status"], "appended")
        self.assertEqual(status2, 200)
        self.assertEqual(dup["status"], "duplicate")
        self.assertEqual(dup["event"]["event_id"], first["event"]["event_id"])
        self.assertEqual(dup["event"]["seq"], 1)

    def test_identity_evidence_reused_key_with_different_claim_is_409(self):
        """A replayed key carrying a *different* claim must not answer 200.

        Returning the first event would silently discard the second decision,
        leaving the speaker attributed to whoever the client named first --
        exactly the wrong-person wikilink this whole feature exists to avoid.
        """
        meeting_id = self._new_meeting_id()
        key = str(uuid.uuid4())
        first_person = str(uuid.uuid4())
        second_person = str(uuid.uuid4())
        status1, first = self.post_identity(
            meeting_id,
            self.identity_body(person_id=first_person, confirmed_by_human=True,
                               method="manual"),
            headers={"Idempotency-Key": key})
        status2, conflict = self.post_identity(
            meeting_id,
            self.identity_body(person_id=second_person, confirmed_by_human=True,
                               method="manual"),
            headers={"Idempotency-Key": key})
        self.assertEqual(status1, 201)
        self.assertEqual(status2, 409)
        self.assertEqual(conflict["error"], "idempotency_conflict")
        # The conflict must not leak the stored claim back to the caller.
        self.assertNotIn(first_person, json.dumps(conflict))
        # And the original evidence is still the only one on the timeline.
        self.assertEqual(first["event"]["payload"]["person_id"], first_person)

    def test_identity_evidence_non_uuid_idempotency_key_is_400(self):
        meeting_id = self._new_meeting_id()
        status, payload = self.post_identity(
            meeting_id, self.identity_body(), headers={"Idempotency-Key": "abc"})
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "invalid_idempotency_key")

    def test_append_event_creates_and_returns_public_event(self):
        _, created = self.create_meeting()
        meeting_id = created["meetingId"]
        status, body = self.append(meeting_id)
        self.assertEqual(status, 201)
        self.assertEqual(body["status"], "appended")
        self.assertEqual(body["event"]["seq"], 1)
        self.assertEqual(body["event"]["meeting_id"], meeting_id)

    def test_append_duplicate_same_command_returns_original_event(self):
        _, created = self.create_meeting()
        meeting_id = created["meetingId"]
        key = str(uuid.uuid4())
        status, first = self.append(meeting_id, idempotency_key=key, payload={"title": "same"})
        self.assertEqual(status, 201)
        status, dup = self.append(
            meeting_id, idempotency_key=key, payload={"title": "same"},
            command_id=str(uuid.uuid4()),
        )
        self.assertEqual(status, 200)
        self.assertEqual(dup["status"], "duplicate")
        self.assertEqual(dup["event"]["event_id"], first["event"]["event_id"])
        self.assertEqual(dup["event"]["seq"], 1)

    def test_append_idempotency_conflict_maps_409_without_leaking_payload(self):
        _, created = self.create_meeting()
        meeting_id = created["meetingId"]
        key = str(uuid.uuid4())
        secret = "TOTALLY-SECRET-TRANSCRIPT-MARKER"
        status, first = self.append(meeting_id, idempotency_key=key, payload={"title": secret})
        self.assertEqual(status, 201)
        status, conflict = self.append(
            meeting_id, idempotency_key=key, payload={"title": "a different payload"},
            command_id=str(uuid.uuid4()),
        )
        self.assertEqual(status, 409)
        self.assertEqual(conflict["error"], "idempotency_conflict")
        self.assertNotIn(secret, json.dumps(conflict))

    def test_append_expected_seq_cas_success_and_conflict(self):
        _, created = self.create_meeting()
        meeting_id = created["meetingId"]
        status, first = self.append(meeting_id, expected_seq=0)
        self.assertEqual(status, 201)
        self.assertEqual(first["event"]["seq"], 1)
        status, conflict = self.append(
            meeting_id, expected_seq=0, idempotency_key=str(uuid.uuid4())
        )
        self.assertEqual(status, 409)
        self.assertEqual(conflict["error"], "seq_conflict")
        status, second = self.append(
            meeting_id, expected_seq=1, idempotency_key=str(uuid.uuid4())
        )
        self.assertEqual(status, 201)
        self.assertEqual(second["event"]["seq"], 2)

    def test_append_validation_errors_map_to_400_without_leaking_payload(self):
        _, created = self.create_meeting()
        meeting_id = created["meetingId"]
        secret = "SUPER-SECRET-PAYLOAD-VALUE"
        bad_cases = [
            {"event_type": "Bad Type!", "payload": {"text": secret}},
            {"payload": "not-an-object"},
            {"version": 2},
        ]
        for overrides in bad_cases:
            status, body = self.append(meeting_id, **overrides)
            self.assertEqual(status, 400, overrides)
            self.assertEqual(body["error"], "invalid_command")
            self.assertNotIn(secret, json.dumps(body))

        # meeting_id in the envelope must match the path -- built manually
        # since `append()`'s meeting_id parameter would otherwise collide.
        mismatched = self.command(meeting_id)
        mismatched["meeting_id"] = str(uuid.uuid4())
        response, body = self.request(
            "POST", f"/v1/meetings/{meeting_id}/events",
            body=json.dumps(mismatched).encode("utf-8"),
        )
        self.assertEqual(response.status, 400)
        self.assertEqual(body["error"], "invalid_command")

    # --- process lock contention --------------------------------------------

    def test_process_lock_contention_maps_409_with_backoff_hint(self):
        _, created = self.create_meeting()
        meeting_id = created["meetingId"]
        with SingleInstanceLock(
            self.lock_path(meeting_id), error_message="test holds the lock"
        ):
            response, body = self.request("GET", f"/v1/meetings/{meeting_id}/status")
            append_response, append_body = self.request(
                "POST", f"/v1/meetings/{meeting_id}/events",
                body=json.dumps(self.command(meeting_id)).encode("utf-8"),
            )
        self.assertEqual(response.status, 409)
        self.assertEqual(body["error"], "meeting_locked")
        self.assertIn("retryAfterMs", body)
        self.assertEqual(response.getheader("Retry-After"), "1")
        self.assertEqual(append_response.status, 409)
        self.assertEqual(append_body["error"], "meeting_locked")

    # --- quarantine / corruption ---------------------------------------------

    def test_corrupted_journal_maps_423_and_fails_loud(self):
        _, created = self.create_meeting()
        meeting_id = created["meetingId"]
        status, _ = self.append(meeting_id)
        self.assertEqual(status, 201)
        with self.events_path(meeting_id).open("ab") as stream:
            stream.write(b'{"broken":\n')

        response, body = self.request("GET", f"/v1/meetings/{meeting_id}/status")
        self.assertEqual(response.status, 423)
        self.assertEqual(body["error"], "journal_quarantined")
        self.assertTrue(body["quarantined"])

        response, body = self.request("GET", f"/v1/meetings/{meeting_id}/timeline")
        self.assertEqual(response.status, 423)
        self.assertEqual(body["error"], "journal_quarantined")

        status, body = self.append(meeting_id)
        self.assertEqual(status, 423)
        self.assertEqual(body["error"], "journal_quarantined")

        quarantine_dir = self.state / JOURNAL_FOLDER / meeting_id / "quarantine"
        self.assertTrue(list(quarantine_dir.glob("*.events.ndjson")))
        self.assertTrue(body["evidencePreserved"])

    def test_unquarantinable_journal_still_fails_loud_and_says_evidence_was_lost(self):
        """End-to-end: the flag has to survive the whole handler chain.

        Asserting on the mapper alone would keep passing if a handler
        re-wrapped or replaced the exception on its way out, which is
        precisely the regression worth catching.
        """
        _, created = self.create_meeting()
        meeting_id = created["meetingId"]
        status, _ = self.append(meeting_id)
        self.assertEqual(status, 201)
        with self.events_path(meeting_id).open("ab") as stream:
            stream.write(b'{"broken":\n')
        # A plain file where the quarantine directory needs to be: mkdir
        # fails with FileExistsError, so the bytes cannot be set aside.
        (self.state / JOURNAL_FOLDER / meeting_id / "quarantine").write_bytes(b"x")

        response, body = self.request("GET", f"/v1/meetings/{meeting_id}/status")
        self.assertEqual(
            response.status, 423,
            "a failed quarantine must not downgrade corruption to a 500",
        )
        self.assertEqual(body["error"], "journal_quarantined")
        self.assertFalse(body["evidencePreserved"])
        self.assertNotIn(str(self.state), json.dumps(body))

    # --- timeline paging -----------------------------------------------------

    def test_timeline_since_seq_and_paging(self):
        _, created = self.create_meeting()
        meeting_id = created["meetingId"]
        for index in range(3):
            status, _ = self.append(
                meeting_id, idempotency_key=str(uuid.uuid4()), payload={"n": index}
            )
            self.assertEqual(status, 201)

        response, page = self.request("GET", f"/v1/meetings/{meeting_id}/timeline")
        self.assertEqual(response.status, 200)
        self.assertEqual([event["seq"] for event in page["events"]], [1, 2, 3])
        self.assertEqual(page["nextSinceSeq"], 3)
        self.assertFalse(page["hasMore"])

        response, page = self.request(
            "GET", f"/v1/meetings/{meeting_id}/timeline?since_seq=1"
        )
        self.assertEqual([event["seq"] for event in page["events"]], [2, 3])

        response, page = self.request(
            "GET", f"/v1/meetings/{meeting_id}/timeline?since_seq=0&limit=1"
        )
        self.assertEqual(len(page["events"]), 1)
        self.assertTrue(page["hasMore"])
        self.assertEqual(page["nextSinceSeq"], 1)

        response, page = self.request(
            "GET", f"/v1/meetings/{meeting_id}/timeline?limit=100000"
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(len(page["events"]), 3)

        response, body = self.request(
            "GET", f"/v1/meetings/{meeting_id}/timeline?since_seq=-1"
        )
        self.assertEqual((response.status, body["error"]), (400, "invalid_since_seq"))

        response, body = self.request(
            "GET", f"/v1/meetings/{meeting_id}/timeline?since_seq=abc"
        )
        self.assertEqual((response.status, body["error"]), (400, "invalid_since_seq"))

        response, body = self.request(
            "GET", f"/v1/meetings/{meeting_id}/timeline?limit=0"
        )
        self.assertEqual((response.status, body["error"]), (400, "invalid_limit"))

        response, body = self.request(
            "GET", f"/v1/meetings/{meeting_id}/timeline?limit=abc"
        )
        self.assertEqual((response.status, body["error"]), (400, "invalid_limit"))

    # --- journal storage I/O failures --------------------------------------
    #
    # MeetingJournal raises JournalError for anything it can reason about,
    # but a raw OSError from the underlying filesystem (unwritable directory,
    # unreadable file, exhausted disk) is not a JournalError. Those must
    # still become a structured JSON response: letting one escape the handler
    # tears down the connection mid-request and prints a traceback containing
    # absolute state-directory paths.

    def test_append_storage_failure_is_structured_and_keeps_connection(self):
        status, created = self.create_meeting()
        self.assertEqual(status, 201)
        meeting_id = created["meetingId"]

        with mock.patch.object(
            MeetingJournal, "append_command",
            side_effect=OSError(28, "No space left on device", "/private/state/events.ndjson"),
        ):
            status, body = self.append(meeting_id)

        self.assertEqual(status, 500)
        self.assertEqual(body, {
            "error": "journal_io_error",
            "detail": "meeting journal storage is unavailable",
        })

    def test_timeline_storage_failure_is_structured(self):
        status, created = self.create_meeting()
        meeting_id = created["meetingId"]
        self.append(meeting_id)

        with mock.patch.object(
            MeetingJournal, "validate",
            side_effect=OSError(13, "Permission denied", str(self.state / "events.ndjson")),
        ):
            response, body = self.request("GET", f"/v1/meetings/{meeting_id}/timeline")

        self.assertEqual(response.status, 500)
        self.assertEqual(body["error"], "journal_io_error")
        self.assertNotIn(str(self.state), json.dumps(body))

    def test_status_storage_failure_is_structured(self):
        status, created = self.create_meeting()
        meeting_id = created["meetingId"]

        with mock.patch.object(
            MeetingJournal, "validate",
            side_effect=OSError(5, "Input/output error", str(self.state / "events.ndjson")),
        ):
            response, body = self.request("GET", f"/v1/meetings/{meeting_id}/status")

        self.assertEqual(response.status, 500)
        self.assertEqual(body["error"], "journal_io_error")
        self.assertEqual(body["meetingId"], meeting_id)
        # An I/O failure is not evidence of corruption or of a held lock;
        # reporting either would send the client down the wrong recovery path.
        self.assertFalse(body["quarantined"])
        self.assertFalse(body["locked"])

    def test_create_meeting_storage_failure_is_structured(self):
        with mock.patch.object(
            MeetingJournal, "validate",
            side_effect=OSError(28, "No space left on device"),
        ):
            status, body = self.create_meeting()

        self.assertEqual(status, 500)
        self.assertEqual(body["error"], "journal_io_error")

    def test_unwritable_meeting_root_returns_structured_error(self):
        # End-to-end variant of the mocked test above: a real filesystem
        # permission failure must also come back as JSON rather than
        # dropping the connection.
        if os.name == "nt" or os.geteuid() == 0:
            self.skipTest("POSIX directory permissions required")
        status, created = self.create_meeting()
        meeting_id = created["meetingId"]
        root = self.state / JOURNAL_FOLDER / meeting_id
        os.chmod(root, 0o500)
        try:
            status, body = self.append(meeting_id)
        finally:
            os.chmod(root, 0o700)

        self.assertEqual(status, 500)
        self.assertEqual(body["error"], "journal_io_error")

    def test_error_details_never_expose_filesystem_paths(self):
        scrub = control_api._scrub_filesystem_paths
        self.assertEqual(
            scrub("failed at /Users/alice/Library/state/events.ndjson now"),
            "failed at [redacted-path] now",
        )
        self.assertEqual(
            scrub(r"failed at C:\Users\alice\AppData\state\events.ndjson"),
            "failed at [redacted-path]",
        )
        self.assertEqual(
            scrub(r"unc \\server\share\state\events.ndjson end"),
            "unc [redacted-path] end",
        )
        # Journal diagnostics that carry no path must survive untouched.
        self.assertEqual(
            scrub("line 4: seq gap: expected 3 but found 7"),
            "line 4: seq gap: expected 3 but found 7",
        )
        self.assertEqual(scrub("expected_seq=2 but current_seq=5"),
                         "expected_seq=2 but current_seq=5")
        self.assertIsNone(scrub(None))

    def test_journal_error_detail_is_path_scrubbed(self):
        status, created = self.create_meeting()
        meeting_id = created["meetingId"]

        leaky = JournalValidationError(
            f"bad destination {self.state / 'meeting-journal' / 'x.ndjson'}"
        )
        with mock.patch.object(MeetingJournal, "append_command", side_effect=leaky):
            status, body = self.append(meeting_id)

        self.assertEqual(status, 400)
        self.assertNotIn(str(self.state), json.dumps(body))
        self.assertIn("[redacted-path]", body["detail"])

    # --- state_dir-level storage failures (review finding: OSError escaped
    # via MeetingJournal.__init__, which mkdirs state_workspace) -----------

    @contextlib.contextmanager
    def broken_state_dir(self):
        """Makes every stat/mkdir under the state dir fail with EACCES.

        Dropping the execute bit on the parent is the realistic shape of the
        failure this guards against (an unmounted volume, a revoked
        permission, an evicted cloud folder): MeetingJournal.__init__ calls
        state_workspace.mkdir() unconditionally, so it raises before any
        route reaches its own guarded block.
        """
        if os.name == "nt" or os.geteuid() == 0:
            self.skipTest("POSIX directory permissions required")
        os.chmod(self.root, 0o600)
        try:
            yield
        finally:
            os.chmod(self.root, 0o700)

    def test_state_dir_failure_on_status_returns_structured_error(self):
        _, created = self.create_meeting()
        meeting_id = created["meetingId"]
        with self.broken_state_dir():
            response, body = self.request("GET", f"/v1/meetings/{meeting_id}/status")
        self.assertEqual(response.status, 500)
        self.assertEqual(body["error"], "journal_io_error")
        self.assertNotIn(str(self.state), json.dumps(body))

    def test_state_dir_failure_on_timeline_returns_structured_error(self):
        _, created = self.create_meeting()
        meeting_id = created["meetingId"]
        with self.broken_state_dir():
            response, body = self.request(
                "GET", f"/v1/meetings/{meeting_id}/timeline"
            )
        self.assertEqual(response.status, 500)
        self.assertEqual(body["error"], "journal_io_error")
        self.assertNotIn(str(self.state), json.dumps(body))

    def test_state_dir_failure_on_append_returns_structured_error(self):
        _, created = self.create_meeting()
        meeting_id = created["meetingId"]
        with self.broken_state_dir():
            status, body = self.append(meeting_id)
        self.assertEqual(status, 500)
        self.assertEqual(body["error"], "journal_io_error")
        self.assertNotIn(str(self.state), json.dumps(body))

    def test_state_dir_failure_on_create_returns_structured_error(self):
        # Which of the two structured codes wins depends on the Python
        # version: pathlib.Path.is_file() swallows EACCES on 3.14, so the
        # registry probe returns "no registry" and the journal constructor
        # is the first call to actually raise. Both are guarded now, and the
        # invariant under test is that *some* JSON error comes back rather
        # than the connection being torn down.
        with self.broken_state_dir():
            status, body = self.create_meeting()
        self.assertEqual(status, 500)
        self.assertIn(body["error"], {"registry_unavailable", "journal_io_error"})
        self.assertNotIn(str(self.state), json.dumps(body))

    def test_state_dir_failure_is_never_reported_as_corruption(self):
        # Storage being unreachable says nothing about the bytes on disk;
        # sending a client down the manual-recovery path would be wrong.
        with self.broken_state_dir():
            status, body = self.create_meeting()
        self.assertEqual(status, 500)
        self.assertFalse(body.get("corrupted", False))
        self.assertFalse(body.get("quarantined", False))

    def test_scrubber_redacts_paths_containing_spaces(self):
        scrub = control_api._scrub_filesystem_paths
        # The project's own default macOS state dir contains spaces, so a
        # scrubber that stopped at the first space would leak it.
        self.assertEqual(
            scrub("denied: '/Users/al/Library/Application Support/AIME/state'"),
            "denied: '[redacted-path]'",
        )
        self.assertEqual(
            scrub(r"at C:\Users\al\My Documents\state\events.ndjson end"),
            "at [redacted-path] end",
        )
        self.assertEqual(
            scrub(r"unc \\server\share\My Docs\events.ndjson end"),
            "unc [redacted-path] end",
        )
        # A trailing prose word must still survive: only a space-bearing
        # segment that is followed by a separator counts as part of a path.
        self.assertEqual(
            scrub("failed at /Users/alice/Library/state/events.ndjson now"),
            "failed at [redacted-path] now",
        )
        self.assertEqual(scrub("line 4: seq gap: expected 3 but found 7"),
                         "line 4: seq gap: expected 3 but found 7")

    # --- Non-finite JSON constants -------------------------------------
    #
    # Python's json.loads accepts the bare literals NaN, Infinity and
    # -Infinity even though RFC 8259 does not.  The journal serialises with
    # allow_nan=False, so such a value parsed successfully at the boundary
    # blows up later as a ValueError inside the handler, dropping the
    # connection and printing a traceback.  Reject them at the boundary.

    def _post_raw(self, meeting_id, raw_text):
        return self.request(
            "POST", f"/v1/meetings/{meeting_id}/events",
            body=raw_text.encode("utf-8"),
        )

    def _command_with_literal(self, meeting_id, json_fragment):
        command = self.command(meeting_id)
        command["payload"] = {"probe": "__SENTINEL__"}
        return json.dumps(command).replace('"__SENTINEL__"', json_fragment)

    def test_nested_nan_in_payload_is_rejected_not_a_dropped_connection(self):
        _, created = self.create_meeting()
        meeting_id = created["meetingId"]
        for literal in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(literal=literal):
                raw = self._command_with_literal(
                    meeting_id, '{"nested": {"v": %s}}' % literal)
                response, payload = self._post_raw(meeting_id, raw)
                self.assertEqual(response.status, 400)
                self.assertEqual(payload["error"], "invalid_json")

    def test_non_finite_inside_array_is_rejected(self):
        _, created = self.create_meeting()
        meeting_id = created["meetingId"]
        raw = self._command_with_literal(meeting_id, '[1, 2, NaN]')
        response, payload = self._post_raw(meeting_id, raw)
        self.assertEqual(response.status, 400)
        self.assertEqual(payload["error"], "invalid_json")

    def test_non_finite_does_not_leak_a_traceback_or_path(self):
        _, created = self.create_meeting()
        meeting_id = created["meetingId"]
        raw = self._command_with_literal(meeting_id, '{"v": NaN}')
        _, payload = self._post_raw(meeting_id, raw)
        serialised = json.dumps(payload)
        self.assertNotIn("Traceback", serialised)
        self.assertNotIn(str(self.root), serialised)

    def test_server_still_serves_after_a_non_finite_command(self):
        _, created = self.create_meeting()
        meeting_id = created["meetingId"]
        self._post_raw(
            meeting_id, self._command_with_literal(meeting_id, '{"v": NaN}'))
        # The connection must not have been poisoned for later callers.
        status, _ = self.append(meeting_id)
        self.assertEqual(status, 201)

    def test_non_finite_in_meeting_creation_body_is_rejected(self):
        response, payload = self.request(
            "POST", "/v1/meetings",
            body=b'{"meeting_id": "x", "started_at_ms": NaN}',
        )
        self.assertEqual(response.status, 400)
        self.assertEqual(payload["error"], "invalid_json")

    def test_ordinary_floats_are_still_accepted(self):
        _, created = self.create_meeting()
        meeting_id = created["meetingId"]
        status, _ = self.append(
            meeting_id, payload={"confidence": 0.5, "big": 1e308})
        self.assertEqual(status, 201)


class JournalQuarantineFailureResponseTests(unittest.TestCase):
    """A 423 must say whether the corrupt bytes were actually preserved.

    Both facts reach the client or neither is actionable: "your journal is
    untrustworthy" tells an operator to recover by hand, and
    "evidencePreserved: false" tells them the copy they would recover *from*
    was never written. Reporting only the first invites someone to start
    deleting state that is the last remaining copy.
    """

    def test_successful_quarantine_reports_evidence_preserved(self):
        status, body, _ = control_api._journal_error_response(
            JournalCorruptionError("seq 3 breaks the hash chain")
        )
        self.assertEqual(status, 423)
        self.assertEqual(body["error"], "journal_quarantined")
        self.assertTrue(body["evidencePreserved"])

    def test_failed_quarantine_is_surfaced_not_swallowed(self):
        exc = JournalCorruptionError("seq 3 breaks the hash chain")
        exc.quarantine_failed = True
        status, body, _ = control_api._journal_error_response(exc)
        self.assertEqual(status, 423)
        self.assertEqual(
            body["error"], "journal_quarantined",
            "a quarantine failure must not downgrade the corruption signal",
        )
        self.assertFalse(body["evidencePreserved"])

    def test_storage_failure_is_not_reported_as_corruption(self):
        status, body, _ = control_api._journal_error_response(OSError("disk full"))
        self.assertEqual(status, 500)
        self.assertNotIn("evidencePreserved", body)

class MeetingMaterializeControlAPITests(unittest.TestCase):
    """HTTP-level coverage for POST /v1/meetings/{id}/materialize.

    Every note written here lands in a scratch vault created by setUp. No
    test may ever point this route at a real Obsidian vault.
    """

    def setUp(self):
        self.root = SCRATCH / uuid.uuid4().hex
        self.state = self.root / "state"
        self.vault = self.root / "vault"
        self.state.mkdir(parents=True)
        self.vault.mkdir(parents=True)
        self.db_path = self.state / "queue.sqlite3"
        self.token_path = self.state / "control.token"
        self.endpoint_path = self.state / "control.endpoint.json"
        self.config = {
            "state_dir": str(self.state),
            "vault_root": str(self.vault),
            "control_api": {
                "port": 0,
                "token_file": str(self.token_path),
                "endpoint_file": str(self.endpoint_path),
            },
        }
        self.server, self.thread = start_control_server(self.config, self.db_path)
        self.port = self.server.server_address[1]
        self.token = self.token_path.read_text(encoding="utf-8")
        self.meeting_id = self.create_meeting()

    def tearDown(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=5)
        shutil.rmtree(self.root, ignore_errors=True)
        if SCRATCH.exists() and not any(SCRATCH.iterdir()):
            SCRATCH.rmdir()

    # --- helpers ---------------------------------------------------------

    def request(self, method, path, token=None, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        request_headers = {
            "Authorization": "Bearer " + (token if token is not None else self.token)
        }
        request_headers.update(headers or {})
        conn.request(method, path, body=body, headers=request_headers)
        response = conn.getresponse()
        raw = response.read()
        payload = json.loads(raw.decode("utf-8")) if raw else None
        conn.close()
        return response.status, payload

    def create_meeting(self):
        status, payload = self.request(
            "POST", "/v1/meetings", body=json.dumps({}).encode("utf-8")
        )
        self.assertEqual(status, 201)
        return payload["meetingId"]

    def quick_note(self, text, offset_ms=0):
        envelope = {
            "version": 1,
            "meeting_id": self.meeting_id,
            "command_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "event_type": "meeting_context",
            "payload": {
                "version": 1,
                "meeting_id": self.meeting_id,
                "context_id": str(uuid.uuid4()),
                "media_offset_ms": offset_ms,
                "kind": "quick_note",
                "payload": {"text": text},
                "created_at": "2026-08-30T10:00:00+00:00",
            },
        }
        status, payload = self.request(
            "POST", f"/v1/meetings/{self.meeting_id}/events",
            body=json.dumps(envelope).encode("utf-8"),
        )
        self.assertEqual(status, 201)
        return payload["event"]["seq"]

    def materialize(self, meeting_id=None, **body):
        body.setdefault("note", "Meetings/Sync.md")
        return self.request(
            "POST", f"/v1/meetings/{meeting_id or self.meeting_id}/materialize",
            body=json.dumps(body).encode("utf-8"),
        )

    @property
    def note(self):
        return self.vault / "Meetings" / "Sync.md"

    # --- auth / routing ---------------------------------------------------

    def test_materialize_requires_bearer_auth(self):
        status, payload = self.request(
            "POST", f"/v1/meetings/{self.meeting_id}/materialize",
            token="wrong-token", body=json.dumps({"cutoff_seq": 0}).encode("utf-8"),
        )
        self.assertEqual(status, 401)
        self.assertEqual(payload["error"], "unauthorized")

    def test_unknown_meeting_is_404_and_bad_id_is_400(self):
        status, payload = self.materialize(
            meeting_id=str(uuid.uuid4()), cutoff_seq=0)
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"], "meeting_not_found")

        status, payload = self.materialize(meeting_id="..%2f..", cutoff_seq=0)
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "invalid_meeting_id")

    # --- happy path -------------------------------------------------------

    def test_materialize_writes_the_note_and_leaks_no_absolute_path(self):
        seq = self.quick_note("Ship v1 next week", offset_ms=90_000)
        status, payload = self.materialize(cutoff_seq=seq)

        self.assertEqual(status, 200)
        self.assertEqual(payload["status"], "written")
        self.assertEqual(payload["meetingId"], self.meeting_id)
        self.assertEqual(payload["cutoffSeq"], seq)
        self.assertEqual(payload["note"], "Sync.md")
        self.assertEqual(payload["conflicts"], [])
        self.assertIn("context", payload["sections"])
        text = self.note.read_text(encoding="utf-8")
        self.assertIn("Ship v1 next week", text)
        self.assertNotIn(str(self.state), json.dumps(payload))
        self.assertNotIn(str(self.vault), json.dumps(payload))

    def test_confirmed_speaker_in_a_configured_people_dir_reaches_the_note(self):
        """A person note outside the built-in folders must still produce a link.

        `people_dir` was threaded into the read-only /v1/people routes but not
        into the materializer, so a person kept in a configured directory was
        invisible exactly where it mattered: the confirmed speaker resolved to
        an empty name, failed `linkable`, and was dropped from the wikilink
        list *and* from the pending hints. The user confirmed someone and the
        note simply did not mention them -- no error, no fallback, no trace.
        """
        people_dir = "Team/People"
        person_id = str(uuid.uuid4())
        folder = self.vault / people_dir
        folder.mkdir(parents=True)
        (folder / "张三.md").write_text(
            "---\ntype: person\nperson_id: " + person_id + "\n---\n\n# 张三\n",
            encoding="utf-8")
        with self.server.config_lock:
            self.server.config["people_dir"] = people_dir

        envelope = {
            "speaker_tag": "1",
            "person_id": person_id,
            "method": "manual",
            "confidence": 1.0,
            "confirmed_by_human": True,
        }
        status, payload = self.request(
            "POST", f"/v1/meetings/{self.meeting_id}/identities",
            body=json.dumps(envelope).encode("utf-8"))
        self.assertEqual(status, 201)
        seq = payload["event"]["seq"]

        status, _ = self.materialize(cutoff_seq=seq)
        self.assertEqual(status, 200)
        text = self.note.read_text(encoding="utf-8")
        self.assertIn(
            "[[张三]]", text,
            "a human-confirmed speaker must be linked wherever the note lives")

    def test_replaying_the_same_cutoff_is_unchanged(self):
        seq = self.quick_note("Alpha")
        self.materialize(cutoff_seq=seq)
        before = self.note.read_text(encoding="utf-8")
        status, payload = self.materialize(cutoff_seq=seq)
        self.assertEqual(status, 200)
        self.assertEqual(payload["status"], "unchanged")
        self.assertEqual(self.note.read_text(encoding="utf-8"), before)

    def test_a_user_edit_inside_a_runtime_region_is_reported_as_a_conflict(self):
        first = self.quick_note("Alpha")
        self.materialize(cutoff_seq=first)
        self.note.write_text(
            self.note.read_text(encoding="utf-8").replace("Alpha", "Alpha (mine)"),
            encoding="utf-8",
        )
        second = self.quick_note("Beta")
        status, payload = self.materialize(cutoff_seq=second)
        self.assertEqual(status, 200)
        self.assertEqual(payload["conflicts"], ["context"])
        text = self.note.read_text(encoding="utf-8")
        self.assertIn("Alpha (mine)", text)
        self.assertIn("Beta", text)

    # --- validation / conflict discipline ---------------------------------

    def test_bad_cutoff_seq_is_400(self):
        self.quick_note("Alpha")
        for bad in [None, -1, "1", 1.5, True]:
            status, payload = self.materialize(cutoff_seq=bad)
            self.assertEqual(status, 400, bad)
            self.assertEqual(payload["error"], "invalid_cutoff_seq", bad)

    def test_cutoff_beyond_head_is_400(self):
        self.quick_note("Alpha")
        status, payload = self.materialize(cutoff_seq=99)
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "invalid_cutoff_seq")

    def test_out_of_order_cutoff_is_409(self):
        self.quick_note("Alpha")
        second = self.quick_note("Beta")
        self.materialize(cutoff_seq=second)
        before = self.note.read_text(encoding="utf-8")
        status, payload = self.materialize(cutoff_seq=1)
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"], "materialization_out_of_order")
        self.assertEqual(self.note.read_text(encoding="utf-8"), before)

    def test_malformed_note_markers_are_409_not_a_clobbering_write(self):
        first = self.quick_note("Alpha")
        self.materialize(cutoff_seq=first)
        self.note.write_text(
            self.note.read_text(encoding="utf-8")
            + f"\n<!-- aimeetings:begin section=context "
              f"meeting={self.meeting_id} -->\nstray\n",
            encoding="utf-8",
        )
        second = self.quick_note("Beta")
        status, payload = self.materialize(cutoff_seq=second)
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"], "note_markers_malformed")
        self.assertIn("stray", self.note.read_text(encoding="utf-8"))

    def test_undecodable_note_is_409_and_the_bytes_are_left_alone(self):
        """The only route that reads an arbitrary user document must answer
        with a mapped status instead of dropping the connection."""
        seq = self.quick_note("Alpha")
        raw = "标题\n正文\n".encode("gbk")
        self.note.parent.mkdir(parents=True, exist_ok=True)
        self.note.write_bytes(raw)
        status, payload = self.materialize(cutoff_seq=seq)
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"], "note_markers_malformed")
        self.assertEqual(self.note.read_bytes(), raw)

    def test_path_escaping_note_is_refused_by_confine(self):
        seq = self.quick_note("Alpha")
        for bad in ["../../escape.md", "/etc/escaped.md", "no-extension"]:
            status, payload = self.materialize(cutoff_seq=seq, note=bad)
            self.assertEqual(status, 400, bad)
            self.assertEqual(payload["error"], "invalid_note_target", bad)
        self.assertFalse((self.root / "escape.md").exists())
        self.assertFalse((self.vault.parent / "escape.md").exists())

    def test_unknown_note_target_is_400(self):
        seq = self.quick_note("Alpha")
        status, payload = self.materialize(cutoff_seq=seq, note_target="nope")
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "invalid_note_target")

    # --- storage failures are never corruption ----------------------------

    def test_storage_failure_is_500_and_never_reported_as_corruption(self):
        seq = self.quick_note("Alpha")
        with mock.patch.object(
            control_api.vault_materializer, "materialize",
            side_effect=OSError("disk full"),
        ):
            status, payload = self.materialize(cutoff_seq=seq)
        self.assertEqual(status, 500)
        self.assertEqual(payload["error"], "note_write_failed")
        self.assertNotIn("quarantin", json.dumps(payload))

    def test_corrupt_materialization_record_is_423(self):
        seq = self.quick_note("Alpha")
        self.materialize(cutoff_seq=seq)
        record = (self.state / JOURNAL_FOLDER / self.meeting_id
                  / control_api.vault_materializer.MATERIALIZATION_FILE)
        record.write_text("{not json", encoding="utf-8")
        status, payload = self.materialize(cutoff_seq=seq)
        self.assertEqual(status, 423)
        self.assertEqual(payload["error"], "materialization_state_quarantined")

    def test_materialize_error_detail_is_path_scrubbed(self):
        seq = self.quick_note("Alpha")
        leaky = control_api.vault_materializer.MaterializationNoteError(
            f"bad note {self.vault / 'Meetings' / 'Sync.md'}"
        )
        with mock.patch.object(
            control_api.vault_materializer, "materialize", side_effect=leaky
        ):
            status, payload = self.materialize(cutoff_seq=seq)
        self.assertEqual(status, 409)
        self.assertNotIn(str(self.vault), json.dumps(payload))
        self.assertIn("[redacted-path]", payload["detail"])
