"""The user's story, end to end, at the runtime layer.

"I start a meeting, I type my own observations while it runs, the recording is
transcribed, I confirm who was speaking, and all of it lands in the right
section of my Obsidian note with `[[wikilinks]]` I can navigate — without the
runtime ever touching a word I wrote myself."

This module is the acceptance test for that sentence. It drives the real
journal, the real merge and the real renderer; only the vault is a scratch
directory. Nothing here reads or writes a real vault, recording, voiceprint or
credential.
"""

import shutil
import unittest
import uuid
from pathlib import Path

from transcription_queue import core
from transcription_queue import person_identity as pi
from transcription_queue import vault_materializer as vm
from transcription_queue.meeting_journal import MeetingJournal
from transcription_queue.note_targets import parse_target
from tests._scratch import scratch_dir

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = scratch_dir(ROOT / ".test-scratch")


class MeetingToVaultTests(unittest.TestCase):
    def setUp(self):
        self.root = SCRATCH / uuid.uuid4().hex
        self.state = self.root / "state"
        self.vault = self.root / "vault"
        self.state.mkdir(parents=True)
        self.people_dir = self.vault / "02 Microsoft" / "01 People & Org"
        self.people_dir.mkdir(parents=True)
        self.meeting_id = str(uuid.uuid4())
        self.journal = MeetingJournal(self.state, self.meeting_id)
        self.journal.meeting_root.mkdir(parents=True, exist_ok=True)
        self.target = parse_target({
            "id": "default", "kind": "folder",
            "location": str(self.vault), "dialect": "obsidian",
        })
        self.note_rel = "Meetings/2026-08-30 产品同步.md"

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        if SCRATCH.exists() and not any(SCRATCH.iterdir()):
            SCRATCH.rmdir()

    # --- the meeting -----------------------------------------------------

    def person(self, name: str) -> str:
        """A person profile as the vault already holds it, plus a person_id."""
        person_id = pi.mint_person_id()
        (self.people_dir / f"{name}.md").write_text(
            "---\n"
            "type: person\n"
            f'person_id: "{person_id}"\n'
            'aliases: ["老' + name[-1] + '"]\n'
            "role: PM\n"
            "---\n"
            f"\n# {name}\n\n手写的人物背景，运行时不得改动。\n",
            encoding="utf-8")
        return person_id

    def emit(self, event_type, payload):
        return self.journal.append_command({
            "version": 1,
            "meeting_id": self.meeting_id,
            "command_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "event_type": event_type,
            "payload": payload,
        })["event"]

    def quick_note(self, text, offset_ms, kind="quick_note", **body):
        return self.emit("meeting_context", {
            "version": 1,
            "meeting_id": self.meeting_id,
            "context_id": str(uuid.uuid4()),
            "media_offset_ms": offset_ms,
            "kind": kind,
            "payload": {"text": text, **body},
            "created_at": "2026-08-30T02:00:00+00:00",
        })

    def caption(self, text, tag, offset_ms):
        return self.emit("live_caption", {
            "version": 1,
            "meeting_id": self.meeting_id,
            "segment_id": str(uuid.uuid4()),
            "revision": 0,
            "is_final": True,
            "authority": "provisional",
            "source": "azure_speech_realtime",
            "provider_id": "azure_speech",
            "media_offset_ms": offset_ms,
            "duration_ms": 2000,
            "speaker_tag": tag,
            "text": text,
        })

    def segment(self, text, tag, offset_ms):
        return self.emit("final_transcript_segment", {
            "version": 1,
            "meeting_id": self.meeting_id,
            "segment_id": str(uuid.uuid4()),
            "authority": "authoritative",
            "source": "azure_speech_fast_transcription",
            "provider_id": "azure_speech",
            "start_ms": offset_ms,
            "end_ms": offset_ms + 2000,
            "speaker_tag": tag,
            "text": text,
        })

    def confirm(self, tag, person_id, *, method="manual", confidence=0.98,
                confirmed=True):
        return self.emit(pi.EVIDENCE_EVENT_TYPE, {
            "version": 1,
            "meeting_id": self.meeting_id,
            "evidence_id": str(uuid.uuid4()),
            "speaker_tag": tag,
            "person_id": person_id,
            "method": method,
            "confidence": confidence,
            "confirmed_by_human": confirmed,
            "observed_at": "2026-08-30T02:30:00+00:00",
        })

    def publish(self):
        events = self.journal.validate().events
        return vm.materialize(
            self.journal,
            cutoff_seq=events[-1]["seq"] if events else 0,
            target=self.target,
            note_path=self.note_rel,
        )

    @property
    def note(self) -> Path:
        return self.vault / self.note_rel

    def note_text(self) -> str:
        return self.note.read_text(encoding="utf-8")

    # --- the story -------------------------------------------------------

    def test_a_whole_meeting_lands_in_one_navigable_note(self):
        zhang = self.person("张三")
        li = self.person("李四")

        # The meeting runs: live captions, and the user typing as it happens.
        self.caption("我们先看上周的数据", "Speaker1", 5_000)
        self.quick_note("数据口径和上周不一致", 12_000, kind="question")
        self.caption("下周一定版", "Speaker2", 30_000)
        self.quick_note("下周一定版发布", 32_000, kind="decision")
        self.quick_note("准备发布说明", 40_000, kind="action_item",
                        owner="张三", due="2026-09-01")

        # A first publish mid-meeting: captions only, nobody identified yet.
        self.assertEqual(self.publish()["status"], "written")
        mid = self.note_text()
        self.assertIn("## 实时字幕（临时）", mid)
        self.assertIn("**Speaker1** 我们先看上周的数据", mid)
        self.assertNotIn("## 参会人", mid)

        # The user writes their own framing into the note, around the regions.
        self.note.write_text(
            "# 产品同步\n\n> 我自己的会前提纲，运行时不得改动。\n\n"
            + mid
            + "\n## 我的会后总结\n\n手写结论。\n",
            encoding="utf-8")

        # After the meeting: the authoritative transcript arrives, and the user
        # confirms who was speaking.
        self.segment("我们先看上周的数据", "Speaker1", 5_000)
        self.segment("下周一定版", "Speaker2", 30_000)
        self.confirm("Speaker1", zhang)
        self.confirm("Speaker2", li, method="voiceprint", confidence=0.91)

        result = self.publish()
        self.assertEqual(result["status"], "written")
        text = self.note_text()

        # Every section is present, in the canonical order.
        for heading in ("## 参会人", "## 会议记录", "## 待办事项",
                        "## 实时字幕（临时）", "## 转录（正式）"):
            self.assertIn(heading, text)
        order = [text.index(h) for h in ("## 参会人", "## 会议记录", "## 待办事项",
                                         "## 实时字幕（临时）", "## 转录（正式）")]
        self.assertEqual(order, sorted(order))

        # The user's own quick notes are on the timeline with their labels.
        self.assertIn("**疑问** 数据口径和上周不一致", text)
        self.assertIn("**决定** 下周一定版发布", text)

        # The action item is a real Obsidian task pointing at a person note.
        self.assertIn("- [ ] 准备发布说明 👤 [[张三]] 📅 2026-09-01", text)

        # Both speakers are linked, in both the captions and the transcript.
        self.assertIn("**[[张三]]** 我们先看上周的数据", text)
        self.assertIn("**[[李四]]** 下周一定版", text)
        self.assertEqual(text.count("**[[张三]]**"), 2)

        # And the user's handwriting is untouched, in its original order.
        for line in ("# 产品同步", "> 我自己的会前提纲，运行时不得改动。",
                     "## 我的会后总结", "手写结论。"):
            self.assertIn(line, text)
        self.assertLess(text.index("我自己的会前提纲"), text.index("## 参会人"))
        self.assertLess(text.index("## 转录（正式）"), text.index("## 我的会后总结"))
        self.assertEqual(result["conflicts"], [])

        # Publishing again changes nothing.
        self.assertEqual(self.publish()["status"], "unchanged")
        self.assertEqual(self.note_text(), text)

    def test_the_person_profile_is_reachable_from_the_meeting_note(self):
        """The wikilink must address the person note's real filename."""
        zhang = self.person("张三")
        self.segment("我们先看上周的数据", "Speaker1", 0)
        self.confirm("Speaker1", zhang)
        self.publish()
        self.assertIn("[[张三]]", self.note_text())
        self.assertTrue((self.people_dir / "张三.md").exists())

    def test_an_unconfirmed_meeting_never_puts_a_guess_in_the_vault(self):
        zhang = self.person("张三")
        self.segment("我们先看上周的数据", "Speaker1", 0)
        self.confirm("Speaker1", zhang, method="voiceprint", confidence=0.99,
                     confirmed=False)
        self.publish()
        text = self.note_text()
        self.assertNotIn("[[张三]]", text)
        self.assertIn("待确认", text)
        self.assertIn("**Speaker1** 我们先看上周的数据", text)

    def test_a_correction_after_publication_rewrites_only_the_regions(self):
        zhang = self.person("张三")
        li = self.person("李四")
        self.segment("我们先看上周的数据", "Speaker1", 0)
        self.confirm("Speaker1", zhang)
        self.publish()
        self.note.write_text(self.note_text() + "\n我在会后补的想法。\n",
                             encoding="utf-8")

        self.confirm("Speaker1", li)
        self.publish()
        text = self.note_text()
        self.assertIn("**[[李四]]**", text)
        self.assertNotIn("张三", text)
        self.assertIn("我在会后补的想法。", text)


    def test_the_notes_and_the_transcript_share_one_note(self):
        """The whole point: 观点 and 录音转录 in the same document.

        The journal materializes at recording stop, *before* the pipeline has
        published the transcript. The scaffold then has to add the transcript
        link to a note that already exists, without disturbing the runtime's
        marker regions or the user's own text — and a later cutoff has to keep
        that link.

        Scope limit worth knowing: this hardcodes the shared destination by
        passing the same note to both halves, so it pins the *runtime* seam
        only. It would stay green if the app routed the sections to a different
        note; that mis-routing class is pinned on the Swift side by
        WatchLoopRouteConsumptionTests.
        """
        zhang = self.person("张三")
        self.quick_note("数据口径和上周不一致", 12_000, kind="question")
        self.segment("我们先看上周的数据", "Speaker1", 0)
        self.confirm("Speaker1", zhang)
        self.publish()

        self.note.write_text(
            "# 产品同步\n\n> 我的会前提纲。\n\n" + self.note_text(),
            encoding="utf-8")

        # The pipeline publishes the recording into the same note.
        core.ensure_meeting_note(self.note, {"startedAt": "x"}, self.target)
        text = self.note_text()
        embed = f"_attachments/{self.note.stem}.transcript.md"
        self.assertIn(embed, text, "the transcript has to be reachable here")
        self.assertIn("**[[张三]]**", text)
        self.assertIn("数据口径和上周不一致", text)
        self.assertIn("我的会前提纲。", text)

        # A later cutoff must not cost the user the transcript link.
        self.quick_note("下周一定版发布", 32_000, kind="decision")
        self.publish()
        final = self.note_text()
        self.assertIn(embed, final)
        self.assertIn("下周一定版发布", final)
        self.assertIn("**[[张三]]**", final)
        self.assertIn("我的会前提纲。", final)
        self.assertEqual(final.count(embed), 1)


if __name__ == "__main__":
    unittest.main()
