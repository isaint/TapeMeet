"""AES-256-GCM for the encrypted voice store.

A voiceprint is biometric data, so the bytes at rest must be both confidential
and *authenticated*: an attacker who can write to the store must not be able to
swap one person's embedding into another person's slot and have it silently
accepted. That is why every sealed blob binds additional authenticated data
naming the record it belongs to, and why a tag mismatch is a hard error rather
than a fallback to plaintext.

No cipher is implemented here. This module is a thin, vetted-backend adapter:

* **CommonCrypto** (``/usr/lib/system/libcommonCrypto.dylib``) — Apple's
  platform crypto, reached through ``ctypes``. This is the default on macOS and
  needs no third-party package, which matters because the runtime is expected to
  work against a stock system ``python3``.
* **cryptography** (``AESGCM``) — the declared dependency everywhere else
  (``sys_platform != 'darwin'``), because no other platform ships an equivalent
  system binding. Hash-locked into the Windows wheelhouse.

Both backends are pinned against the published AES-256-GCM known-answer vectors
in ``tests/test_voice_crypto.py``; "it round-trips with itself" is not accepted
as evidence of correctness. ``tests/test_voice_crypto_cryptography_backend.py``
additionally proves the two are mutually decryptable, so a sealed record is
portable between platforms rather than readable only where it was written.

When neither backend is present, `available()` returns False and every entry
point raises `CryptoError`. Callers must gate on `available()` rather than
degrade to writing plaintext.
"""

from __future__ import annotations

import ctypes
import os
import sys

#: Wire format: ``magic || version || nonce(12) || ciphertext || tag(16)``.
#: The magic and version are covered by the GCM tag (they are fed in as AAD),
#: so an attacker cannot downgrade the version byte without detection.
MAGIC = b"AMVP"
FORMAT_VERSION = 1
HEADER_LEN = len(MAGIC) + 1
NONCE_LEN = 12
TAG_LEN = 16
KEY_LEN = 32


class CryptoError(Exception):
    """The operation could not be attempted (no backend, bad key length)."""


class DecryptionError(CryptoError):
    """The blob did not authenticate. Never treat this as "empty record"."""


# --- CommonCrypto backend ---------------------------------------------------

_CC_ALGORITHM_AES = 0
_CC_SUCCESS = 0

_cc_lib = None
_cc_encrypt = None
_cc_decrypt = None


def _load_commoncrypto() -> bool:
    """Bind the two one-shot GCM entry points, or report that we cannot."""
    global _cc_lib, _cc_encrypt, _cc_decrypt
    if _cc_lib is not None:
        return True
    if sys.platform != "darwin":
        return False
    for candidate in ("/usr/lib/system/libcommonCrypto.dylib", "/usr/lib/libSystem.dylib"):
        try:
            lib = ctypes.CDLL(candidate)
        except OSError:
            continue
        if not (hasattr(lib, "CCCryptorGCMOneshotEncrypt")
                and hasattr(lib, "CCCryptorGCMOneshotDecrypt")):
            continue
        # CCCryptorStatus CCCryptorGCMOneshot{En,De}crypt(
        #     CCAlgorithm, key, keyLen, iv, ivLen, aData, aDataLen,
        #     dataIn, dataInLen, dataOut, tag, tagLen)
        signature = [
            ctypes.c_uint32, ctypes.c_void_p, ctypes.c_size_t,
            ctypes.c_void_p, ctypes.c_size_t,
            ctypes.c_void_p, ctypes.c_size_t,
            ctypes.c_void_p, ctypes.c_size_t,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
        ]
        encrypt = lib.CCCryptorGCMOneshotEncrypt
        encrypt.restype = ctypes.c_int32
        encrypt.argtypes = signature
        decrypt = lib.CCCryptorGCMOneshotDecrypt
        decrypt.restype = ctypes.c_int32
        decrypt.argtypes = signature
        _cc_lib, _cc_encrypt, _cc_decrypt = lib, encrypt, decrypt
        return True
    return False


def _cc_gcm_encrypt(key: bytes, iv: bytes, aad: bytes, plaintext: bytes) -> tuple[bytes, bytes]:
    out = ctypes.create_string_buffer(max(len(plaintext), 1))
    tag = ctypes.create_string_buffer(TAG_LEN)
    status = _cc_encrypt(_CC_ALGORITHM_AES, key, len(key), iv, len(iv),
                         aad, len(aad), plaintext, len(plaintext),
                         out, tag, TAG_LEN)
    if status != _CC_SUCCESS:
        raise CryptoError(f"CommonCrypto GCM encrypt failed ({status})")
    return out.raw[:len(plaintext)], tag.raw


def _cc_gcm_decrypt(key: bytes, iv: bytes, aad: bytes,
                    ciphertext: bytes, tag: bytes) -> bytes:
    out = ctypes.create_string_buffer(max(len(ciphertext), 1))
    # CommonCrypto compares against the caller's tag buffer in place, so the
    # expected tag is copied into a writable buffer rather than passed as a
    # read-only ``bytes`` object.
    tag_buffer = ctypes.create_string_buffer(tag, TAG_LEN)
    status = _cc_decrypt(_CC_ALGORITHM_AES, key, len(key), iv, len(iv),
                         aad, len(aad), ciphertext, len(ciphertext),
                         out, tag_buffer, TAG_LEN)
    if status != _CC_SUCCESS:
        raise DecryptionError("voice record failed authentication")
    # Older CommonCrypto builds report success and hand back the *computed* tag
    # instead of comparing, so the comparison is repeated here in constant time.
    # Getting this wrong turns an AEAD into unauthenticated AES-CTR.
    if not _constant_time_equals(tag_buffer.raw[:TAG_LEN], tag):
        raise DecryptionError("voice record failed authentication")
    return out.raw[:len(ciphertext)]


def _constant_time_equals(left: bytes, right: bytes) -> bool:
    import hmac
    return hmac.compare_digest(left, right)


# --- cryptography backend ---------------------------------------------------

def _cryptography_aesgcm():
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except Exception:
        return None
    return AESGCM


def _lib_gcm_encrypt(key: bytes, iv: bytes, aad: bytes, plaintext: bytes) -> tuple[bytes, bytes]:
    aesgcm = _cryptography_aesgcm()(key)
    joined = aesgcm.encrypt(iv, plaintext, aad or None)
    return joined[:-TAG_LEN], joined[-TAG_LEN:]


def _lib_gcm_decrypt(key: bytes, iv: bytes, aad: bytes,
                     ciphertext: bytes, tag: bytes) -> bytes:
    aesgcm = _cryptography_aesgcm()(key)
    try:
        return aesgcm.decrypt(iv, ciphertext + tag, aad or None)
    except Exception as exc:
        raise DecryptionError("voice record failed authentication") from exc


# --- backend selection ------------------------------------------------------

def backend_name() -> str:
    """Identifier of the backend that will be used, or ``""`` when there is
    none. CommonCrypto wins on macOS so the common deployment needs no wheel."""
    if _load_commoncrypto():
        return "commoncrypto"
    if _cryptography_aesgcm() is not None:
        return "cryptography"
    return ""


def available() -> bool:
    return backend_name() != ""


def _require_backend() -> str:
    name = backend_name()
    if not name:
        raise CryptoError(
            "no vetted AES-GCM backend is available on this platform; "
            "install the 'cryptography' package to enable the encrypted "
            "voice store")
    return name


def aes_gcm_encrypt(key: bytes, iv: bytes, aad: bytes,
                    plaintext: bytes) -> tuple[bytes, bytes]:
    """Raw AES-GCM. Exposed so known-answer vectors can pin the backend."""
    _check_key(key)
    if _require_backend() == "commoncrypto":
        return _cc_gcm_encrypt(key, iv, aad, plaintext)
    return _lib_gcm_encrypt(key, iv, aad, plaintext)


def aes_gcm_decrypt(key: bytes, iv: bytes, aad: bytes,
                    ciphertext: bytes, tag: bytes) -> bytes:
    _check_key(key)
    if _require_backend() == "commoncrypto":
        return _cc_gcm_decrypt(key, iv, aad, ciphertext, tag)
    return _lib_gcm_decrypt(key, iv, aad, ciphertext, tag)


def _check_key(key: bytes) -> None:
    if not isinstance(key, (bytes, bytearray)) or len(key) != KEY_LEN:
        raise CryptoError("voice store key must be 32 bytes")


def random_bytes(count: int) -> bytes:
    """CSPRNG bytes. ``os.urandom`` is the OS entropy source on every platform
    this runtime targets."""
    if count <= 0:
        raise CryptoError("invalid random length")
    return os.urandom(count)


# --- sealed record format ---------------------------------------------------

def seal(key: bytes, plaintext: bytes, aad: bytes) -> bytes:
    """Encrypt ``plaintext`` into the on-disk blob format.

    ``aad`` binds the blob to the record it belongs to (in practice the person
    id and schema version). Opening it under a different ``aad`` fails, so a
    file copied between two people's slots is rejected rather than decrypted.
    """
    _check_key(key)
    header = MAGIC + bytes([FORMAT_VERSION])
    nonce = random_bytes(NONCE_LEN)
    ciphertext, tag = aes_gcm_encrypt(key, nonce, header + aad, bytes(plaintext))
    return header + nonce + ciphertext + tag


def open_sealed(key: bytes, blob: bytes, aad: bytes) -> bytes:
    """Authenticate and decrypt a blob produced by `seal`.

    Every structural problem raises `DecryptionError` too. A truncated file must
    not be distinguishable from a forged one by exception type, and it must
    never be reported to a caller as "this person has no voiceprint" — that
    would turn a corrupted store into silent, permanent biometric data loss.
    """
    _check_key(key)
    if not isinstance(blob, (bytes, bytearray)):
        raise DecryptionError("voice record is not bytes")
    blob = bytes(blob)
    minimum = HEADER_LEN + NONCE_LEN + TAG_LEN
    if len(blob) < minimum:
        raise DecryptionError("voice record is truncated")
    if blob[:len(MAGIC)] != MAGIC:
        raise DecryptionError("voice record has an unrecognised format")
    if blob[len(MAGIC)] != FORMAT_VERSION:
        raise DecryptionError("voice record has an unsupported format version")
    header = blob[:HEADER_LEN]
    nonce = blob[HEADER_LEN:HEADER_LEN + NONCE_LEN]
    ciphertext = blob[HEADER_LEN + NONCE_LEN:-TAG_LEN]
    tag = blob[-TAG_LEN:]
    return aes_gcm_decrypt(key, nonce, header + aad, ciphertext, tag)
