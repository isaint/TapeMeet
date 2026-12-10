"""Vault-backed person profiles: voiceprint sidecars and meeting footprints.

The vault is the source of truth for a person's voiceprint. A person note
``People/张三.md`` gets a machine-readable sidecar next to it in a hidden
directory Obsidian does not index:

    People/张三.md
    People/.voiceprints/张三.vpr.json

The sidecar carries the same embedding structure the macOS capture app keeps in
its local ``speakers.json`` cache, plus a ``model_version`` (embeddings from
different models are not comparable) and a ``schema_version``. It is written
owner-only because a voiceprint is biometric data.

The app-owned part of the human-readable note is bounded by HTML comments so a
hand-written note is never clobbered:

    <!-- aimeetings:begin footprint -->
    ...generated...
    <!-- aimeetings:end footprint -->

Only three frontmatter keys are ever touched (``voiceprint``,
``voice_confirmed_count``, ``last_meeting``); every other line of the
frontmatter is preserved byte-for-byte.

Nothing in this module logs an embedding vector.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import re
import unicodedata
from pathlib import Path, PurePosixPath
from typing import Any

from . import note_targets
from . import person_identity
from .note_targets import NoteTarget, NoteTargetError

from .core import (
    _PEOPLE_GLOBS,
    LINK_UNSAFE,
    OBSIDIAN_TARGET,
    SPEAKER_LABEL,
    UNKNOWN_OWNER,
    PermanentError,
    _fm_plain,
    _fm_scalar,
    _fm_string_list,
    _person_ref,
    _set_fm_scalar,
    atomic_text,
    join_frontmatter,
    split_frontmatter,
)

# Request ceiling for a voiceprint upload. A 256-dim centroid plus three recent
# samples serialises to roughly 40 KB of JSON; the cap leaves headroom for a
# larger model without letting an unauthenticated-sized body through.
MAX_VOICEPRINT_BODY = 512 * 1024

VOICEPRINT_DIRNAME = ".voiceprints"
VOICEPRINT_SUFFIX = ".vpr.json"
VOICEPRINT_SCHEMA_VERSION = 1
FOOTPRINT_BLOCK_KEY = "footprint"
FOOTPRINT_HEADING = "## 会议足迹"

# Per-person structural limits. A voiceprint is a handful of small vectors; a
# body that exceeds these is either a bug or an attempt to use the vault as
# blob storage.
MAX_EMBEDDING_DIM = 4096
MAX_RECENT_SAMPLES = 16
MAX_NAME_LENGTH = 120
# Upper bound on transcripts scanned for one footprint request.
MAX_FOOTPRINT_SCAN = 2000
DEFAULT_FOOTPRINT_LIMIT = 50

# Characters that are illegal (or merely hostile) in a vault filename. `#^[]|`
# additionally break Obsidian wikilinks, so a name carrying them can never be
# stored under its own stem.
_ILLEGAL_STEM = re.compile(r"[\\/:*?\"<>|#^\[\]%\x00-\x1f\x7f]")
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_WINDOWS_RESERVED = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


# --- person names -----------------------------------------------------------


def validate_person_name(raw: Any) -> str:
    """Return a normalised person name, or raise ``PermanentError``.

    This is the traversal gate: a name is a *label*, never a path. Anything
    carrying a separator, a control character, or a relative-path component is
    rejected outright rather than sanitised, because silently rewriting
    ``../../etc/passwd`` into a filename would hide an attack instead of
    surfacing it.
    """
    if not isinstance(raw, str):
        raise PermanentError("invalid person name")
    # NFC so "å" typed as a+combining-ring and "å" precomposed resolve to one
    # person instead of two sidecars that never match.
    name = unicodedata.normalize("NFC", raw).strip()
    if not name or len(name) > MAX_NAME_LENGTH:
        raise PermanentError("invalid person name")
    if _CONTROL_CHARS.search(name):
        raise PermanentError("invalid person name")
    if "/" in name or "\\" in name or "\x00" in name:
        raise PermanentError("person name must not contain a path separator")
    if name in {".", ".."} or name.startswith("."):
        raise PermanentError("invalid person name")
    if name.endswith((".", " ")):
        raise PermanentError("invalid person name")
    # A placeholder is not a person. The vault convention (see `_person_ref`)
    # is that "待定"/"TBD" collapses to a single [[TBD]] link and an unresolved
    # diarisation label like "Speaker 2" stays plain text precisely so the vault
    # never accumulates notes that can never be merged into a contact. Creating
    # a *voiceprint profile* for one would do exactly that, and would attach a
    # real person's biometric data to a name that means "we don't know".
    normalized = _link_target(name)
    if not normalized or normalized.lower() in UNKNOWN_OWNER:
        raise PermanentError("person name is a placeholder")
    if SPEAKER_LABEL.fullmatch(normalized):
        raise PermanentError("person name is an unresolved speaker label")
    return name


def _stem_digest(name: str) -> str:
    return hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]


def _sanitized_stem(name: str) -> str:
    cleaned = _ILLEGAL_STEM.sub("_", name).strip(" .")
    return cleaned or "person"


def stem_candidates(name: str) -> list[str]:
    """Filesystem stems to try for ``name``, most preferred first.

    A name that is already filesystem-safe keeps its own stem, so the common
    case reads as ``.voiceprints/张三.vpr.json``. Anything else — illegal
    characters, a Windows reserved device name — only ever gets the
    digest-suffixed form. The digest is derived from the *original* name, so it
    is stable across machines and disambiguates two people whose sanitised
    stems collide (or who differ only by case on a case-insensitive volume).
    """
    sanitized = _sanitized_stem(name)
    suffixed = f"{sanitized}-{_stem_digest(name)}"
    if sanitized != name or sanitized.lower() in _WINDOWS_RESERVED:
        return [suffixed]
    return [sanitized, suffixed]


# --- vault locations --------------------------------------------------------


def default_people_dir(config: dict[str, Any]) -> str:
    """Vault-relative directory new person notes are created in.

    Read from ``people_dir`` in the queue config; falls back to the directory
    of the first configured person-note glob so the location is never hardcoded
    at two different layers.
    """
    configured = str((config or {}).get("people_dir") or "").strip().strip("/")
    if configured:
        return configured
    return str(PurePosixPath(_PEOPLE_GLOBS[0]).parent)


def default_topics_dir(config: dict[str, Any]) -> str:
    """Vault-relative folder of project/document notes that prose may link to.

    Empty unless the user sets ``topics_dir``, and deliberately has no default:
    guessing a folder would start writing backlinks into notes the user never
    pointed us at, and a wrong backlink is only discoverable from the other
    note, months later. Off until asked for.
    """
    return str((config or {}).get("topics_dir") or "").strip().strip("/")


def configured_people_extra_dirs(config: dict[str, Any]) -> tuple[str, ...]:
    """The configured people directory, as a safe extra dir for the people scan.

    `core.build_people_index` scans a fixed set of globs covering the two
    default vault layouts. A deployment that points ``people_dir`` somewhere
    else was therefore never indexed at all, so ``/v1/people`` returned an
    empty list with no error — indistinguishable from "this vault has no
    people".

    An absolute path, or one containing ``..``, is **dropped rather than
    sanitised**: quietly rewriting a path the user configured is worse than
    ignoring it, and the built-in globs still cover the defaults either way.
    Absoluteness is judged on the raw configured value, because
    `default_people_dir` strips a leading slash before we would see it.
    """
    raw = str((config or {}).get("people_dir") or "")
    cleaned = default_people_dir(config).strip().strip("/")
    if not cleaned:
        return ()
    if PurePosixPath(raw.strip()).is_absolute() or Path(raw.strip()).is_absolute():
        return ()
    if ".." in PurePosixPath(cleaned).parts:
        return ()
    return (cleaned,)


def people_target(config: dict[str, Any]) -> NoteTarget:
    """The note target person profiles live in: the configured default.

    Profiles are cross-meeting hubs, so they belong wherever the user's notes
    normally go rather than in a separate, Obsidian-only location. A legacy
    ``vault_root``-only config migrates to the Obsidian target, which is the
    same directory and the same dialect it always used.
    """
    try:
        return note_targets.resolve_target(config or {})
    except NoteTargetError as exc:
        raise PermanentError(str(exc)) from exc


def vault_root(config: dict[str, Any]) -> Path:
    """Directory person notes are read from and written to.

    Named for the vault it used to be hardwired to; it now follows the default
    note target so a user whose notes live in a plain folder still gets person
    profiles instead of ``vault_root is not configured``.
    """
    return people_target(config).root


def _resolve_in_vault(root: Path, relative: str) -> Path:
    """Resolve ``relative`` under ``root``, refusing anything that escapes it
    (including via an existing symlink on the way down)."""
    base = root.resolve()
    target = (base / relative).resolve()
    if not target.is_relative_to(base):
        raise PermanentError("path escapes vault")
    current = base
    for part in PurePosixPath(relative).parts:
        current = current / part
        if current.exists() and not current.resolve().is_relative_to(base):
            raise PermanentError("symlink escapes vault")
    return target


def find_person_note(root: Path, name: str) -> Path | None:
    """Locate an existing person note by exact stem, searching every configured
    person-note glob. Returns ``None`` when the person has no note yet."""
    base = root.resolve()
    for pattern in _PEOPLE_GLOBS:
        for path in sorted(base.glob(pattern)):
            if path.name.startswith("_") or path.suffix.lower() != ".md":
                continue
            if unicodedata.normalize("NFC", path.stem) != name:
                continue
            try:
                resolved = path.resolve()
            except OSError:
                continue
            if resolved.is_relative_to(base):
                return resolved
    return _find_by_alias(base, name)


def _find_by_alias(base: Path, name: str) -> Path | None:
    """Second pass: match `name` against a person note's `aliases` frontmatter.

    Without this the same human is two people to the runtime. `[[Dr. Smith]]`
    and `[[Smith, Alice]]` are how the same person shows up in different
    meetings, and matching on filename alone means a second note gets created,
    the footprint splits across both, and the profile under each is wrong.

    Deliberately a *fallback*, never a first pass: an exact filename match must
    always win, otherwise someone who listed a common first name as an alias
    would start swallowing other people's notes. `type: person` is required so
    an MOC or org note that happens to carry aliases cannot claim a name.
    """
    needle = unicodedata.normalize("NFC", name).casefold()
    if not needle:
        return None
    matches: list[Path] = []
    for pattern in _PEOPLE_GLOBS:
        for path in sorted(base.glob(pattern)):
            if path.name.startswith("_") or path.suffix.lower() != ".md":
                continue
            try:
                resolved = path.resolve()
                if not resolved.is_relative_to(base):
                    continue
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            fm_lines, _ = split_frontmatter(text)
            if fm_lines is None or _fm_plain(fm_lines, "type") != "person":
                continue
            aliases = {unicodedata.normalize("NFC", alias).casefold()
                       for alias in _fm_string_list(fm_lines, "aliases")}
            if needle in aliases and resolved not in matches:
                matches.append(resolved)
    # Two notes claiming the same alias is a vault the user has to fix; picking
    # one would silently attribute meetings to whichever sorted first.
    return matches[0] if len(matches) == 1 else None


def person_note_path(root: Path, name: str, config: dict[str, Any]) -> Path:
    """The person note for ``name``: the existing one when present, otherwise
    the path it would be created at inside the configured people directory."""
    existing = find_person_note(root, name)
    if existing is not None:
        return existing
    folder = default_people_dir(config)
    relative = f"{folder}/{name}.md" if folder else f"{name}.md"
    return _resolve_in_vault(root, relative)


def ensure_person_note(note: Path, name: str, root: Path) -> bool:
    """Create a minimal ``type: person`` note when it doesn't exist yet.
    Returns True when a note was created."""
    if note.is_file():
        return False
    body = "\n".join([
        "---",
        f"title: {json.dumps(name, ensure_ascii=False)}",
        "type: person",
        "source: AIMeetings",
        "---",
        "",
        f"# {name}",
        "",
    ])
    atomic_text(body, note, root)
    return True


def voiceprint_dir(note: Path) -> Path:
    return note.parent / VOICEPRINT_DIRNAME


def _sidecar_owner(path: Path) -> str | None:
    """The ``name`` recorded inside an existing sidecar, or None when the file
    is missing or unreadable."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if isinstance(payload, dict) and isinstance(payload.get("name"), str):
        return unicodedata.normalize("NFC", payload["name"])
    return None


def sidecar_path(note: Path, name: str, *, existing_only: bool = False) -> Path | None:
    """Resolve the ``.vpr.json`` path for ``name`` next to its note.

    Picks the first candidate stem that is either free or already owned by this
    person, so two people whose stems collide (case-insensitive volume, or the
    same sanitised form) never overwrite each other. With ``existing_only`` set,
    returns ``None`` unless a sidecar for this person is actually on disk.
    """
    folder = voiceprint_dir(note)
    fallback: Path | None = None
    for stem in stem_candidates(name):
        candidate = folder / f"{stem}{VOICEPRINT_SUFFIX}"
        if candidate.is_file():
            if _sidecar_owner(candidate) in (None, name):
                return candidate
            continue
        if fallback is None:
            fallback = candidate
    if existing_only:
        return None
    # Every candidate is taken by somebody else: fall back to the digest form,
    # which is unique per original name.
    return fallback or folder / f"{stem_candidates(name)[-1]}{VOICEPRINT_SUFFIX}"


def sidecar_reference(note: Path, sidecar: Path) -> str:
    """Note-relative reference stored in the ``voiceprint`` frontmatter key."""
    try:
        return sidecar.relative_to(note.parent).as_posix()
    except ValueError:
        return sidecar.name


# --- sidecar payload --------------------------------------------------------


def _finite_floats(raw: Any, field: str) -> list[float]:
    if not isinstance(raw, list) or not raw:
        raise PermanentError(f"invalid {field}")
    if len(raw) > MAX_EMBEDDING_DIM:
        raise PermanentError(f"invalid {field}")
    out: list[float] = []
    for value in raw:
        # bool is an int subclass; a JSON `true` is not a coordinate.
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise PermanentError(f"invalid {field}")
        number = float(value)
        if not math.isfinite(number):
            raise PermanentError(f"invalid {field}")
        out.append(number)
    return out


def normalize_voiceprint(payload: Any, name: str, *, now: str | None = None) -> dict[str, Any]:
    """Validate an uploaded voiceprint and return the canonical sidecar dict.

    Rejects a payload whose vectors are not finite numbers, whose dimensions
    disagree between the centroid and the recent samples, or that omits the
    embedding model version — a vector produced by a different model is not
    comparable and must never be silently matched against.
    """
    if not isinstance(payload, dict):
        raise PermanentError("invalid voiceprint")
    model_version = payload.get("model_version")
    if not isinstance(model_version, str) or not model_version.strip():
        raise PermanentError("invalid model_version")
    model_version = model_version.strip()
    if len(model_version) > 120:
        raise PermanentError("invalid model_version")

    raw_samples = payload.get("embeddings") or []
    if not isinstance(raw_samples, list) or len(raw_samples) > MAX_RECENT_SAMPLES:
        raise PermanentError("invalid embeddings")
    embeddings = [_finite_floats(vector, "embeddings") for vector in raw_samples]

    centroid_raw = payload.get("centroid")
    centroid = None if centroid_raw is None else _finite_floats(centroid_raw, "centroid")
    if centroid is None and not embeddings:
        raise PermanentError("voiceprint carries no embedding")

    dims = {len(vector) for vector in embeddings}
    if centroid is not None:
        dims.add(len(centroid))
    if len(dims) > 1:
        raise PermanentError("voiceprint dimensions disagree")

    return {
        "schema_version": VOICEPRINT_SCHEMA_VERSION,
        "model_version": model_version,
        "name": name,
        "centroid": centroid,
        "centroid_sample_count": _non_negative_int(payload.get("centroid_sample_count")),
        "embeddings": embeddings,
        "use_count": _non_negative_int(payload.get("use_count")),
        "last_used": _iso_or_none(payload.get("last_used")),
        "updated_at": now or utcnow(),
        "source_device": _short_text(payload.get("source_device"), 64),
    }


def _non_negative_int(raw: Any) -> int:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return 0
    value = int(raw)
    return value if value > 0 else 0


def _short_text(raw: Any, limit: int) -> str:
    if not isinstance(raw, str):
        return ""
    return _CONTROL_CHARS.sub("", raw).strip()[:limit]


def _iso_or_none(raw: Any) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()[:40]
    try:
        dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return text


def utcnow() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def voiceprint_summary(payload: dict[str, Any]) -> dict[str, Any]:
    """Vector-free view of a sidecar, for listings and write acknowledgements."""
    centroid = payload.get("centroid")
    embeddings = payload.get("embeddings") or []
    dimension = 0
    if isinstance(centroid, list) and centroid:
        dimension = len(centroid)
    elif embeddings and isinstance(embeddings[0], list):
        dimension = len(embeddings[0])
    return {
        "name": payload.get("name", ""),
        "modelVersion": payload.get("model_version", ""),
        "schemaVersion": payload.get("schema_version", VOICEPRINT_SCHEMA_VERSION),
        "dimension": dimension,
        "sampleCount": len(embeddings),
        "centroidSampleCount": payload.get("centroid_sample_count", 0),
        "useCount": payload.get("use_count", 0),
        "lastUsed": payload.get("last_used"),
        "updatedAt": payload.get("updated_at"),
    }


def read_sidecar(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def write_sidecar(path: Path, payload: dict[str, Any], root: Path) -> None:
    """Persist a sidecar owner-only. The hidden directory is created with
    owner-only permissions too, so a voiceprint is never group/world readable
    even for the instant between create and chmod."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    atomic_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", path, root)
    os.chmod(path, 0o600)


# --- managed regions in the person note -------------------------------------


def _block_markers(key: str) -> tuple[str, str]:
    return f"<!-- aimeetings:begin {key} -->", f"<!-- aimeetings:end {key} -->"


def replace_managed_block(body: str, key: str, content: str) -> str:
    """Idempotently replace the app-owned region named ``key``.

    Everything outside the markers is preserved byte-for-byte. An unbalanced
    marker pair (a user deleted the end marker) is treated as "no block": a new
    one is appended rather than swallowing the rest of the note.
    """
    begin, end = _block_markers(key)
    start = body.find(begin)
    stop = body.find(end, start + len(begin)) if start != -1 else -1
    block = f"{begin}\n{content.rstrip()}\n{end}" if content.strip() else f"{begin}\n{end}"
    if start != -1 and stop != -1:
        return body[:start] + block + body[stop + len(end):]
    prefix = body.rstrip("\n")
    separator = "\n\n" if prefix else ""
    return f"{prefix}{separator}{block}\n"


def remove_managed_block(body: str, key: str) -> str:
    begin, end = _block_markers(key)
    start = body.find(begin)
    stop = body.find(end, start + len(begin)) if start != -1 else -1
    if start == -1 or stop == -1:
        return body
    return (body[:start].rstrip("\n") + "\n" + body[stop + len(end):].lstrip("\n")).rstrip("\n") + "\n"


def _remove_fm_scalar(fm_lines: list[str], key: str) -> list[str]:
    prefix = key + ":"
    return [line for line in fm_lines if not line.startswith(prefix)]


# Characters that would terminate or re-target an Obsidian wikilink. Kept as a
# module-level pattern because an f-string expression may not contain a
# backslash before Python 3.12, and 3.11 is the floor (the macOS app bundles
# CPython 3.11).
def _link_target(name: str) -> str:
    """Normalise a name into the exact text a wikilink should point at.

    Byte-identical to what ``core._person_ref`` produces for a real name, and
    deliberately so: an Obsidian wikilink resolves by name, so if the meeting
    note says ``[[Aki Liu]]`` while the person profile says ``[[AkiLiu]]`` they
    address two different notes and the backlink that makes a person profile a
    cross-meeting hub silently does not exist.

    That means the *replacement* matters as much as the character class —
    substituting a space (then collapsing runs) rather than deleting is what
    keeps ``Aki[Liu]`` rendering as ``Aki Liu`` on both sides.
    """
    cleaned = LINK_UNSAFE.sub(" ", str(name or "")).strip()
    return re.sub(r"\s+", " ", cleaned)


def _wikilink(target: str, note_target: NoteTarget | None = None,
              note_path: str = "") -> str:
    """Render a **meeting** reference in the note target's dialect.

    Only the link-safety normalisation of ``_person_ref`` is shared, not its
    person-specific branches: a meeting legitimately named "Unknown" must not
    collapse to ``[[TBD]]``, and one named "Speaker training" matches
    ``SPEAKER_LABEL`` and would lose its link entirely. Those branches belong to
    person names, which are gated in `validate_person_name` instead.

    ``note_target`` defaults to Obsidian so every existing caller keeps emitting
    the byte-identical ``[[wikilink]]`` it always did. A plain-Markdown target
    gets a real relative link when the caller knows the meeting's path, and the
    bare title when it does not — never a wikilink Obsidian alone can resolve.
    """
    text = _link_target(target)
    dialect = (note_target or OBSIDIAN_TARGET).dialect
    if dialect in ("obsidian", "logseq"):
        return f"[[{text}]]"
    if note_path:
        return f"[{text}]({note_path})"
    return text


def _format_minutes(seconds: float | None) -> str:
    if seconds is None or seconds <= 0:
        return ""
    if seconds < 60:
        return f"≈{int(round(seconds))} 秒"
    return f"≈{int(round(seconds / 60))} 分钟"


def render_footprint(rows: list[dict[str, Any]],
                     target: NoteTarget | None = None) -> str:
    """Markdown for the ``## 会议足迹`` managed region — meeting link, speaking
    time, viewpoint count, newest first, rendered in ``target``'s dialect."""
    lines = [FOOTPRINT_HEADING, ""]
    if not rows:
        lines.append("_暂无会议记录。_")
        return "\n".join(lines)
    for row in rows:
        link = _wikilink(str(row.get("meeting", "")), target,
                         str(row.get("note_path", "")))
        parts = [f"- {link}"]
        spoken = _format_minutes(row.get("spoken_seconds"))
        if spoken:
            parts.append(f"发言 {spoken}")
        elif row.get("utterances"):
            parts.append(f"发言 {row['utterances']} 次")
        if row.get("viewpoints"):
            parts.append(f"观点 {row['viewpoints']} 条")
        lines.append(" · ".join(parts))
    return "\n".join(lines)


def apply_person_note_update(
    text: str,
    *,
    voiceprint_ref: str | None,
    confirmed_count: int | None,
    last_meeting: str | None,
    footprint: str | None,
    target: NoteTarget | None = None,
) -> str:
    """Rewrite only the app-owned frontmatter keys and the footprint region.

    ``None`` for any argument means "leave that key alone"; passing an empty
    string for ``voiceprint_ref`` removes the voiceprint keys (the deletion
    path). User keys, their order, and the note body outside the managed
    markers are untouched.

    Storing a voiceprint is the moment the app first takes ownership of a
    person note, so that is where the note gains a durable ``person_id``: a
    UUIDv4 the macOS client can name in speaker-identity evidence. It is minted
    exactly once and never rewritten, so every later update leaves it stable.
    The deletion path deliberately does not touch it (see
    ``clear_person_note_voiceprint``).
    """
    if isinstance(voiceprint_ref, str) and voiceprint_ref != "":
        text, _ = person_identity.ensure_person_id(text)
    fm_lines, body = split_frontmatter(text)
    if fm_lines is None:
        fm_lines, body = [], text.lstrip("\n")
    if voiceprint_ref == "":
        fm_lines = _remove_fm_scalar(fm_lines, "voiceprint")
        fm_lines = _remove_fm_scalar(fm_lines, "voice_confirmed_count")
    elif voiceprint_ref is not None:
        fm_lines = _set_fm_scalar(
            fm_lines, "voiceprint", json.dumps(voiceprint_ref, ensure_ascii=False))
    if voiceprint_ref != "" and confirmed_count is not None:
        fm_lines = _set_fm_scalar(fm_lines, "voice_confirmed_count", str(max(0, confirmed_count)))
    if last_meeting == "":
        fm_lines = _remove_fm_scalar(fm_lines, "last_meeting")
    elif last_meeting is not None:
        fm_lines = _set_fm_scalar(
            fm_lines, "last_meeting",
            json.dumps(_wikilink(last_meeting, target), ensure_ascii=False))
    if footprint is not None:
        body = replace_managed_block(body, FOOTPRINT_BLOCK_KEY, footprint)
    return join_frontmatter(fm_lines, body)


def clear_person_note_voiceprint(text: str) -> str:
    """Deletion path: drop the voiceprint keys and the footprint region, leaving
    every hand-written byte in place.

    The durable ``person_id`` is deliberately kept. Deleting a voiceprint
    withdraws biometric data; it does not dissolve the person. Removing the id
    would orphan any existing speaker-identity evidence and mint a fresh id on
    the next voiceprint, silently splitting one person's history in two.
    """
    fm_lines, body = split_frontmatter(text)
    if fm_lines is None:
        return text
    fm_lines = _remove_fm_scalar(fm_lines, "voiceprint")
    fm_lines = _remove_fm_scalar(fm_lines, "voice_confirmed_count")
    return join_frontmatter(fm_lines, remove_managed_block(body, FOOTPRINT_BLOCK_KEY))


# --- meeting footprint ------------------------------------------------------

_SPEAKER_LINE = re.compile(r"(?m)^\*\*(?:Speaker (?P<label>[^:*\n]+?)|\[\[(?P<name>[^\]\n]+)\]\]):\*\*(?P<text>.*)$")


def _speaker_labels_for(fm_lines: list[str], name: str) -> set[str]:
    raw = _fm_scalar(fm_lines, "speakers") if fm_lines else None
    if not raw:
        return set()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return set()
    if not isinstance(parsed, dict):
        return set()
    return {str(key) for key, value in parsed.items()
            if isinstance(value, str) and value.strip() == name}


def _count_viewpoints(draft: Path, name: str) -> int:
    """Bullets under the person's heading in an AI draft.

    The heading is rebuilt with `_person_ref` — the same function that wrote it
    in `core._render_speaker` — rather than interpolating the raw name. Building
    the needle a second way is how this silently returns 0 for every name that
    needed sanitising, which is exactly the class of name a person profile is
    most likely to have.
    """
    try:
        text = draft.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return 0
    heading = f"### {_person_ref(name)}"
    start = text.find(heading)
    if start == -1:
        return 0
    rest = text[start + len(heading):]
    count = 0
    for line in rest.split("\n"):
        stripped = line.strip()
        if stripped.startswith("#"):
            break
        if stripped.startswith("- ") or stripped.startswith("* "):
            count += 1
    return count


def _total_duration(fm_lines: list[str]) -> float | None:
    raw = _fm_scalar(fm_lines, "audio_metrics")
    if not raw:
        return None
    try:
        metrics = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(metrics, dict):
        return None
    durations = [
        float(entry["duration_seconds"])
        for entry in metrics.values()
        if isinstance(entry, dict) and isinstance(entry.get("duration_seconds"), (int, float))
    ]
    finite = [value for value in durations if math.isfinite(value) and value > 0]
    return max(finite) if finite else None


def _transcript_stats(body: str, name: str, labels: set[str]) -> tuple[int, int, int]:
    """(utterances by the person, characters by the person, total characters)."""
    utterances = 0
    person_chars = 0
    total_chars = 0
    for match in _SPEAKER_LINE.finditer(body):
        spoken = len(match.group("text").strip())
        total_chars += spoken
        label = match.group("label")
        linked = match.group("name")
        mine = (label is not None and label.strip() in labels) or (
            linked is not None and linked.strip() == name)
        if mine:
            utterances += 1
            person_chars += spoken
    return utterances, person_chars, total_chars


def build_footprint(root: Path, name: str, limit: int = DEFAULT_FOOTPRINT_LIMIT,
                    target: NoteTarget | None = None) -> list[dict[str, Any]]:
    """Meetings this person spoke in, newest first.

    ``spoken_seconds`` is an estimate: published transcripts carry no per-line
    timing, so the person's share of the transcript text is scaled by the
    recording's duration. It is ``None`` when the duration is unknown, rather
    than guessed — the renderer then falls back to an utterance count.
    """
    base = root.resolve()
    # The attachments directory name is per-target, so a folder target that
    # calls it something else still gets its transcripts scanned.
    attachments = (target or OBSIDIAN_TARGET).attachments_dir
    rows: list[dict[str, Any]] = []
    scanned = 0
    for transcript in sorted(base.glob(f"**/{attachments}/*.transcript.md")):
        if scanned >= MAX_FOOTPRINT_SCAN:
            break
        scanned += 1
        try:
            if not transcript.resolve().is_relative_to(base):
                continue
            text = transcript.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        fm_lines, body = split_frontmatter(text)
        fm_lines = fm_lines or []
        labels = _speaker_labels_for(fm_lines, name)
        utterances, person_chars, total_chars = _transcript_stats(body, name, labels)
        if not utterances:
            continue
        stem = transcript.name[: -len(".transcript.md")]
        duration = _total_duration(fm_lines)
        spoken = None
        if duration is not None and total_chars > 0:
            spoken = duration * person_chars / total_chars
        note_dir = transcript.parent.parent
        rows.append({
            "meeting": stem,
            "note_path": (note_dir / f"{stem}.md").relative_to(base).as_posix(),
            "transcript_path": transcript.relative_to(base).as_posix(),
            "recorded_at": _fm_plain(fm_lines, "recorded_at"),
            "utterances": utterances,
            "spoken_seconds": None if spoken is None else round(spoken, 1),
            "viewpoints": _count_viewpoints(transcript.parent / f"{stem}.ai-draft.md", name),
        })
    rows.sort(key=lambda row: (row["recorded_at"] or "", row["meeting"]), reverse=True)
    return rows[: max(1, limit)]
