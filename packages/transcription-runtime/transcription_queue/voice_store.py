"""OS-protected encrypted store for voiceprints.

Today a voiceprint is a plaintext JSON sidecar *inside the vault*. A vault is
synced, shared, backed up and indexed by tools the user does not control, so
biometric data riding along inside it is exposed far more widely than the user
ever agreed to. This module moves the vectors out:

* the records live under the app's private ``state_dir``, never in the vault;
* each is sealed with AES-256-GCM (`voice_crypto`) and named by `person_id`,
  never by the person's name — a directory listing must not be a roster of who
  has been enrolled;
* the key lives in the OS keychain, so reading the files off a stolen disk is
  not enough, and destroying the key crypto-erases every record at once.

Additional authenticated data binds each blob to the person id it was written
for, so a file copied into somebody else's slot is refused rather than
decrypted. Anything unreadable raises `VoiceStoreError`; it is never reported
to a caller as "this person has no voiceprint", because that invites a
re-enrolment straight over data the user still owns.

Nothing here logs a vector.
"""

from __future__ import annotations

import base64
import binascii
import ctypes
import json
import os
import sys
from pathlib import Path
from typing import Any, Protocol

from .durable_io import replace_durably
from . import voice_crypto
from .core import PermanentError
from .voice_identity import is_person_id, validate_person_id

RECORD_SUFFIX = ".vpr.enc"
STORE_SCHEMA_VERSION = 1

#: Default keychain coordinates. Held here rather than in the config file so a
#: mis-edited config cannot silently point the runtime at a different key and
#: make every stored record look corrupt.
DEFAULT_KEY_SERVICE = "com.aimeetings.voicestore"
DEFAULT_KEY_ACCOUNT = "voice-store-key-v1"

#: A sealed record is a handful of small vectors. Anything larger is a bug or
#: an attempt to use the store as blob storage, and is refused before it is
#: read into memory.
MAX_RECORD_BYTES = 2 * 1024 * 1024


class VoiceStoreError(Exception):
    """The store could not serve the request. Never means "no record"."""


# --- key material -----------------------------------------------------------


class KeyBackend(Protocol):
    """The narrow slice of an OS credential store this module needs."""

    def get_secret(self, service: str, account: str) -> str | None: ...
    def set_secret(self, service: str, account: str, secret: str) -> None: ...
    def delete_secret(self, service: str, account: str) -> bool: ...


class MacKeychainBackend:
    """macOS login keychain via Security.framework.

    The framework is called directly through ``ctypes`` rather than shelling
    out to ``security add-generic-password -w <secret>``: an argv is readable
    by every process on the machine, and putting the voice store's master key
    there would undo the point of having a keychain at all. (The existing
    read-only lookups in `core` shell out safely because a *read* passes no
    secret on the command line.)
    """

    _FRAMEWORK = "/System/Library/Frameworks/Security.framework/Security"
    _ERR_ITEM_NOT_FOUND = -25300
    _ERR_DUPLICATE_ITEM = -25299

    def __init__(self):
        self._lib = ctypes.CDLL(self._FRAMEWORK)
        self._find = self._lib.SecKeychainFindGenericPassword
        self._find.restype = ctypes.c_int32
        self._find.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p,
            ctypes.c_uint32, ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p)]
        self._add = self._lib.SecKeychainAddGenericPassword
        self._add.restype = ctypes.c_int32
        self._add.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p,
            ctypes.c_uint32, ctypes.c_char_p,
            ctypes.c_uint32, ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p)]
        self._modify = self._lib.SecKeychainItemModifyAttributesAndData
        self._modify.restype = ctypes.c_int32
        self._modify.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                 ctypes.c_uint32, ctypes.c_void_p]
        self._delete = self._lib.SecKeychainItemDelete
        self._delete.restype = ctypes.c_int32
        self._delete.argtypes = [ctypes.c_void_p]
        self._free = self._lib.SecKeychainItemFreeContent
        self._free.restype = ctypes.c_int32
        self._free.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self._release = ctypes.CDLL(
            "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation").CFRelease
        self._release.argtypes = [ctypes.c_void_p]

    def _lookup(self, service: str, account: str):
        service_b = service.encode("utf-8")
        account_b = account.encode("utf-8")
        length = ctypes.c_uint32()
        data = ctypes.c_void_p()
        item = ctypes.c_void_p()
        status = self._find(None, len(service_b), service_b,
                            len(account_b), account_b,
                            ctypes.byref(length), ctypes.byref(data),
                            ctypes.byref(item))
        return status, length, data, item

    def get_secret(self, service: str, account: str) -> str | None:
        status, length, data, item = self._lookup(service, account)
        if status == self._ERR_ITEM_NOT_FOUND:
            return None
        if status != 0:
            raise VoiceStoreError(f"keychain lookup failed ({status})")
        try:
            raw = ctypes.string_at(data, length.value)
        finally:
            self._free(None, data)
            if item:
                self._release(item)
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise VoiceStoreError("keychain item is not text") from exc

    def set_secret(self, service: str, account: str, secret: str) -> None:
        service_b = service.encode("utf-8")
        account_b = account.encode("utf-8")
        secret_b = secret.encode("utf-8")
        status = self._add(None, len(service_b), service_b,
                           len(account_b), account_b,
                           len(secret_b), secret_b, None)
        if status == self._ERR_DUPLICATE_ITEM:
            _, _, data, item = self._lookup(service, account)
            try:
                status = self._modify(item, None, len(secret_b), secret_b)
            finally:
                self._free(None, data)
                if item:
                    self._release(item)
        if status != 0:
            raise VoiceStoreError(f"keychain write failed ({status})")

    def delete_secret(self, service: str, account: str) -> bool:
        status, _, data, item = self._lookup(service, account)
        if status == self._ERR_ITEM_NOT_FOUND:
            return False
        if status != 0:
            raise VoiceStoreError(f"keychain lookup failed ({status})")
        try:
            status = self._delete(item)
        finally:
            self._free(None, data)
            if item:
                self._release(item)
        if status != 0:
            raise VoiceStoreError(f"keychain delete failed ({status})")
        return True


class KeyringBackend:
    """`keyring`, used where it is installed. This is the Windows path (the
    package is already a win32 dependency of this runtime) and the escape hatch
    for a Linux deployment with a Secret Service agent."""

    def __init__(self, keyring_module):
        self._keyring = keyring_module

    def get_secret(self, service: str, account: str) -> str | None:
        try:
            return self._keyring.get_password(service, account)
        except Exception as exc:
            raise VoiceStoreError("keychain lookup failed") from exc

    def set_secret(self, service: str, account: str, secret: str) -> None:
        try:
            self._keyring.set_password(service, account, secret)
        except Exception as exc:
            raise VoiceStoreError("keychain write failed") from exc

    def delete_secret(self, service: str, account: str) -> bool:
        try:
            self._keyring.delete_password(service, account)
            return True
        except Exception:
            return False


#: Credential stores that actually protect a secret at rest with the logged-in
#: user's own key material: Windows Credential Manager (DPAPI, CurrentUser
#: scope), the freedesktop Secret Service, and KWallet.
#:
#: An allowlist, not a denylist, because the thing being protected is the
#: master key for *biometric* data. `keyring` resolves whatever backend is
#: installed and `keyrings.alt` ships a `PlaintextKeyring` that writes
#: base64 to a file in the user's home directory — installable as an ordinary
#: transitive dependency of something unrelated. With a denylist, the next
#: plaintext backend somebody publishes is trusted by default; with this, an
#: unknown backend costs the user the voice feature until it is reviewed,
#: which is the direction a mistake should fall.
_TRUSTED_KEYRING_MODULES = frozenset({
    "keyring.backends.Windows",
    "keyring.backends.SecretService",
    "keyring.backends.kwallet",
    "keyring.backends.macOS",
    "keyring.backends.OS_X",
})


def _keyring_is_trusted(backend: object, _depth: int = 0) -> bool:
    """Whether `keyring` resolved to a store that keeps a secret secret.

    A chainer delegates to whichever of its members answers first, and which
    one that is depends on installed packages rather than on anything we
    control — so every member has to be trusted, not just the one at the front
    today.
    """
    if _depth > 3:
        return False
    members = getattr(backend, "backends", None)
    if isinstance(members, (list, tuple)):
        return bool(members) and all(
            _keyring_is_trusted(member, _depth + 1) for member in members
        )
    return type(backend).__module__ in _TRUSTED_KEYRING_MODULES


def default_key_backend() -> KeyBackend | None:
    """The platform's credential store, or None when there is not one.

    macOS is checked first even when `keyring` is installed: Security.framework
    is the same store `keyring` would use, without the extra dependency.

    Everywhere else the resolved `keyring` backend is checked before it is
    trusted. Returning None here makes the store refuse to open, which costs
    the user speaker recognition; the alternative is writing the key that
    decrypts everyone's voiceprints into a plaintext file while reporting
    success, which costs them the guarantee the feature was built to give.
    """
    if sys.platform == "darwin":
        try:
            return MacKeychainBackend()
        except (OSError, AttributeError):
            pass
    try:
        import keyring
    except Exception:
        return None
    try:
        resolved = keyring.get_keyring()
    except Exception:
        return None
    if not _keyring_is_trusted(resolved):
        print(
            "refusing to use the voice store: the `keyring` backend in use "
            f"({type(resolved).__module__}.{type(resolved).__name__}) does not "
            "protect secrets at rest with the logged-in user's key material. "
            "On Windows this must be the Credential Manager backend "
            "(keyring.backends.Windows).",
            file=sys.stderr,
        )
        return None
    return KeyringBackend(keyring)


def _decode_key(text: str) -> bytes:
    try:
        raw = base64.b64decode(text.strip().encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
        raise VoiceStoreError("voice store key is malformed") from exc
    if len(raw) != voice_crypto.KEY_LEN:
        raise VoiceStoreError("voice store key is the wrong length")
    return raw


class VoiceKeyProvider:
    """Fetches (and, once, mints) the store's master key.

    A malformed existing item is an error, never a prompt to mint a
    replacement: overwriting it would leave every sealed record permanently
    undecryptable while the write path reported success.
    """

    def __init__(self, service: str = DEFAULT_KEY_SERVICE,
                 account: str = DEFAULT_KEY_ACCOUNT,
                 backend: KeyBackend | None = ...):
        self.service = service
        self.account = account
        self._backend = default_key_backend() if backend is ... else backend

    def available(self) -> bool:
        return self._backend is not None

    def _require_backend(self) -> KeyBackend:
        if self._backend is None:
            raise VoiceStoreError(
                "no OS keychain is available, so the encrypted voice store "
                "cannot be opened")
        return self._backend

    def peek(self) -> bytes | None:
        """The key if it already exists. Never creates one — read paths must
        not have key creation as a side effect."""
        stored = self._require_backend().get_secret(self.service, self.account)
        return None if stored is None else _decode_key(stored)

    def get_or_create(self) -> bytes:
        backend = self._require_backend()
        stored = backend.get_secret(self.service, self.account)
        if stored is not None:
            return _decode_key(stored)
        key = voice_crypto.random_bytes(voice_crypto.KEY_LEN)
        backend.set_secret(self.service, self.account,
                           base64.b64encode(key).decode("ascii"))
        return key

    def destroy(self) -> bool:
        """Crypto-erase every record at once by discarding the key."""
        return self._require_backend().delete_secret(self.service, self.account)


# --- the store --------------------------------------------------------------


def default_voice_dir(config: dict[str, Any]) -> Path:
    """Where records live: under the app's private state directory.

    Explicitly *not* under the vault. `state_dir` is already the runtime's
    "app-private, not user-facing" location, so this inherits whatever the
    user configured there.
    """
    state = (config or {}).get("state_dir")
    if not state:
        raise PermanentError("state_dir is not configured")
    return Path(state) / "voice"


class VoiceStore:
    """One sealed file per person, named by `person_id`."""

    def __init__(self, directory: Path | str, key_provider: VoiceKeyProvider | None = None):
        self.directory = Path(directory)
        self.key_provider = key_provider if key_provider is not None else VoiceKeyProvider()

    # --- paths --------------------------------------------------------------

    def path_for(self, person_id: str) -> Path:
        """Record path for ``person_id``.

        The id is validated as a canonical UUIDv4 first, so no caller-supplied
        text ever reaches path construction — a person id is not a filename
        fragment to be sanitised, it is either exactly a UUID or it is refused.

        The **case** half of that strictness is load-bearing somewhere else and
        must not be relaxed. ``person_identity.recover_person_id`` repairs a
        hand-edited id by lowercasing it, and trusts the result to name at most
        one record; that holds only because a record can never be *named* with
        non-canonical case. Accepting UUIDs case-insensitively here sounds
        principled — RFC 4122 does define them as case-insensitive, and that is
        the argument that justified the recovery behaviour — but it gives
        recovery a second possible target and lets one person own two records.

        Tolerate case on read, refuse it on write. The traversal tests do not
        cover this; ``test_a_case_variant_uuid_never_becomes_a_path`` does.
        """
        return self.directory / f"{validate_person_id(person_id)}{RECORD_SUFFIX}"

    def _aad(self, person_id: str) -> bytes:
        return f"aimeetings/voice/v{STORE_SCHEMA_VERSION}|{person_id}".encode("utf-8")

    def _ensure_directory(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.directory, 0o700)
        except OSError:
            pass

    # --- reads --------------------------------------------------------------

    def has(self, person_id: str) -> bool:
        return self.path_for(person_id).is_file()

    def list_ids(self) -> list[str]:
        """Ids with a record on disk. Files that are not well-formed record
        names are ignored rather than guessed at."""
        try:
            entries = list(self.directory.iterdir())
        except (FileNotFoundError, NotADirectoryError):
            return []
        except OSError as exc:
            raise VoiceStoreError("voice store is unreadable") from exc
        found = []
        for entry in entries:
            if not entry.name.endswith(RECORD_SUFFIX):
                continue
            candidate = entry.name[: -len(RECORD_SUFFIX)]
            if is_person_id(candidate):
                found.append(candidate)
        return sorted(found)

    def get(self, person_id: str) -> dict[str, Any] | None:
        path = self.path_for(person_id)
        try:
            blob = path.read_bytes()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise VoiceStoreError("voice record is unreadable") from exc
        if len(blob) > MAX_RECORD_BYTES:
            raise VoiceStoreError("voice record is implausibly large")
        key = self.key_provider.peek()
        if key is None:
            # The key is gone but the file is not. That is either a
            # crypto-erase or a keychain that failed to unlock; both must stop
            # the caller rather than read as "never enrolled".
            raise VoiceStoreError("voice store key is unavailable")
        try:
            plaintext = voice_crypto.open_sealed(key, blob, self._aad(person_id))
        except voice_crypto.CryptoError as exc:
            raise VoiceStoreError("voice record failed authentication") from exc
        try:
            payload = json.loads(plaintext.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise VoiceStoreError("voice record is corrupt") from exc
        if not isinstance(payload, dict):
            raise VoiceStoreError("voice record is corrupt")
        return payload

    # --- writes -------------------------------------------------------------

    def put(self, person_id: str, record: Any) -> Path:
        path = self.path_for(person_id)
        if not isinstance(record, dict):
            raise PermanentError("voice record must be an object")
        try:
            body = json.dumps(record, ensure_ascii=False, sort_keys=True,
                              allow_nan=False).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise PermanentError("voice record is not serialisable") from exc
        key = self.key_provider.get_or_create()
        blob = voice_crypto.seal(key, body, self._aad(person_id))
        if len(blob) > MAX_RECORD_BYTES:
            raise PermanentError("voice record is too large")
        self._ensure_directory()
        partial = path.with_name("." + path.name + ".partial")
        try:
            # O_BINARY: on Windows a plain os.open is a text-mode descriptor
            # whose write turns every 0x0A in the ciphertext into 0x0D 0x0A, so
            # the record fails authentication on the next read.
            fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                         | getattr(os, "O_BINARY", 0), 0o600)
            try:
                os.write(fd, blob)
                os.fsync(fd)
            finally:
                os.close(fd)
            os.chmod(partial, 0o600)
            replace_durably(partial, path)
        except OSError as exc:
            # Best-effort: the cleanup must not be able to replace the
            # diagnosis. `partial.unlink` can itself raise -- if the partial
            # path is occupied by something unlinkable, the raw OSError escapes
            # untranslated, and `voice_migration` catches only
            # `(PermanentError, VoiceStoreError)` per person, so one unwritable
            # record would abort the whole migration sweep instead of being
            # recorded as a single failure.
            try:
                partial.unlink(missing_ok=True)
            except OSError:
                pass
            raise VoiceStoreError("voice record could not be written") from exc
        return path

    def delete(self, person_id: str) -> bool:
        """Remove one person's record. True when there was one to remove.

        The blob is overwritten before unlinking. On a copy-on-write or
        wear-levelled filesystem that does *not* guarantee the old bytes are
        unrecoverable, and this comment exists so nobody later mistakes it for
        a secure-erase guarantee. The guarantee that does hold is
        cryptographic: `VoiceKeyProvider.destroy` makes every remaining record
        undecryptable regardless of what the filesystem kept.
        """
        path = self.path_for(person_id)
        if not path.exists():
            return False
        try:
            shred_file(path)
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise VoiceStoreError("voice record could not be deleted") from exc
        return True


def shred_file(path: Path) -> None:
    """Overwrite a file's bytes, then unlink it.

    Best-effort by nature: on a copy-on-write or wear-levelled filesystem the
    previous blocks may survive. It is done anyway because it costs nothing and
    defeats casual recovery, but it is deliberately *not* claimed as a
    secure-erase guarantee anywhere in this package.
    """
    try:
        size = path.stat().st_size
        with path.open("r+b") as stream:
            stream.write(os.urandom(max(size, 1)))
            stream.flush()
            os.fsync(stream.fileno())
    except OSError:
        pass
    path.unlink()
