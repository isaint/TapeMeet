"""Owned Markdown workbench, safe document I/O, and its derived search index."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import struct
import tempfile
import threading
import urllib.parse
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Iterator, Mapping

from .durable_io import replace_durably
from .io_lock import SingleInstanceLock
from .meeting_journal import JOURNAL_FOLDER, MeetingJournal
from .note_targets import NoteTarget, confine, safe_stem
from .person_identity import PersonDirectory
from . import note_targets, vault_materializer

DEFAULT_MEETINGS_DIR = "Meetings"
DEFAULT_INBOX_DIR = "Inbox"
DEFAULT_ASSETS_DIR = "_assets"
INDEX_FILE = "library-index.sqlite3"
MAX_DOCUMENT_BYTES = 2 * 1024 * 1024
MAX_DOCUMENTS = 10_000
MAX_FALLBACK_DOCUMENTS = 2_000
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
PUBLICATION_DIR = "library-publications"
_HASH = re.compile(r"^[0-9a-f]{64}$")
_SCREENSHOT_NAME = re.compile(
    r"^aimeetings-screenshot-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-"
    r"[89ab][0-9a-f]{3}-[0-9a-f]{12}\.png$"
)
_MARKDOWN_SUFFIXES = {".md", ".markdown"}
_LOCKS: dict[Path, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


class LibraryError(RuntimeError):
    code = "library_error"


class LibraryValidationError(LibraryError):
    code = "invalid_library_request"


class LibraryNotFoundError(LibraryError):
    code = "document_not_found"


class LibraryConflictError(LibraryError):
    code = "document_conflict"


class LibraryTooLargeError(LibraryError):
    code = "document_too_large"


class LibraryAssetError(LibraryError):
    code = "library_asset_error"


class LibraryPublicationConflictError(LibraryConflictError):
    code = "document_publish_conflict"


@dataclass(frozen=True)
class LibrarySettings:
    root: Path
    state_dir: Path
    meetings_dir: str = DEFAULT_MEETINGS_DIR
    inbox_dir: str = DEFAULT_INBOX_DIR
    assets_dir: str = DEFAULT_ASSETS_DIR

    @property
    def target(self) -> NoteTarget:
        return NoteTarget(
            id="canonical-library",
            label="AIMeetings Markdown library",
            kind="folder",
            location=self.root,
            write_mode="new_file",
            dialect="plain",
            attachments_dir=self.assets_dir,
        )

    @property
    def index_path(self) -> Path:
        return self.state_dir / INDEX_FILE


def _relative_dir(value: Any, field: str, default: str) -> str:
    text = default if value is None else str(value).strip().replace("\\", "/")
    path = PurePosixPath(text)
    if (
        not text
        or path.is_absolute()
        or any(part in {"", ".", ".."} for part in path.parts)
        or len(text) > 240
    ):
        raise LibraryValidationError(f"library.{field} must be a relative directory")
    return path.as_posix()


def settings(config: Mapping[str, Any], *, base: Path | None = None) -> LibrarySettings:
    state_raw = config.get("state_dir")
    if not isinstance(state_raw, (str, os.PathLike)) or not str(state_raw):
        raise LibraryValidationError("state_dir is required")
    state = Path(os.path.expanduser(os.path.expandvars(str(state_raw))))
    if not state.is_absolute():
        state = ((base or Path.cwd()) / state).resolve()
    raw = config.get("library")
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise LibraryValidationError("library must be an object")
    unknown = set(raw) - {"root", "meetings_dir", "inbox_dir", "assets_dir"}
    if unknown:
        raise LibraryValidationError(f"unknown library fields: {sorted(unknown)}")
    root_raw = raw.get("root")
    if root_raw is None or not str(root_raw).strip():
        root = state / "workbench"
    else:
        root = Path(os.path.expanduser(os.path.expandvars(str(root_raw))))
        if not root.is_absolute():
            root = ((base or Path.cwd()) / root).resolve()
    return LibrarySettings(
        root=root.resolve(),
        state_dir=state.resolve(),
        meetings_dir=_relative_dir(raw.get("meetings_dir"), "meetings_dir", DEFAULT_MEETINGS_DIR),
        inbox_dir=_relative_dir(raw.get("inbox_dir"), "inbox_dir", DEFAULT_INBOX_DIR),
        assets_dir=_relative_dir(raw.get("assets_dir"), "assets_dir", DEFAULT_ASSETS_DIR),
    )


def _lock(path: Path) -> threading.RLock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(path, threading.RLock())


@contextmanager
def _library_writer(library: LibrarySettings) -> Iterator[None]:
    path = library.state_dir / "library-write.lock"
    library.state_dir.mkdir(parents=True, exist_ok=True)
    with _lock(path):
        process_lock = SingleInstanceLock(
            path, error_message="the library is being written by another process"
        )
        try:
            process_lock.__enter__()
        except RuntimeError as exc:
            raise LibraryConflictError(str(exc)) from exc
        try:
            if os.name != "nt":
                os.chmod(path, 0o600)
            yield
        finally:
            process_lock.__exit__()


def _atomic_private_text(
    text: str,
    destination: Path,
    *,
    expected_sha256: str | None = None,
    source_path: Path | None = None,
    expected_source_sha256: str | None = None,
) -> None:
    data = text.encode("utf-8")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(destination.parent, 0o700)
    if destination.is_symlink():
        raise LibraryValidationError("document path must not be a symlink")
    fd, partial_raw = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".partial",
        dir=destination.parent,
    )
    partial = Path(partial_raw)
    digest = hashlib.sha256(data).hexdigest()
    try:
        with os.fdopen(fd, "wb") as stream:
            fd = -1
            if os.name != "nt":
                os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        written = partial.read_bytes()
        if len(written) != len(data) or hashlib.sha256(written).hexdigest() != digest:
            raise OSError("atomic write verification failed")
        if expected_sha256 is not None:
            current = _sha256_path(destination) if destination.is_file() else ""
            if current != expected_sha256:
                raise LibraryPublicationConflictError(
                    "connector note changed immediately before replacement"
                )
        if source_path is not None and expected_source_sha256 is not None:
            if (
                not source_path.is_file()
                or _sha256_path(source_path) != expected_source_sha256
            ):
                raise LibraryPublicationConflictError(
                    "canonical document changed immediately before publication"
                )
        replace_durably(partial, destination)
        if os.name != "nt":
            os.chmod(destination, 0o600)
    except Exception:
        if fd >= 0:
            os.close(fd)
        partial.unlink(missing_ok=True)
        raise


def _confined_asset(library: LibrarySettings, relative: PurePosixPath) -> Path:
    if (
        relative.is_absolute()
        or not relative.parts
        or any(part in {"", ".", ".."} for part in relative.parts)
    ):
        raise LibraryAssetError("asset path is not confined")
    root = library.root.resolve()
    destination = root.joinpath(*relative.parts)
    try:
        destination.resolve(strict=False).relative_to(root)
    except ValueError as exc:
        raise LibraryAssetError("asset path escapes the library") from exc
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise LibraryAssetError("asset path must not contain symlinks")
    return destination


def _sha256_path(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_private_copy(source: Path, destination: Path, root: Path) -> None:
    try:
        source_size = source.stat().st_size
        source_hash = _sha256_path(source)
    except (FileNotFoundError, IsADirectoryError, OSError) as exc:
        raise LibraryAssetError("asset source is not available") from exc
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        destination.resolve(strict=False).relative_to(root.resolve())
    except ValueError as exc:
        raise LibraryAssetError("asset destination escapes its root") from exc
    current = destination
    confined_root = root.resolve()
    while current != confined_root:
        if current.is_symlink():
            raise LibraryAssetError("asset destination must not be a symlink")
        if current.parent == current:
            raise LibraryAssetError("asset destination escapes its root")
        current = current.parent
    fd, partial_raw = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".partial",
        dir=destination.parent,
    )
    partial = Path(partial_raw)
    try:
        with os.fdopen(fd, "wb") as output, source.open("rb") as input_:
            fd = -1
            if os.name != "nt":
                os.fchmod(output.fileno(), 0o600)
            while chunk := input_.read(1024 * 1024):
                output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
        if (
            partial.stat().st_size != source_size
            or _sha256_path(partial) != source_hash
        ):
            raise LibraryAssetError("asset copy verification failed")
        replace_durably(partial, destination)
        if (
            destination.stat().st_size != source_size
            or _sha256_path(destination) != source_hash
        ):
            destination.unlink(missing_ok=True)
            raise LibraryAssetError("durable asset verification failed")
        if os.name != "nt":
            os.chmod(destination, 0o600)
    except Exception:
        if fd >= 0:
            os.close(fd)
        partial.unlink(missing_ok=True)
        raise


def publish_audio_assets(
    config: Mapping[str, Any],
    *,
    meeting_id: str,
    source_hash: str,
    prepared: list[tuple[str, Path]],
    base: Path | None = None,
) -> list[dict[str, Any]]:
    """Durably publish prepared M4A tracks before capture sources can be pruned."""
    if not re.fullmatch(r"[0-9a-f]{64}", source_hash):
        raise LibraryAssetError("source_hash is invalid")
    if not re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",
        meeting_id,
    ):
        raise LibraryAssetError("meeting_id is invalid")
    library = settings(config, base=base)
    published: list[dict[str, Any]] = []
    with _library_writer(library):
        for role, source in prepared:
            if role not in {"mix", "mic", "system", "mobile"}:
                raise LibraryAssetError("audio asset role is invalid")
            relative = PurePosixPath(
                library.assets_dir, meeting_id, source_hash, f"{role}.m4a"
            )
            destination = _confined_asset(library, relative)
            _atomic_private_copy(source, destination, library.root)
            size = destination.stat().st_size
            digest = _sha256_path(destination)
            published.append({
                "role": role,
                "path": relative.as_posix(),
                "sha256": digest,
                "byte_size": size,
            })
    return published


def transcript_asset_path(
    config: Mapping[str, Any],
    *,
    meeting_id: str,
    source_hash: str,
    base: Path | None = None,
) -> Path:
    if not re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",
        meeting_id,
    ):
        raise LibraryAssetError("meeting_id is invalid")
    if not re.fullmatch(r"[0-9a-f]{64}", source_hash):
        raise LibraryAssetError("source_hash is invalid")
    library = settings(config, base=base)
    return _confined_asset(
        library,
        PurePosixPath(
            library.assets_dir, meeting_id, source_hash, "transcript.md"
        ),
    )


def publish_transcript_asset(
    config: Mapping[str, Any],
    *,
    meeting_id: str,
    source_hash: str,
    transcript_text: str,
    base: Path | None = None,
) -> dict[str, Any]:
    """Write-once transcript input, isolated from mutable canonical notes."""
    if not isinstance(transcript_text, str):
        raise LibraryAssetError("transcript text is invalid")
    library = settings(config, base=base)
    destination = transcript_asset_path(
        config,
        meeting_id=meeting_id,
        source_hash=source_hash,
        base=base,
    )
    text = transcript_text.strip() + "\n"
    expected = hashlib.sha256(text.encode("utf-8")).hexdigest()
    with _library_writer(library):
        if destination.exists():
            if (
                not destination.is_file()
                or destination.is_symlink()
                or _sha256_path(destination) != expected
            ):
                raise LibraryConflictError(
                    "immutable transcript asset already has different content"
                )
        else:
            _atomic_private_text(text, destination)
        if _sha256_path(destination) != expected:
            raise LibraryAssetError("transcript asset verification failed")
    return {
        "path": destination.relative_to(library.root).as_posix(),
        "sha256": expected,
        "byte_size": destination.stat().st_size,
    }


def verify_audio_assets(
    config: Mapping[str, Any],
    *,
    meeting_id: str,
    source_hash: str,
    required_roles: set[str],
    base: Path | None = None,
) -> None:
    """Prove the journal-described canonical copies still exist before pruning."""
    library = settings(config, base=base)
    journal = MeetingJournal(library.state_dir, meeting_id)
    matching: Mapping[str, Any] | None = None
    for event in journal.recover().events:
        payload = event.get("payload")
        if (
            event.get("event_type") == vault_materializer.PUBLISHED_AUDIO_EVENT_TYPE
            and isinstance(payload, Mapping)
            and payload.get("source_hash") == source_hash
        ):
            matching = payload
    assets = matching.get("assets") if matching is not None else None
    if not isinstance(assets, list):
        raise LibraryAssetError("canonical audio publication record is missing")
    found: set[str] = set()
    for asset in assets:
        if not isinstance(asset, Mapping):
            continue
        role = asset.get("role")
        relative = asset.get("path")
        digest = asset.get("sha256")
        size = asset.get("byte_size")
        if (
            role not in required_roles
            or not isinstance(relative, str)
            or not isinstance(digest, str)
            or not _HASH.fullmatch(digest)
            or not isinstance(size, int)
            or isinstance(size, bool)
            or size < 1
        ):
            continue
        path = _confined_asset(library, PurePosixPath(relative))
        try:
            if (
                path.stat().st_size != size
                or _sha256_path(path) != digest
            ):
                raise LibraryAssetError("canonical audio asset does not match its record")
        except (FileNotFoundError, IsADirectoryError, OSError) as exc:
            raise LibraryAssetError("canonical audio asset is missing") from exc
        found.add(str(role))
    if found != required_roles:
        raise LibraryAssetError("canonical audio publication is incomplete")


def _png_dimensions(path: Path) -> tuple[int, int]:
    try:
        head = path.read_bytes()[:24]
    except OSError as exc:
        raise LibraryAssetError("screenshot asset is not readable") from exc
    if (
        len(head) != 24
        or head[:8] != b"\x89PNG\r\n\x1a\n"
        or head[12:16] != b"IHDR"
    ):
        raise LibraryAssetError("screenshot asset is not a PNG")
    return struct.unpack(">II", head[16:24])


def _verify_screenshot(path: Path, metadata: Mapping[str, Any]) -> None:
    name = metadata.get("name")
    digest = metadata.get("sha256")
    size = metadata.get("byte_size")
    width = metadata.get("width_px")
    height = metadata.get("height_px")
    if (
        not isinstance(name, str)
        or not _SCREENSHOT_NAME.fullmatch(name)
        or not isinstance(digest, str)
        or not _HASH.fullmatch(digest)
        or metadata.get("media_type") != "image/png"
        or not isinstance(size, int)
        or isinstance(size, bool)
        or size < 1
        or not isinstance(width, int)
        or isinstance(width, bool)
        or width < 1
        or not isinstance(height, int)
        or isinstance(height, bool)
        or height < 1
    ):
        raise LibraryAssetError("screenshot metadata is invalid")
    try:
        actual_size = path.stat().st_size
        actual_hash = _sha256_path(path)
    except (FileNotFoundError, IsADirectoryError, OSError) as exc:
        raise LibraryAssetError("screenshot asset is missing") from exc
    if actual_size != size or actual_hash != digest:
        raise LibraryAssetError("screenshot asset does not match its metadata")
    if _png_dimensions(path) != (width, height):
        raise LibraryAssetError("screenshot PNG dimensions do not match metadata")


def screenshot_path(
    config: Mapping[str, Any], metadata: Mapping[str, Any], *, base: Path | None = None
) -> Path:
    library = settings(config, base=base)
    name = metadata.get("name")
    if not isinstance(name, str) or not _SCREENSHOT_NAME.fullmatch(name):
        raise LibraryAssetError("screenshot filename is invalid")
    return _confined_asset(library, PurePosixPath(library.assets_dir, name))


def publish_screenshot_asset(
    config: Mapping[str, Any],
    metadata: Mapping[str, Any],
    *,
    sources: Iterator[Path] | list[Path] | tuple[Path, ...] = (),
    base: Path | None = None,
) -> Path:
    """Verify a screenshot and make the canonical library copy authoritative."""
    library = settings(config, base=base)
    destination = screenshot_path(config, metadata, base=base)
    if destination.is_file():
        _verify_screenshot(destination, metadata)
        return destination
    source = next((path for path in sources if path.is_file()), None)
    if source is None:
        raise LibraryAssetError("screenshot asset is missing")
    _verify_screenshot(source, metadata)
    with _library_writer(library):
        if destination.is_file():
            _verify_screenshot(destination, metadata)
        else:
            _atomic_private_copy(source, destination, library.root)
        _verify_screenshot(destination, metadata)
    return destination


def _event_screenshots(journal: MeetingJournal) -> Iterator[Mapping[str, Any]]:
    seen: set[str] = set()
    for event in journal.recover().events:
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            continue
        bodies = [payload]
        nested = payload.get("payload")
        if isinstance(nested, Mapping):
            bodies.append(nested)
        for body in bodies:
            attachment = body.get("attachment")
            if not isinstance(attachment, Mapping):
                continue
            name = attachment.get("name")
            if isinstance(name, str) and name not in seen:
                seen.add(name)
                yield attachment


def mirror_screenshot_assets(
    config: Mapping[str, Any],
    journal: MeetingJournal,
    target: NoteTarget,
    *,
    base: Path | None = None,
    destination_dir: str | None = None,
) -> list[Path]:
    """Copy verified canonical screenshots to a connector after its note write."""
    copied: list[Path] = []
    for metadata in _event_screenshots(journal):
        source = screenshot_path(config, metadata, base=base)
        _verify_screenshot(source, metadata)
        directory = target.attachments_dir if destination_dir is None else _relative_dir(
            destination_dir, "assets_dir", DEFAULT_ASSETS_DIR
        )
        destination = target.root / directory / str(metadata["name"])
        try:
            destination.resolve(strict=False).relative_to(target.root.resolve())
        except ValueError as exc:
            raise LibraryAssetError("connector screenshot path escapes target") from exc
        _atomic_private_copy(source, destination, target.root)
        _verify_screenshot(destination, metadata)
        copied.append(destination)
    return copied


def _event_title(events: list[dict[str, Any]], fallback: str) -> str:
    title = ""
    for event in events:
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            continue
        for source in (payload, payload.get("metadata")):
            if not isinstance(source, Mapping):
                continue
            candidate = source.get("title")
            if isinstance(candidate, str) and candidate.strip():
                title = candidate.strip()
    return safe_stem(title, fallback=fallback)


def _recording_day(events: list[dict[str, Any]]) -> str:
    for event in events:
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            continue
        sources = [payload]
        metadata = payload.get("metadata")
        if isinstance(metadata, Mapping):
            sources.append(metadata)
        for source in sources:
            for key in ("recorded_at", "recordedAt", "startedAt"):
                value = source.get(key)
                day = str(value or "")[:10]
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                    continue
                try:
                    dt.date.fromisoformat(day)
                except ValueError:
                    continue
                return day
    return ""


def document_path(
    journal: MeetingJournal,
    settings_: LibrarySettings,
    *,
    kind: str = "meeting",
) -> str:
    events = journal.recover().events
    created = _recording_day(events)
    if not created:
        created = str(events[0].get("created_at", ""))[:10] if events else ""
    if kind == "inbox":
        for event in events:
            payload = event.get("payload")
            if isinstance(payload, Mapping):
                captured = str(payload.get("captured_at", ""))[:10]
                if re.fullmatch(r"\d{4}-\d{2}-\d{2}", captured):
                    created = captured
                    break
        day = created if re.fullmatch(r"\d{4}-\d{2}-\d{2}", created) else "undated"
        return f"{settings_.inbox_dir}/{day}.md"
    day = created if re.fullmatch(r"\d{4}-\d{2}-\d{2}", created) else "undated"
    title = _utf8_prefix(_event_title(events, "Meeting"), 160)
    return f"{settings_.meetings_dir}/{day} {title}--{journal.meeting_id}.md"


def _utf8_prefix(value: str, maximum_bytes: int) -> str:
    encoded = value.encode("utf-8")
    if len(encoded) <= maximum_bytes:
        return value
    shortened = value
    while shortened and len(shortened.encode("utf-8")) > maximum_bytes:
        shortened = shortened[:-1]
    return shortened.rstrip() or "Meeting"


def materialize_journal(
    config: Mapping[str, Any],
    journal: MeetingJournal,
    *,
    cutoff_seq: int,
    kind: str = "meeting",
    base: Path | None = None,
) -> dict[str, Any]:
    library = settings(config, base=base)
    record = vault_materializer.load_record(journal, namespace="library")
    relative = (
        str(record["note_path"])
        if record is not None
        else document_path(journal, library, kind=kind)
    )
    try:
        with _library_writer(library):
            result = vault_materializer.materialize(
                journal,
                cutoff_seq=cutoff_seq,
                target=library.target,
                note_path=relative,
                writer=_atomic_private_text,
                people=PersonDirectory({}),
                kind=kind,
                state_namespace="library",
                relative_record_path=True,
            )
    except LibraryConflictError as exc:
        raise vault_materializer.MaterializationLockedError(str(exc)) from exc
    reindex(config, base=base)
    backup = ""
    if result["backup"]:
        try:
            backup = Path(result["backup"]).relative_to(library.root).as_posix()
        except ValueError:
            backup = ""
    return {
        **result,
        "note_path": relative,
        "note_name": Path(relative).name,
        "backup": backup,
    }


def _stable_uuid4(seed: str) -> str:
    raw = bytearray(hashlib.sha256(seed.encode("utf-8")).digest()[:16])
    raw[6] = (raw[6] & 0x0F) | 0x40
    raw[8] = (raw[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(raw)))


def materialize_transcription(
    config: Mapping[str, Any],
    *,
    meeting_id: str,
    source_hash: str,
    transcript_text: str,
    provider: str,
    title: str = "",
    recorded_at: str = "",
    timed_segments: list[Mapping[str, Any]] | None = None,
    untimed_segments: list[Mapping[str, Any]] | None = None,
    audio_assets: list[Mapping[str, Any]] | None = None,
    expected_segments: int = 0,
    base: Path | None = None,
) -> dict[str, Any]:
    """Ensure a finalized transcription is represented in a journal and library."""
    library = settings(config, base=base)
    journal = MeetingJournal(library.state_dir, meeting_id)
    journal.meeting_root.mkdir(parents=True, exist_ok=True)
    transcript_asset = publish_transcript_asset(
        config,
        meeting_id=meeting_id,
        source_hash=source_hash,
        transcript_text=transcript_text,
        base=base,
    )
    if recorded_at:
        metadata_id = _stable_uuid4(
            f"aimeetings/library-recording-metadata/{source_hash}"
        )
        journal.append_command({
            "version": 1,
            "meeting_id": meeting_id,
            "command_id": _stable_uuid4(f"command/{metadata_id}"),
            "idempotency_key": _stable_uuid4(f"event/{metadata_id}"),
            "event_type": "recording_metadata",
            "payload": {
                "source_hash": source_hash,
                "recorded_at": recorded_at,
                **({"title": title} if title else {}),
            },
            "expected_seq": None,
        })
    if audio_assets:
        event_id = _stable_uuid4(f"aimeetings/library-audio/{source_hash}")
        journal.append_command({
            "version": 1,
            "meeting_id": meeting_id,
            "command_id": _stable_uuid4(f"command/{event_id}"),
            "idempotency_key": _stable_uuid4(f"event/{event_id}"),
            "event_type": vault_materializer.PUBLISHED_AUDIO_EVENT_TYPE,
            "payload": {
                "source_hash": source_hash,
                "assets": [dict(asset) for asset in audio_assets],
            },
            "expected_seq": None,
        })
    report = journal.recover()
    timed_segments = timed_segments or []
    untimed_segments = untimed_segments or []
    if (
        isinstance(expected_segments, bool)
        or not isinstance(expected_segments, int)
        or expected_segments < 0
    ):
        raise LibraryValidationError("expected_segments must be non-negative")
    expected_count = expected_segments or (
        len(timed_segments) + len(untimed_segments)
    )
    expected_ids = [
        segment.get("segment_id")
        for segment in [*timed_segments, *untimed_segments]
        if isinstance(segment.get("segment_id"), str)
        and segment.get("segment_id")
    ]
    if expected_count and (
        len(expected_ids) != expected_count
        or len(set(expected_ids)) != expected_count
    ):
        raise LibraryAssetError("timed transcript segment set is incomplete")
    if expected_count:
        from .journal_ingest import ingest_final_transcript_segments

        present = {
            event.get("payload", {}).get("segment_id")
            for event in report.events
            if event.get("event_type") in {
                vault_materializer.TRANSCRIPT_EVENT_TYPE,
                vault_materializer.PUBLISHED_TRANSCRIPT_EVENT_TYPE,
            }
            and isinstance(event.get("payload"), Mapping)
        }
        missing = [
            segment for segment in timed_segments
            if segment.get("segment_id") not in present
        ]
        if missing:
            ingest_final_transcript_segments(
                library.state_dir, meeting_id, missing
            )
            report = journal.recover()
        present = {
            event.get("payload", {}).get("segment_id")
            for event in report.events
            if event.get("event_type") in {
                vault_materializer.TRANSCRIPT_EVENT_TYPE,
                vault_materializer.PUBLISHED_TRANSCRIPT_EVENT_TYPE,
            }
            and isinstance(event.get("payload"), Mapping)
        }
        missing_untimed = [
            segment for segment in untimed_segments
            if segment.get("segment_id") not in present
        ]
        for segment in missing_untimed:
            segment_id = str(segment["segment_id"])
            journal.append_command({
                "version": 1,
                "meeting_id": meeting_id,
                "command_id": _stable_uuid4(
                    f"command/published-untimed/{segment_id}"
                ),
                "idempotency_key": _stable_uuid4(
                    f"event/published-untimed/{segment_id}"
                ),
                "event_type": vault_materializer.PUBLISHED_TRANSCRIPT_EVENT_TYPE,
                "payload": dict(segment),
                "expected_seq": None,
            })
        if missing_untimed:
            report = journal.recover()
            present = {
                event.get("payload", {}).get("segment_id")
                for event in report.events
                if event.get("event_type") in {
                    vault_materializer.TRANSCRIPT_EVENT_TYPE,
                    vault_materializer.PUBLISHED_TRANSCRIPT_EVENT_TYPE,
                }
                and isinstance(event.get("payload"), Mapping)
            }
        if not set(expected_ids).issubset(present):
            raise LibraryAssetError(
                "timed transcript ingestion did not reach every expected segment"
            )
        has_final = True
    else:
        has_final = any(
            event.get("event_type") in {
                vault_materializer.TRANSCRIPT_EVENT_TYPE,
                vault_materializer.PUBLISHED_TRANSCRIPT_EVENT_TYPE,
            }
            for event in report.events
        )
    if not has_final:
        text = transcript_text.strip()
        segment_id = _stable_uuid4(
            f"aimeetings/library-transcript/{source_hash}/{text}"
        )
        journal.append_command({
            "version": 1,
            "meeting_id": meeting_id,
            "command_id": _stable_uuid4(f"command/{segment_id}"),
            "idempotency_key": _stable_uuid4(f"event/{segment_id}"),
            "event_type": vault_materializer.PUBLISHED_TRANSCRIPT_EVENT_TYPE,
            "payload": {
                "segment_id": segment_id,
                "meeting_id": meeting_id,
                "text": text,
                "provider": provider,
                **({"title": title} if title else {}),
            },
            "expected_seq": None,
        })
    events = journal.recover().events
    cutoff = int(events[-1]["seq"]) if events else 0
    result = materialize_journal(
        config, journal, cutoff_seq=cutoff, kind="meeting", base=base
    )
    return {**result, "transcript_asset": transcript_asset}


def _safe_relative(raw: Any) -> str:
    if not isinstance(raw, str):
        raise LibraryValidationError("path must be a string")
    text = raw.strip().replace("\\", "/")
    path = PurePosixPath(text)
    if (
        not text
        or len(text) > 1024
        or path.is_absolute()
        or any(part in {"", ".", ".."} for part in path.parts)
        or path.suffix.lower() not in _MARKDOWN_SUFFIXES
    ):
        raise LibraryValidationError("path must name a relative Markdown document")
    return path.as_posix()


def _resolve_document(library: LibrarySettings, raw: Any) -> tuple[str, Path]:
    relative = _safe_relative(raw)
    root = library.root.resolve()
    candidate = root.joinpath(*PurePosixPath(relative).parts)
    resolved = candidate.resolve(strict=False)
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise LibraryValidationError("document path escapes the library") from exc
    current = root
    for part in PurePosixPath(relative).parts:
        current = current / part
        if current.is_symlink():
            raise LibraryValidationError("document path must not contain symlinks")
    return relative, resolved


def _timestamp(path: Path) -> str:
    return dt.datetime.fromtimestamp(
        path.stat().st_mtime, tz=dt.timezone.utc
    ).isoformat(timespec="seconds").replace("+00:00", "Z")


def _title(text: str, path: str) -> str:
    for line in text.splitlines():
        match = re.match(r"^#\s+(.+?)\s*$", line)
        if match:
            return match.group(1)[:300]
    return PurePosixPath(path).stem[:300]


def _public_document(relative: str, path: Path, text: str, *, include_text: bool) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "path": relative,
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "modifiedAt": _timestamp(path),
        "title": _title(text, relative),
    }
    if include_text:
        payload["text"] = text
    return payload


def read_document(
    config: Mapping[str, Any], path: str, *, base: Path | None = None
) -> dict[str, Any]:
    library = settings(config, base=base)
    relative, resolved = _resolve_document(library, path)
    if not resolved.is_file():
        raise LibraryNotFoundError("document does not exist")
    if resolved.stat().st_size > MAX_DOCUMENT_BYTES:
        raise LibraryTooLargeError("document exceeds the read limit")
    try:
        text = resolved.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise LibraryValidationError("document is not valid UTF-8") from exc
    return _public_document(relative, resolved, text, include_text=True)


def write_document(
    config: Mapping[str, Any],
    path: str,
    text: Any,
    expected_sha256: Any,
    *,
    base: Path | None = None,
) -> dict[str, Any]:
    if not isinstance(text, str):
        raise LibraryValidationError("text must be a string")
    if len(text.encode("utf-8")) > MAX_DOCUMENT_BYTES:
        raise LibraryTooLargeError("document exceeds the write limit")
    if not isinstance(expected_sha256, str) or (
        expected_sha256 != "" and not _HASH.fullmatch(expected_sha256)
    ):
        raise LibraryValidationError("expected_sha256 must be empty or a SHA-256 hash")
    library = settings(config, base=base)
    relative, resolved = _resolve_document(library, path)
    with _library_writer(library):
        current = ""
        if resolved.exists():
            if (
                not resolved.is_file()
                or resolved.stat().st_size > MAX_DOCUMENT_BYTES
            ):
                raise LibraryTooLargeError(
                    "existing document exceeds the write limit"
                )
            try:
                raw = resolved.read_bytes()
                raw.decode("utf-8")
                current = hashlib.sha256(raw).hexdigest()
            except UnicodeDecodeError as exc:
                raise LibraryValidationError(
                    "existing document is not valid UTF-8"
                ) from exc
        if current != expected_sha256:
            raise LibraryConflictError(
                "expected_sha256 does not match the document"
            )
        try:
            _atomic_private_text(
                text,
                resolved,
                expected_sha256=current,
            )
        except LibraryPublicationConflictError as exc:
            raise LibraryConflictError(
                "document changed immediately before replacement"
            ) from exc
    reindex(config, base=base)
    return _public_document(relative, resolved, text, include_text=False)


def owning_journal(
    config: Mapping[str, Any], document: str, *, base: Path | None = None
) -> MeetingJournal:
    """Find the sole journal whose canonical materialization owns a document."""
    library = settings(config, base=base)
    relative, _path = _resolve_document(library, document)
    root = library.state_dir / JOURNAL_FOLDER
    matches: list[MeetingJournal] = []
    if root.is_dir():
        for index, entry in enumerate(sorted(root.iterdir())):
            if index >= MAX_DOCUMENTS:
                raise LibraryTooLargeError(
                    "too many journals to resolve document owner"
                )
            if len(matches) > 1:
                break
            if not entry.is_dir() or entry.is_symlink():
                continue
            try:
                journal = MeetingJournal(library.state_dir, entry.name)
                record = vault_materializer.load_record(
                    journal, namespace="library"
                )
            except ValueError:
                continue
            except vault_materializer.MaterializationError as exc:
                raise LibraryPublicationConflictError(
                    "a canonical materialization record is unreadable"
                ) from exc
            if record is not None and record.get("note_path") == relative:
                matches.append(journal)
    if not matches:
        raise LibraryNotFoundError(
            "document has no canonical materialization owner"
        )
    if len(matches) != 1:
        raise LibraryPublicationConflictError(
            "document has more than one materialization owner"
        )
    return matches[0]


_PUBLICATION_KEYS = {
    "version",
    "status",
    "document_path",
    "target_id",
    "target_path",
    "target_root_fingerprint",
    "source_sha256",
    "target_sha256",
    "previous_target_sha256",
    "assets",
    "previous_assets",
}


def _publication_state_path(
    library: LibrarySettings, document: str, target_id: str
) -> Path:
    key = hashlib.sha256(document.encode("utf-8")).hexdigest()
    target_key = hashlib.sha256(target_id.encode("utf-8")).hexdigest()
    root = library.state_dir.resolve()
    path = root / PUBLICATION_DIR / key / f"{target_key}.json"
    try:
        path.resolve(strict=False).relative_to(root)
    except ValueError as exc:
        raise LibraryPublicationConflictError(
            "publication state escapes state_dir"
        ) from exc
    current = root
    for part in path.relative_to(root).parts:
        current = current / part
        if current.is_symlink():
            raise LibraryPublicationConflictError(
                "publication state must not contain symlinks"
            )
    return path


def _prepare_publication_state(path: Path, library: LibrarySettings) -> None:
    publication_root = library.state_dir / PUBLICATION_DIR
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(publication_root, 0o700)
        os.chmod(path.parent, 0o700)


def _load_publication_state(
    path: Path, *, document: str, target_id: str
) -> dict[str, Any] | None:
    if not path.exists():
        return None
    if not path.is_file() or path.is_symlink():
        raise LibraryPublicationConflictError("publication state is not a file")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LibraryPublicationConflictError(
            "publication state is unreadable"
        ) from exc
    if (
        not isinstance(value, dict)
        or set(value) != _PUBLICATION_KEYS
        or value.get("version") != 1
        or value.get("status") not in {"preparing", "published"}
        or value.get("document_path") != document
        or value.get("target_id") != target_id
        or not isinstance(value.get("target_path"), str)
        or not isinstance(value.get("target_root_fingerprint"), str)
        or not _HASH.fullmatch(value["target_root_fingerprint"])
        or not all(
            isinstance(value.get(key), str)
            and (value[key] == "" or _HASH.fullmatch(value[key]))
            for key in (
                "source_sha256",
                "target_sha256",
                "previous_target_sha256",
            )
        )
        or _state_assets(value.get("assets")) is None
        or _state_assets(value.get("previous_assets")) is None
    ):
        raise LibraryPublicationConflictError("publication state is invalid")
    return value


def _state_assets(value: Any) -> list[dict[str, Any]] | None:
    if not isinstance(value, list):
        return None
    clean: list[dict[str, Any]] = []
    for item in value:
        if (
            not isinstance(item, dict)
            or set(item) != {"path", "sha256", "byte_size"}
            or not isinstance(item.get("path"), str)
            or PurePosixPath(item["path"]).is_absolute()
            or any(
                part in {"", ".", ".."}
                for part in PurePosixPath(item["path"]).parts
            )
            or not isinstance(item.get("sha256"), str)
            or not _HASH.fullmatch(item["sha256"])
            or not isinstance(item.get("byte_size"), int)
            or isinstance(item["byte_size"], bool)
            or item["byte_size"] < 1
        ):
            return None
        clean.append(dict(item))
    return clean


def _target_digest(path: Path) -> str:
    if not path.exists():
        return ""
    if not path.is_file() or path.is_symlink():
        raise LibraryPublicationConflictError(
            "connector destination is not a regular file"
        )
    return _sha256_path(path)


def _publication_destination(
    target: NoteTarget, canonical_name: str
) -> tuple[Path, str]:
    destination = confine(
        target.root,
        target.root / "10 Inbox" / "AIMeetings" / canonical_name,
    )
    return destination, destination.relative_to(target.root).as_posix()


_MARKDOWN_LINK = re.compile(r"!?\[[^\]\n]*\]\(([^)\n]+)\)")


def _cutoff_asset_manifest(
    config: Mapping[str, Any],
    journal: MeetingJournal,
    cutoff_seq: int,
    *,
    base: Path | None,
) -> dict[str, Mapping[str, Any]]:
    library = settings(config, base=base)
    manifest: dict[str, Mapping[str, Any]] = {}
    events = [
        event for event in journal.recover().events
        if isinstance(event.get("seq"), int) and event["seq"] <= cutoff_seq
    ]
    for event in events:
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            continue
        if event.get("event_type") == vault_materializer.PUBLISHED_AUDIO_EVENT_TYPE:
            assets = payload.get("assets")
            if not isinstance(assets, list):
                continue
            for asset in assets:
                if not isinstance(asset, Mapping):
                    continue
                relative = asset.get("path")
                digest = asset.get("sha256")
                size = asset.get("byte_size")
                if (
                    not isinstance(relative, str)
                    or not isinstance(digest, str)
                    or not _HASH.fullmatch(digest)
                    or not isinstance(size, int)
                    or isinstance(size, bool)
                    or size < 1
                ):
                    raise LibraryAssetError("canonical audio metadata is invalid")
                path = _confined_asset(library, PurePosixPath(relative))
                if not path.is_relative_to(
                    library.root.joinpath(
                        *PurePosixPath(library.assets_dir).parts
                    )
                ):
                    raise LibraryAssetError("canonical audio path is outside assets")
                value = {
                    "kind": "audio",
                    "sha256": digest,
                    "byte_size": size,
                }
                if relative in manifest and manifest[relative] != value:
                    raise LibraryAssetError("canonical asset metadata conflicts")
                manifest[relative] = value
        bodies = [payload]
        nested = payload.get("payload")
        if isinstance(nested, Mapping):
            bodies.append(nested)
        for body in bodies:
            attachment = body.get("attachment")
            if not isinstance(attachment, Mapping):
                continue
            name = attachment.get("name")
            if not isinstance(name, str) or not _SCREENSHOT_NAME.fullmatch(name):
                raise LibraryAssetError("canonical screenshot metadata is invalid")
            relative = PurePosixPath(library.assets_dir, name).as_posix()
            value = {"kind": "screenshot", **dict(attachment)}
            if relative in manifest and manifest[relative] != value:
                raise LibraryAssetError("canonical asset metadata conflicts")
            manifest[relative] = value
    return manifest


def _referenced_assets(
    library: LibrarySettings,
    canonical: Path,
    canonical_text: str,
    manifest: Mapping[str, Mapping[str, Any]],
) -> list[tuple[str, Path, Mapping[str, Any]]]:
    assets_root = library.root.joinpath(
        *PurePosixPath(library.assets_dir).parts
    ).resolve()
    references: list[tuple[str, Path, Mapping[str, Any]]] = []
    seen: set[tuple[str, str]] = set()
    matched_spans: list[tuple[int, int]] = []
    for match in _MARKDOWN_LINK.finditer(canonical_text):
        matched_spans.append(match.span())
        raw = match.group(1).strip()
        if raw.startswith("<") and raw.endswith(">"):
            raw = raw[1:-1]
        parsed = urllib.parse.urlsplit(raw)
        if parsed.scheme or parsed.netloc or not parsed.path:
            continue
        decoded = urllib.parse.unquote(parsed.path)
        source = (canonical.parent / decoded).resolve()
        try:
            relative = source.relative_to(library.root.resolve()).as_posix()
            source.relative_to(assets_root)
        except ValueError:
            continue
        if relative not in manifest:
            raise LibraryAssetError(
                "document references an asset outside its materialized cutoff"
            )
        identity = (relative, decoded)
        if identity not in seen:
            references.append((decoded, source, manifest[relative]))
            seen.add(identity)
    remainder = canonical_text
    for start, end in reversed(matched_spans):
        remainder = remainder[:start] + remainder[end:]
    if library.assets_dir in remainder:
        raise LibraryAssetError("document contains an unsupported asset reference")
    return references


def _copy_referenced_assets(
    references: list[tuple[str, Path, Mapping[str, Any]]],
    *,
    destination: Path,
    target: NoteTarget,
    expected_existing: Mapping[str, str],
) -> list[dict[str, Any]]:
    published: dict[str, dict[str, Any]] = {}
    for link, source, metadata in references:
        target_asset = confine(target.root, destination.parent / link)
        if metadata.get("kind") == "screenshot":
            _verify_screenshot(source, metadata)
        else:
            if (
                source.stat().st_size != metadata.get("byte_size")
                or _sha256_path(source) != metadata.get("sha256")
            ):
                raise LibraryAssetError(
                    "canonical audio does not match materialized metadata"
                )
        target_relative = target_asset.relative_to(target.root).as_posix()
        if target_asset.exists():
            expected = expected_existing.get(target_relative)
            current = _sha256_path(target_asset)
            desired = str(metadata["sha256"])
            if expected is None and current == desired:
                published[target_relative] = {
                    "path": target_relative,
                    "sha256": desired,
                    "byte_size": int(metadata["byte_size"]),
                }
                continue
            if expected is None or current != expected:
                raise LibraryPublicationConflictError(
                    "connector asset changed after publication"
                )
        _atomic_private_copy(source, target_asset, target.root)
        if metadata.get("kind") == "screenshot":
            _verify_screenshot(target_asset, metadata)
        elif (
            target_asset.stat().st_size != metadata.get("byte_size")
            or _sha256_path(target_asset) != metadata.get("sha256")
        ):
            target_asset.unlink(missing_ok=True)
            raise LibraryAssetError("published audio asset verification failed")
        published[target_relative] = {
            "path": target_relative,
            "sha256": str(metadata["sha256"]),
            "byte_size": int(metadata["byte_size"]),
        }
    return sorted(published.values(), key=lambda item: item["path"])


def _publication_asset_plan(
    references: list[tuple[str, Path, Mapping[str, Any]]],
    *,
    destination: Path,
    target: NoteTarget,
) -> list[dict[str, Any]]:
    plan: dict[str, dict[str, Any]] = {}
    for link, _source, metadata in references:
        target_asset = confine(target.root, destination.parent / link)
        relative = target_asset.relative_to(target.root).as_posix()
        item = {
            "path": relative,
            "sha256": str(metadata["sha256"]),
            "byte_size": int(metadata["byte_size"]),
        }
        if relative in plan and plan[relative] != item:
            raise LibraryAssetError("two canonical assets map to one connector path")
        plan[relative] = item
    return sorted(plan.values(), key=lambda item: item["path"])


def _other_publication_asset_claims(
    library: LibrarySettings, current_state: Path
) -> set[str] | None:
    root = library.state_dir / PUBLICATION_DIR
    claims: set[str] = set()
    scanned = 0
    for path in root.glob("*/*.json"):
        if path == current_state:
            continue
        scanned += 1
        if scanned > MAX_DOCUMENTS:
            return None
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None
        if not isinstance(value, Mapping):
            return None
        for key in ("assets", "previous_assets"):
            assets = _state_assets(value.get(key))
            if assets is None:
                return None
            claims.update(str(item["path"]) for item in assets)
    return claims


def _remove_stale_publication_assets(
    library: LibrarySettings,
    state_path: Path,
    target: NoteTarget,
    previous: list[dict[str, Any]],
    current: list[dict[str, Any]],
) -> None:
    desired = {str(item["path"]) for item in current}
    shared = _other_publication_asset_claims(library, state_path)
    if shared is None:
        return
    for item in previous:
        relative = str(item["path"])
        if relative in desired or relative in shared:
            continue
        path = confine(target.root, target.root / relative)
        if not path.exists():
            continue
        if (
            not path.is_file()
            or path.is_symlink()
            or path.stat().st_size != item["byte_size"]
            or _sha256_path(path) != item["sha256"]
        ):
            continue
        path.unlink()


def publish_document(
    config: Mapping[str, Any],
    document: str,
    *,
    requested_target: Any = None,
    base: Path | None = None,
) -> dict[str, Any]:
    """Explicitly copy an owned canonical document to one guarded connector."""
    library = settings(config, base=base)
    relative, canonical = _resolve_document(library, document)
    try:
        target = note_targets.resolve_target(
            dict(config), requested_target, base=base
        )
    except note_targets.NoteTargetError as exc:
        raise LibraryValidationError(str(exc)) from exc
    destination, target_relative = _publication_destination(
        target, canonical.name
    )
    target_root_fingerprint = hashlib.sha256(
        str(target.root.resolve()).encode("utf-8")
    ).hexdigest()
    state_path = _publication_state_path(library, relative, target.id)

    with _library_writer(library):
        if not canonical.is_file():
            raise LibraryNotFoundError("document does not exist")
        if canonical.stat().st_size > MAX_DOCUMENT_BYTES:
            raise LibraryTooLargeError("document exceeds the publish limit")
        try:
            # Decode the bytes, not read_text(): universal-newline reading turns
            # CRLF (any note saved by a Windows editor) into LF, so the hash
            # would never match _sha256_path(canonical) and every publish of
            # that note would report a conflict.
            canonical_text = canonical.read_bytes().decode("utf-8")
        except UnicodeDecodeError as exc:
            raise LibraryValidationError(
                "document is not valid UTF-8"
            ) from exc
        source_hash = hashlib.sha256(
            canonical_text.encode("utf-8")
        ).hexdigest()
        journal = owning_journal(config, relative, base=base)
        record = vault_materializer.load_record(journal, namespace="library")
        if record is None:
            raise LibraryPublicationConflictError(
                "canonical materialization record is missing"
            )
        manifest = _cutoff_asset_manifest(
            config,
            journal,
            int(record["cutoff_seq"]),
            base=base,
        )
        references = _referenced_assets(
            library, canonical, canonical_text, manifest
        )
        desired_assets = _publication_asset_plan(
            references, destination=destination, target=target
        )
        _prepare_publication_state(state_path, library)
        state = _load_publication_state(
            state_path, document=relative, target_id=target.id
        )
        current_hash = _target_digest(destination)
        if state is None:
            if destination.exists():
                raise LibraryPublicationConflictError(
                    "existing publication has no matching state"
                )
        else:
            if state["target_path"] != target_relative:
                raise LibraryPublicationConflictError(
                    "connector destination changed after publication"
                )
            if state["target_root_fingerprint"] != target_root_fingerprint:
                raise LibraryPublicationConflictError(
                    "connector root changed after publication"
                )
            expected = str(state["target_sha256"])
            previous = str(state["previous_target_sha256"])
            if state["status"] == "preparing":
                if current_hash not in {expected, previous}:
                    raise LibraryPublicationConflictError(
                        "connector note changed during publication"
                    )
            elif current_hash != expected:
                raise LibraryPublicationConflictError(
                    "connector note changed after publication"
                )

        unchanged = (
            state is not None
            and current_hash == source_hash
            and state["source_sha256"] == source_hash
        )
        previous_assets: list[dict[str, Any]] = []
        if state is not None:
            for item in [*state["assets"], *state["previous_assets"]]:
                if item not in previous_assets:
                    previous_assets.append(dict(item))
        expected_existing_assets = {
            str(item["path"]): str(item["sha256"])
            for item in previous_assets
        }
        preparing = {
            "version": 1,
            "status": "preparing",
            "document_path": relative,
            "target_id": target.id,
            "target_path": target_relative,
            "target_root_fingerprint": target_root_fingerprint,
            "source_sha256": source_hash,
            "target_sha256": source_hash,
            "previous_target_sha256": current_hash,
            "assets": desired_assets,
            "previous_assets": previous_assets,
        }
        _atomic_private_text(
            json.dumps(preparing, sort_keys=True, separators=(",", ":")) + "\n",
            state_path,
        )

        copied_assets = _copy_referenced_assets(
            references,
            destination=destination,
            target=target,
            expected_existing=expected_existing_assets,
        )
        if copied_assets != desired_assets:
            raise LibraryAssetError("published asset graph verification failed")
        if _target_digest(destination) != current_hash:
            raise LibraryPublicationConflictError(
                "connector note changed while assets were publishing"
            )
        if _sha256_path(canonical) != source_hash:
            raise LibraryPublicationConflictError(
                "canonical document changed while assets were publishing"
            )
        if not unchanged:
            _atomic_private_text(
                canonical_text,
                destination,
                expected_sha256=current_hash,
                source_path=canonical,
                expected_source_sha256=source_hash,
            )
        if _target_digest(destination) != source_hash:
            raise LibraryAssetError("connector document verification failed")
        _remove_stale_publication_assets(
            library,
            state_path,
            target,
            previous_assets,
            desired_assets,
        )
        preparing["status"] = "published"
        preparing["previous_target_sha256"] = source_hash
        preparing["previous_assets"] = []
        _atomic_private_text(
            json.dumps(preparing, sort_keys=True, separators=(",", ":")) + "\n",
            state_path,
        )
    return {
        "status": "unchanged" if unchanged else "published",
        "path": target_relative,
        "target": target.id,
        "sha256": source_hash,
    }


def _iter_documents(library: LibrarySettings, *, maximum: int = MAX_DOCUMENTS) -> Iterator[tuple[str, Path]]:
    if not library.root.is_dir():
        return
    assets_root = library.root.joinpath(
        *PurePosixPath(library.assets_dir).parts
    ).resolve()
    produced = 0
    for root, dirs, files in os.walk(library.root, followlinks=False):
        dirs[:] = sorted(
            name for name in dirs
            if (
                not name.startswith(".")
                and not (Path(root) / name).is_symlink()
                and (Path(root) / name).resolve() != assets_root
            )
        )
        for name in sorted(files):
            path = Path(root) / name
            if (
                name.startswith(".")
                or path.is_symlink()
                or path.suffix.lower() not in _MARKDOWN_SUFFIXES
            ):
                continue
            yield path.relative_to(library.root).as_posix(), path
            produced += 1
            if produced >= maximum:
                return


def _connect_index(library: LibrarySettings) -> tuple[sqlite3.Connection, bool]:
    library.state_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(library.index_path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE IF NOT EXISTS documents (
             path TEXT PRIMARY KEY, sha256 TEXT NOT NULL, modified_at TEXT NOT NULL,
             title TEXT NOT NULL, text TEXT NOT NULL
           )"""
    )
    if os.name != "nt":
        os.chmod(library.index_path, 0o600)
    try:
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts USING fts5(path UNINDEXED,title,text)"
        )
        fts = True
    except sqlite3.OperationalError as exc:
        if "fts5" not in str(exc).lower():
            conn.close()
            raise
        fts = False
    return conn, fts


def reindex(
    config: Mapping[str, Any], *, base: Path | None = None
) -> dict[str, Any]:
    library = settings(config, base=base)
    library.root.mkdir(parents=True, exist_ok=True)
    seen: set[str] = set()
    indexed = updated = skipped = 0
    with _lock(library.index_path):
        conn, fts = _connect_index(library)
        try:
            existing = {
                row["path"]: (row["sha256"], row["modified_at"])
                for row in conn.execute(
                    "SELECT path,sha256,modified_at FROM documents"
                )
            }
            fts_paths = (
                {
                    row["path"]
                    for row in conn.execute("SELECT path FROM documents_fts")
                }
                if fts
                else set()
            )
            conn.execute("BEGIN IMMEDIATE")
            invalid: set[str] = set()
            for relative, path in _iter_documents(library):
                seen.add(relative)
                try:
                    if path.stat().st_size > MAX_DOCUMENT_BYTES:
                        invalid.add(relative)
                        skipped += 1
                        continue
                    raw = path.read_bytes()
                    text = raw.decode("utf-8")
                except (OSError, UnicodeDecodeError):
                    invalid.add(relative)
                    skipped += 1
                    continue
                digest = hashlib.sha256(raw).hexdigest()
                indexed += 1
                modified = _timestamp(path)
                if existing.get(relative) == (digest, modified):
                    if fts and relative not in fts_paths:
                        conn.execute(
                            "INSERT INTO documents_fts(path,title,text) VALUES(?,?,?)",
                            (relative, _title(text, relative), text),
                        )
                        updated += 1
                    continue
                title = _title(text, relative)
                conn.execute(
                    """INSERT INTO documents(path,sha256,modified_at,title,text)
                       VALUES(?,?,?,?,?)
                       ON CONFLICT(path) DO UPDATE SET sha256=excluded.sha256,
                         modified_at=excluded.modified_at,title=excluded.title,text=excluded.text""",
                    (relative, digest, modified, title, text),
                )
                if fts:
                    conn.execute("DELETE FROM documents_fts WHERE path=?", (relative,))
                    conn.execute(
                        "INSERT INTO documents_fts(path,title,text) VALUES(?,?,?)",
                        (relative, title, text),
                    )
                updated += 1
            truncated = indexed + skipped >= MAX_DOCUMENTS
            removed = sorted(
                (invalid | (set() if truncated else set(existing) - seen))
                & set(existing)
            )
            for relative in removed:
                conn.execute("DELETE FROM documents WHERE path=?", (relative,))
                if fts:
                    conn.execute("DELETE FROM documents_fts WHERE path=?", (relative,))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    if os.name != "nt":
        os.chmod(library.index_path, 0o600)
    return {
        "indexed": indexed,
        "updated": updated,
        "removed": len(removed),
        "skipped": skipped,
        "fts5": fts,
        "truncated": truncated,
    }


def _scope_prefix(library: LibrarySettings, scope: Any) -> str:
    value = str(scope or "all").strip().lower()
    if value in {"", "all"}:
        return ""
    if value == "meetings":
        return library.meetings_dir.rstrip("/") + "/"
    if value == "inbox":
        return library.inbox_dir.rstrip("/") + "/"
    raise LibraryValidationError("scope must be all, meetings, or inbox")


def _scope_like_pattern(prefix: str) -> str:
    return (
        prefix.replace("!", "!!")
        .replace("%", "!%")
        .replace("_", "!_")
        + "%"
    )


def _bounded_limit(value: Any) -> int:
    try:
        limit = int(value)
    except (TypeError, ValueError) as exc:
        raise LibraryValidationError("limit must be an integer") from exc
    if isinstance(value, bool) or limit < 1:
        raise LibraryValidationError("limit must be positive")
    return min(limit, MAX_LIMIT)


def list_documents(
    config: Mapping[str, Any],
    *,
    scope: str = "all",
    query: str = "",
    limit: int = DEFAULT_LIMIT,
    base: Path | None = None,
) -> dict[str, Any]:
    library = settings(config, base=base)
    prefix = _scope_prefix(library, scope)
    path_pattern = _scope_like_pattern(prefix)
    bounded = _bounded_limit(limit)
    needle = str(query or "").strip()
    if len(needle) > 200:
        raise LibraryValidationError("query is too long")
    reindex(config, base=base)
    conn, fts = _connect_index(library)
    try:
        rows: list[sqlite3.Row]
        if needle and fts:
            phrase = '"' + needle.replace('"', '""') + '"'
            rows = list(conn.execute(
                """SELECT d.path,d.sha256,d.modified_at,d.title,
                          snippet(documents_fts,2,'','…','…',24) AS snippet
                   FROM documents_fts JOIN documents d USING(path)
                   WHERE documents_fts MATCH ? AND d.path LIKE ? ESCAPE '!'
                   ORDER BY bm25(documents_fts),d.modified_at DESC LIMIT ?""",
                (phrase, path_pattern, bounded),
            ))
        else:
            rows = list(conn.execute(
                """SELECT path,sha256,modified_at,title,text FROM documents
                   WHERE path LIKE ? ESCAPE '!'
                   ORDER BY modified_at DESC,path LIMIT ?""",
                (path_pattern, MAX_FALLBACK_DOCUMENTS if needle else bounded),
            ))
            if needle:
                folded = needle.casefold()
                rows = [
                    row for row in rows
                    if folded in (row["title"] + "\n" + row["text"]).casefold()
                ][:bounded]
        documents = []
        for row in rows:
            text = row["snippet"] if "snippet" in row.keys() else row["text"]
            collapsed = " ".join(str(text).split())
            documents.append({
                "path": row["path"],
                "sha256": row["sha256"],
                "modifiedAt": row["modified_at"],
                "title": row["title"],
                "snippet": collapsed[:300],
            })
        return {
            "documents": documents,
            "scope": str(scope or "all"),
            "query": needle,
            "fts5": fts,
            "fallbackBounded": bool(needle and not fts),
        }
    finally:
        conn.close()


def search_documents(
    config: Mapping[str, Any],
    query: str,
    *,
    scope: str = "all",
    limit: int = DEFAULT_LIMIT,
    base: Path | None = None,
) -> dict[str, Any]:
    if not str(query or "").strip():
        raise LibraryValidationError("query is required")
    return list_documents(
        config, scope=scope, query=query, limit=limit, base=base
    )


def is_owned_corpus(config: Mapping[str, Any], *, base: Path | None = None) -> bool:
    library = settings(config, base=base)
    if "library" in config:
        return True
    if library.index_path.is_file():
        try:
            conn = sqlite3.connect(library.index_path)
            try:
                if conn.execute("SELECT 1 FROM documents LIMIT 1").fetchone():
                    return True
            finally:
                conn.close()
        except sqlite3.Error:
            pass
    return next(_iter_documents(library, maximum=1), None) is not None


__all__ = [
    "LibraryConflictError",
    "LibraryError",
    "LibraryNotFoundError",
    "LibrarySettings",
    "LibraryTooLargeError",
    "LibraryValidationError",
    "document_path",
    "is_owned_corpus",
    "list_documents",
    "materialize_journal",
    "materialize_transcription",
    "read_document",
    "reindex",
    "search_documents",
    "settings",
    "write_document",
]
