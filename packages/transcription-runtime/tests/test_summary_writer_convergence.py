"""`## AI 纪要` had two writers, and they collided in the note.

`ensure_meeting_note` scaffolds a `## AI 纪要` heading with a transclusion of
the `.ai-draft.md` sidecar, once, when the note is created. `approve_ai_draft`
then appended *another* `## AI 纪要` with the draft body inlined, guarded only
by a marker derived from the source hash and template. It never looked for the
heading, so every scaffolded note ended up with two headings of the same name
saying the same thing — one transcluded, one inlined. Retemplating or
regenerating the draft changed the hash, changed the marker, and appended a
third. There was no upper bound.

These tests measure that specific defect. They are deliberately written as
counts rather than as "is the heading present", because presence was never the
problem: duplication was.

Every test writes into a scratch directory under the package. No test may ever
touch a real Obsidian vault, recording, voiceprint or credential.
"""

import shutil
import unittest
import uuid
from pathlib import Path

from transcription_queue import core
from transcription_queue.meeting_journal import MeetingJournal
from transcription_queue.note_targets import parse_target
from tests._scratch import scratch_dir

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = scratch_dir(ROOT / ".test-scratch")

SUMMARY_HEADING = "## AI 纪要"


class _Row(dict):
    def __getitem__(self, key):
        return dict.__getitem__(self, key)


class SummaryWriterConvergenceTests(unittest.TestCase):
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
        self.source_hash = "b" * 64

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        if SCRATCH.exists() and not any(SCRATCH.iterdir()):
            SCRATCH.rmdir()

    # --- helpers ---------------------------------------------------------

    def config(self):
        return {
            "state_dir": str(self.state),
            "note_targets": [{
                "id": "default",
                "kind": "folder",
                "location": str(self.vault),
                "dialect": "obsidian",
            }],
            "default_note_target": "default",
        }

    def scaffold(self):
        """A note exactly as `ensure_meeting_note` writes it."""
        core.ensure_meeting_note(
            self.note,
            {
                "noteRelativePath": self.note_rel,
                "title": "Sync",
                "recordedAt": "2026-08-30T10:00:00+00:00",
            },
            self.target,
        )
        return self.note

    def draft(self, body="- 定价下周复议"):
        attachments = self.note.parent / "_attachments"
        attachments.mkdir(parents=True, exist_ok=True)
        (attachments / f"{self.note.stem}.transcript.md").write_text(
            "**Speaker 1:** 定价。\n", encoding="utf-8")
        path = attachments / f"{self.note.stem}.ai-draft.md"
        path.write_text(
            "---\nstatus: unreviewed\n---\n\n## 摘要\n\n" + body + "\n",
            encoding="utf-8")
        return path

    def row(self, *, meeting_id=None, source_hash=None, template="general"):
        return _Row({
            "id": 1,
            "source_hash": source_hash or self.source_hash,
            "note_relative_path": self.note_rel,
            "provider": "litellm",
            "model": "gpt-5.6",
            "template": template,
            "note_target": "default",
            "meeting_id": self.meeting_id if meeting_id is None else meeting_id,
            "state": "published",
            "created_at": "2026-08-30T11:58:00+00:00",
            "updated_at": "2026-08-30T12:00:00+00:00",
        })

    @property
    def note(self) -> Path:
        return self.vault / self.note_rel

    def note_text(self) -> str:
        return self.note.read_text(encoding="utf-8")

    def headings(self) -> int:
        return self.note_text().count(SUMMARY_HEADING)

    # --- the defect ------------------------------------------------------

    def test_the_scaffold_actually_ran(self):
        """Without this, every count below starts from a file that was never
        written and the duplication these tests exist to catch cannot appear."""
        self.scaffold()
        self.assertTrue(self.note.is_file())
        self.assertIn(".transcript.md", self.note_text())

    def test_the_scaffold_no_longer_opens_a_summary_heading(self):
        """One half of the collision, removed at the source.

        The scaffold used to write `## AI 纪要` plus a transclusion of the
        unreviewed sidecar. Leaving it in place while the materializer also
        renders a summary region would put two summary presentations in one
        note -- one protected by the three-way merge, one not.
        """
        self.scaffold()
        text = self.note_text()
        self.assertIn("## 转录", text, "the transcript scaffold must survive")
        self.assertEqual(0, self.headings())
        self.assertNotIn(".ai-draft.md", text)

    def test_approval_leaves_exactly_one_summary_heading(self):
        """The collision: scaffold transcluded, approval inlined, both stayed."""
        self.scaffold()
        self.draft()
        self.assertEqual(0, self.headings(), "the fixture must start clean")

        core.approve_ai_draft(self.config(), self.row())

        self.assertEqual(
            1, self.headings(),
            "a scaffolded note must carry exactly one '## AI 纪要' after "
            "approval -- the materializer's, and only that one",
        )

    def test_retemplating_does_not_stack_a_third_heading(self):
        """The marker is derived from source hash and template, so a new
        template produced a new marker and therefore an unbounded append."""
        self.scaffold()
        self.draft()
        core.approve_ai_draft(self.config(), self.row(template="general"))
        self.draft(body="- 换个模板后的结论")
        core.approve_ai_draft(self.config(), self.row(template="standup"))

        self.assertEqual(
            1, self.headings(),
            "retemplating must not append another '## AI 纪要'",
        )

    def test_a_regenerated_draft_does_not_stack_a_heading(self):
        """A different source hash is a different marker, and used to append."""
        self.scaffold()
        self.draft()
        core.approve_ai_draft(self.config(), self.row(source_hash="c" * 64))
        core.approve_ai_draft(self.config(), self.row(source_hash="d" * 64))

        self.assertEqual(1, self.headings())

    def test_the_summary_body_lands_in_a_runtime_region(self):
        """Converging the writers is only correct if the summary still arrives."""
        self.scaffold()
        self.draft(body="- 定价下周复议")
        core.approve_ai_draft(self.config(), self.row())
        text = self.note_text()
        begin = f"<!-- aimeetings:begin section=summary meeting={self.meeting_id} -->"
        self.assertIn(begin, text)
        self.assertIn("定价下周复议", text)

    def test_a_note_with_several_legacy_headings_is_left_alone(self):
        """History has notes this bug already damaged; they are not ours to
        rewrite, and the count must tolerate more than one."""
        self.scaffold()
        self.draft()
        # Two headings, as an older build would have left them: one from the
        # scaffold's transclusion and one from an approval's append.
        damaged = self.note_text() + (
            f"\n\n{SUMMARY_HEADING}\n![[_attachments/Sync.ai-draft.md]]\n"
            f"\n{SUMMARY_HEADING}\n\n- 旧的重复块\n"
        )
        self.note.write_text(damaged, encoding="utf-8")
        before = self.headings()
        self.assertEqual(2, before, "the fixture must actually be damaged")

        result = core.approve_ai_draft(self.config(), self.row())

        self.assertIn("旧的重复块", self.note_text())
        self.assertEqual(
            before + 1, self.headings(),
            "the runtime adds its own region and touches neither old heading",
        )
        self.assertEqual(
            2, result["legacySummaryHeadings"],
            "a note damaged by the old writer carries more than one heading, "
            "and the report has to count them rather than test for presence",
        )
        self.assertTrue(result["legacySummary"])


if __name__ == "__main__":
    unittest.main()
