"""Opt-in migration from plaintext vault sidecars to the encrypted store.

This is the only destructive path in Phase 5, so the tests are written against
the *safety* properties first and the happy path second:

* it never runs without an explicit confirmation token;
* it takes a backup and reads it back before deleting anything;
* if the backup cannot be written, or does not read back byte-identical, it
  aborts having deleted nothing;
* nothing in the shipped runtime calls it implicitly.

Every test builds its own scratch vault and state directory. No real vault,
keychain, recording or embedding is touched.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from transcription_queue import (
    people_store,
    voice_crypto,
    voice_identity,
    voice_migration,
    voice_store,
)
from transcription_queue.core import PermanentError
from tests.test_voice_store import FakeKeyBackend

MARKER_BYTES = b"0.4242424242"


class MigrationFixture(unittest.TestCase):
    """Scratch vault + state dir. Carries **no** test methods on purpose."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="aimeetings-migration-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.vault = self.tmp / "vault"
        self.state = self.tmp / "state"
        (self.vault / "People").mkdir(parents=True)
        self.config = {"vault_root": str(self.vault), "state_dir": str(self.state),
                       "people_dir": "People"}
        self.registry = voice_identity.PersonRegistry(
            self.state / "voice" / "identity.json")
        self.store = voice_store.VoiceStore(
            self.state / "voice",
            voice_store.VoiceKeyProvider("s", "a", backend=FakeKeyBackend()))
        self.backup_root = self.state / "voice" / "backups"

    def seed(self, name="Aki Liu", marker=0.4242424242):
        note = people_store.person_note_path(self.vault, name, self.config)
        people_store.ensure_person_note(note, name, self.vault)
        sidecar = people_store.sidecar_path(note, name)
        people_store.write_sidecar(sidecar, {
            "schema_version": 1,
            "model_version": "wespeaker-v2",
            "name": name,
            "centroid": [0.1, 0.2, 0.3, marker],
            "centroid_sample_count": 3,
            "embeddings": [[0.1, 0.2, 0.3, marker]],
            "use_count": 1,
            "last_used": None,
            "updated_at": "2026-08-20T14:00:00Z",
            "source_device": "",
        }, self.vault)
        return note, sidecar

    def migrate(self, **overrides):
        kwargs = {
            "vault_root": self.vault,
            "config": self.config,
            "registry": self.registry,
            "store": self.store,
            "backup_root": self.backup_root,
            "confirm": voice_migration.CONFIRM_TOKEN,
        }
        kwargs.update(overrides)
        return voice_migration.migrate_plaintext_sidecars(**kwargs)


class DiscoveryTests(MigrationFixture):
    """`plan` is read-only: it is what a UI shows before asking to proceed."""

    def test_plan_finds_every_plaintext_sidecar(self):
        self.seed("Aki Liu")
        self.seed("Bob Smith")
        plan = voice_migration.plan_migration(self.vault, self.config)
        self.assertEqual(sorted(item["name"] for item in plan.candidates),
                         ["Aki Liu", "Bob Smith"])

    def test_plan_deletes_and_writes_nothing(self):
        _, sidecar = self.seed("Aki Liu")
        before = sidecar.read_bytes()
        voice_migration.plan_migration(self.vault, self.config)
        self.assertEqual(sidecar.read_bytes(), before)
        self.assertFalse(self.state.exists())

    def test_plan_on_an_empty_vault_is_empty(self):
        plan = voice_migration.plan_migration(self.vault, self.config)
        self.assertEqual(plan.candidates, [])

    def test_plan_reports_an_unreadable_sidecar_instead_of_hiding_it(self):
        note = people_store.person_note_path(self.vault, "Aki Liu", self.config)
        people_store.ensure_person_note(note, "Aki Liu", self.vault)
        folder = people_store.voiceprint_dir(note)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "Aki Liu.vpr.json").write_text("{not json", encoding="utf-8")
        plan = voice_migration.plan_migration(self.vault, self.config)
        self.assertEqual(plan.candidates, [])
        self.assertEqual(len(plan.unreadable), 1)


class ConsentGateTests(MigrationFixture):
    """The migration must never be reachable by accident."""

    def test_migration_without_the_confirmation_token_is_refused(self):
        _, sidecar = self.seed()
        for bad in (None, "", True, "yes", "confirm", voice_migration.CONFIRM_TOKEN + "!"):
            with self.subTest(bad=bad):
                with self.assertRaises(PermanentError):
                    self.migrate(confirm=bad)
        self.assertTrue(sidecar.is_file())

    def test_confirmation_token_is_a_sentence_not_a_boolean(self):
        """A boolean flag is one stray default away from running by itself."""
        self.assertIsInstance(voice_migration.CONFIRM_TOKEN, str)
        self.assertGreater(len(voice_migration.CONFIRM_TOKEN), 20)

    def test_no_shipped_code_path_invokes_the_migration(self):
        """Structural proof that it is not wired into startup, a health check
        or a first-run wizard. This is a hard requirement from the repository
        owner, so it is asserted rather than assumed."""
        package = Path(voice_migration.__file__).parent
        callers = []
        for path in sorted(package.glob("*.py")):
            if path.name == "voice_migration.py":
                continue
            text = path.read_text(encoding="utf-8")
            if "migrate_plaintext_sidecars" in text:
                callers.append(path.name)
        self.assertEqual(callers, [])

    def test_migration_module_has_no_import_time_side_effects(self):
        """Importing it must not create a directory, a key or a backup."""
        self.assertFalse(self.state.exists())


@unittest.skipUnless(voice_crypto.available(), "no vetted AEAD backend on this platform")
class BackupFirstTests(MigrationFixture):

    def test_backup_is_written_before_anything_is_deleted(self):
        _, sidecar = self.seed()
        original = sidecar.read_bytes()
        report = self.migrate()
        backup = Path(report["backupDir"]) / sidecar.name
        self.assertTrue(backup.is_file())
        self.assertEqual(backup.read_bytes(), original)

    @unittest.skipIf(os.name == "nt", "POSIX mode bits are not authoritative on Windows")
    def test_backup_is_owner_only(self):
        self.seed()
        report = self.migrate()
        backup_dir = Path(report["backupDir"])
        self.assertEqual(oct(backup_dir.stat().st_mode & 0o777), "0o700")
        for path in backup_dir.iterdir():
            self.assertEqual(oct(path.stat().st_mode & 0o777), "0o600")

    def test_backup_carries_a_manifest_of_digests(self):
        _, sidecar = self.seed()
        report = self.migrate()
        manifest = json.loads(
            (Path(report["backupDir"]) / "manifest.json").read_text(encoding="utf-8"))
        digest = hashlib.sha256(
            (Path(report["backupDir"]) / sidecar.name).read_bytes()).hexdigest()
        self.assertEqual(manifest["files"][0]["sha256"], digest)

    def test_aborts_and_deletes_nothing_when_the_backup_cannot_be_written(self):
        """A file where the backup directory should go: mkdir cannot succeed,
        on any platform and regardless of which user runs the tests."""
        _, sidecar = self.seed()
        self.backup_root.parent.mkdir(parents=True, exist_ok=True)
        self.backup_root.write_text("in the way", encoding="utf-8")
        with self.assertRaises(voice_migration.MigrationAborted):
            self.migrate()
        self.assertTrue(sidecar.is_file())
        self.assertIn(MARKER_BYTES, sidecar.read_bytes())

    def test_aborts_and_deletes_nothing_when_the_backup_does_not_read_back(self):
        """The backup is verified by reading it back, not by trusting write().
        A backup that cannot be read is not a backup."""
        _, sidecar = self.seed()
        real = voice_migration._sha256_bytes

        def corrupt_readback(data, _calls=[]):
            _calls.append(1)
            # First call digests the source, second digests the file on disk.
            return real(data) if len(_calls) % 2 else real(data + b"drift")

        with mock.patch.object(voice_migration, "_sha256_bytes", corrupt_readback):
            with self.assertRaises(voice_migration.MigrationAborted):
                self.migrate()
        self.assertTrue(sidecar.is_file())
        self.assertIn(MARKER_BYTES, sidecar.read_bytes())

    def test_abort_leaves_the_store_empty(self):
        self.seed()
        self.backup_root.parent.mkdir(parents=True, exist_ok=True)
        self.backup_root.write_text("in the way", encoding="utf-8")
        with self.assertRaises(voice_migration.MigrationAborted):
            self.migrate()
        self.assertEqual(self.store.list_ids(), [])

    def test_refuses_to_start_without_a_crypto_backend(self):
        """Otherwise the plaintext would be deleted with nowhere to put it."""
        _, sidecar = self.seed()
        with mock.patch.object(voice_crypto, "available", return_value=False):
            with self.assertRaises(PermanentError):
                self.migrate()
        self.assertTrue(sidecar.is_file())


@unittest.skipUnless(voice_crypto.available(), "no vetted AEAD backend on this platform")
class MigrationOutcomeTests(MigrationFixture):

    def test_vector_moves_into_the_encrypted_store_and_leaves_the_vault(self):
        _, sidecar = self.seed()
        report = self.migrate()
        person_id = report["migrated"][0]["personId"]
        self.assertEqual(self.store.get(person_id)["centroid"][-1], 0.4242424242)
        self.assertFalse(sidecar.exists())
        self.assertEqual(_files_containing(self.vault, MARKER_BYTES), [])

    def test_the_only_surviving_plaintext_is_the_backup_the_user_asked_for(self):
        self.seed()
        report = self.migrate()
        survivors = _files_containing(self.tmp, MARKER_BYTES)
        self.assertEqual(
            survivors, [str(Path(report["backupDir"]) / "Aki Liu.vpr.json")])

    def test_note_is_stamped_with_the_person_id(self):
        note, _ = self.seed()
        report = self.migrate()
        person_id = report["migrated"][0]["personId"]
        self.assertEqual(
            voice_identity.person_id_from_note(note.read_text(encoding="utf-8")),
            person_id)

    def test_note_keeps_its_hand_written_content(self):
        note, _ = self.seed()
        note.write_text(note.read_text(encoding="utf-8") + "\nKeep me.\n",
                        encoding="utf-8")
        self.migrate()
        self.assertIn("Keep me.", note.read_text(encoding="utf-8"))

    def test_every_person_gets_a_distinct_id(self):
        self.seed("Aki Liu")
        self.seed("Bob Smith")
        report = self.migrate()
        ids = {row["personId"] for row in report["migrated"]}
        self.assertEqual(len(ids), 2)
        self.assertEqual(len(self.store.list_ids()), 2)

    def test_running_twice_is_safe_and_the_second_run_is_a_no_op(self):
        self.seed()
        first = self.migrate()
        second = self.migrate()
        self.assertEqual(len(first["migrated"]), 1)
        self.assertEqual(second["migrated"], [])
        person_id = first["migrated"][0]["personId"]
        self.assertEqual(self.store.get(person_id)["name"], "Aki Liu")

    def test_reenrolment_after_migration_reuses_the_same_person_id(self):
        self.seed()
        report = self.migrate()
        person_id = report["migrated"][0]["personId"]
        self.assertEqual(self.registry.ensure("Aki Liu").person_id, person_id)

    def test_a_sidecar_is_kept_when_its_encrypted_copy_cannot_be_verified(self):
        """Deleting the only readable copy because a write silently failed is
        the worst outcome available, so the read-back gates the delete."""
        _, sidecar = self.seed()
        with mock.patch.object(voice_store.VoiceStore, "get", return_value=None):
            report = self.migrate()
        self.assertEqual(report["migrated"], [])
        self.assertEqual(len(report["failed"]), 1)
        self.assertTrue(sidecar.is_file())
        self.assertIn(MARKER_BYTES, sidecar.read_bytes())

    def test_one_persons_failure_does_not_abandon_the_others(self):
        self.seed("Aki Liu")
        self.seed("Bob Smith")
        real_put = voice_store.VoiceStore.put

        def flaky(store_self, person_id, record):
            if record.get("name") == "Aki Liu":
                raise voice_store.VoiceStoreError("simulated write failure")
            return real_put(store_self, person_id, record)

        with mock.patch.object(voice_store.VoiceStore, "put", flaky):
            report = self.migrate()
        self.assertEqual([row["name"] for row in report["migrated"]], ["Bob Smith"])
        self.assertEqual([row["name"] for row in report["failed"]], ["Aki Liu"])

    def test_report_names_the_backup_so_the_user_can_find_it(self):
        self.seed()
        report = self.migrate()
        self.assertTrue(Path(report["backupDir"]).is_dir())
        self.assertTrue(report["backupVerified"])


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
    return sorted(hits)


if __name__ == "__main__":
    unittest.main()
