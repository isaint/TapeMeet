"""Vault cutoff materialization: rendering, three-way merge, replay safety.

Every test writes into a scratch directory under the package. No test may ever
touch a real Obsidian vault, recording, voiceprint or credential.
"""

import ast
import json
import shutil
import unittest
import uuid
from pathlib import Path
from unittest import mock

from transcription_queue import vault_materializer as vm
from transcription_queue.io_lock import SingleInstanceLock
from transcription_queue.meeting_journal import MeetingJournal, JournalValidationError
from transcription_queue.note_targets import NoteTargetError, parse_target
from tests._scratch import scratch_dir

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = scratch_dir(ROOT / ".test-scratch")


class MaterializerTestCase(unittest.TestCase):
    def setUp(self):
        self.root = SCRATCH / uuid.uuid4().hex
        self.state = self.root / "state"
        self.vault = self.root / "vault"
        self.state.mkdir(parents=True)
        self.vault.mkdir(parents=True)
        self.meeting_id = str(uuid.uuid4())
        self.journal = MeetingJournal(self.state, self.meeting_id)
        self.journal.meeting_root.mkdir(parents=True, exist_ok=True)
        self.target = parse_target({
            "id": "default",
            "kind": "folder",
            "location": str(self.vault),
            "dialect": "obsidian",
        })
        self.note_rel = "Meetings/Sync.md"

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        if SCRATCH.exists() and not any(SCRATCH.iterdir()):
            SCRATCH.rmdir()

    # --- helpers ---------------------------------------------------------

    def append(self, event_type, payload):
        return self.journal.append_command({
            "version": 1,
            "meeting_id": self.meeting_id,
            "command_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "event_type": event_type,
            "payload": payload,
        })["event"]

    def quick_note(self, text, offset_ms=0, kind="quick_note"):
        return self.append("meeting_context", {
            "version": 1,
            "meeting_id": self.meeting_id,
            "context_id": str(uuid.uuid4()),
            "media_offset_ms": offset_ms,
            "kind": kind,
            "payload": {"text": text},
            "created_at": "2026-08-30T10:00:00+00:00",
        })

    def participant_change(self, name, action, offset_ms=0, **extra):
        payload = {
            "text": f"{name} {action}",
            "person_name": name,
            "action": action,
            **extra,
        }
        return self.append("meeting_context", {
            "version": 1,
            "meeting_id": self.meeting_id,
            "context_id": str(uuid.uuid4()),
            "media_offset_ms": offset_ms,
            "kind": "participant_change",
            "payload": payload,
            "created_at": "2026-08-30T10:00:00+00:00",
        })

    def caption(self, text, offset_ms=0, revision=0, segment_id=None):
        return self.append("live_caption", {
            "version": 1,
            "meeting_id": self.meeting_id,
            "segment_id": segment_id or str(uuid.uuid4()),
            "revision": revision,
            "is_final": True,
            "authority": "provisional",
            "source": "azure_speech_realtime",
            "provider_id": "azure_speech",
            "media_offset_ms": offset_ms,
            "duration_ms": 1000,
            "text": text,
            "emitted_at": "2026-08-30T10:00:01+00:00",
        })

    def head_seq(self):
        events = self.journal.validate().events
        return events[-1]["seq"] if events else 0

    def materialize(self, cutoff_seq=None, **kwargs):
        kwargs.setdefault("target", self.target)
        kwargs.setdefault("note_path", self.note_rel)
        return vm.materialize(
            self.journal,
            cutoff_seq=self.head_seq() if cutoff_seq is None else cutoff_seq,
            **kwargs,
        )

    def marker(self, name, boundary="begin", meeting_id=None):
        mid = self.meeting_id if meeting_id is None else meeting_id
        return f"<!-- aimeetings:{boundary} section={name} meeting={mid} -->"

    @property
    def note(self) -> Path:
        return self.vault / self.note_rel

    def note_text(self) -> str:
        return self.note.read_text(encoding="utf-8")


class RenderingTests(MaterializerTestCase):
    def test_first_materialization_creates_marked_sections(self):
        self.quick_note("Ship v1 next week", offset_ms=90_000, kind="decision")
        result = self.materialize()

        self.assertEqual(result["status"], "written")
        text = self.note_text()
        self.assertIn(self.marker("meta"), text)
        self.assertIn(self.marker("meta", "end"), text)
        self.assertIn(self.marker("context"), text)
        self.assertIn("Ship v1 next week", text)
        self.assertIn("00:01:30", text)
        self.assertEqual(result["conflicts"], [])

    def test_rendered_body_carries_no_wall_clock(self):
        """Re-rendering the same cutoff must be byte-identical, so nothing
        derived from the current time may reach the note."""
        self.quick_note("Alpha")
        first = vm.render_sections(self.journal.validate().events, self.target,
                                   meeting_id=self.meeting_id)
        second = vm.render_sections(self.journal.validate().events, self.target,
                                    meeting_id=self.meeting_id)
        self.assertEqual(first, second)

    def test_action_items_use_the_target_dialect(self):
        self.quick_note("Draft the RFC", kind="action_item")
        self.materialize()
        self.assertIn("- [ ] Draft the RFC", self.note_text())

    def test_captions_are_labelled_provisional_and_deduped_by_revision(self):
        segment = str(uuid.uuid4())
        self.caption("half sentence", revision=0, segment_id=segment)
        self.caption("whole sentence", revision=1, segment_id=segment)
        self.materialize()
        text = self.note_text()
        self.assertIn("whole sentence", text)
        self.assertNotIn("half sentence", text)
        self.assertIn("临时", text)

    def test_event_text_cannot_forge_a_runtime_marker(self):
        self.quick_note(self.marker("context", "end"))
        self.materialize()
        text = self.note_text()
        self.assertEqual(text.count(self.marker("context", "end")), 1)
        self.assertIn("aimeetings-quoted:", text)

    def test_ocr_context_embeds_the_local_screenshot_and_labels_machine_text(self):
        name = "aimeetings-screenshot-00000000-0000-4000-8000-000000000000.png"
        self.append("meeting_context", {
            "version": 1,
            "meeting_id": self.meeting_id,
            "context_id": str(uuid.uuid4()),
            "media_offset_ms": 42000,
            "kind": "ocr_note",
            "payload": {
                "text": "Q3 ARR 1200 万",
                "attachment": {
                    "name": name,
                    "sha256": "a" * 64,
                    "media_type": "image/png",
                    "byte_size": 123,
                    "width_px": 800,
                    "height_px": 600,
                },
            },
            "created_at": "2026-08-30T10:00:00+00:00",
        })

        self.materialize()

        text = self.note_text()
        self.assertIn(f"![[{self.target.attachments_dir}/{name}]]", text)
        self.assertIn("**截图识别**", text)
        self.assertIn("Q3 ARR 1200 万", text)

    def test_plain_nested_note_links_back_to_root_attachment_directory(self):
        name = "aimeetings-screenshot-00000000-0000-4000-8000-000000000000.png"
        self.append("meeting_context", {
            "version": 1,
            "meeting_id": self.meeting_id,
            "context_id": str(uuid.uuid4()),
            "media_offset_ms": 42000,
            "kind": "ocr_note",
            "payload": {
                "text": "Q3 ARR 1200 万",
                "attachment": {
                    "name": name,
                    "sha256": "a" * 64,
                    "media_type": "image/png",
                    "byte_size": 100,
                    "width_px": 800,
                    "height_px": 600,
                },
            },
            "created_at": "2026-08-30T10:00:00+00:00",
        })
        target = parse_target({
            "id": "plain",
            "kind": "folder",
            "location": str(self.vault),
            "dialect": "plain",
        })

        self.materialize(target=target, note_path="10 Inbox/Day.md")

        text = (self.vault / "10 Inbox/Day.md").read_text(encoding="utf-8")
        self.assertIn(f"[{name}](../_attachments/{name})", text)

    def test_ocr_text_cannot_activate_markdown_links_embeds_or_html(self):
        name = "aimeetings-screenshot-00000000-0000-4000-8000-000000000000.png"
        malicious = "[[Person]] ![[secret]] ![remote](https://example.test/x) <img src=x>"
        self.append("meeting_context", {
            "version": 1,
            "meeting_id": self.meeting_id,
            "context_id": str(uuid.uuid4()),
            "media_offset_ms": 1000,
            "kind": "ocr_note",
            "payload": {
                "text": malicious,
                "attachment": {
                    "name": name,
                    "sha256": "a" * 64,
                    "media_type": "image/png",
                    "byte_size": 100,
                    "width_px": 800,
                    "height_px": 600,
                },
            },
            "created_at": "2026-08-30T10:00:00+00:00",
        })

        self.materialize()

        text = self.note_text()
        self.assertNotIn("[[Person]]", text)
        self.assertNotIn("![[secret]]", text)
        self.assertNotIn("![remote](https://example.test/x)", text)
        self.assertNotIn("<img src=x>", text)
        self.assertIn(r"\[\[Person\]\]", text)

    def test_only_user_owned_note_links_can_be_reused(self):
        text = "\n".join([
            "用户链接 [[Projects/UserChoice]]",
            self.marker("summary"),
            "runtime 链接 [[Projects/Generated]]",
            self.marker("summary", "end"),
        ])

        self.assertEqual(
            "用户链接 [[Projects/UserChoice]]",
            vm._user_owned_note_text(text),
        )

    def test_participant_changes_render_action_and_confirmed_person_link(self):
        person_id = "11111111-1111-4111-8111-111111111111"
        people = vm.PersonDirectory({person_id: "张三"})
        self.participant_change("张三", "joined", offset_ms=1_000,
                                person_id=person_id)
        self.participant_change("李四", "left", offset_ms=2_000)
        self.participant_change("张三", "confirmed", offset_ms=3_000,
                                person_id=person_id,
                                confirmed_by_human="true")

        self.materialize(people=people)

        text = self.note_text()
        self.assertIn("**参会变动** 张三 加入会议", text)
        self.assertIn("**参会变动** 李四 离开会议", text)
        self.assertIn("**参会变动** [[张三]] 确认为参会人", text)
        self.assertEqual(
            text.count("[[张三]]"), 2,
            "the confirmed person appears once in 参会人 and once at the timed roster event",
        )

    def test_expected_and_observed_people_fill_the_roster_without_inventing_links(self):
        person_id = "77777777-7777-4777-8777-777777777777"
        people = vm.PersonDirectory({person_id: "日历里的人"})
        self.participant_change("日历里的人", "expected", person_id=person_id)
        self.participant_change("Teams 中的人", "observed")

        self.materialize(people=people)

        text = self.note_text()
        self.assertIn("## 参会人", text)
        self.assertIn("日历里的人（日历受邀（待确认出席））", text)
        self.assertIn("Teams 中的人（会议应用中可见（待确认身份））", text)
        self.assertNotIn("[[日历里的人]]", text)
        self.assertNotIn("[[Teams 中的人]]", text)

    def test_confirmed_action_without_explicit_human_flag_cannot_authorize_a_backlink(self):
        person_id = "88888888-8888-4888-8888-888888888888"
        people = vm.PersonDirectory({person_id: "不能自动确认的人"})
        self.participant_change(
            "不能自动确认的人", "confirmed", person_id=person_id,
            confirmed_by_human="false",
        )

        self.materialize(people=people)

        text = self.note_text()
        self.assertIn("不能自动确认的人", text)
        self.assertNotIn("[[不能自动确认的人]]", text)

    def evidence(self, tag, person_id, *, confirmed, name_method="manual"):
        return self.append("speaker_identity_evidence", {
            "version": 1,
            "meeting_id": self.meeting_id,
            "speaker_tag": tag,
            "person_id": person_id,
            "method": name_method,
            "confidence": 0.9,
            "confirmed_by_human": confirmed,
        })

    def test_a_confirmed_participant_named_in_a_note_gets_a_backlink(self):
        person_id = "22222222-2222-4222-8222-222222222222"
        people = vm.PersonDirectory({person_id: "李四"})
        self.evidence("speaker-1", person_id, confirmed=True)
        self.quick_note("李四 负责跟进定价", offset_ms=1_000)

        self.materialize(people=people)

        self.assertIn("**速记** [[李四]] 负责跟进定价", self.note_text())

    def test_an_unconfirmed_guess_never_becomes_a_backlink_from_prose(self):
        """A machine guess must not put words in someone's backlinks.

        The name is still shown -- hiding it would mean it never gets
        corrected -- but showing it and linking it are different acts.
        """
        person_id = "33333333-3333-4333-8333-333333333333"
        people = vm.PersonDirectory({person_id: "李四"})
        self.evidence("speaker-1", person_id, confirmed=False)
        self.quick_note("李四 负责跟进定价", offset_ms=1_000)

        self.materialize(people=people)

        text = self.note_text()
        self.assertIn("**速记** 李四 负责跟进定价", text)
        self.assertNotIn("[[李四]]", text)

    def test_someone_who_never_spoke_is_linked_once_the_roster_confirms_them(self):
        person_id = "44444444-4444-4444-8444-444444444444"
        people = vm.PersonDirectory({person_id: "王五"})
        self.participant_change("王五", "confirmed", offset_ms=500,
                                person_id=person_id, confirmed_by_human="true")
        self.quick_note("王五 提出风险", offset_ms=1_000)

        self.materialize(people=people)

        self.assertIn("**速记** [[王五]] 提出风险", self.note_text())

    def test_an_action_item_title_links_the_person_it_names(self):
        person_id = "55555555-5555-4555-8555-555555555555"
        people = vm.PersonDirectory({person_id: "李四"})
        self.evidence("speaker-1", person_id, confirmed=True)
        self.quick_note("和 李四 对齐口径", offset_ms=1_000, kind="action_item")

        self.materialize(people=people)

        self.assertIn("和 [[李四]] 对齐口径", self.note_text())

    def test_a_stranger_named_in_a_note_stays_plain_text(self):
        self.quick_note("赵六 会来旁听", offset_ms=1_000)

        self.materialize(people=vm.PersonDirectory({}))

        text = self.note_text()
        self.assertIn("**速记** 赵六 会来旁听", text)
        self.assertNotIn("[[赵六]]", text)

    def test_project_notes_are_only_linked_once_a_folder_is_configured(self):
        projects = self.vault / "Projects"
        projects.mkdir()
        (projects / "定价改版.md").write_text("x", encoding="utf-8")
        self.quick_note("定价改版 下周评审", offset_ms=1_000)

        self.materialize(people=vm.PersonDirectory({}))
        self.assertNotIn("[[定价改版]]", self.note_text())

        self.quick_note("定价改版 再评审一次", offset_ms=2_000)
        self.materialize(people=vm.PersonDirectory({}), topics_dir="Projects")
        self.assertIn("**速记** [[定价改版]] 下周评审", self.note_text())

    def test_rematerializing_does_not_double_link(self):
        person_id = "66666666-6666-4666-8666-666666666666"
        people = vm.PersonDirectory({person_id: "李四"})
        self.evidence("speaker-1", person_id, confirmed=True)
        self.quick_note("李四 负责跟进", offset_ms=1_000)

        self.materialize(people=people)
        self.materialize(people=people)

        self.assertEqual(self.note_text().count("[[李四]]"), 2,
                         "one in 参会人, one in the note body -- and no more")

    def test_markers_are_qualified_with_the_meeting_id(self):
        """Two meetings may legitimately share one document, so a region has
        to say which meeting owns it."""
        self.quick_note("Alpha")
        self.materialize()
        text = self.note_text()
        self.assertIn(f"meeting={self.meeting_id} -->", text)
        self.assertNotIn("<!-- aimeetings:begin section=meta -->", text)


class ThreeWayMergeTests(MaterializerTestCase):
    def test_user_edit_outside_runtime_regions_survives(self):
        self.quick_note("Alpha")
        self.materialize()
        text = self.note_text()
        self.note.write_text(
            "# My own title\n\nA paragraph I wrote by hand.\n\n" + text,
            encoding="utf-8",
        )

        self.quick_note("Beta")
        result = self.materialize()

        merged = self.note_text()
        self.assertEqual(result["status"], "written")
        self.assertIn("# My own title", merged)
        self.assertIn("A paragraph I wrote by hand.", merged)
        self.assertIn("Alpha", merged)
        self.assertIn("Beta", merged)
        self.assertEqual(result["conflicts"], [])

    def test_user_edit_inside_a_runtime_region_is_never_lost(self):
        self.quick_note("Alpha")
        self.materialize()
        edited = self.note_text().replace(
            "- `00:00:00` **速记** Alpha",
            "- `00:00:00` **速记** Alpha (I corrected this by hand)",
        )
        self.assertIn("I corrected this by hand", edited)
        self.note.write_text(edited, encoding="utf-8")

        self.quick_note("Beta")
        result = self.materialize()

        merged = self.note_text()
        self.assertEqual(result["conflicts"], ["context"])
        self.assertIn("I corrected this by hand", merged)
        self.assertIn("Beta", merged)
        self.assertIn("aimeetings:preserved", merged)
        self.assertIn("[!warning]", merged)

    def test_a_preserved_conflict_is_not_re_reported_forever(self):
        self.quick_note("Alpha")
        self.materialize()
        self.note.write_text(
            self.note_text().replace("Alpha", "Alpha (hand edit)"),
            encoding="utf-8",
        )
        self.quick_note("Beta")
        first = self.materialize()
        self.assertEqual(first["conflicts"], ["context"])

        self.quick_note("Gamma")
        second = self.materialize()
        self.assertEqual(second["conflicts"], [])
        merged = self.note_text()
        self.assertIn("Alpha (hand edit)", merged)
        self.assertIn("Gamma", merged)

    def test_user_edits_made_after_the_cutoff_all_survive(self):
        """End-to-end version of the property the merge exists for: the cutoff
        is fixed first, the user then rewrites the note freely, and only then
        is the cutoff published. Every hand-written line must still be there.
        """
        self.quick_note("Alpha")
        self.materialize()

        self.quick_note("Beta", offset_ms=60_000)
        self.quick_note("Gamma", offset_ms=120_000)
        cutoff = self.head_seq()

        # The user now edits the note, after the cutoff was decided: text
        # above, text below, text between the regions, and an edit *inside*
        # the runtime region.
        current = self.note_text()
        edited = "\n".join([
            "# 我自己的标题",
            "",
            "开场白，手写。",
            "",
            current.replace("Alpha", "Alpha —— 我改过这一行"),
            "",
            "## 我的结论",
            "",
            "- 手写待办一",
            "- 手写待办二",
        ])
        self.note.write_text(edited, encoding="utf-8")

        result = self.materialize(cutoff_seq=cutoff)

        merged = self.note_text()
        for line in ("# 我自己的标题", "开场白，手写。", "Alpha —— 我改过这一行",
                     "## 我的结论", "- 手写待办一", "- 手写待办二"):
            self.assertIn(line, merged, line)
        self.assertLess(merged.index("开场白，手写。"), merged.index("## 我的结论"))
        self.assertIn("Beta", merged)
        self.assertIn("Gamma", merged)
        self.assertEqual(result["conflicts"], ["context"])

        # And publishing again with nothing new changes nothing at all.
        stable = self.materialize(cutoff_seq=cutoff)
        self.assertEqual(stable["status"], "unchanged")
        self.assertEqual(self.note_text(), merged)

    def test_deleted_runtime_section_is_reinstated_without_losing_user_text(self):
        self.quick_note("Alpha")
        self.materialize()
        self.note.write_text("# Only my words\n", encoding="utf-8")

        self.quick_note("Beta")
        result = self.materialize()

        merged = self.note_text()
        self.assertIn("# Only my words", merged)
        self.assertIn("Beta", merged)
        self.assertIn("context", result["reinstated"])

    def test_malformed_runtime_markers_refuse_to_write(self):
        self.quick_note("Alpha")
        self.materialize()
        before = self.note_text()
        self.note.write_text(
            before + "\n" + self.marker("context") + "\nstray\n",
            encoding="utf-8",
        )
        self.quick_note("Beta")
        with self.assertRaises(vm.MaterializationNoteError):
            self.materialize()
        self.assertIn("stray", self.note_text())


class ReplaySafetyTests(MaterializerTestCase):
    def test_materializing_the_same_commit_twice_is_a_no_op(self):
        self.quick_note("Alpha")
        first = self.materialize()
        text_after_first = self.note_text()

        second = self.materialize()

        self.assertEqual(first["status"], "written")
        self.assertEqual(second["status"], "unchanged")
        self.assertEqual(self.note_text(), text_after_first)
        self.assertEqual(text_after_first.count("section=context"), 2)

    def test_merging_twice_with_no_new_events_is_stable(self):
        self.quick_note("Alpha")
        self.materialize()
        stable = self.note_text()
        for _ in range(3):
            self.materialize()
            self.assertEqual(self.note_text(), stable)

    def test_commit_n_plus_one_applies_cleanly(self):
        self.quick_note("Alpha")
        self.materialize()
        self.quick_note("Beta")
        result = self.materialize()
        self.assertEqual(result["status"], "written")
        merged = self.note_text()
        self.assertEqual(merged.count("Alpha"), 1)
        self.assertEqual(merged.count("Beta"), 1)

    def test_out_of_order_cutoff_is_rejected(self):
        self.quick_note("Alpha")
        self.quick_note("Beta")
        self.materialize()
        before = self.note_text()
        with self.assertRaises(vm.MaterializationOrderError):
            self.materialize(cutoff_seq=1)
        self.assertEqual(self.note_text(), before)

    def test_cutoff_beyond_head_is_a_validation_error(self):
        self.quick_note("Alpha")
        with self.assertRaises(vm.MaterializationValidationError):
            self.materialize(cutoff_seq=99)

    def test_record_survives_a_fresh_journal_instance(self):
        self.quick_note("Alpha")
        self.materialize()
        reopened = MeetingJournal(self.state, self.meeting_id)
        result = vm.materialize(
            reopened, cutoff_seq=self.head_seq(), target=self.target,
            note_path=self.note_rel,
        )
        self.assertEqual(result["status"], "unchanged")

    def test_corrupt_materialization_record_fails_loud(self):
        self.quick_note("Alpha")
        self.materialize()
        record_path = vm.record_path(self.journal)
        record_path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(vm.MaterializationStateError):
            self.materialize()

    def test_note_path_is_pinned_by_the_record(self):
        self.quick_note("Alpha")
        self.materialize()
        self.quick_note("Beta")
        result = vm.materialize(
            self.journal, cutoff_seq=self.head_seq(), target=self.target,
        )
        self.assertEqual(Path(result["note_path"]), self.note.resolve())


class WriteSafetyTests(MaterializerTestCase):
    def test_path_escaping_note_target_is_refused(self):
        self.quick_note("Alpha")
        with self.assertRaises(NoteTargetError):
            self.materialize(note_path="../../escape.md")
        self.assertFalse((self.root / "escape.md").exists())
        self.assertFalse((self.vault.parent / "escape.md").exists())

    def test_absolute_note_path_outside_the_target_is_refused(self):
        self.quick_note("Alpha")
        with self.assertRaises(NoteTargetError):
            self.materialize(note_path=str(self.root / "outside.md"))

    def test_crash_mid_write_leaves_the_previous_note_intact(self):
        self.quick_note("Alpha")
        self.materialize()
        before = self.note_text()
        self.quick_note("Beta")

        with mock.patch(
            "transcription_queue.meeting_journal.os.replace",
            side_effect=OSError("disk full"),
        ):
            with self.assertRaises(OSError):
                self.materialize()

        self.assertEqual(self.note_text(), before)
        partials = list(self.note.parent.glob(".*.partial"))
        self.assertEqual(partials, [])
        # The record must still describe the last note we actually wrote.
        record = vm.load_record(self.journal)
        self.assertEqual(record["cutoff_seq"], 1)

    def test_note_write_failure_does_not_advance_the_record(self):
        """The note write is the commit point for materialization: if it
        fails, the recorded merge base must still describe the note that is
        actually on disk, or the next merge would use a base the user never
        saw."""
        self.quick_note("Alpha")
        self.materialize()
        before = self.note_text()
        record_before = vm.load_record(self.journal)
        self.quick_note("Beta")

        def explode(_text, _destination):
            raise OSError("disk full")

        with self.assertRaises(OSError):
            self.materialize(writer=explode)

        self.assertEqual(self.note_text(), before)
        self.assertEqual(vm.load_record(self.journal), record_before)

        # A retry after the failure must succeed rather than deadlock on the
        # commit that was already written for this cutoff.
        retry = self.materialize()
        self.assertEqual(retry["status"], "written")
        self.assertIn("Beta", self.note_text())

    def test_a_backup_is_taken_before_a_destructive_write(self):
        self.quick_note("Alpha")
        self.materialize()
        self.quick_note("Beta")
        result = self.materialize()
        self.assertTrue(result["backup"])
        backup = Path(result["backup"])
        self.assertTrue(backup.is_file())
        self.assertIn("Alpha", backup.read_text(encoding="utf-8"))
        self.assertNotIn("Beta", backup.read_text(encoding="utf-8"))

    def test_existing_file_target_writes_the_document_the_user_picked(self):
        picked = self.vault / "Picked.md"
        picked.write_text("# Picked by hand\n", encoding="utf-8")
        target = parse_target({
            "id": "picked",
            "kind": "existing_file",
            "location": str(picked),
            "write_mode": "append",
        })
        self.quick_note("Alpha")
        result = vm.materialize(
            self.journal, cutoff_seq=self.head_seq(), target=target,
            note_path="ignored.md",
        )
        self.assertEqual(Path(result["note_path"]), picked.resolve())
        text = picked.read_text(encoding="utf-8")
        self.assertIn("# Picked by hand", text)
        self.assertIn("Alpha", text)


class MergePrimitiveTests(unittest.TestCase):
    """Unit-level properties of the merge itself, free of the filesystem."""

    MEETING = "11111111-1111-4111-8111-111111111111"
    OTHER = "22222222-2222-4222-8222-222222222222"

    def wrap(self, name, body, meeting_id=None):
        mid = self.MEETING if meeting_id is None else meeting_id
        return (f"<!-- aimeetings:begin section={name} meeting={mid} -->\n"
                f"{body}\n"
                f"<!-- aimeetings:end section={name} meeting={mid} -->")

    def merge(self, existing, **kwargs):
        kwargs.setdefault("meeting_id", self.MEETING)
        return vm.merge_note(existing, **kwargs)

    def test_user_text_survives_at_every_insertion_point(self):
        """Property: a line the user added *anywhere* in the note -- before,
        between, inside or after runtime regions -- is still there after the
        merge, and merging again does not lose it either.

        Losing hand-written notes is the one unrecoverable failure of this
        feature, so this is exercised exhaustively over every line boundary
        rather than at a couple of hand-picked spots.
        """
        old = "## C\n\n- one"
        new = "## C\n\n- one\n- two"
        note = "\n\n".join([
            "# 我的标题", self.wrap("meta", "- 会议：X"),
            self.wrap("context", old), "结尾段落",
        ]) + "\n"
        lines = note.split("\n")

        for index in range(len(lines) + 1):
            with self.subTest(index=index):
                mark = f"USER-MARK-{index}"
                variant = "\n".join(lines[:index] + [mark] + lines[index:])
                merged = self.merge(
                    variant,
                    base_sections={"meta": "- 会议：X", "context": old},
                    new_sections={"meta": "- 会议：X", "context": new},
                    cutoff_seq=2,
                )
                self.assertIn(mark, merged.text)
                self.assertIn("# 我的标题", merged.text)
                self.assertIn("结尾段落", merged.text)
                self.assertIn("- two", merged.text)

                again = self.merge(
                    merged.text,
                    base_sections={"meta": "- 会议：X", "context": new},
                    new_sections={"meta": "- 会议：X", "context": new},
                    cutoff_seq=2,
                )
                self.assertEqual(again.text, merged.text)
                self.assertIn(mark, again.text)

    def test_user_blocks_keep_their_relative_order_at_every_insertion_point(self):
        """Property: the order user tokens appear in on disk is the order they
        appear in after the merge, wherever the new one was inserted."""
        old = "## C\n\n- one"
        note = "\n\n".join(["FIRST", self.wrap("context", old), "LAST"]) + "\n"
        lines = note.split("\n")
        tokens = ("FIRST", "MIDDLE", "LAST")

        for index in range(len(lines) + 1):
            with self.subTest(index=index):
                variant = "\n".join(lines[:index] + ["MIDDLE"] + lines[index:])
                merged = self.merge(
                    variant, base_sections={"context": old},
                    new_sections={"context": old + "\n- two"}, cutoff_seq=2,
                )
                before = sorted(tokens, key=variant.index)
                after = sorted(tokens, key=merged.text.index)
                self.assertEqual(after, before)

    def test_user_block_order_is_preserved(self):
        existing = "\n\n".join([
            "top", self.wrap("context", "## C\n\n- one"), "bottom",
        ]) + "\n"
        merged = self.merge(
            existing,
            base_sections={"context": "## C\n\n- one"},
            new_sections={"context": "## C\n\n- one\n- two"},
            cutoff_seq=2,
        )
        self.assertLess(merged.text.index("top"), merged.text.index("## C"))
        self.assertLess(merged.text.index("## C"), merged.text.index("bottom"))
        self.assertIn("- two", merged.text)
        self.assertEqual(merged.conflicts, [])

    def test_merge_is_idempotent_on_its_own_output(self):
        existing = "hand written\n"
        first = self.merge(
            existing, base_sections={},
            new_sections={"context": "## C\n\n- one"}, cutoff_seq=1,
        )
        second = self.merge(
            first.text, base_sections={"context": "## C\n\n- one"},
            new_sections={"context": "## C\n\n- one"}, cutoff_seq=1,
        )
        self.assertEqual(second.text, first.text)
        self.assertEqual(second.conflicts, [])

    def test_unknown_base_with_divergent_disk_content_conflicts(self):
        existing = self.wrap("context", "## C\n\n- mine") + "\n"
        merged = self.merge(
            existing, base_sections={},
            new_sections={"context": "## C\n\n- theirs"}, cutoff_seq=1,
        )
        self.assertEqual(merged.conflicts, ["context"])
        self.assertIn("- mine", merged.text)
        self.assertIn("- theirs", merged.text)

    def test_duplicate_sections_are_rejected(self):
        existing = "\n\n".join([
            self.wrap("context", "a"), self.wrap("context", "b"),
        ]) + "\n"
        with self.assertRaises(vm.MaterializationNoteError):
            self.merge(existing, base_sections={}, new_sections={}, cutoff_seq=1)

    def test_unterminated_section_is_rejected(self):
        existing = (f"<!-- aimeetings:begin section=context "
                    f"meeting={self.MEETING} -->\nbody\n")
        with self.assertRaises(vm.MaterializationNoteError):
            self.merge(existing, base_sections={}, new_sections={}, cutoff_seq=1)

    def test_preserved_user_text_cannot_reopen_a_runtime_region(self):
        existing = self.wrap(
            "context",
            f"## C\n\n- mine\n<!-- aimeetings:begin section=captions "
            f"meeting={self.MEETING} -->",
        )
        # The above is malformed on purpose; a nested begin must be rejected
        # rather than silently swallowed.
        with self.assertRaises(vm.MaterializationNoteError):
            self.merge(existing + "\n", base_sections={}, new_sections={},
                       cutoff_seq=1)

    def test_another_meetings_region_is_opaque_user_content(self):
        """A shared document must not make two meetings fight over one region
        name: anything owned by another meeting is passed through untouched."""
        foreign = self.wrap("context", "## C\n\n- theirs", meeting_id=self.OTHER)
        existing = foreign + "\n"
        merged = self.merge(
            existing, base_sections={},
            new_sections={"context": "## C\n\n- ours"}, cutoff_seq=1,
        )
        self.assertEqual(merged.conflicts, [])
        self.assertIn(foreign, merged.text)
        self.assertIn("- ours", merged.text)
        self.assertEqual(merged.text.count("aimeetings:begin section=context"), 2)

        again = self.merge(
            merged.text, base_sections={"context": "## C\n\n- ours"},
            new_sections={"context": "## C\n\n- ours"}, cutoff_seq=1,
        )
        self.assertEqual(again.text, merged.text)
        self.assertEqual(again.conflicts, [])

    def test_unqualified_legacy_markers_are_plain_user_text(self):
        existing = ("<!-- aimeetings:begin section=context -->\nlegacy\n"
                    "<!-- aimeetings:end section=context -->\n")
        merged = self.merge(
            existing, base_sections={},
            new_sections={"context": "## C\n\n- ours"}, cutoff_seq=1,
        )
        self.assertIn("legacy", merged.text)
        self.assertIn("- ours", merged.text)
        self.assertEqual(merged.conflicts, [])

    def test_unicode_line_separators_in_user_text_survive(self):
        """``str.splitlines`` treats U+2028, U+2029, \x0b and friends as line
        breaks. Rewriting them would silently edit prose pasted from Word or a
        PDF, which is exactly the user-owned content this merge protects."""
        exotic = "Line one\u2028still one line\u2029next\x0bvtab\x1cfs end"
        existing = exotic + "\n\n" + self.wrap("context", "## C\n\n- one") + "\n"
        merged = self.merge(
            existing, base_sections={"context": "## C\n\n- one"},
            new_sections={"context": "## C\n\n- one\n- two"}, cutoff_seq=2,
        )
        self.assertIn(exotic, merged.text)
        self.assertIn("- two", merged.text)


class WriteAuditTests(unittest.TestCase):
    """Static guard: this module may only write through the verified writer.

    A single direct ``write_text`` added later -- especially on an error path,
    which is exactly where review attention is thinnest -- would lose a user's
    note during the failure the rest of the design exists to survive. This
    parses the module rather than trusting a reading of it.
    """

    ALLOWED = {"atomic_write_text", "write"}
    WRITEISH = {
        "write_text", "write_bytes", "writelines", "touch", "copy", "copy2",
        "copyfile", "copytree", "move", "rename", "unlink", "rmtree", "mkstemp",
        "NamedTemporaryFile",
    }

    def setUp(self):
        source = Path(vm.__file__).read_text(encoding="utf-8")
        self.tree = ast.parse(source)

    def callees(self):
        for node in ast.walk(self.tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Attribute):
                yield node, func.attr
            elif isinstance(func, ast.Name):
                yield node, func.id

    def test_the_only_writes_are_the_verified_writer(self):
        offenders = [
            (node.lineno, name)
            for node, name in self.callees()
            if name in self.WRITEISH
        ]
        self.assertEqual(offenders, [], f"unverified write call sites: {offenders}")

        writes = sorted(
            node.lineno for node, name in self.callees()
            if name in self.ALLOWED
        )
        self.assertEqual(len(writes), 2, f"expected exactly two writes, got {writes}")

    def test_no_error_path_writes_anything(self):
        """Rollback is deliberately absent: undoing a note write means writing
        the note a second time, which is a second chance to corrupt it."""
        statements = []
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ExceptHandler):
                statements.extend(node.body)
            if isinstance(node, ast.Try):
                statements.extend(node.finalbody)
        self.assertTrue(statements)
        for statement in statements:
            self.assertIsInstance(
                statement, ast.Raise,
                f"line {statement.lineno}: error paths may only re-raise",
            )

    def test_the_module_cannot_reach_the_filesystem_sideways(self):
        imported = set()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        for module in ("os", "shutil", "tempfile", "subprocess"):
            self.assertNotIn(module, imported)


class SharedDocumentTests(MaterializerTestCase):
    """Two meetings pointed at one ``existing_file`` note (a daily note)."""

    def setUp(self):
        super().setUp()
        self.shared = self.vault / "Daily.md"
        self.shared.write_text("# 2026-08-30\n\n手写的开场白\n", encoding="utf-8")
        self.file_target = parse_target({
            "id": "daily",
            "kind": "existing_file",
            "location": str(self.shared),
            "dialect": "obsidian",
        })
        self.other_id = str(uuid.uuid4())
        self.other = MeetingJournal(self.state, self.other_id)
        self.other.meeting_root.mkdir(parents=True, exist_ok=True)

    def note_for(self, journal, text, offset_ms=0):
        journal.append_command({
            "version": 1,
            "meeting_id": journal.meeting_id,
            "command_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "event_type": "meeting_context",
            "payload": {
                "version": 1,
                "meeting_id": journal.meeting_id,
                "context_id": str(uuid.uuid4()),
                "media_offset_ms": offset_ms,
                "kind": "quick_note",
                "payload": {"text": text},
                "created_at": "2026-08-30T10:00:00+00:00",
            },
        })

    def publish(self, journal):
        events = journal.validate().events
        return vm.materialize(
            journal, cutoff_seq=events[-1]["seq"] if events else 0,
            target=self.file_target,
        )

    def test_two_meetings_do_not_duplicate_each_other(self):
        self.note_for(self.journal, "Alpha 的记录")
        self.note_for(self.other, "Bravo 的记录")

        self.publish(self.journal)
        self.publish(self.other)
        settled = self.shared.read_text(encoding="utf-8")

        for _ in range(3):
            first = self.publish(self.journal)
            second = self.publish(self.other)
            self.assertEqual(first["conflicts"], [])
            self.assertEqual(second["conflicts"], [])
            self.assertEqual(self.shared.read_text(encoding="utf-8"), settled)

        self.assertEqual(settled.count("Alpha 的记录"), 1)
        self.assertEqual(settled.count("Bravo 的记录"), 1)
        self.assertIn("手写的开场白", settled)
        self.assertEqual(settled.count("aimeetings:preserved"), 0)

    def test_each_meeting_keeps_publishing_new_events(self):
        self.note_for(self.journal, "Alpha 一")
        self.note_for(self.other, "Bravo 一")
        self.publish(self.journal)
        self.publish(self.other)

        self.note_for(self.journal, "Alpha 二", offset_ms=60_000)
        self.publish(self.journal)
        text = self.shared.read_text(encoding="utf-8")
        self.assertIn("Alpha 二", text)
        self.assertEqual(text.count("Bravo 一"), 1)
        self.assertIn("手写的开场白", text)


class UndecodableInputTests(MaterializerTestCase):
    """Notes and records the runtime cannot decode are refused, never guessed."""

    def test_a_non_utf8_note_is_refused_without_writing(self):
        self.quick_note("Alpha")
        self.note.parent.mkdir(parents=True, exist_ok=True)
        raw = "标题\n正文\n".encode("gbk")
        self.note.write_bytes(raw)

        with self.assertRaises(vm.MaterializationNoteError):
            self.materialize()
        self.assertEqual(self.note.read_bytes(), raw)
        self.assertIsNone(vm.load_record(self.journal))

    def test_a_non_utf8_record_is_a_state_error(self):
        self.quick_note("Alpha")
        self.materialize()
        vm.record_path(self.journal).write_bytes(b"\xb1\xea\xcc\xe2")

        with self.assertRaises(vm.MaterializationStateError):
            self.materialize()


class RecordValidationTests(MaterializerTestCase):
    """A record that parses but lies.

    The guards these exercise were all inert: the suite covered a record file
    that is *garbage* -- unparseable JSON, invalid UTF-8, a directory where a
    file belongs -- and nothing covered a record that is well-formed JSON
    saying the wrong thing. That is the more dangerous input, because
    ``load_record`` returns the merge base, and the docstring above it says
    what a wrong merge base costs: the next write "would overwrite user edits
    it can no longer recognise". A record naming another meeting is exactly a
    wrong merge base that still looks valid.
    """

    def corrupt_record(self, mutate):
        self.quick_note("Alpha")
        self.materialize()
        path = vm.record_path(self.journal)
        record = json.loads(path.read_text(encoding="utf-8"))
        mutated = mutate(record)
        path.write_text(
            json.dumps(record if mutated is None else mutated),
            encoding="utf-8",
        )
        return path

    def assert_refused(self, mutate, expected=None):
        """The record is refused, and refusing it leaves the note untouched."""
        self.corrupt_record(mutate)
        before = self.note.read_bytes()
        with self.assertRaises(expected or vm.MaterializationStateError):
            self.materialize()
        self.assertEqual(self.note.read_bytes(), before)

    def test_a_record_naming_another_meeting_is_refused(self):
        self.assert_refused(lambda r: {**r, "meeting_id": str(uuid.uuid4())})

    def test_a_record_of_another_version_is_refused(self):
        self.assert_refused(lambda r: {**r, "version": 2})

    def test_a_boolean_version_does_not_pass_for_one(self):
        self.assert_refused(lambda r: {**r, "version": True})

    def test_a_record_that_is_not_an_object_is_refused(self):
        self.assert_refused(lambda r: [r])

    def test_a_record_missing_a_field_is_refused(self):
        self.assert_refused(lambda r: {k: v for k, v in r.items() if k != "head_hash"})

    def test_a_record_with_an_unknown_field_is_refused(self):
        self.assert_refused(lambda r: {**r, "smuggled": "value"})

    def test_a_negative_cutoff_seq_is_refused(self):
        self.assert_refused(lambda r: {**r, "cutoff_seq": -1})

    def test_a_boolean_cutoff_seq_does_not_pass_for_an_integer(self):
        self.assert_refused(lambda r: {**r, "cutoff_seq": True})

    def test_a_zero_commit_revision_is_refused(self):
        self.assert_refused(lambda r: {**r, "commit_revision": 0})

    def test_a_boolean_commit_revision_does_not_pass_for_an_integer(self):
        self.assert_refused(lambda r: {**r, "commit_revision": True})

    def test_a_non_string_head_hash_is_refused(self):
        self.assert_refused(lambda r: {**r, "head_hash": 1})

    def test_a_non_string_note_path_is_refused(self):
        self.assert_refused(lambda r: {**r, "note_path": None})

    def test_a_non_string_note_sha256_is_refused(self):
        self.assert_refused(lambda r: {**r, "note_sha256": []})

    def test_sections_that_are_not_a_mapping_are_refused(self):
        self.assert_refused(lambda r: {**r, "sections": ["body"]})

    def test_sections_with_non_text_values_are_refused(self):
        self.assert_refused(lambda r: {**r, "sections": {"body": 1}})

    def test_a_record_that_is_a_directory_is_refused(self):
        self.quick_note("Alpha")
        self.materialize()
        path = vm.record_path(self.journal)
        path.unlink()
        path.mkdir()

        with self.assertRaises(vm.MaterializationStateError):
            self.materialize()

    def test_a_record_pointing_at_history_the_journal_lacks_is_a_fork(self):
        """The record's head_hash is what proves the journal still contains the
        history that was materialized. A record that names a hash the journal
        cannot reproduce describes a diverged history, and continuing would
        merge against a base that never existed here."""
        self.assert_refused(
            lambda r: {**r, "head_hash": "0" * 64},
            expected=vm.MaterializationForkError,
        )

    def test_an_untouched_record_still_round_trips(self):
        """The control: this harness rewrites the record, so a green result
        above has to mean the mutation was refused rather than the rewrite
        being rejected on its own."""
        path = self.corrupt_record(lambda r: None)
        reloaded = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(vm.load_record(self.journal), reloaded)
        self.assertEqual(self.materialize()["status"], "unchanged")


class MaterializeArgumentTests(MaterializerTestCase):
    """Arguments are refused before the lock is taken, not after.

    Both of these guards are shadowed, and asserting the exception type alone
    passes with either one removed -- which is how these tests were first
    written, and why the sweep still called both lines inert afterwards.

    An empty note path is also not a ``.md`` document, so the next check
    refuses it with a different message; pinning the message separates them.

    ``cutoff_seq`` is worse: the journal validates the same field with the
    *same wording* (``meeting_journal.py:210``), and the materializer
    translates ``JournalValidationError`` into ``MaterializationValidationError``,
    so severing the early check reproduces the exact type and the exact
    message. Nothing about the exception can tell the difference. What differs
    is *when* it fires -- before ``recover()`` and before the lock, rather than
    after both -- so that is the observable property, and it is the one the
    guard exists for.
    """

    def assert_refused_before_recovery(self, cutoff_seq):
        with mock.patch.object(
            MeetingJournal, "recover",
            side_effect=AssertionError("recovery ran on a rejected argument"),
        ):
            with self.assertRaisesRegex(
                vm.MaterializationValidationError,
                "cutoff_seq must be a non-negative integer",
            ):
                vm.materialize(
                    self.journal, cutoff_seq=cutoff_seq, target=self.target,
                    note_path=self.note_rel,
                )

    def test_a_negative_cutoff_seq_is_refused_before_recovery(self):
        self.quick_note("Alpha")
        self.assert_refused_before_recovery(-1)

    def test_a_boolean_cutoff_seq_does_not_pass_for_an_integer(self):
        self.quick_note("Alpha")
        self.assert_refused_before_recovery(True)

    def test_an_empty_note_path_is_refused(self):
        self.quick_note("Alpha")
        with self.assertRaisesRegex(
            NoteTargetError, "note path must not be empty",
        ):
            vm.materialize(
                self.journal, cutoff_seq=self.head_seq(), target=self.target,
                note_path="   ",
            )
        self.assertFalse(self.note.exists())


class NoteMarkerTests(unittest.TestCase):
    """A hand-edited note whose markers no longer pair up.

    `parse_note` had no direct tests, so three of its guards were inert: the
    surrounding suite reached this function only through round trips of notes
    the renderer had just produced, and the renderer cannot emit an unpaired
    marker. The malformed cases only arise from a human editing the file in
    Obsidian -- deleting a line, pasting a section twice, renaming a heading --
    which is exactly the traffic this parser exists to survive.

    Refusing matters more than it looks. The blocks this returns are the merge
    base: a mis-parsed note yields a base that disagrees with the file on disk,
    and the next write reconciles against it and silently drops whichever user
    prose fell on the wrong side of a marker.
    """

    MEETING = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"
    OTHER = "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d"

    def begin(self, name, meeting=None):
        return (
            f"<!-- {vm.MARKER_NAMESPACE}:begin section={name} "
            f"meeting={meeting or self.MEETING} -->"
        )

    def end(self, name, meeting=None):
        return (
            f"<!-- {vm.MARKER_NAMESPACE}:end section={name} "
            f"meeting={meeting or self.MEETING} -->"
        )

    def parse(self, *lines):
        return vm.parse_note("\n".join(lines) + "\n", meeting_id=self.MEETING)

    def test_a_well_formed_note_parses_so_the_refusals_below_mean_something(self):
        blocks = self.parse(
            "My own notes.",
            self.begin("context"),
            "runtime text",
            self.end("context"),
            "More of my notes.",
        )
        self.assertEqual(
            [("user", ""), ("section", "context"), ("user", "")],
            [(b.kind, b.name) for b in blocks],
        )
        self.assertEqual("runtime text", blocks[1].text)

    def test_a_begin_inside_an_open_section_is_refused(self):
        with self.assertRaisesRegex(
            vm.MaterializationNoteError, "nested runtime section marker",
        ):
            self.parse(
                self.begin("context"),
                "runtime text",
                self.begin("actions"),
                self.end("actions"),
                self.end("context"),
            )

    def test_an_end_without_a_begin_is_refused(self):
        with self.assertRaisesRegex(
            vm.MaterializationNoteError, "end without a begin",
        ):
            self.parse("My own notes.", self.end("context"))

    def test_a_section_closed_by_a_different_name_is_refused(self):
        """The pair is well-formed in isolation; only the names disagree.

        This is the case a `begin`/`end` count would pass: one of each, nested
        correctly, and still describing a region with no agreed boundary.
        """
        with self.assertRaisesRegex(
            vm.MaterializationNoteError, "closed by",
        ):
            self.parse(
                self.begin("context"),
                "runtime text",
                self.end("actions"),
            )

    def test_a_marker_naming_another_meeting_is_user_text_not_a_marker(self):
        """The boundary the three refusals sit on.

        A note may hold sections for several meetings. Markers for a different
        meeting must pass through verbatim -- so an `end` belonging to another
        meeting must *not* trip the unpaired-end guard, or sharing a document
        would be impossible.
        """
        blocks = self.parse(
            "My own notes.",
            self.end("context", meeting=self.OTHER),
            self.begin("context"),
            "runtime text",
            self.end("context"),
        )
        self.assertEqual(
            [("user", ""), ("section", "context")],
            [(b.kind, b.name) for b in blocks],
        )
        self.assertIn(self.end("context", meeting=self.OTHER), blocks[0].text)


class TranslatedErrorTests(MaterializerTestCase):
    """The two re-raises that only change an exception's *type*.

    The inertness sweep called `vault_materializer.py:893` and `:943` live, but
    the shape-preserving probe disagreed: severing them to a bare ``raise``
    turned nothing red. So no test distinguished "the journal's error came out"
    from "the materializer's error came out", and both re-raises were carrying
    an unchecked claim.

    What they buy is not a crash. ``control_api`` catches
    ``MaterializationError`` and, on the *next* handler, ``JournalError`` -- so
    an untranslated error is still handled. Measured, the difference is the
    machine-readable code a client branches on::

        translated    400 {"error": "invalid_cutoff_seq", "detail": "..."}
        untranslated  400 {"error": "invalid_command",    "detail": "..."}

    Same status, same human-readable detail, different code. That is a quiet
    enough difference that nothing would have surfaced it, which is exactly why
    it is pinned here rather than described.
    """

    def test_a_journal_failure_during_staging_comes_out_translated(self):
        self.quick_note("Alpha")
        boom = JournalValidationError("staging refused the cutoff")
        with mock.patch.object(MeetingJournal, "stage_cutoff", side_effect=boom):
            with self.assertRaises(vm.MaterializationValidationError) as caught:
                vm.materialize(
                    self.journal, cutoff_seq=1, target=self.target,
                    note_path=self.note_rel,
                )
        self.assertIn("staging refused the cutoff", str(caught.exception))
        self.assertIs(
            boom, caught.exception.__cause__,
            "the original was not chained, so the journal's context is lost",
        )

    def test_a_held_lock_comes_out_translated(self):
        self.quick_note("Alpha")
        boom = RuntimeError("meeting note is being materialized by another process")
        with mock.patch.object(SingleInstanceLock, "__enter__", side_effect=boom):
            with self.assertRaises(vm.MaterializationLockedError) as caught:
                vm.materialize(
                    self.journal, cutoff_seq=1, target=self.target,
                    note_path=self.note_rel,
                )
        self.assertIs(boom, caught.exception.__cause__)

    def test_the_untranslated_types_are_outside_the_family(self):
        """Why translating matters at all, stated as a type fact.

        ``MaterializationLockedError`` is itself a ``RuntimeError``, so this is
        not symmetric and asserting it in one direction only would look fine
        while proving nothing.
        """
        self.assertFalse(issubclass(JournalValidationError, vm.MaterializationError))
        self.assertTrue(issubclass(vm.MaterializationLockedError, RuntimeError))
        self.assertNotIsInstance(RuntimeError("x"), vm.MaterializationError)

    def test_the_translation_decides_the_api_error_code(self):
        """The consequence, executed rather than described.

        Skipped rather than silently passed if the handler moves: a test whose
        subject has been renamed away should say so, not report success.
        """
        try:
            from transcription_queue import control_api
        except Exception as exc:  # pragma: no cover - import-time environment
            self.skipTest(f"control_api unavailable: {exc}")
        for name in ("_materialization_error_response", "_journal_error_response"):
            if not hasattr(control_api, name):
                self.skipTest(f"control_api.{name} no longer exists")
        message = "cutoff_seq must be a non-negative integer"
        translated = control_api._materialization_error_response(
            vm.MaterializationValidationError(message)
        )
        untranslated = control_api._journal_error_response(
            JournalValidationError(message)
        )
        self.assertEqual(translated[0], untranslated[0], "status is not the difference")
        self.assertEqual(
            translated[1]["detail"], untranslated[1]["detail"],
            "the human-readable detail is not the difference either",
        )
        self.assertNotEqual(
            translated[1]["error"], untranslated[1]["error"],
            "the two paths now return the same error code, so translating "
            "buys nothing and vault_materializer.py:893 can go",
        )


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
