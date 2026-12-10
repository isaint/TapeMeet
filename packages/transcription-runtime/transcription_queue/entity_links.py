"""Turn plain mentions inside a note body into vault backlinks.

A meeting note is only worth keeping if it connects to the rest of the vault:
「李四 负责跟进定价」 should show up in 李四's backlinks and in the pricing
project's, not sit as an orphan sentence in one meeting file. The user typed
that sentence into a quick-note box during a meeting, though, so they cannot be
asked to type wikilink brackets — the linking has to happen at render time.

Which is exactly why this module is conservative to the point of being boring:
a wrong backlink is worse than a missing one. It creates the impression that
somebody said something in a meeting they were not in, and in Obsidian it is
invisible from the note you are reading — you only find it from the *other*
side, months later. So a mention is linked only when a human has already
vouched for that entity:

* people are linked only if a human confirmed the identity and the vault holds
  a note under that name (the same ``linkable`` rule the participant list uses);
* topics are linked only from a directory the user explicitly configured, which
  is empty by default, so no vault gains links it did not ask for.

Nothing here invents a note. Every name linked is a note that already exists.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

from . import note_targets
from .note_targets import NoteTarget

# One character is not a mention, it is a coincidence: a person note called
# "明" would linkify every 说明, 明天 and 明确 in the transcript.
MIN_NAME_CHARS = 2

# A name longer than this is not something a person types mid-meeting, and
# scanning for it costs the same as scanning for a real one.
MAX_NAME_CHARS = 64

# Bounds the per-line scan. A vault with more linkable topics than this has a
# taxonomy problem that silent truncation would only hide, so the cap is
# deliberately generous.
MAX_NAMES = 512

# Directories are scanned one level deep at most this many entries, so a
# misconfigured path pointing at the vault root cannot stall materialization.
MAX_SCANNED_FILES = 4096

_WORDISH = re.compile(r"[0-9A-Za-z_]")

# Only ever used to find regions that must be left alone, never to create them.
_EXISTING_LINK = re.compile(r"!?\[\[[^\[\]]*\]\]")
_LINK_TARGET = re.compile(r"!?\[\[([^\[\]|#]+)(?:#[^\[\]|]*)?(?:\|[^\[\]]*)?\]\]")


@dataclass(frozen=True)
class EntityReference:
    name: str
    target: str


@dataclass(frozen=True)
class EntityIndex:
    """The names that may be linked, longest first.

    Longest first is not a performance choice, it is a correctness one: with
    both 张三 and 张三丰 in the vault, matching the shorter name first would
    turn 张三丰 into ``[[张三]]丰`` and silently attribute a sentence to the
    wrong person.
    """

    names: tuple[str, ...] = ()
    targets: tuple[tuple[str, str], ...] = ()

    def __bool__(self) -> bool:
        return bool(self.names)

    @classmethod
    def build(
        cls,
        *,
        people: Iterable[Any] = (),
        topics: Iterable[Any] = (),
    ) -> "EntityIndex":
        targets_by_name: dict[str, str] = {}
        for raw in list(people) + list(topics):
            if isinstance(raw, EntityReference):
                name = _normalized(raw.name)
                link_target = raw.target
            else:
                name = _normalized(raw)
                link_target = name
            if not name or name in targets_by_name:
                continue
            targets_by_name[name] = link_target
            if len(targets_by_name) >= MAX_NAMES:
                break
        names = tuple(sorted(targets_by_name, key=lambda name: (-len(name), name)))
        return cls(names, tuple((name, targets_by_name[name]) for name in names))

    def target_for(self, name: str) -> str:
        for candidate, target in self.targets:
            if candidate == name:
                return target
        return name


def _normalized(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    name = " ".join(raw.split())
    if not MIN_NAME_CHARS <= len(name) <= MAX_NAME_CHARS:
        return ""
    # A note whose name already contains link syntax cannot be addressed by
    # wrapping it in more of the same, and trying would produce broken markup
    # in the middle of the user's sentence.
    if "[[" in name or "]]" in name or "|" in name or "#" in name:
        return ""
    return name


def _relative_parts(relative_dir: Any) -> tuple[str, ...] | None:
    """The vault-relative path parts, or None when the path is unusable."""
    cleaned = str(relative_dir or "").strip()
    if not cleaned:
        return None
    if PurePosixPath(cleaned).is_absolute() or Path(cleaned).is_absolute():
        return None
    posix = PurePosixPath(cleaned.strip("/"))
    if not posix.parts or ".." in posix.parts:
        return None
    return posix.parts


def topic_dir_is_addressable(relative_dir: Any) -> bool:
    """Whether this configured value could ever name a folder inside the vault."""
    return _relative_parts(relative_dir) is not None


def topic_names(root: Path | str, relative_dir: str) -> tuple[str, ...]:
    """Note names under a vault-relative directory, for use as link targets.

    Returns nothing at all for an unset, absolute or escaping path. A directory
    the user cannot have meant is treated as "no topics" rather than sanitised
    into some nearby directory, because quietly linking a meeting note against
    the wrong folder is not a recoverable mistake — the links are already in
    the vault by the time anyone notices.
    """
    parts = _relative_parts(relative_dir)
    if parts is None:
        return ()
    try:
        base = Path(root) / Path(*parts)
        entries = sorted(base.iterdir())
    except (OSError, ValueError):
        # A vault that has not created the folder yet is not an error: the
        # setting is allowed to point at a directory the user is about to make.
        return ()
    names: list[str] = []
    for index, entry in enumerate(entries):
        if index >= MAX_SCANNED_FILES:
            break
        if entry.suffix.lower() != ".md" or not entry.is_file():
            continue
        name = _normalized(entry.stem)
        if name:
            names.append(name)
    return tuple(names)


def existing_link_targets(root: Path | str, text: str) -> tuple[EntityReference, ...]:
    """Valid link targets the user already placed in this meeting note.

    This is deliberately not a global backlink scan. A name becomes eligible
    only when the current note already links it *and* the corresponding Markdown
    file exists at that exact vault-relative path (or at the vault root for a
    bare target). That reuses the user's own graph decision without inventing a
    note or guessing among duplicate basenames.
    """
    vault = Path(root)
    references: list[EntityReference] = []
    seen: set[str] = set()
    for match in _LINK_TARGET.finditer(text):
        if match.group(0).startswith("!"):
            continue
        raw = match.group(1).strip()
        if not raw:
            continue
        relative = PurePosixPath(raw)
        if relative.is_absolute() or ".." in relative.parts:
            continue
        path = vault.joinpath(*relative.parts)
        if path.suffix.lower() not in (".md", ".markdown"):
            path = Path(f"{path}.md")
        try:
            if not path.resolve().is_relative_to(vault.resolve()) or not path.is_file():
                continue
        except OSError:
            continue
        name = _normalized(path.stem)
        if name and name not in seen:
            seen.add(name)
            references.append(EntityReference(name=name, target=relative.as_posix()))
    return tuple(references)


def linkify(text: str, index: EntityIndex, target: NoteTarget) -> str:
    """Link the first mention of each known entity in one rendered line.

    Only the first, because linking every 李四 in a five-sentence note turns
    the note into a wall of brackets and adds nothing: one backlink already
    connects the two notes, and Obsidian counts the link, not the mentions.

    Text already inside ``[[...]]`` is never touched, so re-rendering the same
    events is idempotent — which the merge relies on to decide that a
    re-materialization with no new events changed nothing.
    """
    if not text or not index:
        return text
    # In a dialect without wikilinks there is nothing to add and the loop below
    # would rewrite each name to itself; bail before touching the string.
    probe = index.names[0]
    if note_targets.person(target, probe, linkable=True) == probe:
        return text
    chunks = _split_protected(text)
    for name in index.names:
        rendered = note_targets.person(
            target,
            index.target_for(name),
            linkable=True,
        )
        chunks = _link_first(chunks, name, rendered)
    return "".join(chunk for chunk, _ in chunks)


def _split_protected(text: str) -> list[tuple[str, bool]]:
    """Split into ``(fragment, is_protected)`` so existing links stay intact."""
    chunks: list[tuple[str, bool]] = []
    cursor = 0
    for match in _EXISTING_LINK.finditer(text):
        if match.start() > cursor:
            chunks.append((text[cursor:match.start()], False))
        chunks.append((match.group(0), True))
        cursor = match.end()
    if cursor < len(text):
        chunks.append((text[cursor:], False))
    return chunks


def _link_first(
    chunks: list[tuple[str, bool]], name: str, rendered: str
) -> list[tuple[str, bool]]:
    for position, (fragment, protected) in enumerate(chunks):
        if protected:
            continue
        start = _find_mention(fragment, name)
        if start is None:
            continue
        end = start + len(name)
        replacement: list[tuple[str, bool]] = []
        if start:
            replacement.append((fragment[:start], False))
        replacement.append((rendered, True))
        if end < len(fragment):
            replacement.append((fragment[end:], False))
        return chunks[:position] + replacement + chunks[position + 1:]
    return chunks


def _find_mention(haystack: str, name: str) -> int | None:
    """Where `name` occurs as a mention rather than as part of a longer word.

    The boundary is only enforced on the sides where it means something. 「李四」
    inside 「李四说」 is a mention, because Chinese does not delimit words — but
    ``Ann`` inside ``Anniversary`` is not, and linking it would attribute a
    date to a person.
    """
    cursor = 0
    while True:
        start = haystack.find(name, cursor)
        if start < 0:
            return None
        end = start + len(name)
        left_ok = not (
            _WORDISH.match(name[0])
            and start > 0
            and _WORDISH.match(haystack[start - 1])
        )
        right_ok = not (
            _WORDISH.match(name[-1])
            and end < len(haystack)
            and _WORDISH.match(haystack[end])
        )
        if left_ok and right_ok:
            return start
        cursor = start + 1
