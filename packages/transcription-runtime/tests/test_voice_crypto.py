"""AEAD used by the encrypted voice store.

These tests do two different jobs and both matter:

* the *known-answer* tests pin the backend against the published AES-GCM
  vectors, so "it round-trips" can never be mistaken for "it is correct";
* the *negative* tests pin the failure mode, because an AEAD that decrypts a
  tampered blob is worse than no encryption at all.

Nothing here touches the user's keychain, vault, or any real embedding.
"""

from __future__ import annotations

import binascii
import unittest

from transcription_queue import voice_crypto


def _h(text: str) -> bytes:
    return binascii.unhexlify(text)


# The canonical AES-256-GCM vectors from McGrew & Viega, "The Galois/Counter
# Mode of Operation", also carried in NIST's GCM validation set. Cases 13, 14
# and 16 cover empty plaintext, a single block with no AAD, and a multi-block
# plaintext with additional authenticated data.
AES_256_GCM_VECTORS = [
    {
        "name": "case13_empty",
        "key": "00" * 32,
        "iv": "00" * 12,
        "aad": "",
        "pt": "",
        "ct": "",
        "tag": "530f8afbc74536b9a963b4f1c4cb738b",
    },
    {
        "name": "case14_one_block",
        "key": "00" * 32,
        "iv": "00" * 12,
        "aad": "",
        "pt": "00" * 16,
        "ct": "cea7403d4d606b6e074ec5d3baf39d18",
        "tag": "d0d1c8a799996bf0265b98b5d48ab919",
    },
    {
        "name": "case16_aad",
        "key": "feffe9928665731c6d6a8f9467308308"
               "feffe9928665731c6d6a8f9467308308",
        "iv": "cafebabefacedbaddecaf888",
        "aad": "feedfacedeadbeeffeedfacedeadbeefabaddad2",
        "pt": "d9313225f88406e5a55909c5aff5269a86a7a9531534f7da2e4c303d8a318a72"
              "1c3c0c95956809532fcf0e2449a6b525b16aedf5aa0de657ba637b39",
        "ct": "522dc1f099567d07f47f37a32a84427d643a8cdcbfe5c0c97598a2bd2555d1aa"
              "8cb08e48590dbb3da7b08b1056828838c5f61e6393ba7a0abcc9f662",
        "tag": "76fc6ece0f4e1768cddf8853bb2d551b",
    },
]


@unittest.skipUnless(voice_crypto.available(), "no vetted AEAD backend on this platform")
class VoiceCryptoKnownAnswerTests(unittest.TestCase):
    """The backend must be real AES-256-GCM, not merely self-consistent."""

    def test_matches_published_aes_256_gcm_vectors(self):
        for vector in AES_256_GCM_VECTORS:
            with self.subTest(vector["name"]):
                ciphertext, tag = voice_crypto.aes_gcm_encrypt(
                    _h(vector["key"]), _h(vector["iv"]),
                    _h(vector["aad"]), _h(vector["pt"]))
                self.assertEqual(binascii.hexlify(ciphertext).decode(), vector["ct"])
                self.assertEqual(binascii.hexlify(tag).decode(), vector["tag"])

    def test_decrypt_reproduces_published_plaintext(self):
        for vector in AES_256_GCM_VECTORS:
            with self.subTest(vector["name"]):
                plaintext = voice_crypto.aes_gcm_decrypt(
                    _h(vector["key"]), _h(vector["iv"]), _h(vector["aad"]),
                    _h(vector["ct"]), _h(vector["tag"]))
                self.assertEqual(binascii.hexlify(plaintext).decode(), vector["pt"])


@unittest.skipUnless(voice_crypto.available(), "no vetted AEAD backend on this platform")
class SealOpenTests(unittest.TestCase):

    KEY = bytes(range(32))

    def test_seal_open_round_trip(self):
        blob = voice_crypto.seal(self.KEY, b"embedding-bytes", b"person:abc")
        self.assertEqual(voice_crypto.open_sealed(self.KEY, blob, b"person:abc"),
                         b"embedding-bytes")

    def test_sealed_blob_does_not_contain_plaintext(self):
        secret = b"this-is-a-voiceprint-vector"
        blob = voice_crypto.seal(self.KEY, secret, b"person:abc")
        self.assertNotIn(secret, blob)

    def test_nonce_is_not_reused_across_seals(self):
        """Nonce reuse in GCM is catastrophic, so it gets its own test."""
        nonces = set()
        for _ in range(64):
            blob = voice_crypto.seal(self.KEY, b"x", b"person:abc")
            nonces.add(blob[voice_crypto.HEADER_LEN:voice_crypto.HEADER_LEN + 12])
        self.assertEqual(len(nonces), 64)

    def test_wrong_key_is_rejected(self):
        blob = voice_crypto.seal(self.KEY, b"secret", b"person:abc")
        with self.assertRaises(voice_crypto.DecryptionError):
            voice_crypto.open_sealed(bytes(32), blob, b"person:abc")

    def test_wrong_aad_is_rejected(self):
        """A blob stolen from one person's slot must not open in another's."""
        blob = voice_crypto.seal(self.KEY, b"secret", b"person:abc")
        with self.assertRaises(voice_crypto.DecryptionError):
            voice_crypto.open_sealed(self.KEY, blob, b"person:def")

    def test_flipped_ciphertext_bit_is_rejected(self):
        blob = bytearray(voice_crypto.seal(self.KEY, b"secret-payload", b"person:abc"))
        blob[-1] ^= 0x01
        with self.assertRaises(voice_crypto.DecryptionError):
            voice_crypto.open_sealed(self.KEY, bytes(blob), b"person:abc")

    def test_flipped_nonce_bit_is_rejected(self):
        blob = bytearray(voice_crypto.seal(self.KEY, b"secret-payload", b"person:abc"))
        blob[voice_crypto.HEADER_LEN] ^= 0x01
        with self.assertRaises(voice_crypto.DecryptionError):
            voice_crypto.open_sealed(self.KEY, bytes(blob), b"person:abc")

    def test_truncated_blob_is_rejected(self):
        blob = voice_crypto.seal(self.KEY, b"secret-payload", b"person:abc")
        for length in (0, 1, voice_crypto.HEADER_LEN, len(blob) - 1):
            with self.subTest(length=length):
                with self.assertRaises(voice_crypto.DecryptionError):
                    voice_crypto.open_sealed(self.KEY, blob[:length], b"person:abc")

    def test_foreign_magic_is_rejected(self):
        blob = bytearray(voice_crypto.seal(self.KEY, b"secret", b"person:abc"))
        blob[0] = ord("Z")
        with self.assertRaises(voice_crypto.DecryptionError):
            voice_crypto.open_sealed(self.KEY, bytes(blob), b"person:abc")

    def test_short_key_is_refused(self):
        with self.assertRaises(voice_crypto.CryptoError):
            voice_crypto.seal(b"tooshort", b"secret", b"person:abc")


class BackendReportingTests(unittest.TestCase):
    """``available()`` must never lie: callers gate destructive work on it."""

    def test_backend_name_is_reported_when_available(self):
        if voice_crypto.available():
            self.assertIn(voice_crypto.backend_name(),
                          {"commoncrypto", "cryptography"})
        else:
            self.assertEqual(voice_crypto.backend_name(), "")

    def test_random_bytes_are_the_requested_length_and_vary(self):
        first = voice_crypto.random_bytes(32)
        second = voice_crypto.random_bytes(32)
        self.assertEqual(len(first), 32)
        self.assertNotEqual(first, second)


if __name__ == "__main__":
    unittest.main()
