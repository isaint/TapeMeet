"""Consent ledger, and withdrawal that actually erases.

A ledger that records a withdrawal but leaves the biometric data on disk is
worse than no ledger, because it produces paperwork that says the right thing
happened. So the load-bearing test here is `WithdrawalErasureTests`, which
sweeps the whole scratch tree for the vector's bytes after a withdrawal and
asserts there is nothing left anywhere.

Every test builds its own scratch vault and state directory and tears them
down. No real vault, keychain, recording or embedding is touched, and every
vector is synthetic.
"""

from __future__ import annotations

import json
import io
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from transcription_queue import (
    people_store,
    voice_consent,
    voice_crypto,
    voice_identity,
    voice_store,
)
from transcription_queue.core import PermanentError, voice_revocation_tombstone_sweep
from tests.test_voice_store import FakeKeyBackend

MARKER = 0.4242424242
MARKER_BYTES = b"0.4242424242"


class ConsentFixture(unittest.TestCase):
    """Scratch vault + state dir. Carries **no** test methods on purpose."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="aimeetings-consent-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.vault = self.tmp / "vault"
        self.state = self.tmp / "state"
        (self.vault / "People").mkdir(parents=True)
        self.config = {"vault_root": str(self.vault), "state_dir": str(self.state),
                       "people_dir": "People"}
        self.ledger = voice_consent.ConsentLedger(self.state / "voice" / "consent.jsonl")
        self.registry = voice_identity.PersonRegistry(
            self.state / "voice" / "identity.json")
        self.backend = FakeKeyBackend()
        self.store = voice_store.VoiceStore(
            self.state / "voice",
            voice_store.VoiceKeyProvider("s", "a", backend=self.backend))

    def synthetic_record(self, name="Aki Liu"):
        return {
            "schema_version": 1,
            "model_version": "wespeaker-v2",
            "name": name,
            "centroid": [0.1, 0.2, 0.3, MARKER],
            "centroid_sample_count": 3,
            "embeddings": [[0.1, 0.2, 0.3, MARKER]],
            "use_count": 1,
            "last_used": None,
            "updated_at": "2026-08-20T14:00:00Z",
            "source_device": "",
        }

    def seed_legacy_plaintext_sidecar(self, name="Aki Liu"):
        """Reproduce the pre-Phase-5 layout: a plaintext sidecar in the vault."""
        note = people_store.person_note_path(self.vault, name, self.config)
        people_store.ensure_person_note(note, name, self.vault)
        sidecar = people_store.sidecar_path(note, name)
        people_store.write_sidecar(sidecar, self.synthetic_record(name), self.vault)
        return note, sidecar


def _files_containing(root: Path, needle: bytes) -> list[str]:
    hits = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        try:
            if needle in path.read_bytes():
                hits.append(str(path))
        except OSError:
            continue
    return hits


class LedgerAppendTests(ConsentFixture):

    def test_grant_is_recorded_with_scope_and_time(self):
        entry = self.ledger.record_grant(
            "2f1c1a4e-0000-4000-8000-000000000001",
            scope="voice_enrolment", source="macos-onboarding")
        self.assertEqual(entry["action"], "granted")
        self.assertEqual(entry["scope"], "voice_enrolment")
        self.assertEqual(entry["source"], "macos-onboarding")
        self.assertTrue(entry["at"].endswith("Z"))
        self.assertEqual(entry["seq"], 1)

    def test_configured_ledger_path_is_vault_synced_control_state(self):
        path = voice_consent.default_ledger_path(self.config)
        self.assertEqual(path, self.vault / ".aimeetings" / "voice-consent.jsonl")
        self.assertNotIn(str(self.state), str(path))

    def test_withdrawal_is_recorded_after_the_grant(self):
        person = "2f1c1a4e-0000-4000-8000-000000000001"
        self.ledger.record_grant(person, scope="voice_enrolment", source="app")
        entry = self.ledger.record_withdrawal(person, reason="user request")
        self.assertEqual(entry["action"], "withdrawn")
        self.assertEqual(entry["seq"], 2)
        self.assertEqual(self.ledger.status(person), "withdrawn")

    def test_status_is_none_before_any_entry(self):
        self.assertIsNone(self.ledger.status("2f1c1a4e-0000-4000-8000-000000000009"))

    def test_withdrawal_tombstone_dominates_later_grants(self):
        person = "2f1c1a4e-0000-4000-8000-000000000001"
        self.ledger.record_grant(person, scope="voice_enrolment", source="app")
        self.ledger.record_withdrawal(person, reason="changed mind")
        with self.assertRaisesRegex(PermanentError, "enrol as a new person"):
            self.ledger.record_grant(person, scope="voice_enrolment", source="app")
        self.assertEqual(self.ledger.status(person), "withdrawn")
        self.assertEqual([e["action"] for e in self.ledger.history(person)],
                         ["granted", "withdrawn"])

    def test_revoked_old_id_does_not_block_a_fresh_person_id(self):
        """Re-enrolment after revocation must be a new biometric identity, not
        resurrection of the old ciphertext slot."""
        revoked = "2f1c1a4e-0000-4000-8000-000000000001"
        fresh = "2f1c1a4e-0000-4000-8000-000000000002"
        self.ledger.record_grant(revoked, scope="voice_enrolment", source="app")
        self.ledger.record_withdrawal(revoked, reason="changed mind")

        entry = self.ledger.record_grant(
            fresh, scope="voice_enrolment", source="same-human-new-enrolment")

        self.assertEqual(entry["action"], voice_consent.ACTION_GRANTED)
        self.assertEqual(self.ledger.status(revoked), voice_consent.ACTION_WITHDRAWN)
        self.assertEqual(self.ledger.status(fresh), voice_consent.ACTION_GRANTED)

    def test_preexisting_stale_grant_after_withdrawal_does_not_clear_tombstone(self):
        """Older builds may already have appended a grant after a withdrawal.
        Reading the ledger must still treat the withdrawal as effective, or a
        stale synced device could resurrect old ciphertext."""
        person = "2f1c1a4e-0000-4000-8000-000000000001"
        self.ledger.record_grant(person, scope="voice_enrolment", source="app")
        self.ledger.record_withdrawal(person, reason="changed mind")
        self.ledger._append(person, voice_consent.ACTION_GRANTED,  # pylint: disable=protected-access
                            scope="voice_enrolment", source="old-device", note="")
        self.assertEqual(self.ledger.status(person), "withdrawn")
        self.assertTrue(self.ledger.is_revoked(person))

    def test_ledger_holds_no_name_and_no_vector(self):
        """The ledger outlives the person's registry entry, so it must not
        itself become a permanent record of who was enrolled."""
        self.ledger.record_grant("2f1c1a4e-0000-4000-8000-000000000001",
                                 scope="voice_enrolment", source="app")
        raw = (self.state / "voice" / "consent.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("Aki Liu", raw)
        self.assertNotIn("0.4242", raw)
        self.assertEqual(set(json.loads(raw.splitlines()[0])), {
            "seq", "at", "person_id", "action", "scope", "source", "note",
            "prev_hash", "hash"})

    def test_tombstone_carries_only_identity_and_consent_metadata(self):
        person = "2f1c1a4e-0000-4000-8000-000000000001"
        self.ledger.record_withdrawal(person, reason="user request")
        tombstone = self.ledger.tombstones()[person]
        self.assertEqual(tombstone["action"], voice_consent.ACTION_WITHDRAWN)
        self.assertEqual(set(tombstone), {
            "seq", "at", "person_id", "action", "scope", "source", "note",
            "prev_hash", "hash"})
        raw = (self.state / "voice" / "consent.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("Aki Liu", raw)
        self.assertNotIn("0.4242", raw)

    @unittest.skipIf(os.name == "nt", "POSIX mode bits are not authoritative on Windows")
    def test_ledger_file_is_owner_only(self):
        self.ledger.record_grant("2f1c1a4e-0000-4000-8000-000000000001",
                                 scope="voice_enrolment", source="app")
        path = self.state / "voice" / "consent.jsonl"
        self.assertEqual(oct(path.stat().st_mode & 0o777), "0o600")

    def test_a_malformed_person_id_is_refused(self):
        with self.assertRaises(PermanentError):
            self.ledger.record_grant("../evil", scope="voice_enrolment", source="app")

    def test_an_empty_scope_is_refused(self):
        """"Consented to something" is not a consent record."""
        with self.assertRaises(PermanentError):
            self.ledger.record_grant("2f1c1a4e-0000-4000-8000-000000000001",
                                     scope="  ", source="app")


class LedgerIntegrityTests(ConsentFixture):

    PERSON = "2f1c1a4e-0000-4000-8000-000000000001"

    def _seed(self):
        self.ledger.record_grant(self.PERSON, scope="voice_enrolment", source="app")
        self.ledger.record_withdrawal(self.PERSON, reason="user request")
        return self.state / "voice" / "consent.jsonl"

    def test_a_clean_ledger_verifies(self):
        self._seed()
        self.assertTrue(self.ledger.verify())

    def test_entries_are_appended_never_rewritten(self):
        path = self._seed()
        first_line = path.read_text(encoding="utf-8").splitlines()[0]
        self.ledger.record_withdrawal(self.PERSON, reason="still revoked")
        self.assertEqual(path.read_text(encoding="utf-8").splitlines()[0], first_line)

    def test_an_edited_entry_is_detected(self):
        """Hash chaining is what makes "append-only" more than a convention."""
        path = self._seed()
        lines = path.read_text(encoding="utf-8").splitlines()
        entry = json.loads(lines[0])
        entry["scope"] = "everything_forever"
        lines[0] = json.dumps(entry, ensure_ascii=False, sort_keys=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with self.assertRaises(voice_consent.LedgerIntegrityError):
            self.ledger.verify()

    def test_a_removed_entry_is_detected(self):
        path = self._seed()
        lines = path.read_text(encoding="utf-8").splitlines()
        path.write_text(lines[1] + "\n", encoding="utf-8")
        with self.assertRaises(voice_consent.LedgerIntegrityError):
            self.ledger.verify()

    def test_a_reordered_ledger_is_detected(self):
        path = self._seed()
        lines = path.read_text(encoding="utf-8").splitlines()
        path.write_text("\n".join(reversed(lines)) + "\n", encoding="utf-8")
        with self.assertRaises(voice_consent.LedgerIntegrityError):
            self.ledger.verify()

    def test_status_refuses_to_answer_from_a_tampered_ledger(self):
        """Answering "granted" from a ledger somebody edited is exactly the
        failure a consent record exists to prevent."""
        path = self._seed()
        lines = path.read_text(encoding="utf-8").splitlines()
        entry = json.loads(lines[1])
        entry["action"] = voice_consent.ACTION_GRANTED
        lines[1] = json.dumps(entry, ensure_ascii=False, sort_keys=True,
                              separators=(",", ":"))
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with self.assertRaises(voice_consent.LedgerIntegrityError):
            self.ledger.status(self.PERSON)
        with self.assertRaises(voice_consent.LedgerIntegrityError):
            self.ledger.entries()

    def test_appending_onto_a_broken_chain_is_refused(self):
        """Otherwise tampering could be buried under a fresh valid suffix."""
        path = self._seed()
        lines = path.read_text(encoding="utf-8").splitlines()
        entry = json.loads(lines[1])
        entry["note"] = "rewritten"
        lines[1] = json.dumps(entry, ensure_ascii=False, sort_keys=True,
                              separators=(",", ":"))
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with self.assertRaises(voice_consent.LedgerIntegrityError):
            self.ledger.record_grant(self.PERSON, scope="voice_enrolment", source="app")

    def test_truncating_to_a_valid_prefix_is_a_known_blind_spot(self):
        """Documented limitation, asserted so it cannot regress unnoticed.

        A bare hash chain proves nothing was edited or reordered, but a prefix
        of a valid chain is itself a valid chain: an attacker with write access
        who deletes the *last* entries leaves no trace. Detecting that needs an
        anchor the attacker cannot reach (a signed or externally stored head),
        which this slice does not build. Recorded here so the property is not
        mistaken for one the ledger actually has.
        """
        path = self._seed()
        lines = path.read_text(encoding="utf-8").splitlines()
        path.write_text(lines[0] + "\n", encoding="utf-8")
        self.assertTrue(self.ledger.verify())
        self.assertEqual(self.ledger.status(self.PERSON), voice_consent.ACTION_GRANTED)

    def test_a_truncated_final_line_is_detected(self):
        path = self._seed()
        raw = path.read_text(encoding="utf-8")
        path.write_text(raw[:-12], encoding="utf-8")
        with self.assertRaises(voice_consent.LedgerIntegrityError):
            self.ledger.verify()

    def test_missing_ledger_is_empty_not_an_error(self):
        self.assertTrue(self.ledger.verify())
        self.assertEqual(self.ledger.entries(), [])


@unittest.skipUnless(voice_crypto.available(), "no vetted AEAD backend on this platform")
class WithdrawalErasureTests(ConsentFixture):
    """Withdrawal has to be honoured, not merely recorded."""

    def test_withdrawal_erases_the_encrypted_record_from_disk(self):
        person = self.registry.ensure("Aki Liu")
        self.store.put(person.person_id, self.synthetic_record())
        self.ledger.record_grant(person.person_id, scope="voice_enrolment", source="app")

        result = voice_consent.withdraw_consent(
            person.person_id, reason="user request",
            ledger=self.ledger, registry=self.registry, store=self.store,
            vault_root=self.vault, config=self.config)

        self.assertTrue(result["tombstoneWritten"])
        self.assertTrue(result["encryptedRecordDeleted"])
        self.assertFalse(self.store.has(person.person_id))
        self.assertEqual(_files_containing(self.tmp, MARKER_BYTES), [])

    def test_withdrawal_erases_a_legacy_plaintext_sidecar_too(self):
        """The vault sidecar is the copy most likely to have been synced
        somewhere. A withdrawal that only cleaned the new store would leave the
        exposed copy behind."""
        note, sidecar = self.seed_legacy_plaintext_sidecar()
        self.assertTrue(sidecar.is_file())
        self.assertNotEqual(_files_containing(self.tmp, MARKER_BYTES), [])
        person = self.registry.ensure("Aki Liu")

        result = voice_consent.withdraw_consent(
            person.person_id, reason="user request",
            ledger=self.ledger, registry=self.registry, store=self.store,
            vault_root=self.vault, config=self.config)

        self.assertTrue(result["plaintextSidecarsDeleted"])
        self.assertFalse(sidecar.exists())
        self.assertEqual(_files_containing(self.tmp, MARKER_BYTES), [])

    def test_withdrawal_erases_both_copies_at_once(self):
        note, sidecar = self.seed_legacy_plaintext_sidecar()
        person = self.registry.ensure("Aki Liu")
        self.store.put(person.person_id, self.synthetic_record())

        voice_consent.withdraw_consent(
            person.person_id, reason="user request",
            ledger=self.ledger, registry=self.registry, store=self.store,
            vault_root=self.vault, config=self.config)

        self.assertEqual(_files_containing(self.tmp, MARKER_BYTES), [])

    def test_withdrawal_keeps_the_hand_written_note_but_drops_the_link(self):
        note, _ = self.seed_legacy_plaintext_sidecar()
        note.write_text(
            note.read_text(encoding="utf-8") + "\nHand written, keep me.\n",
            encoding="utf-8")
        person = self.registry.ensure("Aki Liu")

        voice_consent.withdraw_consent(
            person.person_id, reason="user request",
            ledger=self.ledger, registry=self.registry, store=self.store,
            vault_root=self.vault, config=self.config)

        text = note.read_text(encoding="utf-8")
        self.assertIn("Hand written, keep me.", text)
        self.assertNotIn("voiceprint:", text)

    def test_withdrawal_is_recorded_in_the_ledger(self):
        person = self.registry.ensure("Aki Liu")
        self.ledger.record_grant(person.person_id, scope="voice_enrolment", source="app")
        voice_consent.withdraw_consent(
            person.person_id, reason="user request",
            ledger=self.ledger, registry=self.registry, store=self.store,
            vault_root=self.vault, config=self.config)
        self.assertEqual(self.ledger.status(person.person_id), "withdrawn")
        self.assertTrue(self.ledger.verify())

    def test_withdrawal_forgets_the_identity_so_no_enrolment_record_remains(self):
        person = self.registry.ensure("Aki Liu")
        self.store.put(person.person_id, self.synthetic_record())
        voice_consent.withdraw_consent(
            person.person_id, reason="user request",
            ledger=self.ledger, registry=self.registry, store=self.store,
            vault_root=self.vault, config=self.config)
        self.assertIsNone(self.registry.resolve("Aki Liu"))
        self.assertNotIn("Aki Liu",
                         (self.state / "voice" / "identity.json").read_text("utf-8"))

    def test_withdrawal_of_a_person_with_nothing_stored_still_records_it(self):
        """A withdrawal must be recorded even when there is nothing to erase,
        so a later re-enrolment cannot claim consent was never revoked."""
        person = self.registry.ensure("Aki Liu")
        result = voice_consent.withdraw_consent(
            person.person_id, reason="pre-emptive",
            ledger=self.ledger, registry=self.registry, store=self.store,
            vault_root=self.vault, config=self.config)
        self.assertFalse(result["encryptedRecordDeleted"])
        self.assertFalse(result["plaintextSidecarsDeleted"])
        self.assertEqual(self.ledger.status(person.person_id), "withdrawn")

    def test_withdrawal_leaves_other_people_untouched(self):
        aki = self.registry.ensure("Aki Liu")
        bob = self.registry.ensure("Bob Smith")
        self.store.put(aki.person_id, self.synthetic_record("Aki Liu"))
        self.store.put(bob.person_id, self.synthetic_record("Bob Smith"))

        voice_consent.withdraw_consent(
            aki.person_id, reason="user request",
            ledger=self.ledger, registry=self.registry, store=self.store,
            vault_root=self.vault, config=self.config)

        self.assertTrue(self.store.has(bob.person_id))
        self.assertEqual(self.store.get(bob.person_id)["name"], "Bob Smith")
        self.assertEqual(self.registry.resolve("Bob Smith").person_id, bob.person_id)

    def test_withdrawal_of_an_unknown_id_is_refused(self):
        with self.assertRaises(PermanentError):
            voice_consent.withdraw_consent(
                "not-a-uuid", reason="x",
                ledger=self.ledger, registry=self.registry, store=self.store,
                vault_root=self.vault, config=self.config)

    def test_synced_tombstone_deletes_another_devices_local_ciphertext(self):
        """The vault ledger is the cross-device signal; each machine has its
        own encrypted store. When device B comes online after device A revoked,
        B must delete its local ciphertext even though the file never lived in
        the shared vault."""
        shared_ledger = voice_consent.ConsentLedger(self.vault / ".aimeetings" / "voice-consent.jsonl")
        device_a_registry = voice_identity.PersonRegistry(self.state / "device-a" / "identity.json")
        person = device_a_registry.ensure("Aki Liu")
        shared_ledger.record_grant(person.person_id, scope="voice_enrolment", source="device-a")

        device_b_state = self.tmp / "device-b-state"
        device_b_store = voice_store.VoiceStore(
            device_b_state / "voice",
            voice_store.VoiceKeyProvider("s2", "a2", backend=FakeKeyBackend()))
        device_b_store.put(person.person_id, self.synthetic_record())
        self.assertTrue(device_b_store.has(person.person_id))

        voice_consent.withdraw_consent(
            person.person_id, reason="user request",
            ledger=shared_ledger, registry=device_a_registry, store=self.store,
            vault_root=self.vault, config=self.config)

        device_b_config = {
            "vault_root": str(self.vault),
            "state_dir": str(device_b_state),
            "people_dir": "People",
        }
        result = voice_revocation_tombstone_sweep(device_b_config)
        self.assertEqual(result["tombstonesObserved"], 1)
        self.assertEqual(result["encryptedRecordsDeleted"], 1)
        self.assertEqual(result["encryptedRecordErrors"], [])
        self.assertFalse(device_b_store.has(person.person_id))
        self.assertEqual(_files_containing(device_b_state, MARKER_BYTES), [])

        again = voice_revocation_tombstone_sweep(device_b_config)
        self.assertEqual(again["tombstonesObserved"], 1)
        self.assertEqual(again["encryptedRecordsDeleted"], 0)

    def test_startup_sweep_is_a_fast_noop_before_any_consent_ledger_exists(self):
        result = voice_revocation_tombstone_sweep(self.config)
        self.assertEqual(result["tombstonesObserved"], 0)
        self.assertNotIn("error", result)

    def test_startup_sweep_reports_bad_ledger_without_taking_down_worker(self):
        ledger = voice_consent.default_ledger_path(self.config)
        ledger.parent.mkdir(parents=True)
        ledger.write_text("{not json\n", encoding="utf-8")
        stderr = io.StringIO()

        result = voice_revocation_tombstone_sweep(self.config, stderr=stderr)

        self.assertEqual(result["encryptedRecordsDeleted"], 0)
        self.assertIn("error", result)
        self.assertIn("LedgerIntegrityError", result["error"])
        self.assertIn("LedgerIntegrityError", stderr.getvalue())

    def test_startup_sweep_reports_store_lock_without_taking_down_worker(self):
        person_id = "2f1c1a4e-0000-4000-8000-000000000001"
        ledger = voice_consent.ConsentLedger(voice_consent.default_ledger_path(self.config))
        ledger.record_withdrawal(person_id, reason="user request")

        with mock.patch.object(
            voice_store.VoiceStore, "delete",
            side_effect=voice_store.VoiceStoreError("store is locked"),
        ):
            result = voice_revocation_tombstone_sweep(self.config)

        self.assertEqual(result["tombstonesObserved"], 1)
        self.assertEqual(result["encryptedRecordsDeleted"], 0)
        self.assertEqual(result["encryptedRecordErrors"], [person_id])
        self.assertNotIn("error", result)

    def test_synced_tombstone_forgets_local_registry_without_vectors(self):
        shared_ledger = voice_consent.ConsentLedger(self.vault / ".aimeetings" / "voice-consent.jsonl")
        person = self.registry.ensure("Aki Liu")
        self.store.put(person.person_id, self.synthetic_record())
        shared_ledger.record_withdrawal(person.person_id, reason="user request")

        result = voice_consent.apply_revocation_tombstones(
            ledger=shared_ledger, store=self.store, registry=self.registry,
            vault_root=self.vault, config=self.config)

        self.assertEqual(result["encryptedRecordsDeleted"], 1)
        self.assertEqual(result["identitiesForgotten"], 1)
        self.assertIsNone(self.registry.get(person.person_id))


if __name__ == "__main__":
    unittest.main()
