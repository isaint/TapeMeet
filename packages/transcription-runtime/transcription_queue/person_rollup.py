"""A person note that records where the person actually appeared.

`entity_links` makes `[[张三]]` resolve and `people_store` records a voiceprint,
so the mechanism for a person note is complete — and the note is still empty.
Opening it tells you nothing: not which meetings he was in, not what he
committed to. Requirement 3 ends at 人物档案, and a link target is not one.

## Where the content comes from

Only from the meeting journal, and only from evidence a human confirmed:

* **appearances** come from `speaker_identity_evidence` events whose
  `confirmed_by_human` is true. Raw diarization output is a cluster of audio,
  not a person, and writing "张三 attended" on the strength of a cosine
  similarity puts a claim in the user's vault that nobody made. This is the same
  rule that governs whether a name renders as a `[[wikilink]]`, applied to the
  same evidence, deliberately: two thresholds for "do we believe this is him"
  would eventually disagree.
* **commitments** come from that meeting's `action_item` events whose owner
  resolves to this person.

No new event type and no new schema: everything above is already in the journal
under a contract that already exists. A rollup is a *view*, and giving a view its
own contract would mean two places to keep the same truth.

## Why a person note is never created

`entity_links` will not invent a note, because in Obsidian a link to a missing
note creates it on click and the user, not the runtime, decides who exists in
their vault. The rollup follows that rule for the same reason: a confirmed
speaker identity says a person spoke, not that the user wants a file for them.
An absent note therefore means "nothing to do", never "create one".

## Two authorities, one file

A person note has a user writing prose and a runtime writing a region, exactly
like a meeting note, so it goes through exactly the same three-way merge. A
hand-written `## Background` is user content and comes back byte-for-byte; if the
user edits inside the region, their version is preserved and the conflict is
reported rather than being overwritten by a refresh that looked successful.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from . import note_targets, person_identity
from .note_targets import NoteTarget

__all__ = [
    "APPEARANCES_SECTION",
    "ROLLUP_FOLDER",
    "Appearance",
    "collect_appearances",
    "render_appearances",
    "roll_up_meeting",
    "MAX_APPEARANCES",
    "MAX_COMMITMENTS",
]

APPEARANCES_SECTION = "appearances"

#: State-directory folder holding one accumulator per person. Sibling of the
#: meeting journals, and the same class of artifact as `materialization.json`:
#: it records what the runtime last wrote so the next merge has a base.
ROLLUP_FOLDER = "person-rollup"

ROLLUP_VERSION = 1

#: Meetings listed in one person note. A profile that lists nine hundred
#: meetings is a log, and the note stops being readable long before that.
MAX_APPEARANCES = 100

#: Commitments carried per meeting. Bounded because an action-item extractor
#: having a bad day must not be able to grow one note without limit.
MAX_COMMITMENTS = 10

_MAX_TEXT = 300


@dataclass(frozen=True)
class Appearance:
    """One meeting, from one person's point of view."""

    meeting_id: str
    person_id: str
    name: str
    note_name: str
    occurred_at: str
    commitments: tuple[str, ...] = ()


def _one_line(value: Any, limit: int = _MAX_TEXT) -> str:
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    return text[:limit].rstrip()


def _owner_person(owner: str, identities: Mapping[str, Any]) -> str:
    """The `person_id` an action item's owner names, or ''.

    Matched against both the speaker tag and the resolved name, because an
    extractor writes whichever it saw. An owner that matches neither belongs to
    nobody here and is dropped rather than guessed at -- attributing a
    commitment to the wrong person is the one failure a profile must not have.
    """
    needle = _one_line(owner).casefold()
    if not needle:
        return ""
    for tag, identity in identities.items():
        if not getattr(identity, "linkable", False):
            continue
        if needle == tag.casefold() or needle == (identity.name or "").casefold():
            return identity.person_id
    return ""


def collect_appearances(events: Sequence[Mapping[str, Any]], *,
                        meeting_id: str,
                        note_name: str,
                        occurred_at: str,
                        identities: Mapping[str, Any]) -> list[Appearance]:
    """One `Appearance` per human-confirmed person in this meeting.

    `identities` is the materializer's own resolution of the meeting's speaker
    tags, passed in rather than recomputed so the person note and the meeting
    note cannot disagree about who was in the room.
    """
    confirmed = person_identity.confirmed_identities(identities)
    if not confirmed:
        return []

    commitments: dict[str, list[str]] = {}
    for event in events:
        if not isinstance(event, Mapping) or event.get("event_type") != "action_item":
            continue
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            continue
        text = _one_line(payload.get("text"))
        if not text:
            continue
        person = _owner_person(str(payload.get("owner") or ""), identities)
        if not person:
            continue
        rows = commitments.setdefault(person, [])
        if text not in rows and len(rows) < MAX_COMMITMENTS:
            rows.append(text)

    seen: set[str] = set()
    out: list[Appearance] = []
    for identity in confirmed:
        # Diarization routinely splits one voice across several tags, so the
        # same person arrives more than once. Emitting one appearance each would
        # claim they attended the meeting twice.
        if identity.person_id in seen:
            continue
        seen.add(identity.person_id)
        out.append(Appearance(
            meeting_id=meeting_id,
            person_id=identity.person_id,
            name=identity.name or "",
            note_name=note_name,
            occurred_at=occurred_at,
            commitments=tuple(commitments.get(identity.person_id, ())),
        ))
    return out


def render_appearances(rows: Sequence[Mapping[str, Any]],
                       target: NoteTarget) -> str:
    """The `appearances` section body.

    A pure function of `rows` and `target`: no clock and no filesystem. The
    materializer re-renders on every refresh and compares against what it last
    wrote, so anything ambient here would look like a user edit on the next
    machine to sync and raise a conflict nobody caused.
    """
    lines = ["## 会议出场", ""]
    if not rows:
        lines.append("_暂无已确认的出场记录。_")
        return "\n".join(lines)

    for row in rows:
        note_name = str(row.get("note_name") or "")
        date = str(row.get("occurred_at") or "")[:10]
        label = note_targets.link(target, note_name) if note_name else "(未命名会议)"
        lines.append(f"- {date} · {label}" if date else f"- {label}")
        for text in list(row.get("commitments") or ())[:MAX_COMMITMENTS]:
            lines.append(f"    - [ ] {text}")
    return "\n".join(lines)


# --- accumulation ------------------------------------------------------------

def _rollup_path(state_dir: Path, person_id: str) -> Path:
    # `validate_person_id` first, always: this value becomes a filename, and a
    # person id that has not been checked is a path traversal waiting for a
    # malformed journal payload.
    checked = person_identity.validate_person_id(person_id)
    return Path(state_dir) / ROLLUP_FOLDER / f"{checked}.json"


def _load_rollup(state_dir: Path, person_id: str) -> dict[str, Any]:
    empty: dict[str, Any] = {"version": ROLLUP_VERSION, "meetings": {}, "section": ""}
    try:
        payload = json.loads(_rollup_path(state_dir, person_id).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        # No record, or one we cannot read. Treated as "no base", which degrades
        # the merge to a first write: the region is rewritten, the user's
        # surrounding note is not. Losing the accumulator loses history, not
        # user text, and it rebuilds as meetings are re-materialized.
        return empty
    if not isinstance(payload, dict) or payload.get("version") != ROLLUP_VERSION:
        return empty
    meetings = payload.get("meetings")
    section = payload.get("section")
    if not isinstance(meetings, dict) or not isinstance(section, str):
        return empty
    return {"version": ROLLUP_VERSION, "meetings": meetings, "section": section}


def _save_rollup(state_dir: Path, person_id: str, record: Mapping[str, Any]) -> None:
    path = _rollup_path(state_dir, person_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({
        "version": ROLLUP_VERSION,
        "meetings": dict(record["meetings"]),
        "section": record["section"],
    }, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def _ordered(meetings: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Newest first, ties broken by meeting id so a re-render is byte-stable."""
    rows = [dict(row) for row in meetings.values() if isinstance(row, Mapping)]
    rows.sort(key=lambda row: (str(row.get("occurred_at") or ""),
                               str(row.get("meeting_id") or "")), reverse=True)
    return rows[:MAX_APPEARANCES]


def roll_up_meeting(state_dir: Path, appearances: Iterable[Appearance], *,
                    root: Path,
                    target: NoteTarget,
                    cutoff_seq: int = 0,
                    writer: Callable[[str, Path], None] | None = None,
                    ) -> list[dict[str, Any]]:
    """Fold one meeting into each confirmed attendee's person note.

    Returns one result per person actually considered, including the ones whose
    note does not exist: a caller that cannot tell "skipped" from "written" would
    report a successful rollup for a vault where nothing happened, which is the
    green-but-measured-nothing failure this repository keeps re-learning.
    """
    from . import people_store, vault_materializer
    from .core import atomic_text

    base_root = Path(root).resolve()
    results: list[dict[str, Any]] = []
    for appearance in appearances:
        note = (people_store.find_person_note(base_root, appearance.name)
                if appearance.name else None)
        if note is None:
            results.append({
                "personId": appearance.person_id,
                "name": appearance.name,
                "status": "no_note",
                "note": "",
                "meetings": 0,
                "conflicts": [],
            })
            continue

        record = _load_rollup(state_dir, appearance.person_id)
        meetings = dict(record["meetings"])
        # Keyed by meeting id, so re-materializing a meeting updates its entry
        # instead of listing it twice.
        meetings[appearance.meeting_id] = {
            "meeting_id": appearance.meeting_id,
            "note_name": appearance.note_name,
            "occurred_at": appearance.occurred_at,
            "commitments": list(appearance.commitments),
        }
        rows = _ordered(meetings)
        body = render_appearances(rows, target)

        try:
            existing = note.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            results.append({
                "personId": appearance.person_id,
                "name": appearance.name,
                "status": "unreadable",
                "note": note.name,
                "meetings": len(rows),
                "conflicts": [],
            })
            continue

        merged = vault_materializer.merge_note(
            existing,
            meeting_id=appearance.person_id,
            base_sections=({APPEARANCES_SECTION: record["section"]}
                           if record["section"] else {}),
            new_sections={APPEARANCES_SECTION: body},
            cutoff_seq=cutoff_seq,
            owner="person",
        )
        changed = merged.text != existing
        if changed:
            write = writer or (lambda text, dest: atomic_text(text, dest, base_root))
            write(merged.text, note)
        _save_rollup(state_dir, appearance.person_id,
                     {"meetings": meetings, "section": body})
        results.append({
            "personId": appearance.person_id,
            "name": appearance.name,
            "status": "written" if changed else "unchanged",
            "note": note.name,
            "meetings": len(rows),
            "conflicts": list(merged.conflicts),
        })
    return results


def roll_up_journal(journal: Any, *, cutoff_seq: int, target: NoteTarget,
                    note_name: str,
                    people_dir: str = "",
                    writer: Callable[[str, Path], None] | None = None,
                    ) -> list[dict[str, Any]]:
    """Fold a just-materialized meeting into its confirmed attendees' notes.

    Reads the journal a second time rather than accepting the materializer's
    already-resolved identities, because the alternative is threading person
    state through `vault_materializer.materialize` -- whose every `except` block
    is required by an AST-level test to do nothing but re-raise, so a person
    note that cannot be written would abort publishing the meeting note. A
    person note is downstream of the meeting note and must never be able to
    fail it.
    """
    from .person_identity import PersonDirectory, resolve_identities

    report = journal.recover()
    events = [event for event in report.events
              if int(event.get("seq", 0)) <= cutoff_seq]
    if not events:
        return []
    directory = PersonDirectory.from_vault(target.root, people_dir=people_dir)
    identities = resolve_identities(events, directory)
    appearances = collect_appearances(
        events,
        meeting_id=journal.meeting_id,
        note_name=note_name,
        occurred_at=str(events[0].get("created_at") or ""),
        identities=identities,
    )
    return roll_up_meeting(
        journal.state_workspace, appearances,
        root=Path(target.root), target=target, cutoff_seq=cutoff_seq,
        writer=writer,
    )
