"""Speaker tag -> person identity resolution.

These tests exist to pin one product decision: a wikilink is a claim filed in
the user's vault, so only evidence a human confirmed may produce one.
"""

from __future__ import annotations

import re
import shutil
import unittest
import uuid
from pathlib import Path

from transcription_queue import person_identity as pi
from transcription_queue.core import build_people_index

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT / ".test-scratch"


def _uuid() -> str:
    return str(uuid.uuid4())


def evidence(
    seq: int,
    tag: str,
    person_id: str,
    *,
    method: str = "manual",
    confidence: float = 0.9,
    confirmed: bool = True,
    meeting_id: str = "11111111-1111-4111-8111-111111111111",
) -> dict:
    return {
        "seq": seq,
        "event_type": pi.EVIDENCE_EVENT_TYPE,
        "payload": {
            "version": 1,
            "meeting_id": meeting_id,
            "evidence_id": _uuid(),
            "speaker_tag": tag,
            "person_id": person_id,
            "method": method,
            "confidence": confidence,
            "confirmed_by_human": confirmed,
            "observed_at": "2026-01-01T00:00:00+00:00",
        },
    }


class PersonIdTests(unittest.TestCase):
    def test_minted_ids_are_uuid4_and_accepted_by_the_contract_pattern(self):
        contract = re.compile(
            r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
        )
        for _ in range(50):
            minted = pi.mint_person_id()
            self.assertRegex(minted, contract)
            self.assertTrue(pi.is_person_id(minted))

    def test_non_uuid4_values_are_rejected(self):
        for bad in ("", None, 7, "not-a-uuid",
                    "11111111-1111-1111-8111-111111111111",  # v1, not v4
                    "11111111-1111-4111-c111-111111111111",  # bad variant
                    "11111111-1111-4111-8111-111111111111 "):
            self.assertFalse(pi.is_person_id(bad), bad)

    def test_ensure_person_id_mints_once_and_is_then_stable(self):
        text = "---\ntype: person\nrole: PM\n---\n\n正文\n"
        first, minted = pi.ensure_person_id(text)
        self.assertTrue(pi.is_person_id(minted))
        self.assertEqual(pi.read_person_id(first), minted)
        second, again = pi.ensure_person_id(first)
        self.assertEqual(again, minted)
        self.assertEqual(second, first)

    def test_ensure_person_id_preserves_every_other_byte(self):
        text = ("---\ntype: person\naliases: [\"老张\"]\nrole: PM\n---\n"
                "\n# 张三\n\n手写内容\n<!-- aimeetings:begin footprint -->\nx\n"
                "<!-- aimeetings:end footprint -->\n")
        updated, _ = pi.ensure_person_id(text)
        for line in text.splitlines():
            self.assertIn(line, updated.splitlines())

    def test_ensure_person_id_replaces_a_corrupt_id_rather_than_trusting_it(self):
        text = "---\ntype: person\nperson_id: \"nonsense\"\n---\n\n正文\n"
        updated, minted = pi.ensure_person_id(text)
        self.assertTrue(pi.is_person_id(minted))
        self.assertNotIn("nonsense", pi.read_person_id(updated))
        # The assertion above is satisfied by the empty string -- "nonsense" is
        # absent from "" -- so on its own it cannot tell *replaced* from
        # *vanished*, which is the one thing this test is named for. Verified:
        # making read_person_id return "" unconditionally leaves it green.
        # Pin the note's actual post-condition instead of the absence of a
        # substring in a value that may not exist.
        self.assertEqual(pi.read_person_id(updated), minted)
        self.assertNotIn("nonsense", updated)

    def test_a_note_without_frontmatter_still_gets_an_id(self):
        updated, minted = pi.ensure_person_id("just a body\n")
        self.assertEqual(pi.read_person_id(updated), minted)
        self.assertIn("just a body", updated)

    def test_a_readable_note_is_returned_byte_identical_whatever_its_rendering(self):
        """Case 1 must return the note *untouched*, not re-render it.

        Found by severing the case-1 fast path (``existing = ""``) and running
        the suite: **758 tests, zero failures.** The id survived every input,
        because recovery caught what the reader stopped answering for -- so the
        dangerous property, orphaning an enrolment, was never at risk. What
        changed instead was the bytes. Three of four readable renderings came
        back rewritten:

            person_id:    "..."   (extra spacing)  -> re-rendered
            person_id: ...        (unquoted)       -> re-rendered
            person_id: '...'      (single-quoted)  -> re-rendered

        A note on why that green run is trustworthy, because green mutation
        results usually are not. "758 tests, zero failures" is consistent with
        two different worlds: nothing pins the line, or **the mutation never
        ran**. A red result cannot be ambiguous that way -- failures naming
        specific tests are impossible unless the mutated bytecode executed, so
        redness certifies its own landing. Green certifies nothing. Which puts
        the burden exactly where it cannot be discharged by the result: the runs
        that most need a landing check are the ones whose output can never
        corroborate one.

        The usual landing check does not close it either. Grepping the source
        file -- or ``inspect.getsource`` -- reports a true fact about a *file*,
        and the question is what the *interpreter executed*. Demonstrated rather
        than argued: with a warm ``__pycache__``, an equal-length edit whose
        mtime is restored is served stale, and ``getsource`` cheerfully shows
        the mutated line while ``ensure_person_id.__code__.co_names`` still
        contains ``read_person_id``. The code object cannot name a function the
        mutated source does not call, so it answers the question the file
        cannot.

        This claim is safe for a different reason: the three rewritten
        renderings above were observed in-process. Changed bytes cannot be
        produced by a mutation that did not run, so the *evidence for the
        finding* doubles as the landing check. That is the property to look for
        when a green suite is the headline -- not a stronger grep.

        Only the rendering ``stamp_person_id`` itself emits survived, which is
        exactly why the suite stayed green: every fixture in it was already
        written the way the stamper writes. The tests agreed with the code
        because they were spelled in the code's own dialect.

        This is the note the user typed. ``ensure_person_id`` is called on
        every person-note update, so a silent re-render is a diff in the user's
        vault that nothing in the product asked for -- and this PR's standing
        constraint is that the bytes of a person note do not change.

        The distinction the assertion has to carry: *preserving the id* and
        *preserving the note* are different guarantees, and the second is the
        weaker-looking one that nothing else pins. Asserting only on the
        returned id would pass under the severed wire.

        Two mechanisms are at work here and they do different jobs. Measured by
        varying each independently under the severed wire:

            guard + stamper's dialect only   -> MISSES (green)
            no guard + four renderings       -> catches 3
            guard + four renderings          -> catches 3

        So the **input diversity** is what detects this, not the precondition;
        a reviewer generously credited the guard and the credit belongs to the
        fixtures. Preconditions cannot help, because the failure is not that an
        assertion went vacuous -- it is that the input space was collapsed to a
        single point by both sides independently picking the producer's dialect.
        The only defence against that is an input the producer would not have
        written.

        The guard earns its place against a *different* regression. Under a
        reader that stops answering:

            no guard -> 3 failures, all reading "note re-rendered"
            guard    -> 4 failures, all reading "reader unreadable"

        Both detect it; only one names the right module, and the extra case is
        the stamper's own dialect, where a broken reader is byte-undetectable
        because recovery re-stamps to identical bytes. Detection versus
        attribution -- keep both, for different reasons.
        """
        pid = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
        renderings = {
            "double-quoted": f'person_id: "{pid}"',
            "extra spacing": f'person_id:    "{pid}"',
            "unquoted": f"person_id: {pid}",
            "single-quoted": f"person_id: '{pid}'",
        }
        for label, line in renderings.items():
            with self.subTest(rendering=label):
                note = f"---\ntype: person\n{line}\nname: 阿达\n---\n\n正文\n"

                # Precondition: this rendering really is case 1. Without this,
                # a reader that stopped answering would make the byte-identity
                # assertion below vacuous rather than failing.
                self.assertEqual(
                    pi.read_person_id(note), pid, f"{label} must be readable"
                )

                updated, resolved = pi.ensure_person_id(note)
                self.assertEqual(resolved, pid, f"{label}: id must survive")
                self.assertEqual(
                    updated, note, f"{label}: the user's note must not be re-rendered"
                )

    def test_read_person_id_refuses_case_but_ensure_person_id_recovers_it(self):
        """Pin the read/recover division of labour *in this module's own file*.

        This exists because of where a maintainer looks, not because the
        behaviour was unpinned. Relaxing ``read_person_id`` to accept a
        non-canonical case is the tempting change -- RFC 4122 makes UUIDs
        case-insensitive, and ``recover_person_id``'s docstring says so three
        functions below. It is correct there and destructive here, because
        ``ensure_person_id`` consults ``read_person_id`` first and returns
        early when it answers: tolerance switches *repair off* rather than
        making the reader kinder, and the damaged rendering then travels to
        ``voice_store.VoiceStore.path_for``, which refuses it.

        That relaxation was already caught -- but only by tests named
        ``test_case_recovery_*`` in ``test_voice_identity.py``. Someone editing
        ``read_person_id`` opens *this* file, which referenced the function
        three times and stayed green, because every id it fed in was already
        canonical lowercase and lowering a lowercase string is identity. The
        obviously-relevant file actively reassured while an unrelated-looking
        one carried the only objection.
        """
        upper = "3F2504E0-4F89-41D3-9A0C-0305E82C3301"
        self.assertNotEqual(upper, upper.lower(), "fixture must actually vary in case")
        note = f"---\ntype: person\nperson_id: \"{upper}\"\n---\n\n正文\n"

        # Read is strict: a non-canonical rendering is not a readable id.
        self.assertEqual(pi.read_person_id(note), "")

        # Ensure repairs rather than reminting, and normalises the note so the
        # same hand-edit cannot trigger the path twice.
        updated, resolved = pi.ensure_person_id(note)
        self.assertEqual(resolved, upper.lower())
        self.assertEqual(pi.read_person_id(updated), resolved)
        self.assertNotIn(upper, updated)


class PersonDirectoryTests(unittest.TestCase):
    def setUp(self):
        self.root = SCRATCH / uuid.uuid4().hex
        self.people = self.root / "02 Microsoft" / "01 People & Org"
        self.people.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _person(self, name: str, person_id: str | None = None, kind: str = "person"):
        lines = ["---", f"type: {kind}"]
        if person_id is not None:
            lines.append(f'person_id: "{person_id}"')
        lines += ["---", "", f"# {name}", ""]
        (self.people / f"{name}.md").write_text("\n".join(lines), encoding="utf-8")

    def test_directory_maps_person_id_to_the_note_name(self):
        pid = _uuid()
        self._person("张三", pid)
        directory = pi.PersonDirectory.from_vault(self.root)
        self.assertEqual(directory.name_for(pid), "张三")
        self.assertEqual(len(directory), 1)

    def test_people_index_exposes_person_id_without_dropping_existing_fields(self):
        pid = _uuid()
        self._person("张三", pid)
        entry = build_people_index(self.root)[0]
        self.assertEqual(entry["person_id"], pid)
        for key in ("name", "aliases", "customer", "role", "department", "note_path"):
            self.assertIn(key, entry)

    def test_a_note_without_a_person_id_is_indexed_but_unresolvable(self):
        self._person("李四", None)
        directory = pi.PersonDirectory.from_vault(self.root)
        self.assertEqual(len(directory), 0)
        self.assertEqual(build_people_index(self.root)[0]["person_id"], "")

    def test_non_person_notes_are_never_in_the_directory(self):
        pid = _uuid()
        self._person("市场部", pid, kind="org")
        self.assertEqual(len(pi.PersonDirectory.from_vault(self.root)), 0)

    def test_a_duplicated_person_id_resolves_deterministically(self):
        pid = _uuid()
        self._person("张三", pid)
        self._person("张三的旧档案", pid)
        first = pi.PersonDirectory.from_vault(self.root).name_for(pid)
        second = pi.PersonDirectory.from_vault(self.root).name_for(pid)
        self.assertEqual(first, second)
        self.assertIn(first, ("张三", "张三的旧档案"))

    def test_an_extra_people_dir_is_scanned_when_configured(self):
        pid = _uuid()
        other = self.root / "People"
        other.mkdir()
        (other / "王五.md").write_text(
            f'---\ntype: person\nperson_id: "{pid}"\n---\n\n# 王五\n', encoding="utf-8")
        self.assertEqual(len(pi.PersonDirectory.from_vault(self.root)), 0)
        directory = pi.PersonDirectory.from_vault(self.root, people_dir="People")
        self.assertEqual(directory.name_for(pid), "王五")

    def test_a_people_dir_escaping_the_vault_is_ignored(self):
        directory = pi.PersonDirectory.from_vault(self.root, people_dir="../../etc")
        self.assertEqual(len(directory), 0)

    def test_an_unreadable_vault_root_yields_an_empty_directory(self):
        missing = self.root / "does-not-exist"
        self.assertEqual(len(pi.PersonDirectory.from_vault(missing)), 0)


class ResolutionTests(unittest.TestCase):
    def setUp(self):
        self.pid = _uuid()
        self.other = _uuid()
        self.directory = pi.PersonDirectory({self.pid: "张三", self.other: "李四"})

    def test_confirmed_manual_evidence_resolves_and_is_linkable(self):
        found = pi.resolve_identities(
            [evidence(1, "Speaker1", self.pid)], self.directory)
        identity = found["Speaker1"]
        self.assertEqual(identity.name, "张三")
        self.assertTrue(identity.confirmed)
        self.assertTrue(identity.linkable)

    def test_diarization_alone_can_never_confirm_an_identity(self):
        found = pi.resolve_identities(
            [evidence(1, "Speaker1", self.pid, method="diarization",
                      confidence=1.0, confirmed=True)],
            self.directory)
        identity = found["Speaker1"]
        self.assertFalse(identity.confirmed)
        self.assertFalse(identity.linkable)

    def test_an_unconfirmed_voiceprint_match_is_pending_not_linked(self):
        found = pi.resolve_identities(
            [evidence(1, "Speaker1", self.pid, method="voiceprint",
                      confidence=0.99, confirmed=False)],
            self.directory)
        identity = found["Speaker1"]
        self.assertEqual(identity.name, "张三")
        self.assertFalse(identity.linkable)

    def test_a_machine_guess_never_overrides_a_human_confirmation(self):
        events = [
            evidence(1, "Speaker1", self.pid, method="manual", confirmed=True),
            evidence(2, "Speaker1", self.other, method="voiceprint",
                     confidence=1.0, confirmed=False),
        ]
        self.assertEqual(pi.resolve_identities(events, self.directory)["Speaker1"].name,
                         "张三")

    def test_a_later_human_confirmation_does_override_an_earlier_one(self):
        events = [
            evidence(1, "Speaker1", self.pid, method="manual", confirmed=True),
            evidence(2, "Speaker1", self.other, method="manual", confirmed=True),
        ]
        self.assertEqual(pi.resolve_identities(events, self.directory)["Speaker1"].name,
                         "李四")

    def test_a_later_correction_wins_even_when_it_scores_lower(self):
        """Recency, not confidence, settles two human decisions.

        The score on a confirmation describes how the match was *found*, not how
        sure the person is. If confidence outranked recency, an earlier wrong
        high-scoring confirmation would outlive the correction meant to replace
        it -- a wrong [[link]] surviving the fix, which is the worst outcome
        this module has.
        """
        events = [
            evidence(1, "Speaker1", self.pid, method="manual",
                     confidence=0.95, confirmed=True),
            evidence(2, "Speaker1", self.other, method="manual",
                     confidence=0.5, confirmed=True),
        ]
        self.assertEqual(pi.resolve_identities(events, self.directory)["Speaker1"].name,
                         "李四")

    def test_a_later_confirmed_voiceprint_overrides_an_earlier_manual_one(self):
        """Confirming a voiceprint match is a human decision like any other.

        The user typed a name, then decided the voiceprint suggestion was the
        right one. Ranking the method above recency would silently keep the
        name they just moved away from.
        """
        events = [
            evidence(1, "Speaker1", self.pid, method="manual",
                     confidence=1.0, confirmed=True),
            evidence(2, "Speaker1", self.other, method="voiceprint",
                     confidence=0.71, confirmed=True),
        ]
        self.assertEqual(pi.resolve_identities(events, self.directory)["Speaker1"].name,
                         "李四")

    def test_manual_outranks_voiceprint_among_unconfirmed_guesses(self):
        """Method rank orders *guesses*, where there is no human decision to
        respect. Once a human has confirmed one, recency decides instead."""
        events = [
            evidence(2, "Speaker1", self.other, method="voiceprint",
                     confidence=1.0, confirmed=False),
            evidence(1, "Speaker1", self.pid, method="manual",
                     confidence=0.1, confirmed=False),
        ]
        resolved = pi.resolve_identities(events, self.directory)["Speaker1"]
        self.assertEqual(resolved.name, "张三")
        self.assertFalse(resolved.linkable)

    def test_two_tags_may_legitimately_resolve_to_one_person(self):
        events = [
            evidence(1, "Speaker1", self.pid),
            evidence(2, "Speaker2", self.pid),
        ]
        found = pi.resolve_identities(events, self.directory)
        self.assertEqual(found["Speaker1"].name, "张三")
        self.assertEqual(found["Speaker2"].name, "张三")

    def test_an_unknown_person_id_is_resolved_but_never_linkable(self):
        stranger = _uuid()
        identity = pi.resolve_identities(
            [evidence(1, "Speaker1", stranger)], self.directory)["Speaker1"]
        self.assertEqual(identity.person_id, stranger)
        self.assertEqual(identity.name, "")
        self.assertTrue(identity.confirmed)
        self.assertFalse(identity.linkable)

    def test_malformed_evidence_is_ignored_rather_than_fatal(self):
        bad = [
            {"seq": 1, "event_type": pi.EVIDENCE_EVENT_TYPE, "payload": None},
            {"seq": 2, "event_type": pi.EVIDENCE_EVENT_TYPE, "payload": {}},
            {"seq": 3, "event_type": pi.EVIDENCE_EVENT_TYPE,
             "payload": {"speaker_tag": "Speaker1", "person_id": "nope",
                         "method": "manual", "confidence": 1,
                         "confirmed_by_human": True}},
            {"seq": 4, "event_type": pi.EVIDENCE_EVENT_TYPE,
             "payload": {"speaker_tag": "bad tag", "person_id": self.pid,
                         "method": "manual", "confidence": 1,
                         "confirmed_by_human": True}},
            {"seq": 5, "event_type": pi.EVIDENCE_EVENT_TYPE,
             "payload": {"speaker_tag": "Speaker1", "person_id": self.pid,
                         "method": "telepathy", "confidence": 1,
                         "confirmed_by_human": True}},
            {"seq": 6, "event_type": pi.EVIDENCE_EVENT_TYPE,
             "payload": {"speaker_tag": "Speaker1", "person_id": self.pid,
                         "method": "manual", "confidence": 4,
                         "confirmed_by_human": True}},
            {"seq": 7, "event_type": pi.EVIDENCE_EVENT_TYPE,
             "payload": {"speaker_tag": "Speaker1", "person_id": self.pid,
                         "method": "manual", "confidence": 1,
                         "confirmed_by_human": "yes"}},
            {"seq": 8, "event_type": "meeting_context", "payload": {
                "speaker_tag": "Speaker1", "person_id": self.pid,
                "method": "manual", "confidence": 1, "confirmed_by_human": True}},
        ]
        self.assertEqual(pi.resolve_identities(bad, self.directory), {})

    def test_a_boolean_confidence_is_not_a_number(self):
        found = pi.resolve_identities([
            {"seq": 1, "event_type": pi.EVIDENCE_EVENT_TYPE,
             "payload": {"speaker_tag": "Speaker1", "person_id": self.pid,
                         "method": "manual", "confidence": True,
                         "confirmed_by_human": True}},
        ], self.directory)
        self.assertEqual(found, {})

    def test_resolution_without_a_directory_never_links(self):
        found = pi.resolve_identities([evidence(1, "Speaker1", self.pid)])
        self.assertFalse(found["Speaker1"].linkable)
        self.assertEqual(found["Speaker1"].name, "")

    def test_pending_and_confirmed_are_reported_separately(self):
        events = [
            evidence(1, "Speaker1", self.pid, method="manual", confirmed=True),
            evidence(2, "Speaker2", self.other, method="voiceprint",
                     confidence=0.8, confirmed=False),
        ]
        found = pi.resolve_identities(events, self.directory)
        self.assertEqual([i.speaker_tag for i in pi.confirmed_identities(found)],
                         ["Speaker1"])
        self.assertEqual([i.speaker_tag for i in pi.pending_identities(found)],
                         ["Speaker2"])

    def test_ordering_is_by_tag_so_a_rendered_section_is_deterministic(self):
        events = [evidence(i, tag, self.pid)
                  for i, tag in enumerate(("Speaker3", "Speaker1", "Speaker2"), 1)]
        found = pi.resolve_identities(events, self.directory)
        self.assertEqual([i.speaker_tag for i in pi.confirmed_identities(found)],
                         ["Speaker1", "Speaker2", "Speaker3"])


if __name__ == "__main__":
    unittest.main()
