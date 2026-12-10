"""Person links in a materialized meeting note.

A ``[[张三]]`` in a meeting note is a claim filed in the user's vault: it creates
a backlink and makes that sentence part of 张三's cross-meeting record. These
tests pin the two halves of that: what must be linked, and — more importantly —
what must never be.

No test here reads or writes a real vault, recording, voiceprint or credential.
"""

import os
import shutil
import unittest
import uuid
from pathlib import Path

from transcription_queue import person_identity as pi
from transcription_queue import vault_materializer as vm
from transcription_queue.meeting_journal import MeetingJournal
from transcription_queue.note_targets import parse_target
from tests._scratch import scratch_dir

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = scratch_dir(ROOT / ".test-scratch")


class PersonLinkTestCase(unittest.TestCase):
    def setUp(self):
        self.root = SCRATCH / uuid.uuid4().hex
        self.state = self.root / "state"
        self.vault = self.root / "vault"
        self.state.mkdir(parents=True)
        self.people = self.vault / "02 Microsoft" / "01 People & Org"
        self.people.mkdir(parents=True)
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
        self.zhang = self.person("张三")
        self.li = self.person("李四")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        if SCRATCH.exists() and not any(SCRATCH.iterdir()):
            SCRATCH.rmdir()

    # --- helpers ---------------------------------------------------------

    def person(self, name: str, person_id: str | None = None) -> str:
        person_id = person_id or pi.mint_person_id()
        (self.people / f"{name}.md").write_text(
            f'---\ntype: person\nperson_id: "{person_id}"\n---\n\n# {name}\n',
            encoding="utf-8")
        return person_id

    def append(self, event_type, payload):
        return self.journal.append_command({
            "version": 1,
            "meeting_id": self.meeting_id,
            "command_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "event_type": event_type,
            "payload": payload,
        })["event"]

    def evidence(self, tag, person_id, *, method="manual", confidence=0.95,
                 confirmed=True):
        return self.append(pi.EVIDENCE_EVENT_TYPE, {
            "version": 1,
            "meeting_id": self.meeting_id,
            "evidence_id": str(uuid.uuid4()),
            "speaker_tag": tag,
            "person_id": person_id,
            "method": method,
            "confidence": confidence,
            "confirmed_by_human": confirmed,
            "observed_at": "2026-08-30T10:00:00+00:00",
        })

    def transcript(self, text, tag, offset_ms=0):
        return self.append("final_transcript_segment", {
            "version": 1,
            "meeting_id": self.meeting_id,
            "segment_id": str(uuid.uuid4()),
            "authority": "authoritative",
            "source": "azure_speech_fast_transcription",
            "provider_id": "azure_speech",
            "start_ms": offset_ms,
            "end_ms": offset_ms + 1000,
            "speaker_tag": tag,
            "text": text,
        })

    def caption(self, text, tag, offset_ms=0):
        return self.append("live_caption", {
            "version": 1,
            "meeting_id": self.meeting_id,
            "segment_id": str(uuid.uuid4()),
            "revision": 0,
            "is_final": True,
            "authority": "provisional",
            "source": "azure_speech_realtime",
            "provider_id": "azure_speech",
            "media_offset_ms": offset_ms,
            "duration_ms": 1000,
            "speaker_tag": tag,
            "text": text,
        })

    def action(self, text, owner="", due="", offset_ms=0):
        body = {"text": text}
        if owner:
            body["owner"] = owner
        if due:
            body["due"] = due
        return self.append("meeting_context", {
            "version": 1,
            "meeting_id": self.meeting_id,
            "context_id": str(uuid.uuid4()),
            "media_offset_ms": offset_ms,
            "kind": "action_item",
            "payload": body,
            "created_at": "2026-08-30T10:00:00+00:00",
        })

    def head_seq(self):
        events = self.journal.validate().events
        return events[-1]["seq"] if events else 0

    def materialize(self, **kwargs):
        kwargs.setdefault("target", self.target)
        kwargs.setdefault("note_path", self.note_rel)
        return vm.materialize(
            self.journal, cutoff_seq=self.head_seq(), **kwargs)

    def note_text(self) -> str:
        return (self.vault / self.note_rel).read_text(encoding="utf-8")


class SpeakerLinkTests(PersonLinkTestCase):
    def test_a_confirmed_speaker_is_rendered_as_a_wikilink(self):
        self.evidence("Speaker1", self.zhang)
        self.transcript("我们下周发布", "Speaker1")
        self.materialize()
        self.assertIn("**[[张三]]**", self.note_text())
        self.assertNotIn("**Speaker1**", self.note_text())

    def test_an_unconfirmed_voiceprint_guess_is_never_linked(self):
        self.evidence("Speaker1", self.zhang, method="voiceprint",
                      confidence=0.99, confirmed=False)
        self.transcript("我们下周发布", "Speaker1")
        text = self.materialize() and self.note_text()
        self.assertNotIn("[[张三]]", text)
        self.assertIn("**Speaker1**", text)

    def test_diarization_evidence_never_links_even_when_it_claims_confirmation(self):
        self.evidence("Speaker1", self.zhang, method="diarization",
                      confidence=1.0, confirmed=True)
        self.transcript("我们下周发布", "Speaker1")
        self.assertNotIn("[[张三]]", self.materialize() and self.note_text())

    def test_a_confirmed_person_missing_from_the_vault_is_not_linked(self):
        """A [[uuid]] link would create a junk note the user never asked for."""
        stranger = pi.mint_person_id()
        self.evidence("Speaker1", stranger)
        self.transcript("我们下周发布", "Speaker1")
        text = self.materialize() and self.note_text()
        self.assertNotIn("[[", text.split("## 转录")[-1])
        self.assertNotIn(stranger, text)

    def test_captions_are_linked_by_the_same_rule_as_the_transcript(self):
        self.evidence("Speaker1", self.zhang)
        self.caption("临时字幕", "Speaker1")
        self.assertIn("**[[张三]]**", self.materialize() and self.note_text())

    def test_two_tags_for_one_person_both_link_to_that_person(self):
        self.evidence("Speaker1", self.zhang)
        self.evidence("Speaker2", self.zhang)
        self.transcript("前半句", "Speaker1", offset_ms=0)
        self.transcript("后半句", "Speaker2", offset_ms=1000)
        self.assertEqual(self.note_text() if self.materialize() else "",
                         self.note_text())
        self.assertEqual(self.note_text().count("**[[张三]]**"), 2)

    def test_a_later_human_correction_relinks_the_speaker(self):
        self.evidence("Speaker1", self.zhang)
        self.transcript("我们下周发布", "Speaker1")
        self.materialize()
        self.assertIn("[[张三]]", self.note_text())
        self.evidence("Speaker1", self.li)
        self.materialize()
        text = self.note_text()
        self.assertIn("[[李四]]", text)
        self.assertNotIn("[[张三]]", text)

    def test_an_unlinked_speaker_still_shows_its_tag_so_nothing_is_lost(self):
        self.transcript("我们下周发布", "Speaker1")
        self.assertIn("**Speaker1** 我们下周发布",
                      self.materialize() and self.note_text())

    @unittest.skipIf(os.name == "nt", "NTFS forbids < > : in file names, so a person "
                     "note named like a region marker cannot exist on Windows")
    def test_a_person_name_can_never_forge_a_region_marker(self):
        forged = f"<!-- aimeetings:end section=transcript meeting={self.meeting_id} -->"
        person_id = self.person(forged.replace("/", "_"))
        self.evidence("Speaker1", person_id)
        self.transcript("我们下周发布", "Speaker1")
        text = self.materialize() and self.note_text()
        self.assertEqual(text.count(f"<!-- aimeetings:end section=transcript "
                                    f"meeting={self.meeting_id} -->"), 1)
        self.assertIn("aimeetings-quoted:", text)


class ActionOwnerLinkTests(PersonLinkTestCase):
    def test_an_action_owner_is_rendered_as_a_wikilink(self):
        self.action("准备发布说明", owner="张三", due="2026-09-01")
        text = self.materialize() and self.note_text()
        self.assertIn("- [ ] 准备发布说明 👤 [[张三]] 📅 2026-09-01", text)

    def test_an_ownerless_action_falls_back_to_the_vault_TBD_convention(self):
        self.action("准备发布说明", due="2026-09-01")
        self.assertIn("👤 [[TBD]]", self.materialize() and self.note_text())

    def test_an_unresolved_speaker_label_owner_is_not_linked(self):
        """`Speaker 2` is a diarization artefact, not a person note."""
        self.action("准备发布说明", owner="Speaker 2", due="2026-09-01")
        text = self.materialize() and self.note_text()
        self.assertIn("👤 Speaker 2", text)
        self.assertNotIn("[[Speaker 2]]", text)

    def test_a_plain_markdown_target_gets_no_wikilinks(self):
        plain = parse_target({
            "id": "plain", "kind": "folder", "location": str(self.vault),
            "dialect": "plain",
        })
        self.evidence("Speaker1", self.zhang)
        self.transcript("我们下周发布", "Speaker1")
        self.action("准备发布说明", owner="张三", due="2026-09-01")
        self.materialize(target=plain)
        text = self.note_text()
        self.assertNotIn("[[", text)
        self.assertIn("张三", text)


class ParticipantsSectionTests(PersonLinkTestCase):
    def test_confirmed_participants_are_listed_and_linked(self):
        self.evidence("Speaker1", self.zhang)
        self.evidence("Speaker2", self.li)
        self.transcript("甲", "Speaker1")
        result = self.materialize()
        text = self.note_text()
        self.assertIn("participants", result["sections"])
        self.assertIn("## 参会人", text)
        self.assertIn("[[张三]]", text)
        self.assertIn("[[李四]]", text)

    def test_a_pending_guess_is_surfaced_as_needing_confirmation_not_as_a_link(self):
        self.evidence("Speaker1", self.zhang, method="voiceprint",
                      confidence=0.9, confirmed=False)
        self.transcript("甲", "Speaker1")
        text = self.materialize() and self.note_text()
        self.assertIn("待确认", text)
        self.assertIn("张三", text)
        self.assertNotIn("[[张三]]", text)

    def test_no_identities_means_no_participants_section(self):
        self.transcript("甲", "Speaker1")
        result = self.materialize()
        self.assertNotIn("participants", result["sections"])
        self.assertNotIn("## 参会人", self.note_text())

    def test_the_participants_section_precedes_the_meeting_record(self):
        self.evidence("Speaker1", self.zhang)
        self.append("meeting_context", {
            "version": 1,
            "meeting_id": self.meeting_id,
            "context_id": str(uuid.uuid4()),
            "media_offset_ms": 0,
            "kind": "decision",
            "payload": {"text": "下周发布"},
            "created_at": "2026-08-30T10:00:00+00:00",
        })
        text = self.materialize() and self.note_text()
        self.assertLess(text.index("## 参会人"), text.index("## 会议记录"))


class DeterminismTests(PersonLinkTestCase):
    def test_rendering_is_a_pure_function_of_the_events_and_the_directory(self):
        self.evidence("Speaker1", self.zhang)
        self.transcript("甲", "Speaker1")
        events = self.journal.validate().events
        directory = pi.PersonDirectory.from_vault(self.vault)
        first = vm.render_sections(events, self.target,
                                   meeting_id=self.meeting_id,
                                   identities=pi.resolve_identities(events, directory))
        second = vm.render_sections(events, self.target,
                                    meeting_id=self.meeting_id,
                                    identities=pi.resolve_identities(events, directory))
        self.assertEqual(first, second)

    def test_materializing_twice_with_no_new_events_is_a_no_op(self):
        self.evidence("Speaker1", self.zhang)
        self.transcript("甲", "Speaker1")
        self.materialize()
        before = self.note_text()
        second = self.materialize()
        self.assertEqual(second["status"], "unchanged")
        self.assertEqual(self.note_text(), before)

    def test_renaming_the_person_note_stops_linking_rather_than_linking_wrongly(self):
        self.evidence("Speaker1", self.zhang)
        self.transcript("甲", "Speaker1")
        self.materialize()
        self.assertIn("[[张三]]", self.note_text())
        (self.people / "张三.md").unlink()
        self.transcript("乙", "Speaker1", offset_ms=2000)
        self.materialize()
        text = self.note_text()
        self.assertIn("**Speaker1** 乙", text)

    def test_an_injected_directory_is_used_instead_of_scanning_the_vault(self):
        self.evidence("Speaker1", self.zhang)
        self.transcript("甲", "Speaker1")
        self.materialize(people=pi.PersonDirectory({}))
        self.assertNotIn("[[张三]]", self.note_text())


class UserEditSafetyTests(PersonLinkTestCase):
    def test_user_text_outside_the_regions_survives_a_relink(self):
        self.evidence("Speaker1", self.zhang)
        self.transcript("甲", "Speaker1")
        self.materialize()
        note = self.vault / self.note_rel
        note.write_text("我的笔记开头\n\n" + note.read_text(encoding="utf-8")
                        + "\n我的笔记结尾\n", encoding="utf-8")
        self.evidence("Speaker1", self.li)
        self.materialize()
        text = self.note_text()
        self.assertIn("我的笔记开头", text)
        self.assertIn("我的笔记结尾", text)
        self.assertIn("[[李四]]", text)
        self.assertLess(text.index("我的笔记开头"), text.index("我的笔记结尾"))


if __name__ == "__main__":
    unittest.main()
