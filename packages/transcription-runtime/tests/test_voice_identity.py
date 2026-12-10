"""Stable person identity: a `person_id` that survives a rename.

The pre-existing store keys a person's biometric data on their *name*, so
correcting a spelling silently orphans the voiceprint. These tests pin the
property that fixes it: the id is minted once, is never derived from the name,
and both the old and the new name keep resolving to it.

Every test builds its own scratch directory and tears it down. Nothing here
reads or writes a real vault, keychain, or embedding.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from transcription_queue import people_store, person_identity, voice_crypto, voice_identity, voice_store
from transcription_queue.core import PermanentError


class RegistryFixture(unittest.TestCase):
    """Scratch-directory fixture. Deliberately carries **no** test methods: a
    base class with tests would be re-run once per subclass and quietly inflate
    the suite."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="aimeetings-identity-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.registry_path = self.tmp / "voice" / "identity.json"

    def registry(self):
        return voice_identity.PersonRegistry(self.registry_path)


class MintingTests(RegistryFixture):

    def test_ensure_mints_a_uuid4_and_is_idempotent(self):
        registry = self.registry()
        first = registry.ensure("Aki Liu")
        second = registry.ensure("Aki Liu")
        self.assertEqual(first.person_id, second.person_id)
        self.assertTrue(voice_identity.is_person_id(first.person_id))
        # Version nibble 4, variant bits 10xx: a random UUID, not a digest.
        self.assertEqual(first.person_id[14], "4")
        self.assertIn(first.person_id[19], "89ab")

    def test_person_id_is_not_derived_from_the_name(self):
        """The whole point: identity must not be a function of the name.

        Two independent registries minting an id for the same name must
        disagree, otherwise the id is just a slow hash of the name and every
        rename problem comes straight back.
        """
        one = voice_identity.PersonRegistry(self.tmp / "a.json").ensure("Aki Liu")
        two = voice_identity.PersonRegistry(self.tmp / "b.json").ensure("Aki Liu")
        self.assertNotEqual(one.person_id, two.person_id)

    def test_distinct_names_get_distinct_ids(self):
        registry = self.registry()
        ids = {registry.ensure(name).person_id
               for name in ("Aki Liu", "Bob Smith", "张三", "李四")}
        self.assertEqual(len(ids), 4)

    def test_name_is_nfc_normalised_so_one_person_is_not_two(self):
        registry = self.registry()
        precomposed = registry.ensure("Ångstrom")
        decomposed = registry.ensure("A\u030angstrom")
        self.assertEqual(precomposed.person_id, decomposed.person_id)

    def test_placeholder_and_traversal_names_are_refused(self):
        registry = self.registry()
        for name in ("../../etc/passwd", "TBD", "Speaker 2", "", "  ", ".hidden"):
            with self.subTest(name=name):
                with self.assertRaises(PermanentError):
                    registry.ensure(name)


class RenameTests(RegistryFixture):

    def test_rename_preserves_the_person_id(self):
        registry = self.registry()
        original = registry.ensure("Aki Lui")
        renamed = registry.rename(original.person_id, "Aki Liu")
        self.assertEqual(renamed.person_id, original.person_id)
        self.assertEqual(renamed.display_name, "Aki Liu")

    def test_old_name_still_resolves_after_a_rename(self):
        """The regression this whole module exists to prevent."""
        registry = self.registry()
        original = registry.ensure("Aki Lui")
        registry.rename(original.person_id, "Aki Liu")
        by_old = registry.resolve("Aki Lui")
        by_new = registry.resolve("Aki Liu")
        self.assertIsNotNone(by_old)
        self.assertEqual(by_old.person_id, original.person_id)
        self.assertEqual(by_new.person_id, original.person_id)

    def test_former_names_are_recorded_in_order(self):
        registry = self.registry()
        record = registry.ensure("A")
        registry.rename(record.person_id, "B")
        final = registry.rename(record.person_id, "C")
        self.assertEqual(final.display_name, "C")
        self.assertEqual(final.former_names, ["A", "B"])

    def test_rename_back_to_a_former_name_does_not_duplicate_it(self):
        registry = self.registry()
        record = registry.ensure("A")
        registry.rename(record.person_id, "B")
        final = registry.rename(record.person_id, "A")
        self.assertEqual(final.display_name, "A")
        self.assertEqual(final.former_names, ["B"])

    def test_rename_onto_another_live_person_is_refused(self):
        registry = self.registry()
        aki = registry.ensure("Aki Liu")
        registry.ensure("Bob Smith")
        with self.assertRaises(PermanentError):
            registry.rename(aki.person_id, "Bob Smith")
        self.assertEqual(registry.resolve("Aki Liu").person_id, aki.person_id)

    def test_rename_of_an_unknown_id_is_refused(self):
        registry = self.registry()
        with self.assertRaises(PermanentError):
            registry.rename("2f1c1a4e-0000-4000-8000-000000000000", "Ghost")

    def test_a_new_person_may_reclaim_a_former_name(self):
        """A former name is a hint, not a reservation.

        If Aki was renamed away from "A" and a genuinely different person
        called "A" is later enrolled, the new person must get their own id and
        own the name outright — otherwise the second person's voiceprint lands
        on the first person's record.
        """
        registry = self.registry()
        aki = registry.ensure("A")
        registry.rename(aki.person_id, "Aki Liu")
        newcomer = registry.ensure("A")
        self.assertNotEqual(newcomer.person_id, aki.person_id)
        self.assertEqual(registry.resolve("A").person_id, newcomer.person_id)
        self.assertNotIn("A", registry.get(aki.person_id).former_names)


class PersistenceTests(RegistryFixture):

    def test_registry_survives_a_reload(self):
        minted = self.registry().ensure("Aki Liu")
        reloaded = self.registry().resolve("Aki Liu")
        self.assertEqual(reloaded.person_id, minted.person_id)

    @unittest.skipIf(os.name == "nt", "POSIX mode bits are not authoritative on Windows")
    def test_registry_file_is_owner_only(self):
        self.registry().ensure("Aki Liu")
        self.assertEqual(oct(self.registry_path.stat().st_mode & 0o777), "0o600")
        self.assertEqual(oct(self.registry_path.parent.stat().st_mode & 0o777), "0o700")

    def test_registry_holds_no_embedding_vectors(self):
        """The registry is a name index, not a biometric store."""
        registry = self.registry()
        registry.ensure("Aki Liu")
        raw = json.loads(self.registry_path.read_text(encoding="utf-8"))
        self.assertEqual(set(raw["people"][0]), {
            "person_id", "display_name", "former_names", "created_at", "updated_at"})

    def test_corrupt_registry_raises_instead_of_silently_starting_empty(self):
        """Starting empty would re-mint ids and orphan every voiceprint."""
        self.registry_path.parent.mkdir(parents=True, exist_ok=True)
        self.registry_path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(PermanentError):
            self.registry().resolve("Aki Liu")

    def test_registry_with_a_duplicate_id_is_refused(self):
        self.registry_path.parent.mkdir(parents=True, exist_ok=True)
        duplicate = {
            "schema_version": 1,
            "people": [
                {"person_id": "2f1c1a4e-0000-4000-8000-000000000000",
                 "display_name": "A", "former_names": [],
                 "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z"},
                {"person_id": "2f1c1a4e-0000-4000-8000-000000000000",
                 "display_name": "B", "former_names": [],
                 "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z"},
            ],
        }
        self.registry_path.write_text(json.dumps(duplicate), encoding="utf-8")
        with self.assertRaises(PermanentError):
            self.registry().resolve("A")

    def test_missing_registry_is_an_empty_registry_not_an_error(self):
        self.assertIsNone(self.registry().resolve("Aki Liu"))
        self.assertEqual(self.registry().people(), [])


class ForgetTests(RegistryFixture):

    def test_forget_removes_the_person_and_every_alias(self):
        registry = self.registry()
        record = registry.ensure("Aki Lui")
        registry.rename(record.person_id, "Aki Liu")
        self.assertTrue(registry.forget(record.person_id))
        self.assertIsNone(registry.resolve("Aki Liu"))
        self.assertIsNone(registry.resolve("Aki Lui"))
        self.assertIsNone(registry.get(record.person_id))

    def test_forget_leaves_other_people_intact(self):
        registry = self.registry()
        aki = registry.ensure("Aki Liu")
        bob = registry.ensure("Bob Smith")
        registry.forget(aki.person_id)
        self.assertEqual(registry.resolve("Bob Smith").person_id, bob.person_id)

    def test_forget_of_an_unknown_id_reports_false(self):
        self.assertFalse(self.registry().forget("2f1c1a4e-0000-4000-8000-000000000000"))


class NoteAnchorTests(RegistryFixture):
    """The id also lives in the person note's frontmatter.

    That is what makes it portable: the registry is machine-local, but a vault
    carried to a second machine still says which person a note is.
    """

    def test_person_id_round_trips_through_note_frontmatter(self):
        text = "---\ntitle: \"Aki Liu\"\ntype: person\n---\n\n# Aki Liu\n"
        stamped = voice_identity.apply_person_id(
            text, "2f1c1a4e-0000-4000-8000-000000000000")
        self.assertIn("person_id: \"2f1c1a4e-0000-4000-8000-000000000000\"", stamped)
        self.assertEqual(voice_identity.person_id_from_note(stamped),
                         "2f1c1a4e-0000-4000-8000-000000000000")

    def test_stamping_preserves_every_user_frontmatter_key(self):
        text = "---\ntitle: \"Aki\"\ncustom: keep me\ntags: [a, b]\n---\n\nbody\n"
        stamped = voice_identity.apply_person_id(
            text, "2f1c1a4e-0000-4000-8000-000000000000")
        self.assertIn("custom: keep me", stamped)
        self.assertIn("tags: [a, b]", stamped)
        self.assertIn("body", stamped)

    def test_stamping_is_idempotent(self):
        text = "---\ntitle: \"Aki\"\n---\n\nbody\n"
        once = voice_identity.apply_person_id(text, "2f1c1a4e-0000-4000-8000-000000000000")
        twice = voice_identity.apply_person_id(once, "2f1c1a4e-0000-4000-8000-000000000000")
        self.assertEqual(once, twice)

    def test_note_without_frontmatter_gains_it(self):
        stamped = voice_identity.apply_person_id(
            "# Aki\n", "2f1c1a4e-0000-4000-8000-000000000000")
        self.assertEqual(voice_identity.person_id_from_note(stamped),
                         "2f1c1a4e-0000-4000-8000-000000000000")

    def test_a_malformed_person_id_in_a_note_is_ignored(self):
        text = "---\nperson_id: \"../../etc/passwd\"\n---\n\nbody\n"
        self.assertIsNone(voice_identity.person_id_from_note(text))

    def test_stamping_refuses_a_malformed_id(self):
        with self.assertRaises(PermanentError):
            voice_identity.apply_person_id("# Aki\n", "not-a-uuid")


class AdoptionTests(RegistryFixture):
    """Resolving an existing name-keyed store to ids without losing data."""

    def test_adopt_mints_one_id_per_name_and_reports_the_mapping(self):
        registry = self.registry()
        mapping = registry.adopt(["Aki Liu", "Bob Smith", "张三"])
        self.assertEqual(sorted(mapping), ["Aki Liu", "Bob Smith", "张三"])
        self.assertEqual(len(set(mapping.values())), 3)

    def test_adopt_is_idempotent_and_reuses_existing_ids(self):
        registry = self.registry()
        first = registry.adopt(["Aki Liu", "Bob Smith"])
        second = registry.adopt(["Aki Liu", "Bob Smith", "Carol"])
        self.assertEqual(first["Aki Liu"], second["Aki Liu"])
        self.assertEqual(first["Bob Smith"], second["Bob Smith"])
        self.assertEqual(len(registry.people()), 3)

    def test_adopt_reports_names_it_refused_rather_than_dropping_them(self):
        registry = self.registry()
        mapping, rejected = registry.adopt_reporting(["Aki Liu", "Speaker 2", "TBD"])
        self.assertEqual(list(mapping), ["Aki Liu"])
        self.assertEqual(sorted(name for name, _ in rejected), ["Speaker 2", "TBD"])

    def test_adopt_writes_nothing_when_every_name_is_refused(self):
        registry = self.registry()
        mapping, rejected = registry.adopt_reporting(["Speaker 2"])
        self.assertEqual(mapping, {})
        self.assertEqual(len(rejected), 1)
        self.assertFalse(self.registry_path.exists())


class SharedPrimitiveTests(unittest.TestCase):
    """`voice_identity` and `person_identity` must agree on what a person id is.

    The two modules were written in parallel and each grew its own copy of the
    person-id primitives. They are consolidated onto ``person_identity`` now,
    and these tests pin the two things that consolidation could plausibly have
    broken: the agreement itself, and the *sentinels*, which differ on purpose.

    They also pin a behavioural discrepancy the consolidation exposed. The old
    ``person_id_from_note`` unquoted with ``.strip('"').strip("'")``, which
    removes any run of quote characters from either end and does not require
    them to balance -- so ``person_id: "<uuid>`` (one stray quote, no closing
    one) was accepted. ``read_person_id`` uses the shared ``_fm_plain`` helper,
    which strips exactly one *matching* pair and rejects the rest. The stricter
    reading wins: this value is used to build a filename in the encrypted
    voiceprint store, and the module whose docstring claims to be "strict on
    purpose" was in fact the lax one.
    """

    UUID = "2f1c1a4e-0000-4000-8000-000000000000"

    def _note(self, rendered):
        return f"---\ntype: person\nperson_id: {rendered}\n---\n\nbody\n"

    def test_both_modules_share_one_definition_of_a_person_id(self):
        self.assertIs(voice_identity.is_person_id, person_identity.is_person_id)
        self.assertEqual(voice_identity.PERSON_ID_KEY,
                         person_identity.PERSON_ID_KEY)

    def test_well_formed_quoting_reads_identically_in_both_modules(self):
        for rendered in (self.UUID, f'"{self.UUID}"', f"'{self.UUID}'"):
            with self.subTest(rendered=rendered):
                text = self._note(rendered)
                self.assertEqual(voice_identity.person_id_from_note(text),
                                 self.UUID)
                self.assertEqual(person_identity.read_person_id(text),
                                 self.UUID)

    def test_unbalanced_quoting_is_refused_by_both_modules(self):
        """The pinned discrepancy: these four were accepted by the old reader."""
        for rendered in (f"\"'{self.UUID}'\"",
                         f'""{self.UUID}""',
                         f'"{self.UUID}',
                         f'{self.UUID}"'):
            with self.subTest(rendered=rendered):
                text = self._note(rendered)
                self.assertIsNone(voice_identity.person_id_from_note(text))
                self.assertEqual(person_identity.read_person_id(text), "")

    def test_each_module_keeps_its_own_absence_sentinel(self):
        """None and '' are interchangeable in a truthiness test and not in an
        `is None` test; both call sites depend on their own."""
        for text in ("# no frontmatter\n", "---\n---\n",
                     self._note("nope"), self._note('"../../etc/passwd"')):
            with self.subTest(text=text):
                self.assertIsNone(voice_identity.person_id_from_note(text))
                self.assertEqual(person_identity.read_person_id(text), "")

    def test_a_present_valid_id_is_returned_by_both_not_a_sentinel(self):
        text = self._note(f'"{self.UUID}"')
        self.assertIsNotNone(voice_identity.person_id_from_note(text))
        self.assertNotEqual(person_identity.read_person_id(text), "")

    def test_the_two_stamping_entry_points_write_identical_bytes(self):
        """The on-disk format must not depend on which module stamped it."""
        text = "---\ntitle: \"Aki\"\ncustom: keep me\n---\n\nbody\n"
        self.assertEqual(voice_identity.apply_person_id(text, self.UUID),
                         person_identity.stamp_person_id(text, self.UUID))

    def test_a_note_stamped_by_either_module_is_read_by_the_other(self):
        text = "---\ntitle: \"Aki\"\n---\n\nbody\n"
        stamped = voice_identity.apply_person_id(text, self.UUID)
        self.assertEqual(person_identity.read_person_id(stamped), self.UUID)
        ensured, minted = person_identity.ensure_person_id(text)
        self.assertEqual(voice_identity.person_id_from_note(ensured), minted)

    def test_ensure_stamps_the_same_quoted_scalar_the_voice_side_writes(self):
        ensured, minted = person_identity.ensure_person_id("# Aki\n")
        self.assertIn(f'person_id: "{minted}"', ensured)

    def test_both_validators_refuse_the_same_junk(self):
        for junk in ("not-a-uuid", "", None, 7,
                     self.UUID.upper(), f" {self.UUID} "):
            with self.subTest(junk=junk):
                self.assertFalse(voice_identity.is_person_id(junk))
                self.assertFalse(person_identity.is_person_id(junk))
                with self.assertRaises(PermanentError):
                    voice_identity.validate_person_id(junk)
                with self.assertRaises(PermanentError):
                    person_identity.validate_person_id(junk)


@unittest.skipUnless(voice_crypto.available(), "no vetted AEAD backend on this platform")
class HandEditedNoteOrphanTests(unittest.TestCase):
    """A hand-edited person note must not orphan the sealed voiceprint.

    This is an end-to-end property, not a unit one, and it only shows up when
    three facts are put together:

    * ``people_store.apply_person_note_update`` calls ``ensure_person_id`` on
      **every** voiceprint store -- routine, not exotic;
    * ``voice_store.path_for`` names the sealed record ``<person_id>.vpr.enc``,
      one file per id; and
    * ``ensure_person_id`` mints a fresh id whenever the note's id does not
      read back.

    So a note whose ``person_id`` is merely *quoted badly* -- an unbalanced
    quote survives a hand-edit, which is the entire premise of an
    Obsidian-first app -- used to read as absent, get a brand new id minted
    over it, and leave the sealed record under the old id unreachable. The
    user's enrolment silently stops resolving and nothing reports an error.

    ``people_store``'s own docstring states the invariant: the id "is minted
    exactly once and never rewritten, so every later update leaves it stable."
    These tests pin that invariant against the recovery path.
    """

    UUID = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="aimeetings-orphan-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.provider = voice_store.VoiceKeyProvider(
            "com.aimeetings.test", "scratch", backend=_MemoryKeyBackend())

    def _store_a_voiceprint_for(self, person_id):
        store = voice_store.VoiceStore(self.tmp / "voice", self.provider)
        store.put(person_id, {"schema_version": 1,
                              "model_version": "wespeaker-v2",
                              "name": "Aki Liu"})
        return store

    def _note(self, rendered):
        return (f"---\ntype: person\nperson_id: {rendered}\n"
                f"tags: [person]\n---\n\n# Aki Liu\n")

    def test_a_badly_quoted_id_is_recovered_not_reminted(self):
        """The regression: an unbalanced quote must not orphan the record."""
        store = self._store_a_voiceprint_for(self.UUID)
        self.assertTrue(store.has(self.UUID))
        for rendered in (f'"{self.UUID}',
                         f'{self.UUID}"',
                         f'""{self.UUID}""',
                         f"\"'{self.UUID}'\"",
                         f"  {self.UUID}  "):
            with self.subTest(rendered=rendered):
                updated = people_store.apply_person_note_update(
                    self._note(rendered),
                    voiceprint_ref="voice/aki.vpr.enc",
                    confirmed_count=1,
                    last_meeting=None,
                    footprint=None,
                )
                self.assertEqual(
                    person_identity.read_person_id(updated), self.UUID,
                    "a hand-edited note was given a NEW person_id, orphaning "
                    "the sealed voiceprint under the old one")
                self.assertTrue(
                    store.has(person_identity.read_person_id(updated)),
                    "the sealed record is no longer reachable from the note")

    def test_recovery_normalises_the_note_so_it_cannot_re_trigger(self):
        """Self-healing: the crooked quoting is rewritten canonically."""
        updated = people_store.apply_person_note_update(
            self._note(f'"{self.UUID}'),
            voiceprint_ref="voice/aki.vpr.enc",
            confirmed_count=1, last_meeting=None, footprint=None,
        )
        self.assertIn(f'person_id: "{self.UUID}"', updated)
        again, got = person_identity.ensure_person_id(updated)
        self.assertEqual(got, self.UUID)
        self.assertEqual(again, updated)

    def test_recovery_preserves_the_users_other_frontmatter(self):
        updated = people_store.apply_person_note_update(
            self._note(f'"{self.UUID}'),
            voiceprint_ref="voice/aki.vpr.enc",
            confirmed_count=1, last_meeting=None, footprint=None,
        )
        self.assertIn("type: person", updated)
        self.assertIn("tags: [person]", updated)
        self.assertIn("# Aki Liu", updated)

    def test_genuine_garbage_still_mints_because_nothing_can_be_orphaned(self):
        """Pins the complement, and why it is safe.

        A sealed record's filename is a *validated* canonical UUIDv4, so a
        value that contains no UUID at all can never name an existing record.
        There is nothing to orphan, so minting stays the right answer here --
        and PR #52 already pinned that behaviour in
        ``test_ensure_person_id_replaces_a_corrupt_id_rather_than_trusting_it``.
        """
        for rendered in ('"nonsense"', '"../../etc/passwd"', '""'):
            with self.subTest(rendered=rendered):
                updated = people_store.apply_person_note_update(
                    self._note(rendered),
                    voiceprint_ref="voice/aki.vpr.enc",
                    confirmed_count=1, last_meeting=None, footprint=None,
                )
                minted = person_identity.read_person_id(updated)
                self.assertTrue(person_identity.is_person_id(minted))
                self.assertNotEqual(minted, self.UUID)

    def test_an_uppercase_id_is_recovered_not_reminted(self):
        """Case is rendering, not value -- and the orphaning is identical.

        RFC 4122 defines UUIDs as case-insensitive on input and lowercase only
        on output, so ``3F2504E0-...`` and ``3f2504e0-...`` are the same UUID
        written two ways, exactly as ``"'<uuid>'"`` and ``<uuid>`` are the same
        id punctuated two ways.

        There is no ambiguity to resolve wrongly: ``validate_person_id``
        refuses an uppercase id, so a sealed record can never be *named*
        uppercase, so recovery can only ever land on the lowercase record that
        actually exists. And uppercase is not exotic in a two-platform app --
        Windows tooling emits uppercase GUIDs by habit.
        """
        store = self._store_a_voiceprint_for(self.UUID)
        upper = self.UUID.upper()
        mixed = "3F2504e0-4F89-41d3-9A0c-0305E82C3301"
        for rendered in (f'"{upper}"', f'"{mixed}"', f'"{upper}',
                         f'""{upper}""', f"  {upper}  "):
            with self.subTest(rendered=rendered):
                updated = people_store.apply_person_note_update(
                    self._note(rendered),
                    voiceprint_ref="voice/aki.vpr.enc",
                    confirmed_count=1, last_meeting=None, footprint=None,
                )
                self.assertEqual(
                    person_identity.read_person_id(updated), self.UUID,
                    "an uppercase id was re-minted, orphaning the sealed "
                    "voiceprint stored under its lowercase name")
                self.assertTrue(store.has(person_identity.read_person_id(updated)))

    def test_case_recovery_normalises_to_lowercase_in_the_note(self):
        updated = people_store.apply_person_note_update(
            self._note(f'"{self.UUID.upper()}"'),
            voiceprint_ref="voice/aki.vpr.enc",
            confirmed_count=1, last_meeting=None, footprint=None,
        )
        self.assertIn(f'person_id: "{self.UUID}"', updated)
        self.assertNotIn(self.UUID.upper(), updated)
        again, got = person_identity.ensure_person_id(updated)
        self.assertEqual(got, self.UUID)
        self.assertEqual(again, updated)

    def test_case_normalisation_does_not_widen_the_prose_guard(self):
        """Lowercasing must not turn a sentence into a recoverable id."""
        for rendered in (f"see {self.UUID.upper()} for details",
                         f"SEE {self.UUID} FOR DETAILS",
                         f"{self.UUID.upper()} and more"):
            with self.subTest(rendered=rendered):
                text = self._note(rendered)
                self.assertEqual(person_identity.recover_person_id(text), "")
                _updated, minted = person_identity.ensure_person_id(text)
                self.assertNotEqual(minted, self.UUID)

    def test_recovery_does_not_invent_an_id_from_surrounding_prose(self):
        """Quoting damage is repaired; a sentence mentioning a UUID is not.

        Recovery tolerates *how the value was written*, never *what else the
        line says* -- otherwise a note reading ``person_id: see <uuid>`` would
        silently adopt somebody else's identity.
        """
        text = self._note(f"see {self.UUID} for details")
        self.assertEqual(person_identity.recover_person_id(text), "")
        updated, minted = person_identity.ensure_person_id(text)
        self.assertNotEqual(minted, self.UUID)


class _MemoryKeyBackend:
    """In-memory keychain stand-in. No real Keychain is touched."""

    def __init__(self):
        self._items = {}

    def get_secret(self, service, account):
        return self._items.get((service, account))

    def set_secret(self, service, account, secret):
        self._items[(service, account)] = secret

    def delete_secret(self, service, account):
        return self._items.pop((service, account), None) is not None


if __name__ == "__main__":
    unittest.main()
