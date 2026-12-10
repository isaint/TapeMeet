"""The OS-protected encrypted voice store.

Two safety rules govern this file and they are not negotiable:

* **No test touches the real keychain.** The macOS backend is exercised only
  through an injected fake; the one test that concerns the real backend asserts
  which backend is *selected*, without calling it.
* **No test touches a real vault or a real embedding.** Every test builds a
  scratch directory and tears it down, and every vector is synthetic.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from transcription_queue import voice_crypto, voice_store
from transcription_queue.core import PermanentError

#: Named here so every backend-trust test reads as one question asked of one
#: rule, rather than a private name repeated eight times.
_trusted = voice_store._keyring_is_trusted


def _fake_keyring_module(resolved: object):
    """A stand-in for the `keyring` package that resolves to `resolved`.

    The real package may not be installed on the developer's machine — it is a
    `win32`-only dependency — and where it *is* installed, calling its
    `get_keyring()` would consult the user's own credential store.
    """
    return type("keyring", (), {"get_keyring": staticmethod(lambda: resolved)})


@contextlib.contextmanager
def _installed(module):
    """Make `import keyring` inside `default_key_backend` find `module`."""
    previous = sys.modules.get("keyring")
    sys.modules["keyring"] = module
    try:
        yield
    finally:
        if previous is None:
            del sys.modules["keyring"]
        else:
            sys.modules["keyring"] = previous


@contextlib.contextmanager
def _no_mac_keychain():
    """Force the platform branch to decline, so the `keyring` path is reached
    on any host instead of only on the one platform that does not use it."""
    original = voice_store.MacKeychainBackend

    def unavailable(*_args, **_kwargs):
        raise OSError("Security.framework is unavailable in this test")

    voice_store.MacKeychainBackend = unavailable
    try:
        yield
    finally:
        voice_store.MacKeychainBackend = original


class FakeKeyBackend:
    """Stands in for the OS keychain. Records calls so the provider's
    create-once behaviour can be asserted rather than assumed."""

    def __init__(self):
        self.items: dict[tuple[str, str], str] = {}
        self.set_calls = 0

    def get_secret(self, service, account):
        return self.items.get((service, account))

    def set_secret(self, service, account, secret):
        self.set_calls += 1
        self.items[(service, account)] = secret

    def delete_secret(self, service, account):
        return self.items.pop((service, account), None) is not None


class HostileKeyBackend:
    """A keychain that hands back junk, which is what a corrupted or
    third-party-overwritten keychain item looks like."""

    def __init__(self, value):
        self.value = value

    def get_secret(self, service, account):
        return self.value

    def set_secret(self, service, account, secret):
        raise AssertionError("must not overwrite an existing keychain item")

    def delete_secret(self, service, account):
        return False


class StoreFixture(unittest.TestCase):
    """Scratch fixture with **no** test methods, so subclassing it cannot
    silently re-run somebody else's suite."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="aimeetings-voicestore-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.backend = FakeKeyBackend()
        self.provider = voice_store.VoiceKeyProvider(
            "com.aimeetings.test", "scratch", backend=self.backend)

    def store(self):
        return voice_store.VoiceStore(self.tmp / "voice", self.provider)

    def record(self, marker=0.4242424242):
        return {
            "schema_version": 1,
            "model_version": "wespeaker-v2",
            "name": "Aki Liu",
            "centroid": [0.1, 0.2, 0.3, marker],
            "centroid_sample_count": 3,
            "embeddings": [[0.1, 0.2, 0.3, marker]],
            "use_count": 2,
            "last_used": None,
            "updated_at": "2026-08-20T14:00:00Z",
            "source_device": "",
        }


PERSON = "2f1c1a4e-0000-4000-8000-000000000001"
OTHER = "2f1c1a4e-0000-4000-8000-000000000002"


class KeyProviderTests(StoreFixture):

    def test_key_is_minted_once_and_reused(self):
        first = self.provider.get_or_create()
        second = self.provider.get_or_create()
        self.assertEqual(first, second)
        self.assertEqual(len(first), voice_crypto.KEY_LEN)
        self.assertEqual(self.backend.set_calls, 1)

    def test_peek_never_mints_a_key(self):
        """Read paths must not create key material as a side effect."""
        self.assertIsNone(self.provider.peek())
        self.assertEqual(self.backend.set_calls, 0)

    def test_key_is_stored_as_text_not_raw_bytes(self):
        key = self.provider.get_or_create()
        stored = self.backend.items[("com.aimeetings.test", "scratch")]
        self.assertIsInstance(stored, str)
        self.assertNotIn("\x00", stored)
        self.assertEqual(voice_store._decode_key(stored), key)

    def test_a_corrupt_keychain_item_is_an_error_not_a_new_key(self):
        """Minting a replacement would make every stored record undecryptable
        while looking like success."""
        for junk in ("", "not base64!!", "AAAA"):
            with self.subTest(junk=junk):
                provider = voice_store.VoiceKeyProvider(
                    "s", "a", backend=HostileKeyBackend(junk))
                with self.assertRaises(voice_store.VoiceStoreError):
                    provider.get_or_create()

    def test_destroy_removes_the_key(self):
        self.provider.get_or_create()
        self.assertTrue(self.provider.destroy())
        self.assertIsNone(self.provider.peek())

    def test_missing_backend_reports_unavailable_rather_than_degrading(self):
        provider = voice_store.VoiceKeyProvider("s", "a", backend=None)
        self.assertFalse(provider.available())
        with self.assertRaises(voice_store.VoiceStoreError):
            provider.get_or_create()

    @unittest.skipUnless(sys.platform == "darwin", "macOS keychain backend")
    def test_macos_selects_the_security_framework_backend(self):
        """Asserts the *selection*, and deliberately never calls it: invoking
        the real backend from a test would write to the user's login
        keychain."""
        backend = voice_store.default_key_backend()
        self.assertIsNotNone(backend)
        self.assertEqual(type(backend).__name__, "MacKeychainBackend")

    def test_only_a_store_that_actually_protects_the_key_is_trusted(self):
        """`keyring` resolves whatever is installed, and not all of it is safe.

        `keyrings.alt` ships a `PlaintextKeyring` that writes base64 into a
        file in the user's home directory, and it arrives as an ordinary
        transitive dependency of unrelated packages. Trusting it would put the
        key that decrypts everyone's voiceprints on disk in the clear — while
        every other layer here went on reporting that the store was encrypted.
        """
        def backend_from(module: str, name: str = "Keyring"):
            return type(name, (), {"__module__": module})()

        self.assertTrue(_trusted(backend_from("keyring.backends.Windows",
                                              "WinVaultKeyring")))
        self.assertTrue(_trusted(backend_from("keyring.backends.SecretService")))
        self.assertFalse(_trusted(backend_from("keyrings.alt.file",
                                               "PlaintextKeyring")))
        self.assertFalse(_trusted(backend_from("keyring.backends.fail",
                                               "Keyring")))

    def test_a_chain_is_only_as_trustworthy_as_its_weakest_link(self):
        """A chainer delegates to whichever member answers first, and which one
        that is depends on what is installed rather than on anything here."""
        def backend_from(module: str):
            return type("Keyring", (), {"__module__": module})()

        def chain(*members):
            return type("ChainerBackend", (), {
                "__module__": "keyring.backends.chainer",
                "backends": list(members),
            })()

        self.assertTrue(_trusted(chain(backend_from("keyring.backends.Windows"))))
        self.assertFalse(_trusted(chain(backend_from("keyring.backends.Windows"),
                                        backend_from("keyrings.alt.file"))))
        self.assertFalse(_trusted(chain()))

    def test_an_untrusted_backend_costs_the_feature_not_the_secret(self):
        """The store refuses to open rather than degrading to a plaintext key.

        Losing speaker recognition is recoverable. A biometric master key
        written in the clear, by a build that reported success, is not.

        The macOS backend is forced to decline so this exercises the `keyring`
        branch on any host, rather than being a Windows-only test that only
        ever runs where nobody looks at it.
        """
        keyring_module = _fake_keyring_module(
            type("PlaintextKeyring", (), {"__module__": "keyrings.alt.file"})()
        )
        with _no_mac_keychain(), _installed(keyring_module):
            with contextlib.redirect_stderr(io.StringIO()) as noise:
                self.assertIsNone(voice_store.default_key_backend())
        self.assertIn("Credential Manager", noise.getvalue())

    def test_a_credential_manager_backend_is_accepted(self):
        keyring_module = _fake_keyring_module(
            type("WinVaultKeyring", (), {"__module__": "keyring.backends.Windows"})()
        )
        with _no_mac_keychain(), _installed(keyring_module):
            backend = voice_store.default_key_backend()
        self.assertEqual(type(backend).__name__, "KeyringBackend")


@unittest.skipUnless(voice_crypto.available(), "no vetted AEAD backend on this platform")
class VoiceStoreTests(StoreFixture):

    def test_put_then_get_round_trips(self):
        store = self.store()
        store.put(PERSON, self.record())
        self.assertEqual(store.get(PERSON), self.record())

    def test_stored_file_holds_no_plaintext_vector(self):
        """The reason this module exists."""
        store = self.store()
        store.put(PERSON, self.record())
        blob = store.path_for(PERSON).read_bytes()
        self.assertNotIn(b"0.4242424242", blob)
        self.assertNotIn(b"wespeaker", blob)
        self.assertNotIn("Aki Liu".encode("utf-8"), blob)

    def test_store_lives_outside_the_vault(self):
        """A vault is synced, shared and backed up to places the user does not
        control; biometric data must not ride along inside it."""
        vault = self.tmp / "vault"
        vault.mkdir()
        store = voice_store.VoiceStore(self.tmp / "voice", self.provider)
        store.put(PERSON, self.record())
        self.assertFalse(store.path_for(PERSON).is_relative_to(vault))
        self.assertEqual(list(vault.rglob("*")), [])

    @unittest.skipIf(os.name == "nt", "POSIX mode bits are not authoritative on Windows")
    def test_permissions_are_owner_only(self):
        store = self.store()
        store.put(PERSON, self.record())
        self.assertEqual(oct(store.path_for(PERSON).stat().st_mode & 0o777), "0o600")
        self.assertEqual(oct(store.directory.stat().st_mode & 0o777), "0o700")

    def test_records_are_bound_to_their_person(self):
        """A blob moved into another person's slot must be refused, not read.

        Without this an attacker with write access could impersonate anyone by
        copying one file over another.
        """
        store = self.store()
        store.put(PERSON, self.record())
        store.path_for(OTHER).write_bytes(store.path_for(PERSON).read_bytes())
        with self.assertRaises(voice_store.VoiceStoreError):
            store.get(OTHER)

    def test_tampered_record_raises_instead_of_reporting_absence(self):
        """Reporting "no voiceprint" for a corrupt file invites a caller to
        re-enrol over it and lose the original permanently."""
        store = self.store()
        store.put(PERSON, self.record())
        path = store.path_for(PERSON)
        blob = bytearray(path.read_bytes())
        blob[-1] ^= 0x01
        path.write_bytes(bytes(blob))
        with self.assertRaises(voice_store.VoiceStoreError):
            store.get(PERSON)

    def test_get_of_an_unknown_person_is_none(self):
        self.assertIsNone(self.store().get(PERSON))
        self.assertFalse(self.store().has(PERSON))

    def test_put_overwrites_atomically_and_leaves_no_partial(self):
        store = self.store()
        store.put(PERSON, self.record(marker=0.1))
        store.put(PERSON, self.record(marker=0.9))
        self.assertEqual(store.get(PERSON)["centroid"][-1], 0.9)
        leftovers = [p.name for p in store.directory.iterdir()
                     if p.name.startswith(".") or p.name.endswith(".partial")]
        self.assertEqual(leftovers, [])

    def test_list_ids_reports_only_well_formed_records(self):
        store = self.store()
        store.put(PERSON, self.record())
        store.put(OTHER, self.record())
        (store.directory / "not-a-uuid.vpr.enc").write_bytes(b"junk")
        (store.directory / "README.txt").write_bytes(b"junk")
        self.assertEqual(store.list_ids(), sorted([PERSON, OTHER]))

    def test_delete_removes_the_file_and_reports_whether_it_existed(self):
        store = self.store()
        store.put(PERSON, self.record())
        self.assertTrue(store.delete(PERSON))
        self.assertFalse(store.path_for(PERSON).exists())
        self.assertFalse(store.delete(PERSON))

    def test_delete_leaves_no_trace_of_the_vector_on_disk(self):
        store = self.store()
        store.put(PERSON, self.record())
        store.delete(PERSON)
        self.assertEqual(_files_containing(self.tmp, b"0.4242424242"), [])

    def test_a_malformed_person_id_never_becomes_a_path(self):
        store = self.store()
        for bad in ("../escape", "..", "", "a/b", "NOT-A-UUID"):
            with self.subTest(bad=bad):
                with self.assertRaises(PermanentError):
                    store.put(bad, self.record())
                with self.assertRaises(PermanentError):
                    store.get(bad)

    def test_a_case_variant_uuid_never_becomes_a_path(self):
        """The invariant ``person_identity.recover_person_id`` silently depends on.

        Recovery lowercases a hand-edited ``person_id`` and trusts the result to
        name *at most one* record. That holds only while a record can never be
        **named** with non-canonical case — which is enforced here, in a
        different module from the code that relies on it. Nothing in
        ``person_identity.py`` would fail if this stopped being true.

        The malformed/traversal test above does not cover it: every one of its
        subtests is ill-formed input. A maintainer relaxing ``path_for`` to
        accept UUIDs case-insensitively — which sounds principled, since RFC
        4122 does define them that way, and is the very argument that justified
        the recovery fix — keeps all of those subtests green while giving
        recovery a second possible target and letting one person own two
        records. Verified: that relaxation passes the whole 756-test suite
        without this test, and fails it with.
        """
        store = self.store()
        for variant in (PERSON.upper(), PERSON[:2].upper() + PERSON[2:]):
            with self.subTest(variant=variant):
                self.assertNotEqual(
                    variant, PERSON, "the fixture must be a genuine case variant"
                )
                with self.assertRaises(PermanentError):
                    store.put(variant, self.record())
                with self.assertRaises(PermanentError):
                    store.get(variant)

    def test_record_must_be_json_serialisable_mapping(self):
        store = self.store()
        for bad in ([1, 2], "text", None, {"x": {1, 2}}):
            with self.subTest(bad=bad):
                with self.assertRaises(PermanentError):
                    store.put(PERSON, bad)

    def test_destroying_the_key_makes_every_record_unreadable(self):
        """Crypto-erase: the property that makes bulk withdrawal meaningful
        even when the underlying storage cannot be securely overwritten."""
        store = self.store()
        store.put(PERSON, self.record())
        self.provider.destroy()
        fresh = voice_store.VoiceStore(self.tmp / "voice", self.provider)
        with self.assertRaises(voice_store.VoiceStoreError):
            fresh.get(PERSON)


@unittest.skipUnless(voice_crypto.available(), "no vetted AEAD backend on this platform")
class RefusalDiagnosisTests(StoreFixture):
    """The refusals that no test reached, and the one it reached by accident.

    A guard sweep called 10 of this module's `raise` statements inert: severing
    any of them left all 22 tests green. They are not decorative. Every one sits
    on the read or write path for a user's **voiceprint**, which is the most
    sensitive thing this application stores, and each names a *different* cause
    for what a caller otherwise sees as one undifferentiated failure.

    `voice_store.py:373` is the instructive case. It looked covered --
    `test_destroying_the_key_makes_every_record_unreadable` destroys the key and
    asserts `VoiceStoreError` -- but severing it kept that test green, because
    execution then fell through to the authentication failure at `:377`, which
    raises the same class. Measured on a severed copy::

        intact   VoiceStoreError: voice store key is unavailable
        severed  VoiceStoreError: voice record failed authentication

    The type assertion cannot tell those apart, and they mean opposite things:
    one is an expected consequence of crypto-erase or a locked keychain, the
    other says the record was modified. A test that accepts either is why the
    guard read as covered while pinning nothing. These assert on the message for
    that reason, not out of thoroughness.
    """

    NOT_ROOT = os.geteuid() != 0 if hasattr(os, "geteuid") else True
    #: On Windows chmod only sets the read-only attribute, which denies neither
    #: reading, listing nor unlinking, so the refusals below cannot be staged.
    CHMOD_DENIES = os.name != "nt"

    def seal_raw(self, plaintext: bytes, person_id=PERSON) -> Path:
        """Write a record whose *ciphertext is valid* but whose contents are not.

        Sealing with the store's own key is what makes this a test of the JSON
        guards rather than of authentication -- corrupting the file instead
        would stop at `:377` and never reach them.
        """
        store = self.store()
        store._ensure_directory()
        path = store.path_for(person_id)
        key = self.provider.get_or_create()
        path.write_bytes(voice_crypto.seal(key, plaintext, store._aad(person_id)))
        return path

    # --- the shadowed guard ------------------------------------------------

    def test_a_destroyed_key_is_diagnosed_as_missing_not_as_tampering(self):
        store = self.store()
        store.put(PERSON, self.record())
        self.provider.destroy()
        with self.assertRaises(voice_store.VoiceStoreError) as caught:
            self.store().get(PERSON)
        self.assertIn("key is unavailable", str(caught.exception))
        self.assertNotIn(
            "authentication", str(caught.exception),
            "a crypto-erased store reports tampering, which tells the user "
            "their record was modified when in fact their key is gone",
        )

    def test_a_tampered_record_is_still_diagnosed_as_tampering(self):
        """The other side of the pair: the two diagnoses must not collapse."""
        store = self.store()
        path = store.put(PERSON, self.record())
        blob = bytearray(path.read_bytes())
        blob[-1] ^= 0xFF
        path.write_bytes(bytes(blob))
        with self.assertRaises(voice_store.VoiceStoreError) as caught:
            self.store().get(PERSON)
        self.assertIn("authentication", str(caught.exception))

    # --- reads -------------------------------------------------------------

    def test_an_oversized_record_is_refused_before_it_is_decrypted(self):
        """Refused on length alone, so a hostile file cannot spend memory."""
        store = self.store()
        store._ensure_directory()
        store.path_for(PERSON).write_bytes(b"\0" * (voice_store.MAX_RECORD_BYTES + 1))
        with self.assertRaisesRegex(voice_store.VoiceStoreError, "implausibly large"):
            store.get(PERSON)

    def test_a_record_that_decrypts_to_non_json_is_corrupt(self):
        self.seal_raw(b"\xff\xfe not json at all")
        with self.assertRaisesRegex(voice_store.VoiceStoreError, "corrupt"):
            self.store().get(PERSON)

    def test_a_record_that_decrypts_to_a_json_list_is_corrupt(self):
        """Valid JSON of the wrong shape: a separate guard from the one above,
        and the only one that stands between a list and `payload["name"]`."""
        self.seal_raw(b'["not", "a", "mapping"]')
        with self.assertRaisesRegex(voice_store.VoiceStoreError, "corrupt"):
            self.store().get(PERSON)

    @unittest.skipUnless(NOT_ROOT, "root ignores the permission bits under test")
    @unittest.skipUnless(CHMOD_DENIES, "chmod cannot deny access on Windows")
    def test_an_unreadable_record_is_an_error_not_an_absence(self):
        """`get` returns None for a missing record, so an unreadable one must
        not take that path: 'never enrolled' and 'cannot be read' differ."""
        store = self.store()
        path = store.put(PERSON, self.record())
        path.chmod(0o000)
        self.addCleanup(path.chmod, 0o600)
        with self.assertRaisesRegex(voice_store.VoiceStoreError, "unreadable"):
            store.get(PERSON)

    @unittest.skipUnless(NOT_ROOT, "root ignores the permission bits under test")
    @unittest.skipUnless(CHMOD_DENIES, "chmod cannot deny access on Windows")
    def test_an_unlistable_store_is_an_error_not_an_empty_store(self):
        """Same distinction for enumeration, where the empty answer is worse:
        it reads as 'nobody is enrolled' and invites a re-enrolment that would
        write over records that are still there."""
        store = self.store()
        store.put(PERSON, self.record())
        store.directory.chmod(0o000)
        self.addCleanup(store.directory.chmod, 0o700)
        with self.assertRaisesRegex(voice_store.VoiceStoreError, "unreadable"):
            store.list_ids()

    # --- writes ------------------------------------------------------------

    @unittest.skipUnless(NOT_ROOT, "root ignores the permission bits under test")
    def test_a_failed_write_reports_failure_and_leaves_no_partial(self):
        """The obstruction is the *partial* path, not the directory mode.

        `put` calls `_ensure_directory`, which chmods the directory back to
        0o700 before writing -- so making the directory read-only does not fail
        the write, it silently repairs it. Occupying the partial path with a
        directory fails `os.open` deterministically and needs no permissions.
        """
        store = self.store()
        store.put(OTHER, self.record())
        blocked = store.path_for(PERSON)
        partial = blocked.with_name("." + blocked.name + ".partial")
        partial.mkdir()
        self.addCleanup(partial.rmdir)
        with self.assertRaisesRegex(voice_store.VoiceStoreError, "could not be written"):
            store.put(PERSON, self.record())
        self.assertFalse(blocked.exists(), "the record was written after a failed write")
        self.assertEqual(
            [OTHER], store.list_ids(),
            "the failed write disturbed a record belonging to somebody else",
        )

    def test_a_failed_cleanup_cannot_replace_the_diagnosis(self):
        """The consequence of the guard above, at the caller that depends on it.

        `put`'s error path used to call `partial.unlink(missing_ok=True)`
        unguarded, so an unlinkable partial raised `PermissionError` *from the
        handler* and the `VoiceStoreError` was never constructed.
        `voice_migration` catches `(PermanentError, VoiceStoreError)` per
        person and continues; a raw `OSError` walks straight through that and
        ends the whole sweep, so one unwritable record stopped every remaining
        person from being migrated.
        """
        store = self.store()
        store._ensure_directory()
        path = store.path_for(PERSON)
        partial = path.with_name("." + path.name + ".partial")
        partial.mkdir()
        self.addCleanup(partial.rmdir)
        with self.assertRaises(voice_store.VoiceStoreError) as caught:
            store.put(PERSON, self.record())
        self.assertIsInstance(caught.exception.__cause__, OSError)
        self.assertNotIsInstance(
            caught.exception, OSError,
            "VoiceStoreError became an OSError subclass, so this test would "
            "pass even if the raw error escaped untranslated",
        )

    @unittest.skipUnless(NOT_ROOT, "root ignores the permission bits under test")
    @unittest.skipUnless(CHMOD_DENIES, "chmod cannot deny access on Windows")
    def test_a_failed_delete_reports_failure_rather_than_success(self):
        """`delete` returns False for 'there was nothing to remove'. A refused
        unlink must not borrow that answer: the caller would believe a
        withdrawal completed while the record is still on disk."""
        store = self.store()
        store.put(PERSON, self.record())
        store.directory.chmod(0o500)
        self.addCleanup(store.directory.chmod, 0o700)
        with self.assertRaises(voice_store.VoiceStoreError) as caught:
            store.delete(PERSON)
        self.assertIn("could not be deleted", str(caught.exception))
        store.directory.chmod(0o700)
        self.assertTrue(store.has(PERSON), "the record is gone after a refused delete")

    def test_an_oversized_record_is_refused_on_write(self):
        store = self.store()
        with self.assertRaisesRegex(PermanentError, "too large"):
            store.put(PERSON, {"blob": "x" * (voice_store.MAX_RECORD_BYTES + 1024)})
        self.assertFalse(
            store.has(PERSON), "the refused record was written anyway",
        )

    # --- configuration -----------------------------------------------------

    def test_an_unconfigured_state_dir_is_refused_rather_than_guessed(self):
        """Falling back to a default would scatter voiceprints outside the
        location the user configured, which is the one thing this must not do."""
        for config in ({}, {"state_dir": ""}, {"state_dir": None}, None):
            with self.subTest(config=config):
                with self.assertRaisesRegex(PermanentError, "state_dir is not configured"):
                    voice_store.default_voice_dir(config)

    def test_a_configured_state_dir_is_used_verbatim(self):
        """The control: without it, the test above passes if the function
        raises unconditionally."""
        self.assertEqual(
            Path("/tmp/somewhere") / "voice",
            voice_store.default_voice_dir({"state_dir": "/tmp/somewhere"}),
        )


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


if __name__ == "__main__":
    unittest.main()
