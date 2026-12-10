"""Pluggable note destinations.

Historically every published note landed inside one Obsidian vault: the
``vault_root`` config key was the only output root, the file name was derived by
the program, and the body was written in Obsidian dialect (``[[wikilink]]``,
Tasks-plugin markers, ``![[embed]]``). That is three separate decisions welded
into one, and it forced a note-taking app on people who do not use one.

This module splits them into three orthogonal axes carried by a
:class:`NoteTarget`:

``kind``
    where the note lives — a plain ``folder``, an ``existing_file`` the user
    picked by hand, an ``obsidian`` vault, or a ``logseq`` graph.

``write_mode``
    how the text lands — ``new_file``, ``append``, ``prepend``,
    ``insert_under_heading`` or ``replace_section``.

``dialect``
    which Markdown flavour the body uses — ``plain`` (portable, no plugin
    required), ``obsidian`` or ``logseq``.

The default for a fresh install is ``folder`` + ``new_file`` + ``plain``, which
needs no note-taking software at all. An existing install carrying
``vault_root`` is migrated to a single ``obsidian``/``obsidian`` target so its
output stays byte-for-byte what it was.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .durable_io import replace_durably

TARGET_KEY = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

KINDS = ("folder", "existing_file", "obsidian", "logseq")
WRITE_MODES = ("new_file", "append", "prepend", "insert_under_heading",
               "replace_section")
DIALECTS = ("plain", "obsidian", "logseq")

# Only ``new_file`` makes sense when the destination is a whole directory: the
# other modes edit one specific document, which is what ``existing_file`` names.
FILE_ONLY_MODES = {"append", "prepend", "insert_under_heading", "replace_section"}

DEFAULT_TARGET_ID = "default"
DEFAULT_NAMING = "{date} {title}"
MAX_LABEL_CHARS = 100
MAX_HEADING_CHARS = 200
# Backups are a safety net for *our* writes, not a version-control system.
DEFAULT_BACKUP_KEEP = 5

# Characters that break a file name on at least one supported platform, plus the
# Obsidian link syntax that would corrupt a wikilink built from the stem.
UNSAFE_NAME = re.compile(r'[\\/:*?"<>|#^\[\]\x00-\x1f]+')


class NoteTargetError(ValueError):
    """Raised when a configured note target is malformed."""


@dataclass(frozen=True)
class NoteTarget:
    """One resolved destination for published meeting notes."""

    id: str
    label: str
    kind: str
    location: Path
    write_mode: str = "new_file"
    dialect: str = "plain"
    naming_template: str = DEFAULT_NAMING
    heading: str = ""
    attachments_dir: str = "_attachments"
    backup_keep: int = DEFAULT_BACKUP_KEEP

    @property
    def root(self) -> Path:
        """The directory every write for this target must stay inside.

        For a file target that is the document's own folder, so attachments land
        next to the document the user picked rather than in a sibling tree they
        never asked for.
        """
        location = self.location
        return location.parent if self.kind == "existing_file" else location

    @property
    def is_file_target(self) -> bool:
        return self.kind == "existing_file"

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "kind": self.kind,
            "location": str(self.location),
            "writeMode": self.write_mode,
            "dialect": self.dialect,
            "namingTemplate": self.naming_template,
            "heading": self.heading,
        }


def _text(raw: Any, field: str, limit: int) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise NoteTargetError(f"note_targets.{field} must be a string")
    value = raw.strip()
    if len(value) > limit:
        raise NoteTargetError(f"note_targets.{field} is too long")
    return value


def parse_target(raw: Any, *, base: Path | None = None) -> NoteTarget:
    """Validate one config entry into a :class:`NoteTarget`.

    Relative locations resolve against ``base`` (the config file's directory),
    matching how ``state_dir``/``intake`` already behave, so a config is
    portable between machines.
    """
    if not isinstance(raw, dict):
        raise NoteTargetError("each note target must be an object")
    target_id = _text(raw.get("id"), "id", 64)
    if not TARGET_KEY.fullmatch(target_id):
        raise NoteTargetError(f"invalid note target id: {target_id!r}")
    kind = _text(raw.get("kind"), "kind", 32) or "folder"
    if kind not in KINDS:
        raise NoteTargetError(f"note_targets.kind must be one of {list(KINDS)}")
    location_raw = _text(raw.get("location"), "location", 4096)
    if not location_raw:
        raise NoteTargetError(f"note target {target_id!r} has no location")
    location = Path(os.path.expanduser(os.path.expandvars(location_raw)))
    if not location.is_absolute():
        location = ((base or Path.cwd()) / location).resolve()
    if kind == "existing_file" and location.suffix.lower() != ".md":
        raise NoteTargetError("an existing_file target must name a .md document")
    write_mode = _text(raw.get("write_mode"), "write_mode", 32) or (
        "append" if kind == "existing_file" else "new_file")
    if write_mode not in WRITE_MODES:
        raise NoteTargetError(
            f"note_targets.write_mode must be one of {list(WRITE_MODES)}")
    if kind != "existing_file" and write_mode in FILE_ONLY_MODES:
        raise NoteTargetError(
            f"write_mode {write_mode!r} needs kind=existing_file")
    if kind == "existing_file" and write_mode == "new_file":
        raise NoteTargetError(
            "an existing_file target cannot use write_mode=new_file")
    default_dialect = kind if kind in DIALECTS else "plain"
    dialect = _text(raw.get("dialect"), "dialect", 32) or default_dialect
    if dialect not in DIALECTS:
        raise NoteTargetError(
            f"note_targets.dialect must be one of {list(DIALECTS)}")
    heading = _text(raw.get("heading"), "heading", MAX_HEADING_CHARS)
    if write_mode in {"insert_under_heading", "replace_section"} and not heading:
        raise NoteTargetError(f"write_mode {write_mode!r} requires a heading")
    naming = _text(raw.get("naming_template"), "naming_template", 200) \
        or DEFAULT_NAMING
    attachments = _text(raw.get("attachments_dir"), "attachments_dir", 100) \
        or "_attachments"
    if "/" in attachments or "\\" in attachments or attachments.startswith(".."):
        raise NoteTargetError("note_targets.attachments_dir must be a single name")
    raw_keep = raw.get("backup_keep", DEFAULT_BACKUP_KEEP)
    try:
        backup_keep = int(raw_keep)
    except (TypeError, ValueError) as exc:
        raise NoteTargetError("note_targets.backup_keep must be an integer") from exc
    if backup_keep < 0:
        raise NoteTargetError("note_targets.backup_keep must not be negative")
    label = _text(raw.get("label"), "label", MAX_LABEL_CHARS) or target_id
    return NoteTarget(
        id=target_id, label=label, kind=kind, location=location,
        write_mode=write_mode, dialect=dialect, naming_template=naming,
        heading=heading, attachments_dir=attachments, backup_keep=backup_keep,
    )


def legacy_target(vault_root: str | Path) -> dict[str, Any]:
    """The migration target for a config that only had ``vault_root``.

    Kind and dialect are both ``obsidian`` so an upgrading install keeps writing
    exactly the note it wrote before the abstraction existed.
    """
    return {
        "id": DEFAULT_TARGET_ID,
        "label": "Obsidian vault",
        "kind": "obsidian",
        "location": str(vault_root),
        "write_mode": "new_file",
        "dialect": "obsidian",
    }


def target_registry(config: dict[str, Any], *,
                    base: Path | None = None) -> dict[str, NoteTarget]:
    """All configured targets by id, migrating a legacy ``vault_root``.

    A config that declares neither ``note_targets`` nor ``vault_root`` is an
    error rather than a silent default, because guessing an output directory for
    someone's meeting notes is not a decision this code should make.
    """
    raw = config.get("note_targets")
    entries: list[Any]
    if raw is None:
        vault = config.get("vault_root")
        if not (isinstance(vault, str) and vault.strip()):
            raise NoteTargetError("no note target is configured")
        entries = [legacy_target(vault)]
    elif isinstance(raw, list):
        entries = raw
    else:
        raise NoteTargetError("note_targets must be a list")
    if not entries:
        raise NoteTargetError("no note target is configured")
    registry: dict[str, NoteTarget] = {}
    for entry in entries:
        target = parse_target(entry, base=base)
        if target.id in registry:
            raise NoteTargetError(f"duplicate note target id: {target.id!r}")
        registry[target.id] = target
    return registry


def default_target_id(config: dict[str, Any],
                      registry: dict[str, NoteTarget]) -> str:
    raw = config.get("default_note_target")
    if isinstance(raw, str) and raw.strip():
        key = raw.strip()
        if key not in registry:
            raise NoteTargetError(
                f"default_note_target is not a known target: {key}")
        return key
    if DEFAULT_TARGET_ID in registry:
        return DEFAULT_TARGET_ID
    return next(iter(registry))


def resolve_target(config: dict[str, Any], requested: Any = None, *,
                   base: Path | None = None) -> NoteTarget:
    """The target a job should publish to.

    ``requested`` is the id a recording carried in its metadata — the user's
    manual choice made before, during, or after the meeting. An unknown id is a
    hard error: silently falling back to the default would file a confidential
    meeting somewhere the user did not pick.
    """
    registry = target_registry(config, base=base)
    if requested is not None:
        if not isinstance(requested, str) or not requested.strip():
            raise NoteTargetError("invalid note target id")
        key = requested.strip()
        if key not in registry:
            raise NoteTargetError(f"unknown note target: {key}")
        return registry[key]
    return registry[default_target_id(config, registry)]


def with_location(target: NoteTarget, location: Path) -> NoteTarget:
    """A copy of ``target`` pointed at a document the user picked by hand."""
    if location.suffix.lower() != ".md":
        raise NoteTargetError("a picked note must be a .md document")
    write_mode = target.write_mode
    if write_mode not in FILE_ONLY_MODES:
        write_mode = "append"
    return replace(target, kind="existing_file", location=location,
                   write_mode=write_mode)


# --- naming -----------------------------------------------------------------

def safe_stem(raw: Any, fallback: str = "会议录音") -> str:
    text = UNSAFE_NAME.sub(" ", str(raw or "")).strip()
    text = re.sub(r"\s{2,}", " ", text).strip(". ")
    return text or fallback


def render_name(target: NoteTarget, fields: dict[str, str]) -> str:
    """Fill ``naming_template`` with sanitised fields, always ending in .md.

    Every substituted value passes through :func:`safe_stem`, so a meeting title
    of ``../../etc/passwd`` becomes an ordinary file name rather than a path.
    """
    def substitute(match: re.Match[str]) -> str:
        return safe_stem(fields.get(match.group(1), ""), "")

    rendered = re.sub(r"\{([a-z_]+)\}", substitute, target.naming_template)
    stem = safe_stem(rendered)
    return stem if stem.lower().endswith(".md") else f"{stem}.md"


# --- write safety -----------------------------------------------------------

def anchor(source_hash: str) -> str:
    """Hidden marker proving a given recording was already written here."""
    return f"<!-- aimeetings:{source_hash} -->"


def confine(root: Path, destination: Path) -> Path:
    """Reject any destination that escapes the target's root."""
    resolved_root = Path(root).resolve()
    resolved = Path(destination).resolve()
    if not resolved.is_relative_to(resolved_root):
        raise NoteTargetError("write destination escapes the note target")
    return resolved


def note_digest(path: Path) -> str:
    """Hash of the note as we last saw it, so an outside edit is detectable."""
    if not path.is_file():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _atomic_write_bytes(data: bytes, destination: Path) -> None:
    """Write ``data`` to ``destination`` or leave whatever was there alone.

    The bytes go to a temp file beside the destination, are flushed and
    fsynced, then read back and checked for both size and SHA-256 before the
    rename. An interrupted or short write therefore never reaches the final
    name, and a failure leaves no debris.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name("." + destination.name + ".partial")
    expected_hash = hashlib.sha256(data).hexdigest()
    try:
        with partial.open("wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        actual = partial.read_bytes()
        if len(actual) != len(data):
            raise OSError("atomic write verification failed: size mismatch")
        if hashlib.sha256(actual).hexdigest() != expected_hash:
            raise OSError("atomic write verification failed: hash mismatch")
        replace_durably(partial, destination)
    except Exception:
        partial.unlink(missing_ok=True)
        raise


def _backup_token(item: Path, stem: str, suffix: str) -> str:
    """The truncated digest a ``.bak`` file's own name certifies."""
    prefix = f"{stem}."
    tail = f"{suffix}.bak"
    name = item.name
    if not name.startswith(prefix) or not name.endswith(tail):
        return ""
    return name[len(prefix):len(name) - len(tail)]


def _backup_is_sound(item: Path, token: str) -> bool:
    """Whether a ``.bak`` actually contains the bytes its name claims.

    The name carries a truncated digest, so the comparison is against that
    prefix. An unreadable file is unsound: it is no use as a backup either.
    """
    if not token:
        return False
    try:
        actual = hashlib.sha256(item.read_bytes()).hexdigest()
    except OSError:
        return False
    return actual[:len(token)] == token


def backup(path: Path, target: NoteTarget) -> Path | None:
    """Copy the current document aside before we modify it.

    Editing a document the user wrote by hand is the one irreversible thing this
    program does, so the previous revision is always recoverable even when the
    process dies mid-write.

    The copy is named after the digest of the bytes it holds, which makes the
    file name a certificate. It is therefore never trusted for merely existing:
    a copy left truncated by an earlier crash hashes to something other than
    its own name and is rewritten. The rewrite is a verified atomic replace, so
    the only two states on disk are the previous copy and the complete one.
    """
    if not path.is_file() or target.backup_keep <= 0:
        return None
    directory = path.parent / ".aimeetings-backups"
    directory.mkdir(parents=True, exist_ok=True)
    raw = path.read_bytes()
    token = hashlib.sha256(raw).hexdigest()[:12]
    copy = directory / f"{path.stem}.{token}{path.suffix}.bak"
    if not _backup_is_sound(copy, token):
        _atomic_write_bytes(raw, copy)
        try:
            # shutil.copy2 carried the note's mode across; keep doing so, or a
            # note the user made private would be backed up world-readable.
            os.chmod(copy, path.stat().st_mode & 0o7777)
        except OSError:
            pass

    # Retention is by soundness first, so a copy that does not hash to its own
    # name is always evicted before any healthy one -- a refreshed mtime can no
    # longer promote damaged bytes past a good revision. The copy just taken is
    # pinned: it is the revision about to be overwritten, the most valuable one
    # here. Healthy remainder falls back to mtime, oldest first, with the name
    # as a tiebreaker so a coarse filesystem clock still gives a stable order.
    def retention(item: Path) -> tuple[bool, bool, float, str]:
        sound = _backup_is_sound(
            item, _backup_token(item, path.stem, path.suffix))
        try:
            modified = item.stat().st_mtime
        except OSError:
            modified = 0.0
        return (item == copy, sound, modified, item.name)

    existing = sorted(
        directory.glob(f"{path.stem}.*{path.suffix}.bak"), key=retention)
    for stale in existing[:-target.backup_keep]:
        stale.unlink(missing_ok=True)
    return copy


def compose(existing: str, body: str, target: NoteTarget,
            marker: str) -> str | None:
    """The document's new full text, or ``None`` when the marker already exists.

    Returning ``None`` rather than rewriting makes publication idempotent: a
    retried job, a re-published recording, or a second approval leaves a
    hand-edited document untouched.
    """
    if marker and marker in existing:
        return None
    block = f"{marker}\n\n{body}".strip("\n") if marker else body.strip("\n")
    mode = target.write_mode
    if mode in {"new_file", "append"}:
        if not existing.strip():
            return block + "\n"
        return existing.rstrip("\n") + "\n\n" + block + "\n"
    if mode == "prepend":
        if not existing.strip():
            return block + "\n"
        return block + "\n\n" + existing.lstrip("\n")
    if mode in {"insert_under_heading", "replace_section"}:
        return _section_write(existing, block, target.heading,
                              replace_body=mode == "replace_section")
    raise NoteTargetError(f"unsupported write mode: {mode}")


def _heading_level(line: str) -> int:
    match = re.match(r"^(#{1,6})\s", line)
    return len(match.group(1)) if match else 0


def _section_write(existing: str, block: str, heading: str,
                   *, replace_body: bool) -> str:
    """Insert under, or replace the body of, a named heading.

    A missing heading is created at the end rather than raising: the user picked
    this document on purpose, and refusing to write would strand the meeting in
    the queue over a heading they can add later.
    """
    wanted = heading.strip().lstrip("#").strip().casefold()
    lines = existing.splitlines()
    start = -1
    level = 0
    for index, line in enumerate(lines):
        current = _heading_level(line)
        if current and line[current:].strip().casefold() == wanted:
            start = index
            level = current
            break
    if start < 0:
        prefix = existing.rstrip("\n")
        head = f"## {heading.strip().lstrip('#').strip()}"
        parts = [part for part in (prefix, head, block) if part]
        return "\n\n".join(parts) + "\n"
    end = len(lines)
    for index in range(start + 1, len(lines)):
        current = _heading_level(lines[index])
        if current and current <= level:
            end = index
            break
    body_lines = [] if replace_body else lines[start + 1:end]
    while body_lines and not body_lines[-1].strip():
        body_lines.pop()
    tail = lines[end:]
    merged = lines[:start + 1] + [""] + body_lines
    if body_lines:
        merged.append("")
    merged += block.splitlines() + [""]
    if tail:
        merged += tail
    return "\n".join(merged).rstrip("\n") + "\n"


def write_note(path: Path, body: str, target: NoteTarget, *,
               marker: str = "", expected_digest: str | None = None,
               writer: Any = None) -> dict[str, Any]:
    """Publish ``body`` into ``path`` under this target's rules.

    ``writer`` is the caller's atomic text writer (temp file + fsync + rename);
    injecting it keeps this module free of the queue's error taxonomy while
    reusing the verified write path already in production.

    ``expected_digest`` is the hash recorded when the document was last read. A
    mismatch means the user edited it in the meantime; rather than clobbering
    their work the note is published beside the original as ``<name>.conflict``
    and the caller is told, so nothing is ever lost.
    """
    root = target.root
    destination = confine(root, path)
    existing = destination.read_text(encoding="utf-8") if destination.is_file() else ""
    conflicted = False
    if expected_digest is not None and destination.is_file():
        if note_digest(destination) != expected_digest:
            conflicted = True
    if conflicted:
        destination = confine(
            root, destination.with_name(destination.stem + ".conflict.md"))
        existing = destination.read_text(encoding="utf-8") \
            if destination.is_file() else ""
    merged = compose(existing, body, target, marker)
    if merged is None:
        return {"written": False, "already": True, "path": str(destination),
                "conflict": conflicted}
    saved = backup(destination, target)
    write = writer or _default_writer
    write(merged, destination)
    return {
        "written": True,
        "already": False,
        "path": str(destination),
        "conflict": conflicted,
        "backup": str(saved) if saved else "",
        "digest": note_digest(destination),
    }


def _default_writer(text: str, destination: Path) -> None:
    # newline="\n" was the only reason this wrote in text mode; encoding here
    # keeps a single verified atomic implementation in this module rather than
    # two, one of which never checked what it had written.
    _atomic_write_bytes(text.encode("utf-8"), destination)


# --- dialects ---------------------------------------------------------------

def link(target: NoteTarget, relative: str, label: str = "") -> str:
    """A link to a published attachment in this target's dialect."""
    text = label or Path(relative).name
    if target.dialect == "obsidian":
        return f"[[{relative}]]"
    if target.dialect == "logseq":
        return f"[{text}]({relative})"
    return f"[{text}]({relative})"


def embed(target: NoteTarget, relative: str) -> str:
    """A transclusion where the dialect has one, a plain link where it doesn't."""
    if target.dialect == "obsidian":
        return f"![[{relative}]]"
    return link(target, relative)


def person(target: NoteTarget, name: str, *, linkable: bool) -> str:
    """A person reference: a backlink where the dialect supports one.

    ``linkable`` is the caller's judgement that this is a real person rather
    than an unresolved ``Speaker A`` placeholder, which must never become a
    note.
    """
    if not linkable:
        return name
    if target.dialect == "obsidian":
        return f"[[{name}]]"
    if target.dialect == "logseq":
        return f"[[{name}]]"
    return name


def task(target: NoteTarget, title: str, owner: str, due: str) -> str:
    """One action item in this target's dialect.

    Obsidian keeps the ``👤``/``📅`` markers the Tasks plugin queries. Logseq
    uses its own ``TODO`` keyword and ``DEADLINE`` line. Plain Markdown gets a
    checkbox with the metadata inline, which renders correctly everywhere and
    needs no plugin.
    """
    if target.dialect == "obsidian":
        return f"- [ ] {title} 👤 {owner} 📅 {due}"
    if target.dialect == "logseq":
        line = f"- TODO {title}"
        if owner:
            line += f" 负责人:: {owner}"
        if due and due != "TBD":
            line += f"\n  DEADLINE: <{due}>"
        return line
    parts = [f"- [ ] {title}"]
    details = []
    if owner:
        details.append(f"负责人 {owner}")
    if due:
        details.append(f"截止 {due}")
    if details:
        parts.append("（" + "，".join(details) + "）")
    return "".join(parts)


def describe(config: dict[str, Any], *, base: Path | None = None) -> dict[str, Any]:
    """Targets and the current default, for the control API's picker UI."""
    registry = target_registry(config, base=base)
    return {
        "targets": [target.to_json() for target in registry.values()],
        "default": default_target_id(config, registry),
        "kinds": list(KINDS),
        "writeModes": list(WRITE_MODES),
        "dialects": list(DIALECTS),
    }


__all__ = [
    "DEFAULT_TARGET_ID", "DIALECTS", "KINDS", "WRITE_MODES", "NoteTarget",
    "NoteTargetError", "anchor", "backup", "compose", "confine", "describe",
    "default_target_id", "embed", "legacy_target", "link", "note_digest",
    "parse_target", "person", "render_name", "resolve_target", "safe_stem",
    "target_registry", "task", "with_location", "write_note",
]
