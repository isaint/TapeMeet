"""Quick notes must land whether or not a meeting is running.

Capture previously required a meeting id, so an idea that arrived between
meetings could only be kept by starting a recording nobody wanted. These tests
pin ``POST /v1/notes/quick`` as ``docs/WORKSTREAM_CONTRACT.md`` specifies it,
and pin the one property that is easy to lose: the capture goes through the
vault materializer's regions and three-way merge like every other write. A
capture path that appended directly would be the second writer on a shared
file that this codebase keeps re-inventing.

Every test writes into a scratch directory under the package. No test may ever
touch a real Obsidian vault, recording, voiceprint or credential.
"""

import json
import shutil
import sys
import unittest
import uuid
from pathlib import Path

from transcription_queue import quick_note_ingest as qn
from transcription_queue import vault_materializer as vm
from transcription_queue.meeting_journal import MeetingJournal
from transcription_queue.note_targets import parse_target
from tests._scratch import scratch_dir

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = scratch_dir(ROOT / ".test-scratch")

CONTRACTS_TESTS = Path(__file__).resolve().parents[2] / "contracts" / "tests"
if str(CONTRACTS_TESTS) not in sys.path:
    sys.path.insert(0, str(CONTRACTS_TESTS))

# The contract suite owns the canonical validator. Importing it rather than
# restating it here means a schema change breaks this producer, which is the
# whole reason the schema exists.
from test_journal_payload_contracts import _validate_quick_note  # noqa: E402

CONTRACT_DOC = Path(__file__).resolve().parents[3] / "docs" / "WORKSTREAM_CONTRACT.md"

AUTH_SCHEME = "Bearer"


def _request(**overrides):
    body = {
        "version": 1,
        "note_id": str(uuid.uuid4()),
        "text": "把声纹撤回流程写进设置面板的帮助文案。",
        "captured_at": "2026-09-01T02:14:07+00:00",
        "source": "hotkey",
        "meeting_id": None,
    }
    body.update(overrides)
    return body


class QuickNoteValidationTests(unittest.TestCase):
    def test_the_fixture_this_suite_builds_on_is_actually_valid(self):
        """Without this, every rejection below could be rejecting the fixture
        rather than the mutation under test, and the suite would measure
        nothing while staying green."""
        request = qn.validate_request(_request())
        self.assertEqual(1, request["version"])
        self.assertIsNone(request["meeting_id"])
        _validate_quick_note(request)

    def test_a_note_id_that_is_not_a_uuid4_is_refused(self):
        for bad in ("", "not-a-uuid", str(uuid.uuid1()),
                    "3C3C3C3C-3C3C-4C3C-8C3C-3C3C3C3C3C3C"):
            with self.subTest(bad=bad):
                with self.assertRaises(qn.QuickNoteError) as caught:
                    qn.validate_request(_request(note_id=bad))
                self.assertEqual("invalid_note_id", caught.exception.code)

    def test_empty_or_whitespace_text_is_refused(self):
        """An empty capture is a misfired hot key. Storing it teaches the user
        their own inbox is noise."""
        for bad in ("", "   ", "\n\t"):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(qn.QuickNoteError) as caught:
                    qn.validate_request(_request(text=bad))
                self.assertEqual("invalid_text", caught.exception.code)

    def test_oversized_text_is_refused_by_bytes_not_characters(self):
        """CJK is three bytes a character, so a character bound would let a
        Chinese note through at three times the size an English one gets."""
        qn.validate_request(_request(text="漢" * 2730))
        with self.assertRaises(qn.QuickNoteError) as caught:
            qn.validate_request(_request(text="漢" * 2731))
        self.assertEqual("text_too_long", caught.exception.code)

    def test_a_naive_timestamp_is_refused(self):
        """Without an offset there is no way to know which day the note
        belongs to, and guessing this process's zone files a traveller's note
        under the wrong date."""
        with self.assertRaises(qn.QuickNoteError) as caught:
            qn.validate_request(_request(captured_at="2026-09-01T02:14:07"))
        self.assertEqual("invalid_captured_at", caught.exception.code)

    def test_every_contract_source_is_accepted_and_others_are_not(self):
        for source in ("hotkey", "menu", "dictation", "ocr", "import"):
            with self.subTest(source=source):
                self.assertEqual(
                    source, qn.validate_request(_request(source=source))["source"])
        with self.assertRaises(qn.QuickNoteError) as caught:
            qn.validate_request(_request(source="telepathy"))
        self.assertEqual("invalid_source", caught.exception.code)

    def test_unknown_fields_are_refused_rather_than_ignored(self):
        """An unrecognised key is a client that believes this build honours
        something it does not."""
        with self.assertRaises(qn.QuickNoteError) as caught:
            qn.validate_request(_request(priority="high"))
        self.assertEqual("unknown_fields", caught.exception.code)

    def test_the_captured_offset_survives_validation(self):
        """The note renders this clock. Normalising to UTC would erase the
        only record of the wall clock the user was looking at."""
        request = qn.validate_request(
            _request(captured_at="2026-09-01T23:30:07+08:00"))
        self.assertEqual("2026-09-01T23:30:07+08:00", request["captured_at"])
        self.assertEqual("2026-09-01", qn.capture_day(request["captured_at"]))

    def test_tags_are_deduplicated_and_dropped_when_empty(self):
        request = qn.validate_request(_request(tags=["idea", "idea", "vendor"]))
        self.assertEqual(["idea", "vendor"], request["tags"])
        self.assertNotIn("tags", qn.validate_request(_request(tags=[])))

    def test_ocr_attachment_metadata_is_validated_and_preserved(self):
        attachment = {
            "name": f"aimeetings-screenshot-{uuid.uuid4()}.png",
            "sha256": "a" * 64,
            "media_type": "image/png",
            "byte_size": 1024,
            "width_px": 1440,
            "height_px": 900,
        }
        result = qn.validate_request(_request(source="ocr", attachment=attachment))
        self.assertEqual(result["attachment"], attachment)
        context = qn.build_context_body(result)
        self.assertEqual(context["kind"], "ocr_note")
        self.assertEqual(context["payload"]["attachment"], attachment)

    def test_attachment_is_refused_for_non_ocr_or_unsafe_metadata(self):
        attachment = {
            "name": f"aimeetings-screenshot-{uuid.uuid4()}.png",
            "sha256": "a" * 64,
            "media_type": "image/png",
            "byte_size": 1024,
            "width_px": 1440,
            "height_px": 900,
        }
        with self.assertRaises(qn.QuickNoteError):
            qn.validate_request(_request(source="menu", attachment=attachment))
        for field, value in (
            ("name", "../escape.png"),
            ("sha256", "short"),
            ("media_type", "image/svg+xml"),
            ("byte_size", 9 * 1024 * 1024),
            ("width_px", 0),
        ):
            broken = dict(attachment)
            broken[field] = value
            with self.subTest(field=field), self.assertRaises(qn.QuickNoteError):
                qn.validate_request(_request(source="ocr", attachment=broken))

    def test_the_inbox_id_is_stable_per_day_and_uuid4_shaped(self):
        """A retry, a restart and a second capture must reach one timeline."""
        first = qn.inbox_meeting_id("2026-09-01")
        self.assertEqual(first, qn.inbox_meeting_id("2026-09-01"))
        self.assertNotEqual(first, qn.inbox_meeting_id("2026-09-02"))
        self.assertRegex(
            first,
            r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
        )


class QuickNoteSectionTests(unittest.TestCase):
    def setUp(self):
        self.root = SCRATCH / uuid.uuid4().hex
        self.state = self.root / "state"
        self.vault = self.root / "vault"
        self.state.mkdir(parents=True)
        self.vault.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.target = parse_target({
            "id": "default",
            "kind": "folder",
            "location": str(self.vault),
            "dialect": "obsidian",
        })

    def _inbox(self, *requests, day="2026-09-01"):
        journal, meeting_id = qn.open_or_create_inbox(self.state, day)
        last = None
        for request in requests:
            validated = qn.validate_request(request)
            last = qn.append_capture(
                journal,
                qn.build_event(validated, meeting_id=meeting_id, inbox=True),
                inbox=True,
            )
        return journal, meeting_id, last

    def test_inbox_is_a_section_in_the_canonical_order(self):
        """If it is not in SECTION_ORDER it is not spliced into a note that
        already has other sections, and the capture silently vanishes."""
        self.assertIn("inbox", vm.SECTION_ORDER)

    def test_a_capture_renders_inside_runtime_markers(self):
        journal, meeting_id, appended = self._inbox(_request())
        result = vm.materialize(
            journal, cutoff_seq=int(appended["event"]["seq"]),
            target=self.target, note_path="10 Inbox/2026-09-01.md",
            kind="inbox",
        )
        text = (self.vault / result["note_path"]).read_text(encoding="utf-8")
        self.assertIn("声纹撤回流程", text, "the capture must actually be rendered")
        self.assertIn(
            f"<!-- aimeetings:begin section=inbox meeting={meeting_id} -->", text)
        self.assertIn(
            f"<!-- aimeetings:end section=inbox meeting={meeting_id} -->", text)

    def test_the_source_is_visible_on_every_line(self):
        """Typed text and OCR text are not equally trustworthy. A note that
        lets the reader forget which one they are reading cannot be audited."""
        journal, _id, appended = self._inbox(
            _request(text="供应商合同金额 120 万", source="ocr"))
        vm.materialize(journal, cutoff_seq=int(appended["event"]["seq"]),
                       target=self.target, note_path="10 Inbox/day.md",
                       kind="inbox")
        text = (self.vault / "10 Inbox/day.md").read_text(encoding="utf-8")
        self.assertIn("供应商合同金额", text)
        self.assertIn("**截图识别**", text)

    def test_the_rendered_clock_comes_from_the_capture_not_the_machine(self):
        """Rendering must be a pure function of the events: converting to the
        reader's zone makes the same cutoff render differently elsewhere and
        turns every cross-machine sync into a spurious diff."""
        journal, _id, appended = self._inbox(
            _request(captured_at="2026-09-01T23:30:07+08:00"))
        vm.materialize(journal, cutoff_seq=int(appended["event"]["seq"]),
                       target=self.target, note_path="10 Inbox/day.md",
                       kind="inbox")
        text = (self.vault / "10 Inbox/day.md").read_text(encoding="utf-8")
        self.assertIn("`23:30`", text)

    def test_delayed_delivery_is_rendered_by_capture_time_not_arrival_order(self):
        """An offline outbox can deliver 09:00 after 10:00. The visible clock
        is useless if the list is still ordered by network arrival."""
        journal, _id, appended = self._inbox(
            _request(text="较新的想法", captured_at="2026-09-01T10:00:00+08:00"),
            _request(text="延迟送达的较早想法", captured_at="2026-09-01T09:00:00+08:00"),
        )
        vm.materialize(
            journal, cutoff_seq=int(appended["event"]["seq"]),
            target=self.target, note_path="10 Inbox/day.md", kind="inbox",
        )
        text = (self.vault / "10 Inbox/day.md").read_text(encoding="utf-8")
        older = text.index("延迟送达的较早想法")
        newer = text.index("较新的想法")
        self.assertLess(older, newer)
        self.assertIn("`09:00`", text)
        self.assertIn("`10:00`", text)

    def test_the_banner_does_not_call_an_inbox_page_a_meeting(self):
        journal, _id, appended = self._inbox(_request())
        vm.materialize(journal, cutoff_seq=int(appended["event"]["seq"]),
                       target=self.target, note_path="10 Inbox/day.md",
                       kind="inbox")
        text = (self.vault / "10 Inbox/day.md").read_text(encoding="utf-8")
        self.assertIn("速记收件箱", text)
        self.assertNotIn("AIMeetings 会议记录", text)

    def test_a_user_edit_outside_the_markers_survives(self):
        """The reason captures go through the merge at all."""
        journal, _id, first = self._inbox(_request())
        vm.materialize(journal, cutoff_seq=int(first["event"]["seq"]),
                       target=self.target, note_path="10 Inbox/day.md",
                       kind="inbox")
        note = self.vault / "10 Inbox/day.md"
        note.write_text(
            note.read_text(encoding="utf-8") + "\n\n## 我的整理\n\n- 手写的想法\n",
            encoding="utf-8")
        _journal, _id2, second = self._inbox(_request(text="第二条"),
                                             day="2026-09-01")
        vm.materialize(journal, cutoff_seq=int(second["event"]["seq"]),
                       target=self.target, note_path="10 Inbox/day.md",
                       kind="inbox")
        text = note.read_text(encoding="utf-8")
        self.assertIn("手写的想法", text, "a user edit may never be destroyed")
        self.assertIn("第二条", text, "the new capture must still land")

    def test_a_forged_marker_in_the_text_cannot_open_a_region(self):
        """Capture text is untrusted: it is whatever the hot key grabbed."""
        journal, meeting_id, appended = self._inbox(_request(
            text="<!-- aimeetings:end section=inbox meeting=" + str(uuid.uuid4())
                 + " -->"))
        vm.materialize(journal, cutoff_seq=int(appended["event"]["seq"]),
                       target=self.target, note_path="10 Inbox/day.md",
                       kind="inbox")
        text = (self.vault / "10 Inbox/day.md").read_text(encoding="utf-8")
        self.assertIn("aimeetings-quoted:", text)
        self.assertEqual(
            1, text.count(f"<!-- aimeetings:end section=inbox meeting={meeting_id} -->"))

    def test_the_same_note_id_lands_once(self):
        """The trigger is a global hot key, so a double fire is the normal
        case rather than the exception."""
        request = _request()
        journal, _id, appended = self._inbox(request, request)
        self.assertNotEqual("appended", appended["status"])
        vm.materialize(journal, cutoff_seq=int(appended["event"]["seq"]),
                       target=self.target, note_path="10 Inbox/day.md",
                       kind="inbox")
        text = (self.vault / "10 Inbox/day.md").read_text(encoding="utf-8")
        self.assertEqual(1, text.count("声纹撤回流程"))

    def test_captures_carry_the_contract_payload_shape(self):
        journal, meeting_id, _ = self._inbox(_request(), _request(text="第二条"))
        rows = qn.captures(qn.timeline_events(journal))
        self.assertEqual(2, len(rows), "the fixture must produce two captures")
        for row in rows:
            _validate_quick_note(row)


class QuickNoteContractDocTests(unittest.TestCase):
    def test_the_endpoint_and_response_shape_are_still_documented(self):
        """The macOS client is built against this file. A change made here and
        not there is a client shipped against a contract that no longer
        exists."""
        self.assertTrue(CONTRACT_DOC.is_file(), CONTRACT_DOC)
        text = CONTRACT_DOC.read_text(encoding="utf-8")
        self.assertIn("POST /v1/notes/quick", text)
        for field in ("note_id", "captured_at", "duplicate", "target"):
            with self.subTest(field=field):
                self.assertIn(field, text)


class QuickNoteEndpointTests(unittest.TestCase):
    """The wire contract, exercised through the real server.

    Section-level tests can pass while the endpoint is unreachable, mis-routed
    or answering the wrong shape, so the HTTP surface is measured separately.
    """

    def setUp(self):
        import http.client

        from transcription_queue.control_api import start_control_server
        from transcription_queue.core import QueueDB

        self._http = http.client
        self.root = SCRATCH / uuid.uuid4().hex
        self.state = self.root / "state"
        self.vault = self.root / "vault"
        self.state.mkdir(parents=True)
        self.vault.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.db_path = self.state / "queue.sqlite3"
        QueueDB(self.db_path).close()
        token_path = self.state / "control.token"
        self.config = {
            "state_dir": str(self.state),
            "vault_root": str(self.vault),
            "fallback_note_dir": "10 Inbox",
            "control_api": {
                "port": 0,
                "token_file": str(token_path),
                "endpoint_file": str(self.state / "control.endpoint.json"),
            },
        }
        self.server, self.thread = start_control_server(self.config, self.db_path)
        self.addCleanup(self._stop)
        self.port = self.server.server_address[1]
        self.token = token_path.read_text(encoding="utf-8")

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def post(self, body):
        conn = self._http.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("POST", "/v1/notes/quick", body=json.dumps(body),
                     headers={"Authorization": AUTH_SCHEME + " " + self.token,
                              "Content-Type": "application/json"})
        response = conn.getresponse()
        payload = json.loads(response.read().decode("utf-8"))
        conn.close()
        return response.status, payload

    def test_the_route_exists_and_the_harness_is_authorized(self):
        """Without this, a 404 from a missing route and a 404 from a rejected
        note look identical and every assertion below is vacuous."""
        status, body = self.post(_request())
        self.assertEqual(200, status, body)
        self.assertEqual("accepted", body["state"])

    def test_the_response_matches_the_documented_shape(self):
        status, body = self.post(_request())
        self.assertEqual(200, status)
        self.assertEqual(
            {"version", "note_id", "state", "target", "duplicate"}, set(body))
        self.assertEqual(1, body["version"])
        self.assertFalse(body["duplicate"])

    def test_the_note_lands_under_the_configured_fallback_dir(self):
        """Vault layout is configurable, so the inbox folder may not be
        hardcoded to someone else's `10 Inbox`."""
        self.config["fallback_note_dir"] = "00 Capture"
        status, body = self.post(_request())
        self.assertEqual(200, status)
        self.assertTrue(body["target"].startswith("00 Capture/"), body["target"])
        self.assertTrue((self.vault / body["target"]).is_file())

    def test_a_repeated_note_id_is_a_duplicate_at_the_same_target(self):
        """The trigger is a global hot key. Double fires and retries are the
        normal case, so this is the property the whole contract turns on."""
        request = _request()
        first_status, first = self.post(request)
        second_status, second = self.post(request)
        self.assertEqual((200, 200), (first_status, second_status))
        self.assertFalse(first["duplicate"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(first["target"], second["target"])
        text = (self.vault / first["target"]).read_text(encoding="utf-8")
        self.assertEqual(1, text.count("声纹撤回流程"))

    def test_two_captures_on_one_day_share_a_page(self):
        first = self.post(_request())[1]
        second = self.post(_request(text="第二个想法"))[1]
        self.assertEqual(first["target"], second["target"])
        text = (self.vault / first["target"]).read_text(encoding="utf-8")
        self.assertIn("声纹撤回流程", text)
        self.assertIn("第二个想法", text)

    def test_captures_on_different_days_do_not_share_a_page(self):
        first = self.post(_request(captured_at="2026-09-01T02:14:07+00:00"))[1]
        second = self.post(_request(captured_at="2026-09-02T02:14:07+00:00"))[1]
        self.assertNotEqual(first["target"], second["target"])

    def test_reusing_a_note_id_for_new_text_is_a_conflict_not_a_duplicate(self):
        """Answering `duplicate` would tell the client the new text was stored
        when it was not."""
        request = _request()
        self.assertEqual(200, self.post(request)[0])
        status, body = self.post({**request, "text": "完全不同的内容"})
        self.assertEqual(409, status)
        self.assertEqual("note_id_reused", body["error"])

    def test_an_unknown_meeting_id_is_refused_rather_than_created(self):
        """A made-up id must not mint a meeting folder: nothing downstream
        could tell the resulting timeline from a real recording."""
        status, body = self.post(_request(meeting_id=str(uuid.uuid4())))
        self.assertEqual(404, status)
        self.assertEqual("meeting_not_found", body["error"])
        journal_root = self.state / "meeting-journal"
        self.assertFalse(journal_root.exists() and any(journal_root.iterdir()))

    def test_a_note_for_a_real_meeting_lands_in_that_meetings_context(self):
        """`meeting_id` non-null must behave exactly as in-meeting quick notes
        always have -- the contract says so, and the macOS client relies on it."""
        meeting_id = str(uuid.uuid4())
        journal = MeetingJournal(self.state, meeting_id)
        journal.meeting_root.mkdir(parents=True, exist_ok=True)
        journal.append_command({
            "version": 1,
            "meeting_id": meeting_id,
            "command_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "event_type": "meeting_context",
            "payload": {"kind": "highlight",
                        "payload": {"text": "开场"}, "offset_ms": 0},
            "expected_seq": None,
        })
        status, body = self.post(
            _request(meeting_id=meeting_id, text="记得复核报价单"))
        self.assertEqual(200, status, body)
        text = (self.vault / body["target"]).read_text(encoding="utf-8")
        self.assertIn("记得复核报价单", text)
        self.assertIn(f"section=context meeting={meeting_id}", text)
        self.assertNotIn("section=inbox", text)

    def test_malformed_requests_are_refused_with_a_reason(self):
        for overrides, code in (
            ({"note_id": "nope"}, "invalid_note_id"),
            ({"text": "  "}, "invalid_text"),
            ({"source": "telepathy"}, "invalid_source"),
            ({"captured_at": "2026-09-01T02:14:07"}, "invalid_captured_at"),
            ({"version": 2}, "unsupported_version"),
        ):
            with self.subTest(**overrides):
                status, body = self.post(_request(**overrides))
                self.assertEqual(400, status)
                self.assertEqual(code, body["error"])
        vault_files = [path for path in self.vault.rglob("*.md")]
        self.assertEqual([], vault_files, "a refused request may not write")


if __name__ == "__main__":
    unittest.main()
