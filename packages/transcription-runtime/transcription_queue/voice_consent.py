"""Append-only consent ledger, and withdrawal that actually erases.

Voice enrolment is the collection of biometric data, so there has to be a
durable answer to "who agreed to this, when, and to what". A ledger alone is
not enough though: a record of a withdrawal that leaves the vectors on disk is
worse than no record, because it manufactures paperwork saying the right thing
happened. `withdraw_consent` therefore does the erasing itself, across *both*
places a voiceprint can live — the encrypted store and any legacy plaintext
sidecar still sitting in the vault — and reports what it removed.

The ledger is one JSON object per line, appended with ``O_APPEND`` and never
rewritten, with each entry carrying the hash of the previous one. The chain is
what makes "append-only" a checkable property rather than a convention: an
edited, reordered, truncated or deleted entry breaks it. Reads verify the chain
before answering, because reporting "consent granted" out of a ledger somebody
edited is precisely the failure this exists to prevent.

Cross-device revocation is represented by the withdrawal entry itself. The
ledger lives in the vault-facing consent state and therefore syncs wherever the
user syncs the vault; every device applies those withdrawal tombstones to its
own local encrypted store on startup/online. Tombstones are intentionally
one-way for a ``person_id``: a stale device must not be able to append an old
"granted" state after seeing a withdrawal and resurrect the ciphertext. A fresh
enrolment must mint a fresh ``person_id``.

Known limitation, stated plainly: a bare hash chain does not detect truncation
to a *valid prefix*. An attacker with write access who deletes the last few
entries leaves a chain that still verifies. Catching that needs an anchor they
cannot reach — a signed head, or one stored outside the file — which this slice
does not build. `test_truncating_to_a_valid_prefix_is_a_known_blind_spot` pins
the behaviour so it is not mistaken for a property the ledger has.

Deliberately, the ledger stores only the opaque `person_id` — no name, no
vector. It outlives the person's registry entry (withdrawal forgets that), so
retaining a name here would turn the audit trail into a permanent record of who
was once enrolled, which is the opposite of honouring a withdrawal.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from . import people_store
from .core import PermanentError, atomic_text
from .voice_identity import PersonRegistry, validate_person_id
from . import voice_store
from .voice_store import VoiceStore, VoiceStoreError

LEDGER_SCHEMA_VERSION = 1
ACTION_GRANTED = "granted"
ACTION_WITHDRAWN = "withdrawn"
_ACTIONS = {ACTION_GRANTED, ACTION_WITHDRAWN}

MAX_SCOPE_LENGTH = 120
MAX_SOURCE_LENGTH = 120
MAX_NOTE_LENGTH = 500
#: One line per consent decision. A file longer than this is not an audit trail
#: any more, and is refused rather than read into memory.
MAX_ENTRIES = 200_000

GENESIS_HASH = "0" * 64
DEFAULT_LEDGER_RELATIVE_PATH = Path(".aimeetings") / "voice-consent.jsonl"


class LedgerIntegrityError(Exception):
    """The ledger's hash chain does not hold. Do not answer from it."""


def _entry_digest(entry: dict[str, Any]) -> str:
    payload = {key: value for key, value in entry.items() if key != "hash"}
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _bounded_text(raw: Any, limit: int, field: str, *, required: bool) -> str:
    if raw is None:
        raw = ""
    if not isinstance(raw, str):
        raise PermanentError(f"invalid {field}")
    text = "".join(ch for ch in raw if ch.isprintable() or ch == " ").strip()
    if required and not text:
        raise PermanentError(f"invalid {field}")
    if len(text) > limit:
        raise PermanentError(f"invalid {field}")
    return text


def default_ledger_path(config: dict[str, Any]) -> Path:
    """Vault-synced consent ledger path.

    Voiceprints themselves must stay out of the vault, but consent revocations
    have to cross devices. The small ledger under ``.aimeetings`` is the shared
    control plane: it carries opaque ids and consent metadata only, never names
    or vectors. A missing vault/ledger is not an error for callers that only want
    to sweep; ``ConsentLedger`` reads it as an empty history.
    """
    vault = (config or {}).get("vault_root")
    if not vault:
        raise PermanentError("vault_root is not configured")
    return Path(vault) / DEFAULT_LEDGER_RELATIVE_PATH


def default_registry_path(config: dict[str, Any]) -> Path:
    """Local name↔person-id registry paired with the encrypted voice store."""
    return voice_store.default_voice_dir(config) / "identity.json"


def apply_configured_revocation_tombstones(config: dict[str, Any]) -> dict[str, Any]:
    """Apply vault-synced revocations using the runtime's configured locations.

    This is intentionally a small wiring adapter around
    ``apply_revocation_tombstones`` so startup/periodic hooks do not each invent
    their own paths. The ledger is shared through the vault; the store and
    registry are local state. Keeping that split in one place prevents the exact
    privacy failure the tombstone is meant to close: one device deletes while a
    second device keeps a stale ciphertext file forever.
    """
    ledger = ConsentLedger(default_ledger_path(config))
    store = VoiceStore(voice_store.default_voice_dir(config))
    registry = PersonRegistry(default_registry_path(config))
    return apply_revocation_tombstones(
        ledger=ledger,
        store=store,
        registry=registry,
        vault_root=Path(config["vault_root"]),
        config=config,
    )


class ConsentLedger:

    def __init__(self, path: Path | str):
        self.path = Path(path)

    # --- reads --------------------------------------------------------------

    def entries(self) -> list[dict[str, Any]]:
        """Every entry, chain-verified. Raises rather than returning a
        partially trusted list."""
        return self._read_verified()

    def history(self, person_id: str) -> list[dict[str, Any]]:
        wanted = validate_person_id(person_id)
        return [e for e in self._read_verified() if e["person_id"] == wanted]

    def status(self, person_id: str) -> str | None:
        """Effective decision for a person, or None when there has never been one.

        A withdrawal is a tombstone, not just another preference value. Once it
        exists for a ``person_id`` it dominates later grant entries that might be
        replayed by a stale device. Re-enrolment uses a new person id instead of
        making the old biometric identity valid again.
        """
        entries = self.history(person_id)
        if not entries:
            return None
        if any(entry["action"] == ACTION_WITHDRAWN for entry in entries):
            return ACTION_WITHDRAWN
        return entries[-1]["action"]

    def tombstones(self, *, scope: str = "voice_enrolment") -> dict[str, dict[str, Any]]:
        """Latest withdrawal entry per person id.

        The values are metadata only: ``person_id``, timestamps, scope/source and
        note. No name or vector is carried, so the synced vault never becomes a
        biometric side channel while still giving every device enough identity to
        delete ``<person_id>.vpr.enc`` locally.
        """
        wanted_scope = _bounded_text(scope, MAX_SCOPE_LENGTH, "scope", required=True)
        result: dict[str, dict[str, Any]] = {}
        for entry in self._read_verified():
            if entry["action"] == ACTION_WITHDRAWN and entry["scope"] == wanted_scope:
                result[entry["person_id"]] = entry
        return result

    def is_revoked(self, person_id: str) -> bool:
        """Whether a tombstone exists for ``person_id``."""
        return validate_person_id(person_id) in self.tombstones()

    def verify(self) -> bool:
        """True when the chain holds. Raises `LedgerIntegrityError` when it
        does not — a bare False would invite callers to shrug it off."""
        self._read_verified()
        return True

    def _read_verified(self) -> list[dict[str, Any]]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except (OSError, UnicodeDecodeError) as exc:
            raise LedgerIntegrityError("consent ledger is unreadable") from exc
        lines = [line for line in raw.splitlines() if line.strip()]
        if len(lines) > MAX_ENTRIES:
            raise LedgerIntegrityError("consent ledger is implausibly long")
        entries: list[dict[str, Any]] = []
        previous = GENESIS_HASH
        for index, line in enumerate(lines):
            try:
                entry = json.loads(line)
            except json.JSONDecodeError as exc:
                # A half-written final line looks exactly like this, and it is
                # still a broken chain: the caller must be told, not guessed at.
                raise LedgerIntegrityError(
                    f"consent ledger entry {index + 1} is not valid JSON") from exc
            if not isinstance(entry, dict):
                raise LedgerIntegrityError(f"consent ledger entry {index + 1} is corrupt")
            if entry.get("seq") != index + 1:
                raise LedgerIntegrityError(
                    f"consent ledger entry {index + 1} is out of order")
            if entry.get("prev_hash") != previous:
                raise LedgerIntegrityError(
                    f"consent ledger entry {index + 1} does not chain")
            if entry.get("hash") != _entry_digest(entry):
                raise LedgerIntegrityError(
                    f"consent ledger entry {index + 1} has been altered")
            previous = entry["hash"]
            entries.append(entry)
        return entries

    # --- writes -------------------------------------------------------------

    def record_grant(self, person_id: str, *, scope: str, source: str,
                     note: str = "") -> dict[str, Any]:
        if self.is_revoked(person_id):
            raise PermanentError(
                "consent has been revoked for this person_id; enrol as a new person")
        return self._append(person_id, ACTION_GRANTED, scope=scope,
                            source=source, note=note)

    def record_withdrawal(self, person_id: str, *, reason: str,
                          scope: str = "voice_enrolment",
                          source: str = "user") -> dict[str, Any]:
        return self._append(person_id, ACTION_WITHDRAWN, scope=scope,
                            source=source, note=reason)

    def _append(self, person_id: str, action: str, *, scope: str,
                source: str, note: str) -> dict[str, Any]:
        if action not in _ACTIONS:
            raise PermanentError("invalid consent action")
        entry = {
            "seq": 0,
            "at": people_store.utcnow(),
            "person_id": validate_person_id(person_id),
            "action": action,
            "scope": _bounded_text(scope, MAX_SCOPE_LENGTH, "scope", required=True),
            "source": _bounded_text(source, MAX_SOURCE_LENGTH, "source", required=True),
            "note": _bounded_text(note, MAX_NOTE_LENGTH, "note", required=False),
            "prev_hash": GENESIS_HASH,
            "hash": "",
        }
        # Verify before extending: appending onto a broken chain would bury the
        # tampering under a fresh, valid-looking suffix.
        existing = self._read_verified()
        entry["seq"] = len(existing) + 1
        entry["prev_hash"] = existing[-1]["hash"] if existing else GENESIS_HASH
        entry["hash"] = _entry_digest(entry)
        line = json.dumps(entry, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False) + "\n"

        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.path.parent, 0o700)
        except OSError:
            pass
        # O_APPEND, so the file is only ever extended. There is no code path in
        # this module that rewrites or truncates it.
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, line.encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
        return entry


# --- withdrawal -------------------------------------------------------------


def withdraw_consent(
    person_id: str,
    *,
    reason: str,
    ledger: ConsentLedger,
    registry: PersonRegistry,
    store: VoiceStore,
    vault_root: Path,
    config: dict[str, Any],
    forget_identity: bool = True,
) -> dict[str, Any]:
    """Record a withdrawal and erase the person's biometric data.

    Order matters. The withdrawal is written to the ledger *first*, so a crash
    midway leaves a recorded withdrawal with data still present (recoverable by
    re-running) rather than erased data with no record of why.

    Both copies are removed: the sealed record in the encrypted store, and any
    legacy plaintext ``.vpr.json`` sidecar still in the vault. Skipping the
    second would leave behind exactly the copy most likely to have been synced
    somewhere the user cannot reach.

    ``forget_identity`` also drops the name-to-id row. It defaults on because
    leaving it is a durable record that this named person was voice-enrolled,
    which is not something a withdrawal should preserve. The ledger keeps the
    opaque id, so the fact that a decision was made remains auditable while the
    personal data does not.
    """
    validated = validate_person_id(person_id)
    ledger.record_withdrawal(validated, reason=reason)

    record = registry.get(validated)
    names: list[str] = []
    if record is not None:
        names = [record.display_name, *record.former_names]

    try:
        encrypted_deleted = store.delete(validated)
    except VoiceStoreError:
        # A record we cannot even stat is not a reason to abandon the vault
        # sweep; report it instead of letting one failure hide the other copy.
        encrypted_deleted = False

    plaintext_deleted = 0
    notes_cleaned = 0
    for name in names:
        deleted, cleaned = _erase_plaintext_for_name(vault_root, name, config)
        plaintext_deleted += deleted
        notes_cleaned += cleaned

    forgot = registry.forget(validated) if forget_identity else False

    return {
        "personId": validated,
        "tombstoneWritten": True,
        "encryptedRecordDeleted": encrypted_deleted,
        "plaintextSidecarsDeleted": plaintext_deleted,
        "notesCleaned": notes_cleaned,
        "identityForgotten": forgot,
    }


def apply_revocation_tombstones(
    *,
    ledger: ConsentLedger,
    store: VoiceStore,
    registry: PersonRegistry | None = None,
    vault_root: Path | None = None,
    config: dict[str, Any] | None = None,
    forget_identity: bool = True,
) -> dict[str, Any]:
    """Apply synced withdrawal tombstones to this device's local voice store.

    This is the "device came online" operation. The vault-synced ledger is the
    source of truth; the encrypted ``VoiceStore`` is machine-local. Every time a
    device observes a withdrawal tombstone it deletes its own ciphertext for the
    same ``person_id``. The sweep is idempotent: missing files count as already
    honoured, and a second run reports zero fresh deletions rather than failing.

    When a local registry is supplied we also forget the local name mapping after
    collecting any names needed to clean legacy plaintext sidecars. A device that
    has already forgotten the person can still honour the tombstone because the
    encrypted filename is the opaque id itself.
    """
    tombstones = ledger.tombstones()
    encrypted_deleted = 0
    encrypted_errors: list[str] = []
    plaintext_deleted = 0
    notes_cleaned = 0
    identities_forgotten = 0

    for person_id in sorted(tombstones):
        names: list[str] = []
        if registry is not None:
            record = registry.get(person_id)
            if record is not None:
                names = [record.display_name, *record.former_names]

        try:
            if store.delete(person_id):
                encrypted_deleted += 1
        except VoiceStoreError:
            # Keep sweeping other tombstones. Returning the id gives the caller a
            # durable diagnostic without logging names or vectors.
            encrypted_errors.append(person_id)

        if vault_root is not None and config is not None:
            for name in names:
                deleted, cleaned = _erase_plaintext_for_name(vault_root, name, config)
                plaintext_deleted += deleted
                notes_cleaned += cleaned

        if registry is not None and forget_identity:
            if registry.forget(person_id):
                identities_forgotten += 1

    return {
        "tombstonesObserved": len(tombstones),
        "encryptedRecordsDeleted": encrypted_deleted,
        "encryptedRecordErrors": encrypted_errors,
        "plaintextSidecarsDeleted": plaintext_deleted,
        "notesCleaned": notes_cleaned,
        "identitiesForgotten": identities_forgotten,
    }


def _erase_plaintext_for_name(vault_root: Path, name: str,
                              config: dict[str, Any]) -> tuple[int, int]:
    """Remove a legacy sidecar for ``name`` and unlink it from the note.

    Reuses `people_store`'s own path resolution rather than rebuilding the stem
    rules here; a second implementation of the digest-suffixed stem logic would
    quietly miss exactly the names that needed sanitising.
    """
    try:
        note = people_store.person_note_path(vault_root, name, config)
    except PermanentError:
        return 0, 0
    deleted = 0
    cleaned = 0
    try:
        sidecar = people_store.sidecar_path(note, name, existing_only=True)
    except PermanentError:
        sidecar = None
    if sidecar is not None and sidecar.is_file():
        try:
            _shred(sidecar)
            deleted = 1
        except OSError:
            pass
        try:
            next(sidecar.parent.iterdir())
        except StopIteration:
            sidecar.parent.rmdir()
        except OSError:
            pass
    if note.is_file():
        try:
            text = note.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return deleted, cleaned
        stripped = people_store.clear_person_note_voiceprint(text)
        if stripped != text:
            try:
                atomic_text(stripped, note, vault_root)
                cleaned = 1
            except (OSError, PermanentError):
                pass
    return deleted, cleaned


def _shred(path: Path) -> None:
    """Overwrite then unlink. See `voice_store.shred_file` for why this is
    best-effort and is not claimed as a secure-erase guarantee."""
    voice_store.shred_file(path)
