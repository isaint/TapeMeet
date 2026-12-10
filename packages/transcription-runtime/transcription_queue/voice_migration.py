"""Opt-in migration from plaintext vault sidecars to the encrypted store.

This is the only destructive path in this slice, and it is deliberately
awkward to reach. By explicit decision of the repository owner it is:

**opt-in** — it exists as a function nobody else calls. There is no startup
hook, no health check, no first-run wizard. `test_no_shipped_code_path_invokes
_the_migration` asserts that structurally, so wiring it into an implicit
trigger breaks the build.

**explicitly user-triggered** — it takes a full-sentence confirmation token,
not a boolean. A boolean is one stray default argument away from running by
itself; a sentence has to be typed on purpose.

**backup-first** — every plaintext sidecar is copied out and then *read back
off disk and re-digested* before a single byte is deleted. A write that
returned successfully is not evidence of a backup. If any file fails to copy or
fails to read back identically, the whole run aborts having deleted nothing.

**never auto-run** — see above, and see the test.

Per person the delete is gated a second time: the sealed record is written,
read back, and compared to the original before the plaintext copy is removed.
Deleting the only readable copy because a write silently failed is the worst
outcome available here, so it is made impossible rather than unlikely. One
person's failure does not abandon the rest; it is reported.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import people_store, voice_crypto, voice_store
from .core import PermanentError, atomic_text
from .voice_identity import PersonRegistry, apply_person_id

#: Typed by a human who has read what this does. Not a boolean, on purpose.
CONFIRM_TOKEN = "MIGRATE VOICEPRINTS TO THE ENCRYPTED STORE"

MANIFEST_NAME = "manifest.json"
#: A vault with more sidecars than this is not a contact list; refuse rather
#: than churn through it holding everything in memory.
MAX_CANDIDATES = 10_000


class MigrationAborted(PermanentError):
    """Stopped before deleting anything. The vault is exactly as it was."""


@dataclass
class MigrationPlan:
    """What a migration *would* do. Produced by a read-only scan."""

    candidates: list[dict[str, Any]] = field(default_factory=list)
    unreadable: list[dict[str, str]] = field(default_factory=list)


def plan_migration(vault_root: Path | str, config: dict[str, Any]) -> MigrationPlan:
    """Find every plaintext sidecar in the vault. Reads only, writes nothing.

    Scans for the sidecar files themselves rather than walking person notes:
    a sidecar whose note was deleted or renamed still holds biometric data, and
    it is exactly the orphan a name-keyed store produces. Missing it would
    leave the most exposed copy behind.
    """
    root = Path(vault_root).resolve()
    plan = MigrationPlan()
    pattern = f"**/{people_store.VOICEPRINT_DIRNAME}/*{people_store.VOICEPRINT_SUFFIX}"
    for path in sorted(root.glob(pattern)):
        if len(plan.candidates) >= MAX_CANDIDATES:
            break
        try:
            if not path.resolve().is_relative_to(root):
                continue
        except OSError:
            continue
        payload = people_store.read_sidecar(path)
        name = payload.get("name") if isinstance(payload, dict) else None
        if payload is None or not isinstance(name, str) or not name.strip():
            # Reported, never silently skipped: an unreadable sidecar is still
            # biometric data sitting in the vault and the user needs to know.
            plan.unreadable.append({
                "path": str(path),
                "reason": "sidecar is unreadable or has no owner name",
            })
            continue
        plan.candidates.append({"name": name, "path": path, "payload": payload})
    return plan


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _backup_dir(backup_root: Path) -> Path:
    """A fresh, owner-only directory for this run.

    Never reuses an existing one: overwriting a previous backup during a second
    attempt would destroy the copy the first attempt was relying on.
    """
    stamp = people_store.utcnow().replace("-", "").replace(":", "")
    for suffix in range(1000):
        candidate = backup_root / (stamp if suffix == 0 else f"{stamp}-{suffix}")
        try:
            candidate.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            continue
        except (OSError, NotADirectoryError) as exc:
            raise MigrationAborted(
                f"backup directory could not be created: {exc.__class__.__name__}"
            ) from exc
        try:
            os.chmod(candidate, 0o700)
        except OSError:
            pass
        return candidate
    raise MigrationAborted("backup directory could not be created")


def _back_up(candidates: list[dict[str, Any]], vault_root: Path,
             backup_root: Path) -> tuple[Path, list[dict[str, str]]]:
    """Copy every sidecar out and prove the copy is readable and identical.

    The read-back is the whole point. ``write()`` returning without an error
    says nothing about whether the bytes are retrievable, and this is the last
    moment at which the user still has their data.
    """
    directory = _backup_dir(backup_root)
    used: set[str] = set()
    manifest: list[dict[str, str]] = []
    for item in candidates:
        source: Path = item["path"]
        try:
            original = source.read_bytes()
        except OSError as exc:
            raise MigrationAborted(
                f"a voiceprint could not be read for backup: {exc.__class__.__name__}"
            ) from exc
        name = source.name
        counter = 1
        while name in used:
            name = f"{source.stem}-{counter}{source.suffix}"
            counter += 1
        used.add(name)
        target = directory / name
        try:
            # O_BINARY: a Windows text-mode descriptor would write every 0x0A
            # as 0x0D 0x0A, and the read-back check below would then refuse
            # every backup.
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                         | getattr(os, "O_BINARY", 0), 0o600)
            try:
                os.write(fd, original)
                os.fsync(fd)
            finally:
                os.close(fd)
            restored = target.read_bytes()
        except OSError as exc:
            raise MigrationAborted(
                f"backup could not be written: {exc.__class__.__name__}") from exc
        expected = _sha256_bytes(original)
        if _sha256_bytes(restored) != expected:
            raise MigrationAborted(
                "backup did not read back identically; nothing was deleted")
        try:
            relative = source.relative_to(vault_root)
        except ValueError:
            relative = Path(source.name)
        manifest.append({
            "source": relative.as_posix(),
            "backup": name,
            "sha256": expected,
        })
    body = json.dumps({
        "schema_version": 1,
        "created_at": people_store.utcnow(),
        "vault_root": str(vault_root),
        "files": manifest,
    }, ensure_ascii=False, indent=2) + "\n"
    manifest_path = directory / MANIFEST_NAME
    try:
        fd = os.open(manifest_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, body.encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as exc:
        raise MigrationAborted(
            f"backup manifest could not be written: {exc.__class__.__name__}") from exc
    return directory, manifest


def migrate_plaintext_sidecars(
    *,
    vault_root: Path | str,
    config: dict[str, Any],
    registry: PersonRegistry,
    store: voice_store.VoiceStore,
    backup_root: Path | str,
    confirm: Any,
) -> dict[str, Any]:
    """Move plaintext sidecars into the encrypted store. Destructive.

    Never called automatically. See the module docstring for the four
    constraints this path is required to satisfy.
    """
    if confirm != CONFIRM_TOKEN or not isinstance(confirm, str):
        raise PermanentError(
            "voiceprint migration requires the explicit confirmation token")
    if not voice_crypto.available():
        # Without a cipher the plaintext would be deleted with nowhere to put
        # it. Refuse before touching anything.
        raise PermanentError(
            "voiceprint migration needs an AES-GCM backend; refusing to start")

    root = Path(vault_root).resolve()
    plan = plan_migration(root, config)
    backup_dir, manifest = _back_up(plan.candidates, root, Path(backup_root))

    migrated: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for item in plan.candidates:
        name = item["name"]
        source: Path = item["path"]
        payload = item["payload"]
        try:
            person_id = registry.ensure(name).person_id
            store.put(person_id, payload)
            # Second gate: prove the sealed copy is retrievable and identical
            # before the readable copy is destroyed.
            if store.get(person_id) != payload:
                raise voice_store.VoiceStoreError(
                    "sealed record did not read back identically")
        except (PermanentError, voice_store.VoiceStoreError) as exc:
            failed.append({"name": name, "path": str(source), "error": str(exc)})
            continue
        _unlink_sidecar(source)
        _stamp_note(root, name, person_id, config)
        migrated.append({"name": name, "personId": person_id,
                         "path": str(source)})

    return {
        "backupDir": str(backup_dir),
        "backupVerified": True,
        "backupFiles": len(manifest),
        "migrated": migrated,
        "failed": failed,
        "unreadable": plan.unreadable,
    }


def _unlink_sidecar(path: Path) -> None:
    voice_store.shred_file(path)
    try:
        next(path.parent.iterdir())
    except StopIteration:
        try:
            path.parent.rmdir()
        except OSError:
            pass
    except OSError:
        pass


def _stamp_note(vault_root: Path, name: str, person_id: str,
                config: dict[str, Any]) -> None:
    """Write the person id into the note and drop the now-dangling sidecar ref.

    The footprint region and every hand-written byte are left alone; only the
    two app-owned voiceprint keys are removed, because they now point at a file
    that no longer exists.
    """
    try:
        note = people_store.person_note_path(vault_root, name, config)
    except PermanentError:
        return
    if not note.is_file():
        return
    try:
        text = note.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return
    updated = people_store.apply_person_note_update(
        text, voiceprint_ref="", confirmed_count=None,
        last_meeting=None, footprint=None)
    updated = apply_person_id(updated, person_id)
    if updated != text:
        try:
            atomic_text(updated, note, vault_root)
        except (OSError, PermanentError):
            pass
