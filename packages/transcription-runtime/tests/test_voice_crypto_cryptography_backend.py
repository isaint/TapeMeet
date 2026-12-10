"""The non-macOS AES-GCM backend, exercised on its own terms.

`tests/test_voice_crypto.py` pins whichever backend happens to be active. On a
Mac that is always CommonCrypto, so the `cryptography` path — the *only* path
Windows and Linux have — was never actually executed by the suite. These tests
force it.

The interesting assertion is not "it round-trips with itself"; it is that the
two backends are **mutually decryptable**. A voiceprint sealed by a Mac and a
voiceprint sealed by a Windows box have to be the same artifact, or the store is
platform-locked and a future cross-machine sync silently loses biometric data
that cannot be regenerated without re-enrolling the person.

`cryptography` is deliberately not installed for the macOS test run (macOS needs
no wheel), so everything here skips cleanly when it is absent. A skip means
"unverified on this machine", never "passed".

Nothing here touches the user's keychain, vault, or any real embedding.
"""

from __future__ import annotations

import binascii
import contextlib
import importlib.util
import unittest
from pathlib import Path
from unittest import mock

from transcription_queue import voice_crypto

_HAS_CRYPTOGRAPHY = voice_crypto._cryptography_aesgcm() is not None
_HAS_COMMONCRYPTO = voice_crypto._load_commoncrypto()


def _published_vectors():
    """Reuse the NIST/McGrew-Viega vectors without re-collecting their tests."""
    path = Path(__file__).with_name("test_voice_crypto.py")
    spec = importlib.util.spec_from_file_location("_voice_crypto_vectors", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.AES_256_GCM_VECTORS


@contextlib.contextmanager
def _forced(backend: str):
    """Pin backend selection for the duration of a test.

    This patches only the two probe helpers, so the production selection logic
    in `backend_name()` is the thing under test rather than being bypassed.
    """
    if backend == "cryptography":
        patch = mock.patch.object(voice_crypto, "_load_commoncrypto", lambda: False)
    elif backend == "commoncrypto":
        patch = mock.patch.object(voice_crypto, "_cryptography_aesgcm", lambda: None)
    else:  # pragma: no cover - programming error in the test itself
        raise AssertionError(f"unknown backend {backend!r}")
    with patch:
        if voice_crypto.backend_name() != backend:
            raise AssertionError(
                f"failed to force the {backend!r} backend; got "
                f"{voice_crypto.backend_name()!r} — this test would otherwise "
                f"pass without exercising the path it claims to cover")
        yield


@unittest.skipUnless(_HAS_CRYPTOGRAPHY, "the 'cryptography' package is not installed")
class CryptographyBackendTests(unittest.TestCase):
    KEY = bytes(range(32))

    def test_backend_selection_falls_through_to_cryptography(self):
        with _forced("cryptography"):
            self.assertTrue(voice_crypto.available())
            self.assertEqual(voice_crypto.backend_name(), "cryptography")

    def test_matches_the_published_aes_256_gcm_vectors(self):
        """Round-tripping proves nothing about correctness; vectors do."""
        with _forced("cryptography"):
            for vector in _published_vectors():
                with self.subTest(vector["name"]):
                    unhex = binascii.unhexlify
                    ciphertext, tag = voice_crypto.aes_gcm_encrypt(
                        unhex(vector["key"]), unhex(vector["iv"]),
                        unhex(vector["aad"]), unhex(vector["pt"]))
                    self.assertEqual(ciphertext, unhex(vector["ct"]))
                    self.assertEqual(tag, unhex(vector["tag"]))
                    self.assertEqual(
                        voice_crypto.aes_gcm_decrypt(
                            unhex(vector["key"]), unhex(vector["iv"]),
                            unhex(vector["aad"]), unhex(vector["ct"]),
                            unhex(vector["tag"])),
                        unhex(vector["pt"]))

    def test_seal_open_round_trip(self):
        with _forced("cryptography"):
            blob = voice_crypto.seal(self.KEY, b"centroid-bytes", b"person:abc")
            self.assertNotIn(b"centroid-bytes", blob)
            self.assertEqual(
                voice_crypto.open_sealed(self.KEY, blob, b"person:abc"),
                b"centroid-bytes")

    def test_wrong_aad_is_rejected(self):
        """A record moved into another person's slot must fail, not decrypt."""
        with _forced("cryptography"):
            blob = voice_crypto.seal(self.KEY, b"centroid-bytes", b"person:abc")
            with self.assertRaises(voice_crypto.DecryptionError):
                voice_crypto.open_sealed(self.KEY, blob, b"person:xyz")

    def test_tampered_ciphertext_is_rejected(self):
        with _forced("cryptography"):
            blob = bytearray(voice_crypto.seal(self.KEY, b"centroid-bytes", b"person:abc"))
            blob[-1] ^= 0x01
            with self.assertRaises(voice_crypto.DecryptionError):
                voice_crypto.open_sealed(self.KEY, bytes(blob), b"person:abc")


@unittest.skipUnless(_HAS_CRYPTOGRAPHY and _HAS_COMMONCRYPTO,
                     "needs both backends present on the same machine")
class CrossBackendCompatibilityTests(unittest.TestCase):
    """Sealed bytes must be portable between macOS and everywhere else."""

    KEY = bytes(range(32))
    AAD = b"person:11111111-2222-4333-8444-555555555555"

    def test_each_backend_opens_the_others_sealed_record(self):
        for sealer, opener in (("commoncrypto", "cryptography"),
                               ("cryptography", "commoncrypto")):
            with self.subTest(sealed_by=sealer, opened_by=opener):
                with _forced(sealer):
                    blob = voice_crypto.seal(self.KEY, b"centroid-bytes", self.AAD)
                with _forced(opener):
                    self.assertEqual(
                        voice_crypto.open_sealed(self.KEY, blob, self.AAD),
                        b"centroid-bytes")

    def test_both_backends_reject_a_foreign_aad_identically(self):
        with _forced("commoncrypto"):
            blob = voice_crypto.seal(self.KEY, b"centroid-bytes", self.AAD)
        for opener in ("commoncrypto", "cryptography"):
            with self.subTest(opened_by=opener), _forced(opener):
                with self.assertRaises(voice_crypto.DecryptionError):
                    voice_crypto.open_sealed(self.KEY, blob, b"person:other")


if __name__ == "__main__":
    unittest.main()
