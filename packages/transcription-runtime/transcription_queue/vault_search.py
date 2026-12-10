"""Search the user's own notes, not just what this app produced.

Two features needed the same thing and would otherwise have grown two different
notions of "search the vault".

`/v1/search` (requirement 2, 速查) said "full-text search" but iterated the job
table and grepped the `transcript` and `ai-draft` attachments this app wrote. A
user asking "what did I write about the vendor contract" got nothing back unless
the phrase happened to appear in a recording we transcribed.

`consultation` (requirement 7) answered 会中内容 from the meeting journals but
could not answer 背景 — what was decided about this topic before, or who this
person is — because a decision recorded in a note the user typed by hand is not
in any journal.

So the scan lives here once and both consume it. Ranking is deliberately shared
with :mod:`meeting_search`: the same tokenizer, so a Chinese query behaves
identically whether the answer comes from a caption or from a note, and a
`score` from either side is on the same scale and can be compared.

## The bound is ours and it is stated

The old handler inherited its bound from the job table — at most `limit` jobs,
`MAX_CONTENT_BYTES` per file. A vault is not the job table: it can hold tens of
thousands of notes, and inheriting a bound that no longer fits is how a "cheap
local grep" becomes a five-second hang on a hotkey. Every bound below is
explicit, and when one is hit the result says so rather than quietly returning a
short list that looks complete.

## What is never done here

Nothing is written. There is no persisted index, no cache file, no copy of note
bodies anywhere on disk. A search that materialised an index would leave the
user's note content sitting in a second location they never agreed to, which for
notes about people and contracts is a meaningfully different privacy posture
from "the notes are in my vault". The cost is that every search re-reads; the
bounds below are what make that affordable.

Reads never leave the configured note-target roots, symlinks are not followed,
and the vault location comes from `note_targets` rather than an assumed Obsidian
path, because `KINDS` is `folder | existing_file | obsidian | logseq`.
"""

from __future__ import annotations

import math
import os
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Sequence

from .meeting_search import MAX_QUERY_LENGTH, tokenize
from .note_targets import NoteTarget, NoteTargetError, target_registry

__all__ = [
    "VAULT_SOURCE",
    "VaultHit",
    "VaultScanReport",
    "MAX_NOTES_SCANNED",
    "MAX_NOTE_BYTES",
    "MAX_DEPTH",
    "SKIPPED_DIR_NAMES",
    "NOTE_SUFFIXES",
    "vault_roots",
    "iter_notes",
    "search_vault",
]

#: The `source` label a vault hit carries, so a caller merging these with
#: journal excerpts can always tell which corpus a passage came from. Journal
#: sources are event types; this is not one, and must never collide with one.
VAULT_SOURCE = "vault_note"

#: Notes opened in one search. A vault with more than this is searched
#: partially and the caller is told so.
MAX_NOTES_SCANNED = 2000

#: Bytes read per note. Beyond this a note is scanned truncated rather than
#: skipped: a 4 MB daily-log note is exactly the kind of file a user searches,
#: and skipping it silently would make it permanently unfindable.
MAX_NOTE_BYTES = 512 * 1024

#: Directory levels below a root. Deep trees are legitimate; unbounded recursion
#: into one is how a misconfigured root pointed at `/` becomes a hang.
MAX_DEPTH = 10

#: Directories never descended into. `_attachments` holds this app's own
#: transcript and draft sidecars, which `/v1/search` already covers through the
#: job table — indexing them here would return every hit twice, once as a
#: transcript row and once as a "note".
SKIPPED_DIR_NAMES = frozenset({
    "_attachments", ".obsidian", ".trash", ".git", ".stfolder", ".stversions",
    "node_modules", "__pycache__", "logseq",
})

NOTE_SUFFIXES = (".md", ".markdown")

MAX_SNIPPET_CHARS = 240

# Frontmatter and the materializer's own region markers are structure, not
# prose. Left in, a query for a person's name would match the `participants`
# marker of every meeting they ever attended and bury the one note that actually
# discusses them.
_MARKER_RE = re.compile(r"^<!--\s*aimeetings(?:-quoted)?:.*?-->\s*$")


@dataclass(frozen=True)
class VaultHit:
    """One matching note passage, with everything a result row needs.

    Carries `note_path` (vault-relative, for display and for opening the note),
    `target_id` (which configured destination it came from, because a user may
    have several) and `line`, so a caller can jump to the passage rather than
    reopening a 3000-line note at the top.
    """

    target_id: str
    note_path: str
    note_name: str
    line: int
    text: str
    modified_at: str
    score: float = 0.0

    @property
    def source_label(self) -> str:
        return VAULT_SOURCE

    def as_public(self) -> dict[str, Any]:
        return {
            "kind": "note",
            "source": VAULT_SOURCE,
            "targetId": self.target_id,
            "noteName": self.note_name,
            "notePath": self.note_path,
            "line": self.line,
            "snippet": self.text,
            "updatedAt": self.modified_at,
            "score": round(self.score, 4),
        }


@dataclass(frozen=True)
class VaultScanReport:
    """What the scan actually covered.

    Returned alongside the hits because a truncated search that looks like a
    complete one is the failure this whole module is bounded to avoid: the user
    concludes they never wrote the note, when in fact we stopped looking.
    """

    notes_scanned: int
    notes_matched: int
    truncated: bool
    roots: tuple[str, ...]

    def as_public(self) -> dict[str, Any]:
        return {
            "notesScanned": self.notes_scanned,
            "notesMatched": self.notes_matched,
            "truncated": self.truncated,
            "roots": len(self.roots),
        }


def vault_roots(config: dict[str, Any], *,
                base: Path | None = None) -> list[tuple[NoteTarget, Path]]:
    """Every configured destination, as `(target, path to scan)`.

    An `existing_file` target scans only that file. Its `root` is the
    document's *parent folder*, which for someone who pointed the app at
    `~/notes.md` is their home directory — walking it would read thousands of
    files the user never associated with this app.

    A config with no target at all yields nothing rather than raising: search is
    a read-only convenience and must not be the thing that breaks a fresh
    install, unlike publishing, where guessing a destination is unacceptable.
    """
    try:
        registry = target_registry(config, base=base)
    except NoteTargetError:
        return []
    picked: list[tuple[NoteTarget, Path]] = []
    seen: set[str] = set()
    for target in registry.values():
        path = target.location if target.is_file_target else target.root
        try:
            resolved = path.resolve()
        except OSError:
            continue
        key = str(resolved)
        if key in seen:
            continue
        seen.add(key)
        picked.append((target, resolved))
    return picked


def _nested_in(candidate: Path, roots: Sequence[Path]) -> bool:
    """Whether `candidate` sits inside another configured root.

    Two targets pointed at a folder and its parent would otherwise walk the
    shared subtree twice and return each note twice, which reads as duplicate
    results rather than as a configuration overlap.
    """
    for other in roots:
        if other == candidate:
            continue
        if candidate.is_relative_to(other):
            return True
    return False


def iter_notes(root: Path, *, budget: int) -> Iterator[Path]:
    """Markdown files under `root`, breadth-first, at most `budget` of them.

    Symlinks are not followed. A vault that contains a link to the home
    directory would otherwise let a search read arbitrary files outside the root
    the user configured, which is the one thing this module must never do.
    """
    if budget <= 0:
        return
    if root.is_file():
        if root.suffix.lower() in NOTE_SUFFIXES:
            yield root
        return
    produced = 0
    queue: list[tuple[Path, int]] = [(root, 0)]
    while queue:
        directory, depth = queue.pop(0)
        try:
            entries = sorted(os.scandir(directory), key=lambda item: item.name)
        except OSError:
            # An unreadable folder must not end the walk: one permission-denied
            # subdirectory would otherwise make the rest of the vault
            # unsearchable, and the user would see an empty result, not a cause.
            continue
        for entry in entries:
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir():
                    if entry.name in SKIPPED_DIR_NAMES or entry.name.startswith("."):
                        continue
                    if depth + 1 <= MAX_DEPTH:
                        queue.append((Path(entry.path), depth + 1))
                    continue
                if not entry.is_file():
                    continue
            except OSError:
                continue
            if entry.name.startswith("."):
                continue
            if not entry.name.lower().endswith(NOTE_SUFFIXES):
                continue
            yield Path(entry.path)
            produced += 1
            if produced >= budget:
                return


def _read(path: Path) -> str:
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_NOTE_BYTES)
    except OSError:
        return ""
    return raw.decode("utf-8", errors="replace")


def _modified_at(path: Path) -> str:
    try:
        stamp = path.stat().st_mtime
    except OSError:
        return ""
    return datetime.fromtimestamp(stamp, tz=timezone.utc).isoformat(
        timespec="seconds").replace("+00:00", "Z")


def _passages(text: str) -> list[tuple[int, str]]:
    """Scorable units: one per non-empty, non-structural line.

    Line-level rather than note-level so a result row can show the sentence that
    matched and a caller can jump to it. Note-level scoring would return "this
    30-page note mentions it somewhere", which is the answer the old
    name-matching search already gave.
    """
    passages: list[tuple[int, str]] = []
    in_frontmatter = False
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if number == 1 and line == "---":
            in_frontmatter = True
            continue
        if in_frontmatter:
            if line in ("---", "..."):
                in_frontmatter = False
            continue
        if not line or _MARKER_RE.match(line):
            continue
        passages.append((number, line[:MAX_SNIPPET_CHARS]))
    return passages


def search_vault(
    config: dict[str, Any],
    query: str,
    *,
    base: Path | None = None,
    limit: int = 12,
    max_notes: int = MAX_NOTES_SCANNED,
) -> tuple[list[VaultHit], VaultScanReport]:
    """Rank passages in the user's notes against `query`.

    Returns the hits and a report of what was covered. Scoring is tf-idf over
    the passages actually considered, matching :func:`meeting_search.search`, so
    the two corpora can be merged and compared without one systematically
    outranking the other for reasons of arithmetic rather than relevance.
    """
    needle = (query or "").strip()
    roots = vault_roots(config, base=base)
    if not needle or not roots:
        return [], VaultScanReport(0, 0, False, tuple(str(path) for _, path in roots))
    query_tokens = set(tokenize(needle[:MAX_QUERY_LENGTH]))
    if not query_tokens:
        return [], VaultScanReport(0, 0, False, tuple(str(path) for _, path in roots))

    all_paths = [path for _, path in roots]
    candidates: list[tuple[VaultHit, Counter]] = []
    scanned = 0
    matched_notes = 0
    truncated = False

    for target, root in roots:
        if _nested_in(root, all_paths):
            continue
        remaining = max_notes - scanned
        if remaining <= 0:
            truncated = True
            break
        for note in iter_notes(root, budget=remaining):
            scanned += 1
            text = _read(note)
            if not text:
                continue
            note_matched = False
            for number, line in _passages(text):
                tokens = Counter(tokenize(line))
                if not (query_tokens & tokens.keys()):
                    continue
                note_matched = True
                candidates.append((
                    VaultHit(
                        target_id=target.id,
                        note_path=_relative(note, root),
                        note_name=note.stem,
                        line=number,
                        text=line,
                        modified_at=_modified_at(note),
                    ),
                    tokens,
                ))
            if note_matched:
                matched_notes += 1
        if scanned >= max_notes:
            truncated = True
            break

    report = VaultScanReport(
        notes_scanned=scanned,
        notes_matched=matched_notes,
        truncated=truncated,
        roots=tuple(str(path) for _, path in roots),
    )
    if not candidates:
        return [], report

    document_frequency: Counter = Counter()
    for _, tokens in candidates:
        document_frequency.update(query_tokens & tokens.keys())
    total = len(candidates)

    scored: list[VaultHit] = []
    for hit, tokens in candidates:
        matched = query_tokens & tokens.keys()
        length = max(sum(tokens.values()), 1)
        raw = 0.0
        for token in matched:
            idf = math.log(1 + total / document_frequency[token])
            raw += idf * tokens[token] / length
        score = raw * (len(matched) / len(query_tokens))
        if score <= 0:
            continue
        scored.append(
            VaultHit(
                target_id=hit.target_id,
                note_path=hit.note_path,
                note_name=hit.note_name,
                line=hit.line,
                text=hit.text,
                modified_at=hit.modified_at,
                score=score,
            )
        )

    # Ties broken by path then line, never by walk order, so repeating a search
    # returns the same list and a result the user clicked yesterday is still
    # in the same place.
    scored.sort(key=lambda item: (-item.score, item.note_path, item.line))
    return scored[: max(1, limit)], report


def _relative(note: Path, root: Path) -> str:
    """The note's path as the user would recognise it.

    Vault-relative, POSIX-separated, because it is shown in a UI and used to
    open the note; an absolute path would also leak the user's home directory
    name into every search response.
    """
    try:
        return note.relative_to(root).as_posix()
    except ValueError:
        return note.name
