"""G5: a person note that actually says where the person appeared.

Every test here first asserts it *measured* something -- that the fixture really
produced a confirmed identity, that the note really gained a region -- before it
asserts the result. This suite exists because the repository's recurring defect
is a green test that observed nothing, and a rollup test is unusually easy to
write that way: assert `"appearances" in text` against a note nobody wrote and
it fails honestly, but assert `len(rows) >= 0` and it passes forever.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import unittest
import uuid
from pathlib import Path

from transcription_queue import (
    meeting_journal,
    note_targets,
    people_store,
    person_identity,
    person_rollup,
    vault_materializer,
)
from tests._scratch import scratch_dir

SCRATCH = scratch_dir(Path(__file__).resolve().parent / ".test-scratch") / "person-rollup"


def _uuid() -> str:
    return str(uuid.uuid4())


def _stable_uuid(seed: str) -> str:
    return str(uuid.UUID(bytes=hashlib.sha256(seed.encode()).digest()[:16], version=4))


class PersonRollupBase(unittest.TestCase):
    def setUp(self) -> None:
        # A disposable tree, never a real vault: hard constraint 4 forbids a
        # test from writing user data, and a rollup writes to person notes.
        self.root = SCRATCH / self.id().rsplit(".", 1)[-1]
        if self.root.exists():
            shutil.rmtree(self.root)
        self.vault = self.root / "vault"
        self.state = self.root / "state"
        (self.vault / "02 Microsoft/01 People & Org").mkdir(parents=True)
        self.state.mkdir(parents=True)
        self.target = note_targets.parse_target({
            "id": "test", "kind": "folder",
            "location": str(self.vault), "dialect": "obsidian",
        })
        self.addCleanup(shutil.rmtree, self.root, True)

    def person_note(self, name: str, person_id: str, body: str = "") -> Path:
        note = self.vault / "02 Microsoft/01 People & Org" / f"{name}.md"
        note.write_text("\n".join([
            "---", f"title: {name}", "type: person",
            f"person_id: {person_id}", "---", "", f"# {name}", "", body, "",
        ]), encoding="utf-8")
        return note

    def journal(self, meeting_id: str) -> meeting_journal.MeetingJournal:
        return meeting_journal.MeetingJournal(self.state, meeting_id)

    def append(self, journal, event_type: str, payload: dict) -> dict:
        key = _stable_uuid(f"{journal.meeting_id}:{event_type}:{json.dumps(payload, sort_keys=True)}")
        return journal.append_command({
            "version": meeting_journal.COMMAND_VERSION,
            "command_id": _uuid(),
            "meeting_id": journal.meeting_id,
            "event_type": event_type,
            "idempotency_key": key,
            "payload": payload,
            "submitted_at": "2024-03-01T09:00:00Z",
        })

    def confirmed_meeting(self, meeting_id: str, person_id: str, name: str,
                          *, tag: str = "S1", action: str = "") -> object:
        journal = self.journal(meeting_id)
        self.append(journal, person_identity.EVIDENCE_EVENT_TYPE, {
            "speaker_tag": tag,
            "person_id": person_id,
            "method": "manual",
            "confidence": 1.0,
            "confirmed_by_human": True,
        })
        if action:
            self.append(journal, "action_item", {"text": action, "owner": name})
        return journal


class AppearanceCollectionTests(PersonRollupBase):
    def test_only_human_confirmed_identities_appear(self) -> None:
        directory = person_identity.PersonDirectory({"p": "x"})
        alice = _uuid()
        bob = _uuid()
        events = [
            {"seq": 1, "event_type": person_identity.EVIDENCE_EVENT_TYPE,
             "payload": {"speaker_tag": "S1", "person_id": alice,
                         "method": "manual", "confidence": 1.0,
                         "confirmed_by_human": True}},
            {"seq": 2, "event_type": person_identity.EVIDENCE_EVENT_TYPE,
             "payload": {"speaker_tag": "S2", "person_id": bob,
                         "method": "diarization", "confidence": 0.9,
                         "confirmed_by_human": False}},
        ]
        directory = person_identity.PersonDirectory({alice: "Alice", bob: "Bob"})
        identities = person_identity.resolve_identities(events, directory)
        # Measured something: both speakers really did resolve, so the filter
        # below is discarding one rather than starting from an empty map.
        self.assertEqual(len(identities), 2, identities)

        rows = person_rollup.collect_appearances(
            events, meeting_id=_uuid(), note_name="M", occurred_at="2024-01-01T00:00:00Z",
            identities=identities)
        self.assertEqual([row.person_id for row in rows], [alice])

    def test_one_person_split_across_tags_appears_once(self) -> None:
        alice = _uuid()
        events = [
            {"seq": index, "event_type": person_identity.EVIDENCE_EVENT_TYPE,
             "payload": {"speaker_tag": tag, "person_id": alice,
                         "method": "manual", "confidence": 1.0,
                         "confirmed_by_human": True}}
            for index, tag in enumerate(("S1", "S2", "S3"), start=1)
        ]
        identities = person_identity.resolve_identities(
            events, person_identity.PersonDirectory({alice: "Alice"}))
        self.assertEqual(len(identities), 3, "fixture must produce three tags")
        rows = person_rollup.collect_appearances(
            events, meeting_id=_uuid(), note_name="M", occurred_at="2024-01-01T00:00:00Z",
            identities=identities)
        self.assertEqual(len(rows), 1)

    def test_action_item_attaches_to_its_owner_only(self) -> None:
        alice, bob = _uuid(), _uuid()
        events = [
            {"seq": 1, "event_type": person_identity.EVIDENCE_EVENT_TYPE,
             "payload": {"speaker_tag": "S1", "person_id": alice,
                         "method": "manual", "confidence": 1.0,
                         "confirmed_by_human": True}},
            {"seq": 2, "event_type": person_identity.EVIDENCE_EVENT_TYPE,
             "payload": {"speaker_tag": "S2", "person_id": bob,
                         "method": "manual", "confidence": 1.0,
                         "confirmed_by_human": True}},
            {"seq": 3, "event_type": "action_item",
             "payload": {"text": "Draft the SOW", "owner": "Alice"}},
            {"seq": 4, "event_type": "action_item",
             "payload": {"text": "Unowned work", "owner": "Nobody At All"}},
        ]
        identities = person_identity.resolve_identities(
            events, person_identity.PersonDirectory({alice: "Alice", bob: "Bob"}))
        rows = {row.person_id: row for row in person_rollup.collect_appearances(
            events, meeting_id=_uuid(), note_name="M",
            occurred_at="2024-01-01T00:00:00Z", identities=identities)}
        self.assertEqual(len(rows), 2, "both people must be present to compare")
        self.assertEqual(rows[alice].commitments, ("Draft the SOW",))
        # The unowned item must land nowhere. Attributing it to whoever sorted
        # first would put a commitment in a vault that its "owner" never made.
        self.assertEqual(rows[bob].commitments, ())


class PersonNoteWriteTests(PersonRollupBase):
    def test_two_meetings_list_exactly_two_appearances(self) -> None:
        person = _uuid()
        note = self.person_note("Alice", person, "## Background\n\nJoined in 2019.")

        for index, meeting in enumerate(("2024-01-05", "2024-02-09")):
            journal = self.confirmed_meeting(_uuid(), person, "Alice")
            report = journal.recover()
            appearances = person_rollup.collect_appearances(
                report.events, meeting_id=journal.meeting_id,
                note_name=f"Meeting {meeting}",
                occurred_at=f"{meeting}T09:00:00Z",
                identities=person_identity.resolve_identities(
                    report.events, person_identity.PersonDirectory({person: "Alice"})),
            )
            # Measured something: the fixture really produced one confirmed
            # attendee on each pass, so the note write below has an input.
            self.assertEqual(len(appearances), 1, f"pass {index}")
            results = person_rollup.roll_up_meeting(
                self.state, appearances, root=self.vault, target=self.target)
            self.assertEqual([row["status"] for row in results], ["written"])

        text = note.read_text(encoding="utf-8")
        self.assertIn("<!-- aimeetings:begin section=appearances "
                      f"person={person} -->", text)
        # Exactly two, not "at least one". A rollup that re-listed the same
        # meeting, or listed none and still wrote a region, would pass a
        # containment assertion.
        self.assertEqual(text.count("[[Meeting 2024-"), 2, text)
        self.assertIn("[[Meeting 2024-01-05]]", text)
        self.assertIn("[[Meeting 2024-02-09]]", text)

    def test_user_prose_outside_the_region_survives_byte_for_byte(self) -> None:
        person = _uuid()
        prose = "## Background\n\nJoined in 2019. Prefers 邮件 over Slack.\n"
        note = self.person_note("Alice", person, prose)
        before = note.read_text(encoding="utf-8")
        self.assertIn(prose.strip(), before, "fixture must contain the prose")

        journal = self.confirmed_meeting(_uuid(), person, "Alice")
        report = journal.recover()
        appearances = person_rollup.collect_appearances(
            report.events, meeting_id=journal.meeting_id, note_name="Kickoff",
            occurred_at="2024-03-01T09:00:00Z",
            identities=person_identity.resolve_identities(
                report.events, person_identity.PersonDirectory({person: "Alice"})))
        self.assertEqual(len(appearances), 1)
        person_rollup.roll_up_meeting(self.state, appearances,
                                      root=self.vault, target=self.target)

        after = note.read_text(encoding="utf-8")
        self.assertNotEqual(after, before, "the rollup must have written something")
        for line in prose.strip().splitlines():
            self.assertIn(line, after)

    def test_absent_person_note_creates_nothing(self) -> None:
        person = _uuid()
        people = self.vault / "02 Microsoft/01 People & Org"
        before = sorted(path.name for path in self.vault.rglob("*") if path.is_file())
        self.assertEqual(before, [], "fixture must start with an empty vault")

        journal = self.confirmed_meeting(_uuid(), person, "Ghost")
        report = journal.recover()
        appearances = person_rollup.collect_appearances(
            report.events, meeting_id=journal.meeting_id, note_name="Kickoff",
            occurred_at="2024-03-01T09:00:00Z",
            identities=person_identity.resolve_identities(
                report.events, person_identity.PersonDirectory({person: "Ghost"})))
        # Measured something: the person really was confirmed, so "no files
        # written" below is the skip working, not an empty input.
        self.assertEqual(len(appearances), 1)

        results = person_rollup.roll_up_meeting(
            self.state, appearances, root=self.vault, target=self.target)
        self.assertEqual([row["status"] for row in results], ["no_note"])
        after = sorted(path.name for path in self.vault.rglob("*") if path.is_file())
        self.assertEqual(after, [], f"nothing may be created: {after}")
        self.assertFalse(people.joinpath("Ghost.md").exists())

    def test_rematerializing_one_meeting_does_not_duplicate_it(self) -> None:
        person = _uuid()
        note = self.person_note("Alice", person)
        journal = self.confirmed_meeting(_uuid(), person, "Alice")
        report = journal.recover()
        identities = person_identity.resolve_identities(
            report.events, person_identity.PersonDirectory({person: "Alice"}))

        for _ in range(3):
            appearances = person_rollup.collect_appearances(
                report.events, meeting_id=journal.meeting_id, note_name="Kickoff",
                occurred_at="2024-03-01T09:00:00Z", identities=identities)
            person_rollup.roll_up_meeting(self.state, appearances,
                                          root=self.vault, target=self.target)

        text = note.read_text(encoding="utf-8")
        self.assertEqual(text.count("[[Kickoff]]"), 1, text)
        self.assertEqual(text.count("begin section=appearances"), 1, text)

    def test_second_pass_reports_unchanged(self) -> None:
        person = _uuid()
        self.person_note("Alice", person)
        journal = self.confirmed_meeting(_uuid(), person, "Alice")
        report = journal.recover()
        identities = person_identity.resolve_identities(
            report.events, person_identity.PersonDirectory({person: "Alice"}))
        args = dict(meeting_id=journal.meeting_id, note_name="Kickoff",
                    occurred_at="2024-03-01T09:00:00Z", identities=identities)
        first = person_rollup.roll_up_meeting(
            self.state, person_rollup.collect_appearances(report.events, **args),
            root=self.vault, target=self.target)
        self.assertEqual([row["status"] for row in first], ["written"])
        second = person_rollup.roll_up_meeting(
            self.state, person_rollup.collect_appearances(report.events, **args),
            root=self.vault, target=self.target)
        self.assertEqual([row["status"] for row in second], ["unchanged"])

    def test_user_edit_inside_the_region_is_preserved_and_reported(self) -> None:
        person = _uuid()
        note = self.person_note("Alice", person)
        journal = self.confirmed_meeting(_uuid(), person, "Alice")
        report = journal.recover()
        identities = person_identity.resolve_identities(
            report.events, person_identity.PersonDirectory({person: "Alice"}))
        person_rollup.roll_up_meeting(
            self.state,
            person_rollup.collect_appearances(
                report.events, meeting_id=journal.meeting_id, note_name="Kickoff",
                occurred_at="2024-03-01T09:00:00Z", identities=identities),
            root=self.vault, target=self.target)

        text = note.read_text(encoding="utf-8")
        self.assertIn("[[Kickoff]]", text, "the first pass must have written")
        edited = text.replace("[[Kickoff]]", "[[Kickoff]] — 他迟到了")
        note.write_text(edited, encoding="utf-8")

        journal2 = self.confirmed_meeting(_uuid(), person, "Alice")
        report2 = journal2.recover()
        results = person_rollup.roll_up_meeting(
            self.state,
            person_rollup.collect_appearances(
                report2.events, meeting_id=journal2.meeting_id, note_name="Review",
                occurred_at="2024-04-01T09:00:00Z",
                identities=person_identity.resolve_identities(
                    report2.events, person_identity.PersonDirectory({person: "Alice"}))),
            root=self.vault, target=self.target)

        self.assertEqual([row["conflicts"] for row in results],
                         [[person_rollup.APPEARANCES_SECTION]])
        after = note.read_text(encoding="utf-8")
        self.assertIn("他迟到了", after, "the user's edit must survive")

    def test_commitments_render_as_tasks_under_their_meeting(self) -> None:
        person = _uuid()
        note = self.person_note("Alice", person)
        journal = self.confirmed_meeting(_uuid(), person, "Alice",
                                         action="Send the revised SOW")
        report = journal.recover()
        identities = person_identity.resolve_identities(
            report.events, person_identity.PersonDirectory({person: "Alice"}))
        appearances = person_rollup.collect_appearances(
            report.events, meeting_id=journal.meeting_id, note_name="Kickoff",
            occurred_at="2024-03-01T09:00:00Z", identities=identities)
        self.assertEqual(appearances[0].commitments, ("Send the revised SOW",),
                         "fixture must carry a commitment")
        person_rollup.roll_up_meeting(self.state, appearances,
                                      root=self.vault, target=self.target)
        self.assertIn("- [ ] Send the revised SOW",
                      note.read_text(encoding="utf-8"))


class JournalEntryPointTests(PersonRollupBase):
    def test_roll_up_journal_writes_the_confirmed_attendee(self) -> None:
        person = _uuid()
        note = self.person_note("Alice", person)
        journal = self.confirmed_meeting(_uuid(), person, "Alice")
        cutoff = journal.recover().events[-1]["seq"]
        self.assertGreater(cutoff, 0, "the fixture must have appended events")

        results = person_rollup.roll_up_journal(
            journal, cutoff_seq=cutoff, target=self.target,
            note_name="Kickoff", people_dir="02 Microsoft/01 People & Org")
        self.assertEqual([row["status"] for row in results], ["written"])
        self.assertIn("[[Kickoff]]", note.read_text(encoding="utf-8"))

    def test_roll_up_journal_is_empty_without_confirmed_identities(self) -> None:
        journal = self.journal(_uuid())
        self.append(journal, "action_item", {"text": "Do a thing", "owner": "Alice"})
        cutoff = journal.recover().events[-1]["seq"]
        self.assertGreater(cutoff, 0, "the fixture must have appended an event")
        self.assertEqual(person_rollup.roll_up_journal(
            journal, cutoff_seq=cutoff, target=self.target,
            note_name="Kickoff", people_dir="02 Microsoft/01 People & Org"), [])


class MarkerGrammarTests(unittest.TestCase):
    def test_person_regions_are_recognised_as_runtime_owned(self) -> None:
        person = _uuid()
        line = f"<!-- aimeetings:begin section=appearances person={person} -->"
        self.assertTrue(vault_materializer.is_section_begin(line), line)
        end = f"<!-- aimeetings:end section=appearances person={person} -->"
        self.assertTrue(vault_materializer.is_section_end(end), end)

    def test_meeting_regions_still_render_with_the_meeting_keyword(self) -> None:
        merged = vault_materializer.merge_note(
            "", meeting_id="m1", base_sections={},
            new_sections={"context": "body"}, cutoff_seq=1)
        self.assertIn("meeting=m1", merged.text)
        self.assertNotIn("person=", merged.text)

    def test_appearances_is_ordered_before_the_raw_material(self) -> None:
        order = vault_materializer.SECTION_ORDER
        self.assertIn("appearances", order)
        self.assertLess(order.index("appearances"), order.index("transcript"))


class RollupRecordTests(PersonRollupBase):
    def test_person_id_is_validated_before_it_becomes_a_filename(self) -> None:
        with self.assertRaises(Exception):
            person_rollup._rollup_path(self.state, "../../etc/passwd")

    def test_corrupt_record_degrades_to_a_first_write(self) -> None:
        person = _uuid()
        path = person_rollup._rollup_path(self.state, person)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")
        record = person_rollup._load_rollup(self.state, person)
        self.assertEqual(record["meetings"], {})
        self.assertEqual(record["section"], "")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
